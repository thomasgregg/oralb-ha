"""Protocol 6 regression captures and the explicitly authorized diagnostic transport."""

import asyncio
from types import SimpleNamespace
import time
from unittest.mock import AsyncMock, Mock, patch

import pytest
from bleak.exc import BleakError
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
import voluptuous as vol  # Import after Core installs its validation backend.

from custom_components.oralb_live import async_setup, const, coordinator, protocol6_probe
from custom_components.oralb_live.protocol import decode_session_record, parse_session_record
from custom_components.oralb_live.protocol6_probe import describe, inspect_records
from custom_components.oralb_live.sync_transport import ManualError
from tests.test_sensor_restart import _brush, _home

# Public fixtures from #93, comment 8077533965. The first pair is one revision.
CAPTURES = [
    ("226f5924b00678802e000000d6010000000101005a", 1712, 0, 46, 120, 4, 0, 90, 0.0, 47.0, 1),
    ("226f5924b00678803200000010020000000505005a", 1712, 0, 50, 120, 4, 0, 90, 0.0, 52.8, 5),
    ("7f245924af067880820000001e0505060001010124", 1711, 0, 130, 120, 4, 1, 36, 0.0, 131.0, 1),
    ("8f625524ae06f0808c000000c6050405000e0e002d", 1710, 0, 140, 240, 4, 0, 45, 0.0, 147.8, 14),
    ("97595524ad06788047000000d30204050001010031", 1709, 0, 71, 120, 4, 0, 49, 0.0, 72.3, 1),
    ("b6125424ac06788022000000620104050001010033", 1708, 0, 34, 120, 4, 0, 51, 0.0, 35.4, 1),
    ("e20f5424ab06788024000000710105060001010034", 1707, 0, 36, 120, 4, 0, 52, 0.0, 36.9, 1),
    ("97ac5a24aa0678802000000051010305000101002c", 1706, 0, 32, 120, 4, 0, 44, 0.0, 33.7, 1),
]
RAW = [bytes.fromhex(row[0]) for row in CAPTURES]
COMMAND = "a0f0ff21-5047-4d53-8208-4f72616c2d42"


@pytest.mark.parametrize("capture", CAPTURES)
def test_selected_layout_does_not_enable_ordinary_protocol6_reads(capture):
    hex_data, sid, user, duration, target, sectors, mode, battery, high, low, events = capture
    raw = bytes.fromhex(hex_data)
    assert decode_session_record(raw, protocol_version=6).status == "unsupported"
    record = parse_session_record(raw)
    assert (record["session_id"], record["user_id"]) == (sid, user)
    assert (record["high_pressure_time"], record["low_pressure_time"]) == (high, low)
    assert describe(raw, 0) == {
        "status": "candidate", "session_id": sid, "duration": duration,
        "mode": mode, "target": target, "sectors": sectors,
        "battery_end": battery, "on_events": events,
        "clock_consistent": False, "pressure_exceeds_duration": True,
        "high_pressure_seconds": high, "low_pressure_seconds": low,
    }


@pytest.mark.parametrize("raw", [
    b"", bytes(20), bytes(21), bytes(23), b"\x44" * 21, b"\xff" * 21,
    RAW[0][:4] + bytes(2) + RAW[0][6:],
    RAW[0][:-1] + b"\x65", RAW[0][:8] + bytes(2) + RAW[0][10:],
    RAW[0][:8] + b"\xff\xff" + RAW[0][10:],
])
def test_bad_selected_data(raw):
    assert describe(raw, None)["status"] != "candidate"


def test_clock_never_becomes_a_date_or_an_import():
    end = int.from_bytes(RAW[0][:4], "little") + 46
    for clock in (None, 0, end - 1, 0xFFFFFFFF):
        assert not describe(RAW[0], clock)["clock_consistent"]
    assert describe(RAW[0], end)["clock_consistent"]
    assert not describe(bytes(4) + RAW[0][4:], end)["clock_consistent"]


