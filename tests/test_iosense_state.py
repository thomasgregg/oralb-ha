"""Issue #70. Simulated Bluetooth, real bridge, session tracker and HA clock."""

import asyncio

import pytest

from tests.test_battery_refresh import _service_info, const, sensor
from tests.test_charger_discovery_retry import NEIGHBOR, OWN, radio
from tests.test_post_session_beta import brush
from oralb_live.charger_protocol import ChargerCommand, decode_charger_read


def status(bridge, value, sample=None):
    packet = decode_charger_read(bytes([ChargerCommand.BRUSH_STATUS, 0xC0, value]))
    bridge._apply_native_packet(packet, sampled_at=sample)


def assumed(c, key="toothbrush_state"):
    description = next(d for d in sensor.SENSORS if d.key == key)
    return sensor.OralBLiveSensor(c, description).assumed_state


@pytest.mark.parametrize("source", ["charger_bit", "native", "handle", "after_loss"])
def test_dock_without_brushing(source):
    async def exercise():
        async with radio() as r:
            h, b = r.h, r.bridge
            c = h.c
            c.async_start()
            r.advert(OWN)
            await r.advance(1)
            assert b.address == OWN
            await h._feed(8)
            await r.advance(1)
            r.brush_status[OWN] = 1
            r.advert(OWN, bits=0x48)
            await r.advance(3)
            assert b.session_running and not b.confirmed
            assert c.data["state"] == "selection_menu"
            if source == "handle":
                await h._feed(4)
                status(b, 0)
            elif source == "native":
                status(b, 3)
            else:
                status(b, 0)
                if source == "after_loss":
                    c._async_unavailable(None)
                    assert assumed(c)
                r.brush_status[OWN] = 0
                r.advert(OWN, bits=0x50)
            assert c.data["state"] == "charging"
            assert c.data["state_raw"] == 4
            assert not assumed(c)
            assert not c._session_active and c._menu_timer is None
            await r.advance(120)
            assert c.data["state"] == "charging"
            assert c.data["last_session_start"] is None
            assert not c.data["sessions_today"] and not c._session_generation
            assert not h.connections
    asyncio.run(exercise())


def test_menu_timeout_never_invents_docking_or_revives_on_charger_return():
    async def exercise():
        async with radio() as r:
            c, b = r.h.c, r.bridge
            c.async_start()
            r.advert(OWN)
            await r.advance(1)
            await r.h._feed(8)
            c._async_unavailable(None)
            assert assumed(c) and assumed(c, "time")
            b._async_unavailable(None)
            assert assumed(c)
            await r.advance(20)
            r.advert(OWN, firmware=5)
            await r.advance(1)
            assert b.available and assumed(c)
            await r.advance(68)
            assert c.data["state"] == "selection_menu"
            await r.advance(1)
            assert c.data["state"] is None and c.data["state_raw"] is None
            assert c.data["time"] is None and not c._session_active
            assert not c.data["sessions_today"]
            assert not r.h.connections
    asyncio.run(exercise())


def test_late_charging_cached_advertisement_and_wrong_charger_are_ignored():
    async def exercise():
        async with radio() as r:
            c, b = r.h.c, r.bridge
            c.async_start()
            old = r.advert(OWN, bits=0x50)
            await r.advance(2)
            await r.h._feed(8)
            start = r.h.clock.now
            b._async_advertisement(old, None)
            status(b, 3, start - 1)
            r.advert(NEIGHBOR, bits=0x50)
            assert c.data["state"] == "selection_menu"
            await r.advance(1)
            status(b, 3)
            assert c.data["state"] == "charging"
            c._parse_advertisement(_service_info(8, 0, start))
            assert c.data["state"] == "charging"
            c._async_unavailable(None)
            b._async_unavailable(None)
            assert assumed(c)
            b.available = True
            c._push()
            assert assumed(c)
    asyncio.run(exercise())


