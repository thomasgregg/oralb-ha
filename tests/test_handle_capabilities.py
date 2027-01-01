"""Issue 38. Exercise the real coordinator, scheduler and Home Assistant BLE history."""

import asyncio
from contextlib import asynccontextmanager
from functools import partial
from itertools import product
from unittest.mock import patch

import pytest

from custom_components.oralb_live import protocol
from tests import test_battery_refresh as h
from tests import test_protocol6_probe as probe

C = h.const


def test_profiles_are_conservative_and_share_decoders():
    for version, model, firmware in product(
        (None, 0, 5, 6, 7, 8, 9, 10, 255), (None, 0, 49, 50, 51, 255),
        (None, 0, 50, 106, 107, 108, 255),
    ):
        identity = protocol.BrushIdentity(model, version, firmware)
        features = identity.features
        verified = identity == (50, 6, 107)
        assert features.manual_selection is verified
        assert features.verify_silent_battery is verified
        assert features.capture == ("once" if verified else "retry" if version == 6 else "off")
        assert features.zero_runtime_unavailable == (version == 6)
        assert features.decoder is (
            protocol.parse_session_record if version in (7, 8, 9) else None
        )
        result = protocol.decode_session_record(
            probe.RAW[0], protocol_version=version, model_id=model, firmware_revision=firmware,
        )
        assert result.status == (
            "unresolved" if version is None else "decoded" if features.decoder else "unsupported"
        )


@asynccontextmanager
async def handle(firmware=107):
    harness = h.BatteryRefreshTests()
    await harness.asyncSetUp()
    try:
        packets = partial(h._service_info, model=50, firmware=firmware)
        with patch.object(h, "_service_info", packets):
            yield harness
    finally:
        await harness.asyncTearDown()


async def minute(t):
    await t._advance(59)
    await t._feed(4, 120, protocol=6)
    await t._advance(1)


@pytest.mark.parametrize("record,clock", [
    (probe.RAW[2], bytes(4)), (probe.RAW[2], None), (probe.RAW[2], bytes(3)),
    (probe.RAW[2], h.PROTOCOL6_FF22), (probe.RAW[2][:19], bytes(4)), (bytes(21), bytes(4)),
    (None, None), (TimeoutError(), bytes(4)),
])
def test_one_settled_capture_and_manual_test_without_reload(record, clock):
    async def exercise():
        async with handle() as t:
            c = t.c
            await t._stop_session(protocol=6)
            t.status = bytes((77, 0, 0, 0))
            t.responses.update({C.CHAR_SESSION_DATA: record, C.CHAR_RTC: clock})
            await minute(t)
            assert c.data["battery"] == 77
            assert c.data["last_session_duration"] == 120
            assert c.data["sessions_today"] == 1
            assert c._session_sync_resolved() and not c._sync_waiting
            await minute(t)
            assert len(t.connections) == 2
            assert sum(uuid == C.CHAR_RING_COLOR for _, uuid in t.reads) == 1
            assert sum(uuid == C.CHAR_SESSION_DATA for _, uuid in t.reads) == 1
            t.client.write_gatt_char.assert_not_called()
            c.history.assign(t.clock.utcnow(), c.history.rows[0].uid, "a" * 32)
            before = c.data.copy(), c.history.dump(), c.history.updated_at
            client = probe.Client()
            client.responses = [probe.RAW[2], probe.RAW[3]]
            client.values[C.CHAR_BRUSH_TIME] = bytes((2, 20))
            with patch.object(c, "_async_establish_brush_connection", return_value=client):
                report = await c.async_probe_protocol6(include_older=False)
            assert client.writes == [0]
            assert report["local_duration"] == 120
            assert report["timer_seconds"] == 140
            assert report["selected_minus_local_seconds"] == 20
            assert report["mode_matches_local"]
            assert report["baseline_session_id"] == 1711
            assert report["records"][0]["session_id"] == 1710
            assert (c.data, c.history.dump(), c.history.updated_at) == before
    asyncio.run(exercise())


@pytest.mark.parametrize("failure", ["connect", "battery", "other_firmware"])
def test_failed_contact_or_unverified_firmware_keeps_retry(failure):
    async def exercise():
        async with handle(108 if failure == "other_firmware" else 107) as t:
            await t._stop_session(protocol=6)
            t.responses.update({C.CHAR_SESSION_DATA: probe.RAW[2], C.CHAR_RTC: bytes(4)})
            if failure == "connect":
                t.connection_error = TimeoutError()
            if failure == "battery":
                t.status = bytes((255,))
            await minute(t)
            assert t.c._sync_waiting and not t.c._session_sync_resolved()
            t.status = bytes((72,))
            t.connection_error = None
            await minute(t)
            assert t.c.data["battery"] == 72
            assert t.c._session_sync_resolved() == (failure != "other_firmware")
    asyncio.run(exercise())


@pytest.mark.parametrize("case", [
    "quiet", "other_firmware", "changed_model", "short_identity", "motor", "menu", "empty",
    "new_session", "bridge", "disconnect", "advert_motor", "timeout", "late_start",
    "new_stop", "stopping", "slow_reads", "connect_timeout",
])
def test_silent_connection_is_limited_to_verified_status(case):
    async def exercise():
        async with handle(108 if case == "other_firmware" else 107) as t:
            c = t.c
            await t._stop_session(protocol=6)
            await t._advance(59)
            await t._feed(4, 120, protocol=6)
            t.reads.clear()
            before = c.data["battery"]

            async def connect(*args, **kwargs):
                await t.clock.sleep(21 if case == "connect_timeout" else 18)
                return await t._connect()

            async def read(uuid):
                if case == "slow_reads":
                    await t.clock.sleep(2)
                if uuid == C.CHAR_MODEL_ID:
                    if case == "changed_model":
                        return bytes((49, 6, 107))
                    if case == "short_identity":
                        return bytes((50, 6))
                    return bytes((50, 6, 107))
                if uuid == C.CHAR_STATE:
                    if case == "new_session":
                        c._session_generation += 1
                    elif case == "bridge":
                        c._charger_association_generation += 1
                    elif case == "new_stop":
                        c._maintenance_revision += 1
                    elif case == "disconnect":
                        t.client.is_connected = False
                    elif case == "advert_motor":
                        await t._feed(3, 0, protocol=6)
                    elif case == "stopping":
                        c._stopping = True
                    elif case == "timeout":
                        await t.clock.sleep(4)
                    return {"motor": bytes([3]), "menu": bytes([8]), "empty": b""}.get(case, b"\x04")
                assert uuid == C.CHAR_STATUS_BLOB
                if case == "late_start":
                    await t._feed(3, 0, protocol=6)
                return bytes([67])

            t.c._async_establish_brush_connection.side_effect = connect
            t.read_hook = read
            await t._advance(29)
            reads = [uuid for _, uuid in t.reads]
            success = case in ("quiet", "slow_reads")
            assert c.data["battery"] == (67 if success else before)
            if success or case == "late_start":
                assert reads == [C.CHAR_MODEL_ID, C.CHAR_STATE, C.CHAR_STATUS_BLOB]
            else:
                assert C.CHAR_STATUS_BLOB not in reads
            if case in ("other_firmware", "connect_timeout"):
                assert not reads
            t.client.write_gatt_char.assert_not_called()
            assert not c._connect_lock.locked()
    asyncio.run(exercise())