class Client:
    is_connected = True

    def __init__(self):
        self.services = SimpleNamespace(get_characteristic=self.lookup)
        self.properties = {COMMAND: ["write"]}
        self.values = {
            const.CHAR_MODEL_ID: bytes((50, 6, 107)),
            const.CHAR_STATE: bytes((4, 0)),
            const.CHAR_BRUSH_TIME: bytes((0, 0)),
            const.CHAR_RTC: bytes(4),
            const.CHAR_STATUS_BLOB: bytes((37, 0)),
        }
        self.responses = [bytes(21), RAW[0], *RAW[2:7], RAW[1]]
        self.writes = []
        self.io = []

    def lookup(self, uuid):
        props = self.properties.get(uuid, ["read"])
        return SimpleNamespace(properties=props) if props else None

    async def read_gatt_char(self, uuid):
        self.io.append(uuid)
        if uuid == const.CHAR_SESSION_DATA:
            return self.responses.pop(0)
        return self.values[uuid]

    async def write_gatt_char(self, uuid, data, *, response):
        assert uuid == COMMAND and response is True
        assert self.io[-1] == const.CHAR_STATE
        assert len(data) == 2 and data[0] == 2 and data[1] in range(6)
        self.io.append(uuid)
        self.writes.append(data[1])

    async def disconnect(self):
        self.is_connected = False


def test_multi_record_scan_revision_and_no_raw_timestamps():
    client = Client()
    result = asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert client.writes == [0, 1, 2, 3, 4, 5, 0]
    assert result["clock"] == "unset" and result["battery_now"] == 37
    assert result["baseline"] == "empty" and result["selection_changed_bytes"]
    assert result["latest_recheck"] == "revised"
    assert [r["session_id"] for r in result["records"]] == list(range(1712, 1706, -1))
    for pos, uuid in enumerate(client.io):
        if uuid == COMMAND:
            assert client.io[pos + 1] == const.CHAR_SESSION_DATA
    assert "timestamp" not in str(result) and "user_id" not in str(result)


@pytest.mark.parametrize(("earlier", "status"), [
    (RAW[1], "repeated_identity"), (bytes(21), "empty"), (RAW[0][:20], "unexpected_length"),
])
def test_scan_stops_then_reselects_latest(earlier, status):
    client = Client()
    client.responses = [RAW[0], RAW[0], earlier, RAW[0]]
    result = asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert client.writes == [0, 1, 0]
    assert result["records"][-1]["status"] == status
    assert not result["selection_changed_bytes"]
    assert result["latest_recheck"] == "unchanged"


def test_backwards_brush_clock_and_shifted_slots():
    client = Client()
    client.responses = [RAW[0], RAW[6], RAW[7], bytes(21), RAW[1]]
    result = asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert not result["records"][1]["older_start_precedes_newer"]
    assert result["latest_recheck"] == "different_identity"


@pytest.mark.parametrize("identity", [
    b"", bytes((50, 6)), bytes((50, 7, 107)), bytes((49, 6, 107)), bytes((50, 6, 108)),
])
def test_identity_must_match_on_current_connection(identity):
    client = Client()
    client.values[const.CHAR_MODEL_ID] = identity
    with pytest.raises(ManualError):
        asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert not client.writes


@pytest.mark.parametrize("missing", [
    COMMAND, const.CHAR_MODEL_ID, const.CHAR_SESSION_DATA, const.CHAR_RTC, const.CHAR_STATE,
])
def test_require_capabilities_and_write_response(missing):
    client = Client()
    client.properties[missing] = ["write-without-response"] if missing == COMMAND else []
    with pytest.raises(ManualError):
        asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert not client.writes


@pytest.mark.parametrize("fault", ["state", "disconnect", "timeout", "error", "cancel"])
def test_never_retry_or_write_cleanup_after_failure(fault):
    client = Client()
    write = client.write_gatt_char

    async def interrupt(uuid, data, *, response):
        await write(uuid, data, response=response)
        if data[1] == 1:
            if fault == "state":
                client.values[const.CHAR_STATE] = b"\x03"
            elif fault == "disconnect":
                client.is_connected = False
            elif fault == "timeout":
                raise TimeoutError
            elif fault == "cancel":
                raise asyncio.CancelledError
            else:
                raise BleakError("failed")

    client.write_gatt_char = interrupt
    with pytest.raises((ManualError, TimeoutError, BleakError, asyncio.CancelledError)):
        asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert client.writes == [0, 1]