@pytest.mark.parametrize("motor", [False, True])
def test_new_menu_and_real_brushing_supersede_old_expiry(motor):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.async_start()
            await h._feed(8)
            old = c._menu_sample
            await h._advance(60)
            await h._feed(8, sector=2)
            c._expire_menu(old)
            await h._advance(32)
            assert c.data["state"] == "selection_menu"
            await h._feed(3 if motor else 8, 1)
            assert c._session_confirmed
            c._settle_menu(h.clock.now, const.DATA_SOURCE_CHARGER)
            await h._advance(119)
            assert c._session_active and c._menu_timer is None
            await h._feed(9, 120)
            await h._advance(20)
            assert c.data["sessions_today"] == 1
            assert c.data["last_session_duration"] == 120
    asyncio.run(exercise())


def test_dock_preserves_pending_predecessor_and_expiry_cancels_on_unload():
    async def exercise():
        async with brush() as h:
            await h._stop_session()
            c = h.c
            pending = c._pending_session
            await h._advance(2)
            await h._feed(8)
            c._settle_menu(h.clock.now, const.DATA_SOURCE_CHARGER)
            assert c._pending_session is pending and pending is not None
            await h._advance(19)
            assert c.data["sessions_today"] == 1
            await h._feed(8, sector=2)
            timer = c._menu_timer
            await c.async_stop()
            assert timer.cancelled()
    asyncio.run(exercise())


@pytest.mark.parametrize("schedule", [False, True])
def test_spurious_reset_and_contradictory_pacer_do_not_rewind_run(schedule):
    async def exercise():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            read = c._async_apply_charger_passthrough
            if schedule:
                await read("FF26", bytes([20] * 6))
            for n in range(6):
                await read("FF09", bytes([n, 0, 6]))
            await read("FF08", bytes([2, 2]))
            await read("FF08", bytes([0, 1]))
            await read("FF09", bytes([240, 0, 1]))
            await read("FF09", bytes([0, 0, 6]))
            assert c.data["time"] == 122
            assert c.data["sector"] == "sector_6"
            await read("FF08", bytes([2, 4]))
            await read("FF09", bytes([240, 0, 1]))
            await read("FF09", bytes([0, 0, 6]))
            assert c.data["number_of_sectors"] == 6
            assert c.data["sector"] == "sector_6"
            await read("FF08", bytes([255, 255]))
            assert c.data["time"] == 124
            c._charger_session_ended()
            await h._advance(20)
            assert c.data["last_session_duration"] == 124
            assert c.data["last_session_sectors"] == 6
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())


@pytest.mark.parametrize("restart", [True, False])
def test_bridge_reconnect_holds_timer_until_native_evidence(restart):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([2, 2]))
            c._charger_session_ended()
            c._charger_session_started(confirmed=True)
            assert c.data["time"] == 122
            await read("FF08", bytes([0, 1]) if restart else bytes([2, 2]))
            assert c.data["time"] == 122
            await read("FF08", bytes([0, 2]) if restart else bytes([2, 4]))
            assert c.data["time"] == (2 if restart else 124)
            c._charger_session_ended()
            await h._advance(20)
            assert c.data["sessions_today"] == (2 if restart else 1)
    asyncio.run(exercise())


@pytest.mark.parametrize("first_mode", [1, 7, 255, None])
def test_pre_run_preserves_startup_reads_and_rechecks_mode(first_mode):
    async def exercise():
        async with radio() as r:
            c = r.h.c
            c._apply_mode(1)
            r.brush_status[OWN] = 1
            values = []
            def mode():
                values.append(r.elapsed)
                if len(values) == 1:
                    return bytes([first_mode]) if first_mode is not None else b""
                return bytes([3])
            r.brush_values[OWN, "FF07"] = mode
            r.brush_values[OWN, "FF26"] = bytes([20] * 6)
            r.brush_values[OWN, "FF08"] = lambda: bytes([0, max(0, int(r.elapsed) - 8)])
            r.bridge.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(8)
            assert not c._session_confirmed and not values
            r.brush_status[OWN] = 4
            await r.advance(18)
            assert len(values) >= 2
            assert c.data["sector_times"] is None
            assert c.data["mode"] == "whiten" and not assumed(c, "mode")
            r.brush_status[OWN] = 2
            await r.advance(30)
            assert c.data["sector_times"] == [20] * 6
            assert c.data["last_session_mode"] == "whiten"
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())


