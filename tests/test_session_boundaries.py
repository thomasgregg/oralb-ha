"""Recovery across iO Sense pickup, transport loss and session boundaries."""

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

from tests.test_battery_refresh import WALL_START, _service_info, const, coordinator
from tests.test_charger_discovery_retry import OWN, radio
from tests.test_iosense_state import assumed, status
from tests.test_post_session_beta import brush
from tests.test_session_reconciliation import _native_time, _record
from oralb_live.charger_protocol import ChargerCommand


@pytest.mark.parametrize("delay", [0.1, 1, 2.9, 3.8])
@pytest.mark.parametrize("latency", [0, 0.15])
def test_pickup_during_reads_or_disconnect(delay, latency):
    async def exercise():
        async with radio() as r:
            c, b = r.h.c, r.bridge
            c.async_start()
            await r.h._feed(4)
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = b"\x00\x1e"
            r.advert(OWN, bits=0x48)
            await r.advance(2)
            first = b._client
            assert b.confirmed
            r.response_delay = latency
            r.brush_status[OWN] = 3
            status(b, 3)
            r.advert(OWN, bits=0x50)
            await r.advance(delay)
            connected = first.is_connected
            before = len(r.requests)
            r.brush_status[OWN] = 4
            r.advert(OWN, bits=0x48)
            await r.advance(5)
            assert (OWN, ChargerCommand.BRUSH_STATUS) in r.requests[before:]
            assert c.data["live"] and b.confirmed and c.data["state"] == "running"
            assert (b._client is first) == connected
            assert len(r.clients[OWN]) == (1 if connected else 2)
            assert b._disconnect_task is None
    asyncio.run(exercise())


@pytest.mark.parametrize("reply", [1, 2, 3, 4])
def test_pickup_needs_new_status_and_never_uses_previous_motor_evidence(reply):
    async def exercise():
        async with radio() as r:
            b = r.bridge
            r.h.c.async_start()
            r.brush_status[OWN] = 4
            r.advert(OWN, bits=0x48)
            await r.advance(1)
            status(b, 3)
            r.advert(OWN, bits=0x50)
            await r.advance(0.5)
            b._connection_session_status = "active_running"
            r.brush_status[OWN] = reply
            r.advert(OWN, bits=0x48)
            await r.advance(4)
            assert b.confirmed == (reply == 4)
            assert b.session_running == (reply in (1, 4))
            assert (b._client is None) == (reply in (2, 3))
    asyncio.run(exercise())


@pytest.mark.parametrize("handle_dock", [True, False])
def test_charger_only_dock_allows_the_next_pickup(handle_dock):
    async def exercise():
        async with radio() as r:
            c, b = r.h.c, r.bridge
            c.async_start()
            if handle_dock:
                await r.h._feed(4)
                await r.advance(1)
            await r.h._feed(8)
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = b"\x00\x01"
            r.advert(OWN, bits=0x48)
            await r.advance(2)
            r.brush_status[OWN] = 3
            status(b, 3)
            r.advert(OWN, bits=0x50)
            await r.advance(22)
            assert c.data["state"] == "charging"
            c._observe_pickup(r.h.clock.now - 30)
            assert c.data["state"] == "charging"
            c._async_unavailable(None)
            r.brush_status[OWN] = 1
            r.brush_values[OWN, "FF04"] = b"\x08"
            r.brush_values[OWN, "FF08"] = b"\x00\x00"
            r.advert(OWN, bits=0x48)
            await r.advance(2)
            assert c.data["state"] == "selection_menu" and not assumed(c)
            assert c._menu_timer is not None
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())


def _notify(c, uuid, *values):
    c._on_notify(SimpleNamespace(uuid=uuid), bytearray(values))


def _send(h, direct, state, seconds):
    c = h.c
    if direct:
        if state == 3 and (not c._direct_state_seen or c.data["state_raw"] != 3):
            _notify(c, const.CHAR_STATE, 3)
        _notify(c, const.CHAR_BRUSH_TIME, *divmod(seconds, 60))
        if state != 3:
            _notify(c, const.CHAR_STATE, state)
    else:
        c._async_advertisement(_service_info(state, seconds, h.clock.now), None)


@pytest.mark.parametrize("unavailable", [True, False])
@pytest.mark.parametrize("direct", [True, False])
def test_direct_mode_missed_stop_with_notifications_or_scanner_fallback(unavailable, direct):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.mode = const.CONNECTION_MODE_LIVE
            c._schedule_connect = lambda: None
            _send(h, direct, 3, 0)
            await h._advance(100)
            _send(h, direct, 3, 100)
            c._detach_direct_client()
            await h._advance(400)
            if unavailable:
                c._async_unavailable(None)
                c._async_unavailable(None)
                assert c.data["last_session_duration"] == 100
            await h._advance(800)
            _send(h, direct, 3, 0)
            await h._advance(2)
            _send(h, direct, 3, 2)
            await h._advance(58)
            _send(h, direct, 2, 60)
            await h._advance(21)
            assert c.data["sessions_today"] == 2
            assert c.data["last_session_duration"] == 60
    asyncio.run(exercise())


