"""Issue 100. A fake handle with independent state, write and readback failures."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from bleak.exc import BleakError
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
import voluptuous as vol

from custom_components.oralb_live import async_setup, const, coordinator, head_reset
from custom_components.oralb_live.sync_transport import ManualError
from tests.test_protocol6_probe import Client, advertisement
from tests.test_sensor_restart import _add, _brush, _home, _state

FF2D = const.CHAR_REFILL_REMAINDER
FF21 = "a0f0ff21-5047-4d53-8208-4f72616c2d42"
FULL = bytes.fromhex("00 5a 00 60 54")
WRITES = [(FF21, b"\x37\x31"), (FF2D, FULL)]
CAPTURES = [
    ((50, 6, 107), bytes.fromhex("00 51 00 d0 50"), 81, 20688),
    ((49, 6, 50), bytes.fromhex("00 04 00 63 50"), 4, 20579),
]


class Handle(Client):
    def __init__(self, identity=CAPTURES[0][0], before=CAPTURES[0][1]):
        super().__init__()
        self.values[const.CHAR_MODEL_ID] = bytes(identity)
        self.values[FF2D] = before
        self.properties[FF2D] = ["read", "write"]
        self.after = FULL

    async def write_gatt_char(self, uuid, data, *, response):
        assert response is True and self.io[-1] == const.CHAR_STATE
        assert (uuid, data) == WRITES[len(self.writes)]
        self.io.append(uuid)
        self.writes.append((uuid, data))
        if uuid == FF2D:
            self.values[FF2D] = self.after


async def run(brush, client, identity=CAPTURES[0][0], state=4):
    model, protocol, firmware = identity
    info = advertisement(identity=(protocol, model, firmware), state=state)
    with (
        patch.object(coordinator.bluetooth, "async_last_service_info", return_value=info),
        patch.object(coordinator.bluetooth, "async_ble_device_from_address"),
        patch.object(brush, "_async_establish_brush_connection", return_value=client) as connect,
        patch.object(head_reset, "_SETTLE_SECONDS", 0),
    ):
        try:
            return await brush.async_reset_brush_head()
        finally:
            assert connect.await_count <= 1
            if connect.await_count:
                assert not client.is_connected


@pytest.mark.parametrize("identity,before,days,seconds", CAPTURES)
def test_verified_reset_and_repeated_press(tmp_path, identity, before, days, seconds):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        await brush.async_load_session_records()
        now = coordinator.dt_util.utcnow()
        brush.history.put(now, now, 90, 120, 0)
        brush.assign_session(brush.history.rows[0].uid, "a" * 32)
        history = brush.history.dump(), brush.history.updated_at
        d = await _add(brush, "refill_days")
        t = await _add(brush, "refill_brushing_time")
        client = Handle(identity, before)
        assert await run(brush, client, identity) == {
            "status": "verified", "previous_days": days, "previous_brushing_seconds": seconds,
            "days": 90, "brushing_seconds": 21600,
        }
        assert client.writes == WRITES
        assert client.io == [
            const.CHAR_MODEL_ID, FF2D, const.CHAR_STATE, FF21, const.CHAR_STATE, FF2D, FF2D,
        ]
        assert (d.native_value, t.native_value) == (90, 6)
        assert _state(d).attributes["brushing_time_remaining_seconds"] == 21600
        assert _state(t).attributes["refill_state"] == "on"
        assert (brush.history.dump(), brush.history.updated_at) == history
        again = Handle(identity, FULL)
        with pytest.raises(ManualError, match="60 seconds"):
            await run(brush, again, identity)
        brush._last_sync_attempt = 0
        assert (await run(brush, again, identity))["status"] == "already_full"
        assert not again.writes
        await brush.async_stop()
    asyncio.run(exercise())


@pytest.mark.parametrize("reason", [
    "model", "firmware", "protocol", "mismatch", "wrong_size", "live", "bridge", "pending",
    "busy", "settling", "idle", "summary", "menu", "running", "not_charging", "short_state",
    "no_read", "no_control", "no_ack", "off", "interval", "reset", "snooze", "unknown",
    "short", "long", "days", "seconds", "missing_days", "missing_seconds",
])
def test_fail_closed(tmp_path, reason):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        client = Handle()
        identity = {"model": (49, 6, 107), "firmware": (50, 6, 108),
                    "protocol": (50, 8, 107)}.get(reason, CAPTURES[0][0])
        if reason in ("model", "firmware", "protocol"):
            client.values[const.CHAR_MODEL_ID] = bytes(identity)
        elif reason == "mismatch":
            client.values[const.CHAR_MODEL_ID] = bytes(CAPTURES[1][0])
        elif reason == "wrong_size":
            client.values[const.CHAR_MODEL_ID] += b"\0"
        elif reason == "live":
            brush.mode = const.CONNECTION_MODE_LIVE
        elif reason == "bridge":
            brush.charger.address = "matched"
        elif reason == "pending":
            brush._pending_session = Mock()
        elif reason == "busy":
            await brush._connect_lock.acquire()
        elif reason == "settling":
            brush._sync_waiting = True
        elif reason == "not_charging":
            client.values[const.CHAR_STATE] = b"\x03\x00"
        elif reason == "short_state":
            client.values[const.CHAR_STATE] = b"\x04"
        elif reason == "no_read":
            client.properties[FF2D] = ["write"]
        elif reason == "no_control":
            client.properties[FF21] = []
        elif reason == "no_ack":
            client.properties[FF2D] = ["read", "write-without-response"]
        state = {"idle": 2, "summary": 9, "menu": 8, "running": 3}.get(reason, 4)
        raw = {"off": 255, "interval": 254, "reset": 1, "snooze": 2, "unknown": 3}
        if reason in raw:
            client.values[FF2D] = bytes([raw[reason]]) + FULL[1:]
        client.values[FF2D] = {
            "short": FULL[:-1], "long": FULL + b"x", "days": bytes.fromhex("00 5b 00 00 00"),
            "seconds": bytes.fromhex("00 01 00 61 54"), "missing_days": bytes.fromhex("00 ff ff 00 00"),
            "missing_seconds": bytes.fromhex("00 00 00 ff ff"),
        }.get(reason, client.values[FF2D])
        with pytest.raises(ManualError):
            await run(brush, client, identity, state)
        assert not client.writes
    asyncio.run(exercise())


@pytest.mark.parametrize("fault,count", [
    ("selection_timeout", 1), ("ownership", 1), ("session", 1), ("motor", 1),
    ("disconnect", 1), ("write_timeout", 2), ("read_error", 2), ("stale", 2),
    ("trailing", 2), ("partial", 2), ("state", 2), ("cancel", 2),
])
def test_no_retry_rollback_or_optimistic_update(tmp_path, fault, count):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        client = Handle()
        brush._apply_refill(client.values[FF2D])
        client.after = {"stale": client.values[FF2D], "trailing": FULL + b"x",
                        "partial": FULL[:-1], "state": b"\x01" + FULL[1:]}.get(fault, FULL)
        write = client.write_gatt_char
        read = client.read_gatt_char

        async def change(uuid, data, **kwargs):
            await write(uuid, data, **kwargs)
            if uuid == FF21:
                if fault == "selection_timeout":
                    raise TimeoutError
                if fault == "ownership":
                    brush._charger_association_generation += 1
                if fault == "session":
                    brush._session_generation += 1
                if fault == "motor":
                    client.values[const.CHAR_STATE] = b"\x03\x00"
                if fault == "disconnect":
                    client.is_connected = False
            elif fault == "write_timeout":
                raise TimeoutError

        async def interrupt(uuid):
            if uuid == FF2D and len(client.writes) == 2:
                if fault == "read_error":
                    raise BleakError("private data")
                if fault == "cancel":
                    raise asyncio.CancelledError
            return await read(uuid)

        client.write_gatt_char = change
        client.read_gatt_char = interrupt
        if fault == "cancel":
            with pytest.raises(asyncio.CancelledError):
                await run(brush, client)
        else:
            with pytest.raises(ManualError, match="Reset unverified"):
                await run(brush, client)
        assert client.writes == WRITES[:count]
        assert brush.data["refill_days"] == 81 and brush.data["refill_brushing_time"] == 20688
        assert brush._manual_task is None and not brush._connect_lock.locked()
    asyncio.run(exercise())


def test_action_needs_explicit_confirmation_and_one_authorized_handle(tmp_path):
    async def exercise():
        hass = await _home(tmp_path)
        await async_setup(hass, {})
        registry = er.async_get(hass)
        brush = _brush(hass)
        hass.data[const.DOMAIN] = {"brush": brush}
        entry = SimpleNamespace(entry_id="brush", disabled_by=None, pref_disable_new_entities=False)
        with patch.object(hass.config_entries, "async_get_entry", return_value=entry):
            entity, charger = [
                registry.async_get_or_create(
                    "sensor", const.DOMAIN, f"{brush.address}-{key}", config_entry=entry,
                    suggested_object_id=key,
                ).entity_id for key in ("battery", "iosense-state")
            ]
        admin = Mock(is_admin=True, is_active=True)
        auth = SimpleNamespace(async_get_user=AsyncMock(return_value=admin))

        async def call(user="admin", target=entity, **data):
            return await hass.services.async_call(
                const.DOMAIN, "reset_brush_head", {"entity_id": target, **data},
                blocking=True, return_response=True, context=Context(user_id=user),
            )

        with (
            patch.object(hass, "auth", auth, create=True),
            patch.object(brush, "async_reset_brush_head", return_value={"status": "verified"}) as reset,
        ):
            for kwargs in (
                {}, {"confirm_reset": False}, {"confirm_reset": 1},
                {"confirm_reset": "true"}, {"confirm_reset": True, "days": 120},
                {"confirm_reset": True, "command": "37 31"},
            ):
                with pytest.raises(vol.Invalid):
                    await call(**kwargs)
            with pytest.raises(ServiceValidationError):
                await call(target=charger, confirm_reset=True)
            with pytest.raises(Unauthorized):
                await call(None, confirm_reset=True)
            for attr in ("is_admin", "is_active"):
                setattr(admin, attr, False)
                with pytest.raises(Unauthorized):
                    await call(confirm_reset=True)
                setattr(admin, attr, True)
            admin.permissions.check_entity.return_value = False
            with pytest.raises(Unauthorized):
                await call(confirm_reset=True)
            admin.permissions.check_entity.return_value = True
            reset.assert_not_awaited()
            assert await call(confirm_reset=True) == {"status": "verified"}
            reset.assert_awaited_once_with()
            reset.side_effect = ManualError("Reset unverified")
            with pytest.raises(ServiceValidationError, match="Reset unverified"):
                await call(confirm_reset=True)
        await brush.async_stop()
    asyncio.run(exercise())