def test_missing_mode_does_not_copy_previous_session_or_late_advertisement():
    async def exercise():
        async with brush() as h:
            c = h.c
            c._apply_mode(1)
            c._charger_session_started(confirmed=True)
            assert assumed(c, "mode")
            await c._async_apply_charger_passthrough("FF08", bytes([1, 15]))
            c._charger_session_ended()
            c._apply_mode(3)
            await h._advance(20)
            assert c.data["mode"] == "whiten"
            assert c.data["last_session_mode"] is None
    asyncio.run(exercise())


@pytest.mark.parametrize("last_reply", [True, False])
@pytest.mark.parametrize("gap", [1, 2, 3])
@pytest.mark.parametrize("timer", ["reset", "continue", "single_low"])
def test_dock_and_pickup_between_status_polls(gap, timer, last_reply):
    async def exercise():
        async with radio() as r:
            c = r.h.c
            r.brush_status[OWN] = 4
            lows = []

            def clock():
                n = int(r.elapsed)
                if 59 <= n < 59 + gap:
                    # Include the last timer reply at the exact dock instant.
                    return bytes((0, 59)) if last_reply else b""
                if not last_reply and n == 59 + gap:
                    return b""
                if n >= 59 + gap and (
                    timer == "reset" or (timer == "single_low" and not lows)
                ):
                    lows.append(n)
                    n -= 59 + gap
                return bytes(divmod(n, 60))

            r.brush_values[OWN, "FF08"] = clock
            r.brush_values[OWN, "FF0B"] = b"\x01"
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(59 if last_reply else 59.1)
            assert c.data["live"] and c.data["state"] == "running"
            r.advert(OWN, bits=0x50)
            assert c._live_dock == r.h.clock.now
            await r.advance(gap)
            r.advert(OWN, bits=0x48)
            assert c._live_pickup == r.h.clock.now
            assert not c.data["sessions_today"]
            await r.advance(24)
            assert c.data["live"] and len(r.clients[OWN]) == 1
            if timer == "reset":
                assert len(lows) >= 2
                assert c.data["sessions_today"] == 1
                assert 50 <= c.data["last_session_duration"] <= 60
                assert 20 <= c.data["time"] <= 25
            else:
                assert not c.data["sessions_today"] and c.data["time"] >= 80
            r.brush_status[OWN] = 3
            await r.advance(28)
            assert c.data["sessions_today"] == (2 if timer == "reset" else 1)
            assert c.data["state"] == "charging"
    asyncio.run(exercise())


@pytest.mark.parametrize("unknown", [0xFF, 0xFE])
@pytest.mark.parametrize("still_reading", [True, False])
def test_unknown_status_only_keeps_stream_if_brush_still_answers(unknown, still_reading):
    async def exercise():
        async with radio() as r:
            c = r.h.c
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = lambda: bytes(divmod(int(r.elapsed), 60))
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(30)
            first = r.clients[OWN][0]
            assert c.data["live"] and not first.released
            r.brush_status[OWN] = unknown
            if not still_reading:
                r.brush_values.clear()
                r.advert(OWN, bits=0x50)
            await r.advance(6)
            assert c.data["live"] and not first.released
            await r.advance(40)
            assert first.released is not still_reading
            assert c.data["live"] is still_reading
            if still_reading:
                assert c.data["time"] >= 74 and not c.data["sessions_today"]
            else:
                assert c.data["sessions_today"] == 1
                assert 20 <= c.data["last_session_duration"] <= 30
    asyncio.run(exercise())


@pytest.mark.parametrize("quiet", [0, 2])
@pytest.mark.parametrize("source", ["native", "advertisement"])
def test_verified_dock_after_motor_idle_without_handle_advertisement(quiet, source):
    async def exercise():
        async with radio() as r:
            c, b = r.h.c, r.bridge
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = b"\x00\x1e"
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(10)
            stale = r.h.clock.now
            await r.advance(1)
            r.brush_status[OWN] = quiet
            status(b, quiet)
            assert c.data["state"] == "idle"
            status(b, 3, stale)
            r.advert(NEIGHBOR, bits=0x50)
            assert c.data["state"] == "idle"
            await r.advance(1)
            r.brush_status[OWN] = 3
            if source == "native":
                status(b, 3)
            else:
                r.advert(OWN, bits=0x50)
            assert c.data["state"] == "charging" and not assumed(c)
            await r.advance(22)
            assert c.data["sessions_today"] == 1
            assert c.data["last_session_duration"] == 30
    asyncio.run(exercise())
