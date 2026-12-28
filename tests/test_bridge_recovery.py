"""Charger evidence, interrupted polling and late handle reports (#98 and #99)."""

import asyncio
from datetime import timedelta

import pytest

from tests.test_battery_refresh import _service_info, const
from tests.test_charger_discovery_retry import NEIGHBOR, OTHER_BRUSH, OWN, ChargerCommand, radio
from tests.test_iosense_state import assumed, status
from tests.test_post_session_beta import brush
from tests.test_session_reconciliation import (
    SECOND_ID,
    _brush,
    _native_time,
    _record,
    _reload,
)


async def stop(h, *, polls=(), loss=False, latency=0):
    """Last native reading at 48 s, idle reply (or loss) at 82 s."""
    c = h.c
    await c.async_load_session_records()
    c.data["protocol_version"] = 8
    start = h.clock.utcnow()
    c._charger_session_started(confirmed=True)
    await c._async_apply_charger_passthrough("FF07", b"\x06")
    await h._advance(48)
    await c._async_apply_charger_passthrough("FF08", b"\x00\x30")
    t = h.clock.now
    for offset in polls:
        await h._advance(t + offset - h.clock.now)
        c._charger_status_polled(running=True)
    await h._advance(t + 34 - h.clock.now)
    c._charger_session_ended(sampled_at=h.clock.now - latency, lost=loss)
    return start


def summary(h, seconds, *, state=10, age=0, mode=6):
    h.c._parse_advertisement(
        _service_info(state, seconds, h.clock.now - age, protocol=8, mode=mode, connectable=False)
    )


@pytest.mark.parametrize("delay", [0.01, 19.999, 20.001, 35.64, 39.999])
@pytest.mark.parametrize("state", [9, 10])
@pytest.mark.parametrize(
    "polls, expected",
    [
        ((), 48),  # Timer silence alone cannot establish motor activity.
        ((23,), 48),  # One late reply cannot fill the preceding gap.
        ((9, 24.01), 48),  # More than one full watchdog interval.
        ((9, 23), 79),
    ],
)
def test_summary_uses_same_evidence_on_both_sides_of_publication(delay, state, polls, expected):
    async def exercise():
        async with brush() as h:
            await stop(h, polls=polls)
            await h._advance(delay)
            for _ in range(2):
                summary(h, 79, state=state)
            await h._advance(21)
            assert h.c.data["sessions_today"] == 1
            assert h.c.data["last_session_duration"] == expected
            assert [row.duration for row in h.c.history.rows] == [expected]

    asyncio.run(exercise())


@pytest.mark.parametrize("delay", [2, 19.99, 20.01, 35])
@pytest.mark.parametrize(
    "case",
    [
        "stale",
        "future",
        "impossible",
        "latency",
        "wrong_mode",
        "dock",
        "unpaired",
        "expired",
        "missing",
    ],
)
def test_invalid_tail_cannot_enter_through_the_generic_timer(delay, case):
    async def exercise():
        async with brush() as h:
            await stop(h, polls=(9, 23), latency=1.4 if case == "latency" else 0)
            await h._advance(40.001 if case == "expired" else delay)
            if case == "dock":
                h.c._settle_menu(h.clock.now, const.DATA_SOURCE_CHARGER)
            if case == "unpaired":
                h.c._charger_unmatched()
            if case != "missing":
                summary(
                    h,
                    {"impossible": 110, "latency": 82}.get(case, 79),
                    mode=1 if case == "wrong_mode" else 6,
                    age={"stale": 15.01, "future": -0.1}.get(case, 0),
                )
            await h._advance(21)
            assert [row.duration for row in h.c.history.rows] == [48]

    asyncio.run(exercise())


@pytest.mark.parametrize("delay", [2, 10, 19, 21])
@pytest.mark.parametrize("confirmed", [True, False])
def test_lost_contact_does_not_invent_a_stop_or_extend_motor_evidence(delay, confirmed):
    async def exercise():
        async with brush() as h:
            await stop(h, loss=True, polls=(9, 23, 33) if confirmed else ())
            await h._advance(delay)
            summary(h, 82 + delay)
            await h._advance(22)
            expected = 82 + delay if confirmed and delay <= 14 else 48
            assert [row.duration for row in h.c.history.rows] == [expected]

    asyncio.run(exercise())