def advertisement(*, state=4, age=0, identity=(6, 50, 107)):
    return SimpleNamespace(
        time=time.monotonic() - age,
        manufacturer_data={
            const.ORALB_MANUFACTURER_ID: bytes((*identity, state)) + bytes(7)
        },
    )


@pytest.mark.parametrize("reason", [
    "direct", "bridge", "pending", "running", "settling", "stopping", "cooldown",
    "old", "missing", "other_model", "other_protocol", "other_firmware", "busy", "motor",
])
def test_preconditions_block_before_connect(tmp_path, reason):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        info = advertisement()
        if reason == "direct":
            brush.mode = const.CONNECTION_MODE_LIVE
        elif reason == "bridge":
            brush.charger.address = "matched"
        elif reason == "pending":
            brush._pending_session = Mock()
        elif reason == "running":
            brush._session_active = True
        elif reason == "settling":
            brush._session_record_not_before = time.monotonic() + 10
        elif reason == "stopping":
            brush._stopping = True
        elif reason == "cooldown":
            brush._last_sync_attempt = time.monotonic()
        elif reason == "old":
            info = advertisement(age=20)
        elif reason == "missing":
            info = None
        elif reason == "other_model":
            info = advertisement(identity=(6, 49, 107))
        elif reason == "other_protocol":
            info = advertisement(identity=(8, 50, 107))
        elif reason == "other_firmware":
            info = advertisement(identity=(6, 50, 106))
        elif reason == "busy":
            await brush._connect_lock.acquire()
        elif reason == "motor":
            info = advertisement(state=3)
        with (
            patch.object(coordinator.bluetooth, "async_last_service_info", return_value=info),
            patch.object(coordinator.bluetooth, "async_ble_device_from_address") as device,
            patch.object(brush, "_async_establish_brush_connection") as connect,
            pytest.raises(ManualError),
        ):
            await brush.async_probe_protocol6(include_older=True)
        device.assert_not_called()
        connect.assert_not_awaited()
    asyncio.run(exercise())


@pytest.mark.parametrize("loss", ["charger", "generation", "motor", "timeout", "ble", "unload"])
def test_loss_of_authority_while_waiting_for_a_read(tmp_path, loss):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        client = Client()
        got_read = asyncio.Event()
        read = client.read_gatt_char

        async def change(uuid):
            if uuid == const.CHAR_STATE:
                if loss == "charger":
                    brush._charger_association_generation += 1
                elif loss == "generation":
                    brush._session_generation += 1
                elif loss == "motor":
                    brush._session_active = True
                elif loss == "timeout":
                    raise TimeoutError
                elif loss == "ble":
                    raise BleakError("disconnected")
                else:
                    got_read.set()
                    await asyncio.Event().wait()
            return await read(uuid)

        client.read_gatt_char = change
        with (
            patch.object(coordinator.bluetooth, "async_last_service_info", return_value=advertisement()),
            patch.object(coordinator.bluetooth, "async_ble_device_from_address"),
            patch.object(brush, "_async_establish_brush_connection", return_value=client) as connect,
        ):
            if loss == "unload":
                task = asyncio.create_task(brush.async_probe_protocol6(include_older=True))
                await asyncio.wait_for(got_read.wait(), timeout=2)
                with pytest.raises(ManualError):
                    await brush.async_probe_protocol6(include_older=False)
                await brush.async_stop()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                with pytest.raises(ManualError):
                    await brush.async_probe_protocol6(include_older=True)
        connect.assert_awaited_once()
        assert not client.is_connected and not client.writes
        assert brush._manual_task is None and not brush._connect_lock.locked()
    asyncio.run(exercise())