def test_scanner_loss_does_not_close_a_direct_owner():
    async def exercise():
        async with brush() as h:
            c = h.c
            c.mode = const.CONNECTION_MODE_LIVE
            _send(h, True, 3, 60)
            await h._advance(60)
            c._async_unavailable(None)
            assert c._session_active
            _send(h, True, 2, 120)
            await h._advance(21)
            assert c.data["sessions_today"] == 1
            assert c.data["last_session_duration"] == 120
    asyncio.run(exercise())


@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("delay", [12, 18, 19.9])
@pytest.mark.parametrize("reset", [True, False])
def test_two_native_samples_can_straddle_grace(direct, delay, reset):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.charger.address = OWN
            if direct:
                c.mode = const.CONNECTION_MODE_LIVE
                c.data["live"] = True
            start = h.clock.utcnow()
            _send(h, direct, 3, 0)
            await h._advance(60)
            _send(h, direct, 2, 60)
            await h._advance(delay)
            base = 0 if reset else 60
            _send(h, direct, 3, base + 1)
            assert c.data["time"] == base + 1
            await h._advance(5)
            if delay > 15:
                assert c.data["last_session_duration"] == 60
                assert c._pending_session is None
            _send(h, direct, 3, base + 6)
            await h._advance(2)
            _send(h, direct, 2, base + 8)
            await h._advance(21)
            assert c.data["sessions_today"] == (2 if reset else 1)
            assert c.data["last_session_duration"] == base + 8
            assert (c.data["last_session_start"] == start) is not reset
    asyncio.run(exercise())


@pytest.mark.parametrize("direct", [True, False])
def test_lone_malformed_timer_cannot_erase_the_session(direct):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.charger.address = OWN
            if direct:
                c.mode = const.CONNECTION_MODE_LIVE
            _send(h, direct, 3, 0)
            await h._advance(60)
            _send(h, direct, 3, 60)
            _send(h, direct, 3, 255 * 60 + 1)
            assert c.data["time"] == 60
            await h._advance(5)
            _send(h, direct, 2, 65)
            await h._advance(21)
            assert c.data["last_session_duration"] == 65
    asyncio.run(exercise())


async def _recover(c, start, now, duration):
    await c._async_apply_charger_passthrough("FF29", _record(start, duration))
    await c._async_apply_charger_passthrough(
        "FF22", _native_time(now).to_bytes(4, "little")
    )


@pytest.mark.parametrize("offset", [0, 20, 119, 120, 121, 135])
def test_native_timer_dates_late_join_before_retained_recovery(offset):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.data["protocol_version"] = 8
            start = h.clock.utcnow()
            await h._advance(offset)
            c._charger_session_started(confirmed=True)
            for seconds in (offset + 2, 150):
                await h._advance(seconds - (h.clock.utcnow() - start).total_seconds())
                await c._async_apply_charger_passthrough("FF08", bytes(divmod(seconds, 60)))
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["last_session_start"] == start
            for _ in range(2):
                await _recover(c, start, h.clock.utcnow(), 150)
                assert c.data["last_session_source"] == const.DATA_SOURCE_SESSION
                assert c.data["sessions_today"] == 1
                assert c.data["last_session_start"] == start
    asyncio.run(exercise())


@pytest.mark.parametrize("zone", ["UTC", "Europe/Berlin", "America/New_York"])
@pytest.mark.parametrize("shift", [-5, 5])
def test_corrected_local_day_moves_only_the_matching_count(zone, shift):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.data["protocol_version"] = 8
            tz = ZoneInfo(zone)
            midnight = datetime(2026, 10, 2, tzinfo=tz).astimezone(timezone.utc)
            with patch.object(coordinator.dt_util.original, "DEFAULT_TIME_ZONE", tz):
                observed = midnight + timedelta(seconds=2 if shift < 0 else -2)
                h.clock.now += (observed - WALL_START).total_seconds()
                c._charger_session_started(confirmed=True)
                await h._advance(60)
                await c._async_apply_charger_passthrough("FF08", bytes([1, 0]))
                c._charger_session_ended()
                await h._advance(21)
                assert c.data["sessions_today"] == int(shift < 0)
                c.data["sessions_today"] += 1
                for _ in range(2):
                    await _recover(c, observed + timedelta(seconds=shift), h.clock.utcnow(), 60)
                    assert c.data["sessions_today"] == 1 + int(shift > 0)
    asyncio.run(exercise())