@pytest.mark.parametrize("delay", [2, 22])
@pytest.mark.parametrize("record_duration", [44, 80])
def test_retained_record_replaces_ambiguous_summary_once_after_reload(delay, record_duration):
    async def exercise():
        async with _brush() as h:
            start = await stop(h)
            await h._advance(delay)
            summary(h, 79)
            await h._advance(22)
            uid = h.c.history.rows[0].uid
            h.c.assign_session(uid, "a" * 32)
            await _reload(h)
            await h.c.async_load_session_records()
            h.c.data["protocol_version"] = 8
            for _ in range(2):
                read = h.c._async_apply_charger_passthrough
                await read("FF29", _record(start, record_duration))
                await read("FF22", _native_time(h.clock.utcnow()).to_bytes(4, "little"))
            assert h.c.data["last_session_id"] == SECOND_ID
            assert h.c.data["sessions_today"] == 1
            assert [(r.uid, r.duration, r.person_ref) for r in h.c.history.rows] == [
                (uid, record_duration, "a" * 32)
            ]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "kind",
    [
        "current",
        "rejected",
        "old",
        "short",
        "clock",
        "unpaired",
        "partial",
        "unsupported",
        "pickup",
    ],
)
def test_one_complete_retry_during_idle_release(kind):
    async def exercise():
        async with radio() as r:
            h, c = r.h, r.h.c
            start = h.clock.utcnow()
            await c.async_load_session_records()
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = lambda: bytes(divmod(int(r.elapsed), 60))
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(32)
            c.data["protocol_version"] = 6 if kind == "unsupported" else 8
            reads = []

            def trace(client):
                if client.command == ChargerCommand.BRUSH_PASSTHROUGH:
                    reads.append(client.short_uuid)
                return False

            r.drop_replies = trace
            good = _record(start, 32)
            prior = _record(start - timedelta(minutes=10), 120, 123)
            r.brush_values[OWN, "FF29"] = {
                "current": good,
                "old": prior,
                "short": b"\x01",
                "clock": good,
            }.get(kind, b"")
            r.brush_values[OWN, "FF22"] = lambda: (
                bytes(4)
                if kind == "clock"
                else _native_time(h.clock.utcnow()).to_bytes(4, "little")
            )
            r.brush_status[OWN] = 2
            await r.advance(1.2)
            assert reads[-9:] == list(const.CHARGER_POST_SESSION_READS)
            r.brush_values[OWN, "FF29"] = good
            r.brush_values[OWN, "FF22"] = lambda: (
                b"" if kind == "partial" else _native_time(h.clock.utcnow()).to_bytes(4, "little")
            )
            if kind == "unpaired":
                r.bridge._invalidate_association()
            elif kind == "pickup":
                r.advert(OWN, bits=0x50)
                await r.advance(0.1)
                r.advert(OWN, bits=0x48)
            await r.advance(5)
            retried = kind in {"rejected", "old", "short", "clock", "partial"}
            assert reads.count("FF29") == reads.count("FF22") == (2 if retried else 1)
            assert all(cl.released for cl in r.clients[OWN])
            await r.advance(20)
            assert c.data["sessions_today"] == len(c.history.rows) == 1
            recovered = kind in {"current", "rejected", "old", "short", "clock"}
            assert c.data["last_session_id"] == (SECOND_ID if recovered else None)

    asyncio.run(exercise())


# Additional transport scenarios
@pytest.mark.parametrize("state", [9, 10])
@pytest.mark.parametrize(
    "event",
    [
        "dock",
        "native",
        "silent",
        "menu",
        "newrun",
        "refresh",
        "stale",
        "wrong",
        "equal",
        "afterexp",
    ],
)
def test_verified_docking_and_summary_expiry(state, event):
    async def check():
        async with radio() as r:
            h, b = r.h, r.bridge
            c = h.c
            c.async_start()
            r.advert(OWN)
            await r.advance(1)
            await h._feed(3, 38, mode=6, protocol=8)
            await r.advance(4)
            t = h.clock.now
            await h._feed(state, 42, mode=6, protocol=8, face=3)
            g = c._session_generation
            await r.advance(2)
            if event == "dock":
                r.advert(OWN, bits=0x50)
                await r.advance(4)
                status(b, 0)
            elif event == "native":
                status(b, 3)
            elif event == "stale":
                status(b, 3, t - 1)
            elif event == "equal":
                status(b, 3, t)
            elif event == "wrong":
                r.advert(NEIGHBOR, bits=0x50)
            elif event == "afterexp":
                await r.advance(90)
                r.advert(OWN, bits=0x50)
            elif event == "silent":
                c._async_unavailable(None)
            if event in ("dock", "native", "afterexp"):
                assert c.data["state"] == "charging"
                assert not assumed(c)
                c._parse_advertisement(_service_info(state, 42, t))
                assert c.data["state"] == "charging"
            else:
                assert c.data["state_raw"] == state
            await r.advance(81 if event != "afterexp" else 1)
            if event in ("newrun", "menu", "refresh"):
                await h._feed(
                    {"newrun": 3, "menu": 8, "refresh": 19 - state}[event],
                    0 if event != "refresh" else 42,
                    mode=6,
                    protocol=8,
                )
            await r.advance(10)
            assert c.data["state_raw"] == dict(
                dock=4, native=4, afterexp=4, newrun=3, menu=8, refresh=19 - state
            ).get(event)
            assert c.data["last_session_duration"] == 42 and c.data["sessions_today"] == 1
            assert len(c.history.rows) == 1
            if event != "newrun":
                assert c._session_generation == g
                assert c.data["last_session_display_face"] is not None

    asyncio.run(check())