def test_ha_action_requires_admin_confirmation_and_preserves_every_sensor(tmp_path):
    async def exercise():
        hass = await _home(tmp_path)
        await async_setup(hass, {})
        registry = er.async_get(hass)
        brush = _brush(hass)
        await brush.async_load_session_records()
        hass.data[const.DOMAIN] = {"brush": brush}
        entry = SimpleNamespace(entry_id="brush", disabled_by=None, pref_disable_new_entities=False)
        with patch.object(hass.config_entries, "async_get_entry", return_value=entry):
            entity = registry.async_get_or_create(
                "sensor", const.DOMAIN, f"{brush.address}-battery", config_entry=entry,
                suggested_object_id="test_brush",
            ).entity_id
        now = coordinator.dt_util.utcnow()
        brush.history.put(now, now, 90, 120, 0)
        brush.assign_session(brush.history.rows[0].uid, "a" * 32)
        brush.data["battery"] = 25
        before = (brush.data.copy(), brush.history.dump(), brush.history.updated_at)
        admin = Mock(is_admin=True, is_active=True)
        auth = SimpleNamespace(async_get_user=AsyncMock(return_value=admin))
        client = Client()

        async def call(user="tester", **data):
            return await hass.services.async_call(
                const.DOMAIN, "probe_protocol6", {"entity_id": entity, **data},
                blocking=True, return_response=True, context=Context(user_id=user),
            )

        with (
            patch.object(hass, "auth", auth, create=True),
            patch.object(coordinator.bluetooth, "async_last_service_info", return_value=advertisement()),
            patch.object(coordinator.bluetooth, "async_ble_device_from_address"),
            patch.object(brush, "_async_establish_brush_connection", return_value=client) as connect,
        ):
            for kwargs in (
                {}, {"confirm_selection": False}, {"confirm_selection": 1},
                {"confirm_selection": "true"}, {"confirm_selection": True, "index": 2},
                {"confirm_selection": True, "include_older": "yes"},
            ):
                with pytest.raises(vol.Invalid):
                    await call(**kwargs)
            with pytest.raises(Unauthorized):
                await call(None, confirm_selection=True)
            admin.is_admin = False
            with pytest.raises(Unauthorized):
                await call(confirm_selection=True)
            admin.is_admin = True
            admin.is_active = False
            with pytest.raises(Unauthorized):
                await call(confirm_selection=True)
            admin.is_active = True
            admin.permissions.check_entity.return_value = False
            with pytest.raises(Unauthorized):
                await call(confirm_selection=True)
            admin.permissions.check_entity.return_value = True
            connect.assert_not_awaited()
            result = await call(confirm_selection=True)
            assert result["records"] == [{"index": 0, **describe(RAW[0], 0)}]
            assert client.writes == [0] and not client.is_connected
            assert (brush.data, brush.history.dump(), brush.history.updated_at) == before
            with pytest.raises(ServiceValidationError):
                await call(confirm_selection=True)
            connect.assert_awaited_once()
        await brush.async_stop()
    asyncio.run(exercise())


def test_invalid_latest_does_not_trigger_a_history_scan():
    client = Client()
    client.responses = [RAW[0], bytes(21)]
    result = asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert result["records"] == [{"index": 0, "status": "empty"}]
    assert client.writes == [0]


def test_short_session_is_not_silently_discarded():
    client = Client()
    short = RAW[0][:8] + bytes((20, 0)) + RAW[0][10:]
    client.responses = [short, short]
    client.values[const.CHAR_RTC] = b""
    result = asyncio.run(inspect_records(client, lambda: None, include_older=False))
    assert result["clock"] == "missing"
    assert result["records"][0]["duration"] == 20
    assert not result["records"][0]["clock_consistent"]


def test_last_connection_may_be_fresh_while_other_advertisement_is_stale(tmp_path):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        with (
            patch.object(coordinator.bluetooth, "async_last_service_info",
                         side_effect=[advertisement(), advertisement(age=20)]),
            patch.object(brush, "_async_establish_brush_connection") as connect,
            pytest.raises(ManualError),
        ):
            await brush.async_probe_protocol6(include_older=True)
        connect.assert_not_awaited()
    asyncio.run(exercise())


def test_slow_client_overrides_connector_timeout_without_touching_default():
    async def exercise():
        with patch.object(coordinator.BleakClientWithServiceCache, "connect") as connect:
            client = object.__new__(coordinator.SlowConnectClient)
            await client.connect(timeout=20, dangerous_use_bleak_cache=True)
            connect.assert_awaited_once_with(timeout=45, dangerous_use_bleak_cache=True)
        assert const.SYNC_CONNECTION_TIMEOUT_SECONDS == 20
    asyncio.run(exercise())