@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("samples, count, duration", [
    ((61, 1, 3), 2, 3),
    ((61, 66, 69), 1, 69),
    ((61, 61, 65), 1, 65),
])
def test_first_resumed_timer_can_be_stale_at_grace_expiry(direct, samples, count, duration):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.charger.address = OWN
            if direct:
                c.mode = const.CONNECTION_MODE_LIVE
                c.data["live"] = True
            _send(h, direct, 3, 0)
            await h._advance(60)
            _send(h, direct, 2, 60)
            await h._advance(18)
            _send(h, direct, 3, samples[0])
            await h._advance(5)
            assert c.data["last_session_duration"] == 60
            _send(h, direct, 3, samples[1])
            await h._advance(2)
            _send(h, direct, 2, samples[2])
            await h._advance(21)
            assert c.data["last_session_duration"] == duration
            assert c.data["sessions_today"] == count
            if not direct:
                assert c._session_generation == count
    asyncio.run(exercise())


@pytest.mark.parametrize("delay", [18, 21])
def test_pause_deadline_cannot_reopen_a_later_unrelated_run(delay):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.charger.address = OWN
            _send(h, False, 3, 0)
            await h._advance(60)
            _send(h, False, 2, 60)
            await h._advance(delay)
            _send(h, False, 3, 61)
            await h._advance(5)
            _send(h, False, 3, 66)
            await h._advance(3)
            _send(h, False, 2, 69)
            await h._advance(21)
            assert c.data["sessions_today"] == (1 if delay == 18 else 2)
            assert c.data["last_session_duration"] == 69
    asyncio.run(exercise())


def test_rollback_corrects_late_join_start_without_inheriting_stale_time():
    async def exercise():
        async with brush() as h:
            c = h.c
            start = h.clock.utcnow()
            c._charger_session_started(confirmed=True)
            for seconds in (122, 2, 4):
                await c._async_apply_charger_passthrough("FF08", bytes(divmod(seconds, 60)))
                await h._advance(2)
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["last_session_start"] == start
            assert c.data["last_session_duration"] == 4
    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("summary", "duration", "mode", "face"),
    [(10, 22, 6, 6), (9, 29, 6, 6), (10, 30, 6, 9), (9, 95, 0, 5)],
)
def test_summary_confirms_menu_with_different_mode(summary, duration, mode, face):
    """The iO 10 can skip running and first show the chosen mode at stop."""
    async def exercise():
        async with brush() as h:
            c = h.c
            c.async_start()
            h.responses[const.CHAR_SMILEY] = bytes([face])
            await h._feed(8, 0, protocol=9, mode=4)
            assert c.data["mode"] == "intense"
            await h._advance(duration)
            await h._feed(summary, duration, protocol=9, mode=mode)
            await h._advance(1)
            await h._feed(2, 0, protocol=9, mode=7)
            await h._advance(20)
            assert c.data["last_session_mode"] == const.MODES[mode]
            assert c.data["last_session_duration"] == duration
            assert c.data["last_session_display_face"] == f"special_{face}"
            assert c.data["last_session_display_face_source"] == const.DATA_SOURCE_DIRECT
            assert c.data["sessions_today"] == 1

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("first_state", "end_state", "end_mode"),
    [(3, 10, 0), (8, 2, 0), (8, 4, 0), (8, 10, 7), (8, 9, 8), (8, 10, 9), (8, 9, 255)],
)
def test_stop_preserves_observed_mode(first_state, end_state, end_mode):
    """Ignore idle defaults, invalid modes and summaries after a known run."""
    async def exercise():
        async with brush() as h:
            c = h.c
            c.async_start()
            await h._feed(first_state, 0, mode=4)
            await h._advance(22)
            await h._feed(end_state, 22, mode=end_mode)
            await h._advance(20)
            assert c.data["last_session_mode"] == "intense"
            assert c.data["sessions_today"] == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("first_state", [3, 8])
def test_summary_preserves_mode_after_active_menu(first_state):
    """Motor state or earlier menu timer progress already confirmed the mode."""
    async def exercise():
        async with brush() as h:
            c = h.c
            c.async_start()
            await h._feed(first_state, 0, mode=4)
            await h._advance(12)
            await h._feed(8, 12, mode=4)
            await h._advance(10)
            await h._feed(10, 22, mode=6)
            await h._advance(20)
            assert c.data["last_session_mode"] == "intense"
            assert c.data["last_session_duration"] == 22
            assert c.data["sessions_today"] == 1

    asyncio.run(exercise())