@pytest.mark.parametrize("kind", [0, 2])
@pytest.mark.parametrize("mode", ["gap", "repeat", "return", "short", "stop"])
def test_bridge_pressure_expires_even_when_ticker_stalls(kind, mode):
    async def check():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            read = c._async_apply_charger_passthrough
            await h._advance(20)
            await read("FF08", bytes([0, 20]))
            for i in range(10 if mode == "repeat" else 1):
                await read("FF0B", bytes([kind]))
                await h._advance(1)
            if mode not in ("short", "stop"):
                await h._advance(32.3)
                assert c.data["pressure"] is None
            if mode == "return":
                await read("FF0B", bytes([kind]))
                await h._advance(1)
            if mode == "stop":
                h.clock.now += 32.3
            c._charger_session_ended()
            assert c._pending_session
            value = (
                c._pending_session.high_pressure_time
                if kind
                else c._pending_session.low_pressure_time
            )
            assert value == pytest.approx(
                {"gap": 3, "repeat": 12, "short": 1, "stop": 3, "return": 4}[mode]
            )

    asyncio.run(check())


@pytest.mark.parametrize(
    "which",
    [
        "normal",
        "drop",
        "wild",
        "replayed",
        "unchanged",
        "broken",
        "foreign",
        "pre_run",
        "docked",
        "grace",
    ],
)
def test_reconnect_requires_fresh_progress(which):
    async def check():
        async with radio() as r:
            c = r.h.c
            b = r.bridge
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = lambda: bytes(divmod(int(r.elapsed + 1), 60))
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(12)
            r.brush_status[OWN] = 0
            await r.advance(1.05)
            first = c._pending_session.duration
            if which == "grace":
                r.notification_delay = 6
            if which == "pre_run":
                r.brush_status[OWN] = 1
            else:
                r.brush_status[OWN] = 4

            def values():
                t = int(r.elapsed)
                if which == "drop" and t == 18:
                    return b""
                if which == "wild":
                    return bytes(divmod(120 + t, 60))
                if which == "replayed":
                    return bytes([0, 8 + (t % 2)])
                if which == "unchanged":
                    return bytes([0, 10])
                if which == "broken":
                    return bytes([0, 60])
                if which == "pre_run":
                    return b""
                return bytes(divmod(t + 1, 60))

            r.brush_values[OWN, "FF08"] = values
            await r.advance(5.2)
            if which == "foreign":
                b._invalidate_association()
            if which == "docked":
                r.brush_status[OWN] = 3
                r.advert(OWN, bits=0x50)
            await r.advance(21)
            r.brush_status[OWN] = 2
            await r.advance(35)
            assert c.data["sessions_today"] == len(c.history.rows) == 1
            if which in ("normal", "drop"):
                assert c.data["last_session_duration"] >= 30
            else:
                assert c.data["last_session_duration"] == first

    asyncio.run(check())