@pytest.mark.parametrize("after", ["silent", "expired", "motor", "identity"])
def test_slow_connection_requires_live_identity_and_idle_state(tmp_path, after):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        client = Client()
        loop = asyncio.get_running_loop()
        now = loop.time()
        info = advertisement()

        async def connect(client_class, *args, **kwargs):
            nonlocal now, info
            assert client_class is coordinator.SlowConnectClient
            assert kwargs["max_attempts"] == 1
            now += 42
            info = {
                "silent": None,
                "expired": advertisement(age=42),
                "motor": advertisement(state=3),
                "identity": advertisement(identity=(6, 49, 50)),
            }[after]
            return client

        original_read = client.read_gatt_char

        async def read(uuid):
            nonlocal now
            now += 1  # 18 reads take this scan beyond the initial connection deadline.
            return await original_read(uuid)

        client.read_gatt_char = read
        with (
            patch.object(loop, "time", side_effect=lambda: now),
            patch.object(
                coordinator.bluetooth, "async_last_service_info", side_effect=lambda *a, **k: info
            ),
            patch.object(coordinator.bluetooth, "async_ble_device_from_address"),
            patch.object(coordinator, "establish_connection", side_effect=connect),
        ):
            if after in ("silent", "expired"):
                result = await brush.async_probe_protocol6(include_older=True)
                assert result["latest_recheck"] == "revised"
                assert client.writes == [0, 1, 2, 3, 4, 5, 0]
                assert brush._sync_window_blocker() is not None
            else:
                with pytest.raises(ManualError, match="Cannot test now"):
                    await brush.async_probe_protocol6(include_older=True)
                assert not client.writes
        assert not client.is_connected and not brush._connect_lock.locked()
        assert brush._manual_task is None
    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["connect", "wrapped", "clock", "write", "selected", "scan"])
def test_probe_timeout_identifies_stage_and_releases_lock(tmp_path, failure):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        client = Client()
        read = client.read_gatt_char
        write = client.write_gatt_char

        async def connect(*args, **kwargs):
            if failure == "connect":
                await asyncio.Event().wait()
            if failure == "wrapped":
                raise BleakError("private address") from TimeoutError
            return client

        async def slow_read(uuid):
            if failure == "clock" and uuid == const.CHAR_RTC:
                raise TimeoutError("private data")
            if (
                failure in ("selected", "scan")
                and uuid == const.CHAR_SESSION_DATA
                and client.writes == [0, 1]
            ):
                if failure == "scan":
                    await asyncio.Event().wait()
                raise TimeoutError
            return await read(uuid)

        async def slow_write(uuid, data, **kwargs):
            await write(uuid, data, **kwargs)
            if failure == "write" and data[1] == 1:
                raise TimeoutError

        client.read_gatt_char = slow_read
        client.write_gatt_char = slow_write
        stage = {
            "connect": "connecting", "wrapped": "connecting", "clock": "reading FF22",
            "write": "selecting slot 1 on FF21", "selected": "reading FF29 for slot 1",
            "scan": "reading FF29 for slot 1",
        }[failure]
        with (
            patch.object(coordinator.bluetooth, "async_last_service_info", return_value=advertisement()),
            patch.object(coordinator.bluetooth, "async_ble_device_from_address"),
            patch.object(brush, "_async_establish_brush_connection", side_effect=connect) as establish,
            patch.object(coordinator, "SLOW_CONNECT_SECONDS", 0.1),
            patch.object(protocol6_probe, "PROBE_SCAN_SECONDS", 0.1),
            pytest.raises(ManualError, match=f"Timed out while {stage}") as error,
        ):
            await asyncio.wait_for(brush.async_probe_protocol6(include_older=True), timeout=2)
        assert "private" not in str(error.value)
        establish.assert_awaited_once()
        if failure not in ("connect", "wrapped"):
            assert not client.is_connected
        assert client.writes == ([] if failure in ("connect", "wrapped", "clock") else [0, 1])
        assert not brush._connect_lock.locked() and brush._manual_task is None
    asyncio.run(exercise())


def test_expired_scan_cannot_start_a_write_after_idle_check():
    async def exercise():
        client = Client()
        loop = asyncio.get_running_loop()
        now = loop.time()

        def guard():
            nonlocal now
            if client.io and client.io[-1] == const.CHAR_STATE:
                now += protocol6_probe.PROBE_SCAN_SECONDS

        with (
            patch.object(loop, "time", side_effect=lambda: now),
            pytest.raises(ManualError, match="selecting slot 0 on FF21"),
        ):
            await inspect_records(client, guard, include_older=True)
        assert not client.writes
    asyncio.run(exercise())


@pytest.mark.parametrize(("timer", "status", "seconds"), [
    (b"", "invalid", None), (b"\x01", "invalid", None), (bytes(3), "invalid", None),
    (bytes((1, 60)), "invalid", None), (bytes((120, 1)), "invalid", None),
    (bytes(2), "zero", 0), (bytes((2, 9)), "present", 129),
    (None, "unavailable", None), (BleakError("private"), "read_failed", None),
    (TimeoutError("private"), "read_failed", None),
])
def test_optional_timer_after_reselection(timer, status, seconds):
    client = Client()
    if timer is None:
        client.properties[const.CHAR_BRUSH_TIME] = []
    read = client.read_gatt_char

    async def timer_read(uuid):
        if uuid != const.CHAR_BRUSH_TIME:
            return await read(uuid)
        assert client.writes == [0, 1, 2, 3, 4, 5, 0]
        if isinstance(timer, Exception):
            raise timer
        return timer

    client.read_gatt_char = timer_read
    report = asyncio.run(inspect_records(client, lambda: None, include_older=True))
    assert report["latest_recheck"] == "revised"
    assert report["timer_status"] == status and report.get("timer_seconds") == seconds
    assert "private" not in str(report)
    assert report["baseline_session_id"] is None


@pytest.mark.parametrize("interrupt", ["cancel", "disconnect"])
def test_optional_timer_never_hides_lost_connection(interrupt):
    client = Client()
    read = client.read_gatt_char

    async def timer_read(uuid):
        if uuid == const.CHAR_BRUSH_TIME:
            if interrupt == "cancel":
                raise asyncio.CancelledError
            client.is_connected = False
            raise BleakError("disconnected")
        return await read(uuid)

    client.read_gatt_char = timer_read
    with pytest.raises(asyncio.CancelledError if interrupt == "cancel" else ManualError):
        asyncio.run(inspect_records(client, lambda: None, include_older=False))
    assert client.writes == [0]


@pytest.mark.parametrize(("low", "exceeds"), [(259, False), (260, False), (261, True)])
def test_pressure_shares_one_duration_budget(low, exceeds):
    raw = bytearray(RAW[0])  # 46 seconds, including 20 seconds of high pressure
    raw[10:12] = (200).to_bytes(2, "little")
    raw[12:14] = low.to_bytes(2, "little")
    assert describe(bytes(raw), 0)["pressure_exceeds_duration"] is exceeds


@pytest.mark.parametrize("case", ["match", "changed", "different", "menu", "missing_local"])
def test_identity_must_remain_exact_if_another_firmware_is_supported(tmp_path, case):
    from custom_components.oralb_live import protocol

    async def exercise():
        brush = _brush(await _home(tmp_path))
        client = Client()
        connected = False
        future = protocol.BrushIdentity(50, 6, 108)
        client.values[const.CHAR_MODEL_ID] = bytes(future)

        def latest(*args, **kwargs):
            if case == "different" or (case == "changed" and connected):
                return advertisement()
            return advertisement(identity=(6, 50, 108), state=8 if case == "menu" else 4)

        async def connect(*args, **kwargs):
            nonlocal connected
            connected = True
            return client

        features = protocol.BrushIdentity(50, 6, 107).features
        with (
            patch.dict(protocol._BY_IDENTITY, {future: features}),
            patch.object(coordinator.bluetooth, "async_last_service_info", side_effect=latest),
            patch.object(coordinator.bluetooth, "async_ble_device_from_address"),
            patch.object(brush, "_async_establish_brush_connection", side_effect=connect),
        ):
            if case in ("match", "missing_local"):
                if case == "missing_local":
                    brush.data["last_session_duration"] = 46  # Restored data has no local witness.
                report = await brush.async_probe_protocol6(include_older=False)
                assert "local_duration" not in report and client.writes == [0]
            else:
                with pytest.raises(ManualError) as error:
                    await brush.async_probe_protocol6(include_older=False)
                assert not client.writes
                if case == "menu":
                    assert "charger" in str(error.value) and not connected
    asyncio.run(exercise())