@pytest.mark.parametrize("loss", ["missing", "rejected", "not_connected"])
def test_pressure_loss_is_isolated_to_one_bridge(loss):
    async def check():
        async with radio() as r:
            r.proxy_slots = 2
            c = r.h.c
            d = r.add_bridge(OTHER_BRUSH).parent
            c.async_start()
            d.async_start()
            for address in [OWN, NEIGHBOR]:
                r.brush_status[address] = 4
                r.brush_values[address, "FF08"] = lambda: bytes(divmod(int(r.elapsed), 60))
                r.brush_values[address, "FF0B"] = b"\x02"
                r.advert(address, bits=0x48)
                await r.advance(3)
            await r.advance(20)
            assert c.charger.confirmed and d.charger.confirmed
            r.brush_values[OWN, "FF0B"] = None if loss == "missing" else b""
            if loss == "not_connected":
                r.brush_status[OWN] = 0
            await r.advance(8)
            assert c.data["pressure"] is None
            assert d.data["pressure"] == "high" and d.charger.confirmed
            r.brush_status[OWN] = 4
            await r.advance(12)
            assert c.charger.confirmed and d.charger.confirmed
            r.brush_status[OWN] = 2
            r.brush_status[NEIGHBOR] = 2
            await r.advance(28)
            assert c.data["sessions_today"] == d.data["sessions_today"] == 1
            assert c.data["last_session_high_pressure_time"] <= 29
            assert d.data["last_session_high_pressure_time"] > 35
            assert len(r.attempts_for(NEIGHBOR)) <= 2

    asyncio.run(check())


@pytest.mark.parametrize("when", ["before", "between", "after", "none"])
@pytest.mark.parametrize("state", [9, 10])
def test_pending_record_survives_summary_arrival(when, state):
    async def check():
        async with brush() as h:
            c = h.c
            c.data["protocol_version"] = 8
            start = h.clock.utcnow()
            await c.async_load_session_records()
            c._charger_session_started(confirmed=True)
            read = c._async_apply_charger_passthrough
            await read("FF07", b"\x06")
            await h._advance(40)
            await read("FF08", bytes([0, 40]))
            await h._advance(3)
            c._charger_session_ended()
            g = c._session_generation
            for point in ["before", "between", "after"]:
                await h._advance(1)
                if when == point:
                    c._parse_advertisement(
                        _service_info(state, 42, h.clock.now, protocol=8, mode=6, connectable=False)
                    )
                if point == "before":
                    await read("FF29", _record(start, 43))
                if point == "between":
                    await read("FF22", _native_time(h.clock.utcnow()).to_bytes(4, "little"))
            await h._advance(21)
            assert (
                c._session_generation,
                c.data["last_session_id"],
                c.data["last_session_duration"],
                c.data["sessions_today"],
            ) == (g, SECOND_ID, 43, 1)

    asyncio.run(check())


@pytest.mark.parametrize("delay", [1, 19.999, 20.001, 35.64])
@pytest.mark.parametrize(
    "motor,reported,expected", [(False, 25, 25), (False, 26, 20), (True, 26, 26), (True, 110, 20)]
)
def test_gain_from_native_timer_is_bounded_even_across_repeated_summaries(
    delay, motor, reported, expected
):
    async def exercise():
        async with brush() as h:
            c = h.c
            await c.async_load_session_records()
            c._charger_session_started(confirmed=True)
            await c._async_apply_charger_passthrough("FF07", b"\x06")
            await h._advance(20)
            await c._async_apply_charger_passthrough("FF08", b"\x00\x14")
            await h._advance(5)
            if motor:
                c._charger_status_polled(running=True)
            await h._advance(1.425)
            c._charger_session_ended()
            await h._advance(delay)
            summary(h, reported)
            summary(h, reported)
            await h._advance(21)
            assert [row.duration for row in c.history.rows] == [expected]
            assert c.data["sessions_today"] == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("slow", ["FF29", "FF22"])
def test_idle_record_retry_cannot_hold_a_proxy_slot_past_release(slow):
    async def exercise():
        async with radio() as r:
            c = r.h.c
            start = r.h.clock.utcnow()
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = lambda: bytes(divmod(int(r.elapsed), 60))
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(32)
            c.data["protocol_version"] = 8
            r.brush_status[OWN] = 2
            await r.advance(1.1)
            assert c._pending_session is not None
            r.response_delay = 0.8
            r.brush_values[OWN, "FF29"] = None if slow == "FF29" else _record(start, 32)
            r.brush_values[OWN, "FF22"] = None
            await r.advance(3)
            assert all(cl.released for cl in r.clients[OWN])
            assert r.bridge._pending_future is None
            await r.advance(21)
            assert c.data["sessions_today"] == 1
            assert c.data["last_session_id"] is None

    asyncio.run(exercise())
