"""Regression tests for live iO Sense scheduling and independent evidence."""

import asyncio
from types import SimpleNamespace

import pytest

from tests.test_battery_refresh import _service_info, const
from tests.test_charger_discovery_retry import OWN, radio
from tests.test_post_session_beta import brush
from oralb_live.charger_protocol import ChargerCommand
from oralb_live.polling import charger_live_auxiliary
from oralb_live.validation import SectorValidator, TimerValidator


@pytest.mark.parametrize("observed", [True, False])
@pytest.mark.parametrize("resumed", [True, False])
@pytest.mark.parametrize("lost", [True, False])
def test_auxiliary_schedule(observed, resumed, lost):
    slots = [
        charger_live_auxiliary(
            t, mode_observed=observed, resumed=resumed, first_sector_missing=lost
        )
        for t in range(319)
    ]
    assert slots[:4] == [
        "FF05" if resumed else "FF08", "FF07", "FF09", "BRUSH_STATUS"
    ]
    assert slots[4] == ("FF08" if resumed else "FF09" if lost else "FF05")
    assert slots.index("FF05") <= 6
    assert "FF26" not in slots
    assert slots.index(None) == (12 if lost and not resumed else 6)
    assert slots[34::30] == ["FF05"] * 10
    assert slots.count(None) == slots.count("FF2D") == 1
    assert slots.count("FF05") == 11
    assert slots.count("FF07") == (12 if observed else 32)
    assert slots.index("FF07", 2) <= 11
    for field, max_gap in (
        ("BRUSH_STATUS", const.CHARGER_BRUSH_STATUS_EVERY_TICKS),
        ("FF08", 6), ("FF09", 5),
    ):
        positions = [t for t, name in enumerate(slots) if name == field]
        assert max(b - a for a, b in zip(positions, positions[1:])) <= max_gap


@pytest.mark.parametrize("bad", [1, 122, 300])
@pytest.mark.parametrize("spacing", [1, 2.8, 5])
def test_native_timer_rejects_one_outlier_and_keeps_good_samples(bad, spacing):
    timer = TimerValidator()
    assert timer.accept(20, 0)
    assert not timer.accept(bad, spacing)
    assert timer.accept(int(20 + 2 * spacing), 2 * spacing)
    assert timer.candidate is None
    assert timer.accept(60, 40)  # Normal progress after a long gap.


def test_backward_sector_correction_becomes_the_new_reference():
    sectors = SectorValidator()
    assert sectors.accept(5, 6, 6)
    assert not sectors.accept(0, 6, 6)
    assert not sectors.accept(0xF0, 1, 6)
    assert not sectors.accept(0, 6, 6)
    assert sectors.accept(1, 6, 6)
    assert sectors.accept(2, 6, 6)
    assert sectors.accept(0xFF, 6, 6)
    assert sectors.previous == 6
    assert SectorValidator().accept(0, 1, 1)


@pytest.mark.parametrize("bad", [1, 122, 300])
def test_timer_outlier_cannot_freeze_sector_or_corrupt_history(bad):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([0, 19]))
            await read("FF09", bytes([0, 19, 6]))
            await h._advance(2)
            await read("FF08", bytes(divmod(bad, 60)))
            await read("FF09", bytes([1, 1, 6]))
            assert c.data["time"] == 21
            assert c.data["sector"] == "sector_2"
            await h._advance(3)
            await read("FF08", bytes([0, 24]))
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["last_session_duration"] == 24
            assert c.data["last_session_sectors"] == 2
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())


def test_bad_initial_anchor_recovers_and_coherent_clock_correction_sticks():
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([2, 2]))
            assert c.data["time"] == 122  # A late join is possible.
            for sec in (3, 5, 7):
                await h._advance(2)
                await read("FF08", bytes([0, sec]))
            assert c.data["time"] == 7
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["last_session_duration"] == 7
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())


@pytest.mark.parametrize("delay", [1, 17, 19.9])
@pytest.mark.parametrize("spacing", [1, 2.8])
@pytest.mark.parametrize("lost", [0, 1])
@pytest.mark.parametrize("reset", [False, True])
def test_motor_resumes_inside_grace_before_slow_timer_replies(delay, spacing, lost, reset):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([1, 0]))
            c._charger_session_ended()
            await h._advance(delay)
            c._charger_session_started(confirmed=True)
            await read("FF09", bytes([1, 3, 6]))
            assert c.data["sector"] == "sector_2"
            for attempt in range(3):
                await h._advance(spacing)
                if attempt == 0:
                    assert c.data["time"] > 60
                    assert not c.data["sessions_today"]
                seconds = (0 if reset else 60) + int((attempt + 1) * spacing)
                if attempt >= lost:
                    await read("FF08", bytes(divmod(seconds, 60)))
                if c.charger_continuation_pending:
                    c._continuation_read_finished()
            assert c._pending_session is None
            assert c.data["time"] == seconds
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["last_session_duration"] == seconds
            assert c.data["sessions_today"] == (2 if reset else 1)
    asyncio.run(exercise())


def test_missing_replies_bound_the_accounting_deferral():
    async def exercise():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            await c._async_apply_charger_passthrough("FF08", bytes([1, 0]))
            c._charger_session_ended()
            await h._advance(19)
            c._charger_session_started(confirmed=True)
            for _ in range(3):
                await h._advance(2)
                assert c.charger_continuation_pending
                c._continuation_read_finished()
            assert c.data["sessions_today"] == 1
            assert c._pending_session is None
            assert c.data["live"]
            assert c.data["time"] == 6
    asyncio.run(exercise())


@pytest.mark.parametrize("gap", [89, 90, 91, 150])
def test_charger_can_settle_menu_after_expiry_without_resurrecting_old_state(gap):
    async def exercise():
        async with radio() as r:
            c = r.h.c
            c.async_start()
            stale = r.advert(OWN, bits=0x50)
            await r.advance(2)
            await r.h._feed(8)
            await r.advance(gap)
            r.bridge._async_advertisement(stale, None)
            assert c.data["state"] == ("selection_menu" if gap < 90 else None)
            r.advert(OWN, bits=0x50, firmware=5)
            assert c.data["state"] == "charging"
            assert not c.data["sessions_today"]
    asyncio.run(exercise())


def test_provisional_ff04_dock_and_deduplicated_pickup():
    async def exercise():
        async with radio() as r:
            c = r.h.c
            c.async_start()
            r.advert(OWN)
            await r.advance(1)
            await r.h._feed(8)
            r.brush_status[OWN] = 1
            r.brush_values[OWN, "FF04"] = bytes([4])
            r.advert(OWN, bits=0x48)
            await r.advance(4)
            assert c.data["state"] == "charging"
            r.brush_values[OWN, "FF04"] = bytes([8])
            r.advert(OWN, bits=0x50)
            await r.advance(4)
            assert c.data["state"] == "charging"
            r.advert(OWN, bits=0x48)
            assert c.data["state"] is None
            await r.advance(4)
            assert c.data["state"] == "selection_menu"
            assert not c.data["sessions_today"]
            await r.h._feed(3, 1)
            assert c.data["state"] == "running"
            assert c._session_confirmed
            await r.h._feed(2, 5)
            assert not c._session_active
    asyncio.run(exercise())


def test_direct_menu_refresh_requires_timer_progress():
    async def exercise():
        async with brush() as h:
            c = h.c
            c.mode = const.CONNECTION_MODE_LIVE
            c._direct_available = True
            c._on_notify(SimpleNamespace(uuid=const.CHAR_STATE), bytearray([8]))
            timer = SimpleNamespace(uuid=const.CHAR_BRUSH_TIME)
            for seconds in range(5, 100, 5):
                await h._advance(5)
                c._on_notify(timer, bytearray(divmod(seconds, 60)))
            assert c.data["time"] == 95
            await h._advance(45)
            c._on_notify(timer, bytearray([1, 35]))
            await h._advance(46)
            assert c.data["state"] is None
            assert not c.data["sessions_today"]
    asyncio.run(exercise())


@pytest.mark.parametrize("samples, count", [
    ((1, 81, 83), 1),  # Delayed low followed by a continuing timer.
    ((81, 1, 3), 2),  # Delayed predecessor followed by a real reset.
    ((7, 9, 11), 2),  # First timer arrives well into a new session.
])
def test_three_replies_resolve_stale_first_timer(samples, count):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([1, 20]))
            c._charger_session_ended()
            await h._advance(19)
            c._charger_session_started(confirmed=True)
            for seconds in samples:
                await h._advance(2)
                await read("FF08", bytes(divmod(seconds, 60)))
                if c.charger_continuation_pending:
                    c._continuation_read_finished()
            assert c.data["time"] == samples[-1]
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["sessions_today"] == count
            assert c.data["last_session_duration"] == samples[-1]
    asyncio.run(exercise())


@pytest.mark.parametrize("latency", [0.33, 0.85, 1.4])
@pytest.mark.parametrize("lose_first_sector", [False, True])
def test_full_session_with_proxy_delay_and_first_sector_loss(latency, lose_first_sector):
    async def exercise():
        async with radio() as r:
            c = r.h.c
            r.response_delay = latency
            start = 9.25
            stop = start + 125
            requests = []

            def elapsed():
                return max(0, int(r.elapsed - start))

            def intercept(client):
                active = start <= r.elapsed < stop
                if client.command == ChargerCommand.BRUSH_STATUS:
                    r.brush_status[OWN] = 4 if active else 1 if r.elapsed < start else 2
                if active and client.command == ChargerCommand.BRUSH_PASSTHROUGH:
                    requests.append(client.short_uuid)
                    if client.short_uuid == "FF09" and lose_first_sector:
                        return requests.count("FF09") == 1
                return False

            r.drop_replies = intercept
            r.brush_values.update({
                (OWN, "FF04"): lambda: bytes([3 if start <= r.elapsed < stop else 8]),
                (OWN, "FF08"): lambda: (
                    bytes(divmod(elapsed(), 60)) if start <= r.elapsed < stop else b""
                ),
                (OWN, "FF09"): lambda: (
                    bytes([min(5, elapsed() // 20), elapsed() % 20, 6])
                    if start <= r.elapsed < stop else b""
                ),
                (OWN, "FF0B"): bytes([1]),
                (OWN, "FF05"): bytes([63]),
                (OWN, "FF26"): bytes([20] * 6),
                (OWN, "FF07"): lambda: bytes([1 if requests.count("FF07") == 1 else 3]),
            })
            c.async_start()
            await r.h._feed(8)
            r.advert(OWN, bits=0x48)
            await r.advance(stop - 0.01)
            assert requests[requests.index("FF0B"):][:6] == [
                "FF0B", "FF08", "FF0B", "FF07", "FF0B", "FF09",
            ]
            assert c.data["battery"] == 63
            assert c.data["mode"] == "whiten"
            assert "FF26" not in requests
            assert c.data["sector_times"] is None
            assert c.data["number_of_sectors"] == 6
            assert c._session_sectors == set(range(1, 7))
            await r.advance(45)
            assert c.data["sector_times"] == [20] * 6
            assert c.data["sessions_today"] == 1
            assert c.data["last_session_sectors"] == 6
            assert c.data["last_session_mode"] == "whiten"
            assert 110 <= c.data["last_session_duration"] <= 125
    asyncio.run(exercise())


@pytest.mark.parametrize("resume", [False, True])
def test_known_start_or_resume_quarantines_first_implausible_high(resume):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            if resume:
                c._charger_session_started(confirmed=True)
                await read("FF08", bytes([1, 0]))
                c._charger_session_ended()
                await h._advance(19)
            else:
                c.async_start()
                await h._feed(8)
            c._charger_session_started(confirmed=True)
            base = 60 if resume else 0
            for sec in (300, base + 2, base + 3):
                await h._advance(1)
                await read("FF08", bytes(divmod(sec, 60)))
                assert c.data["time"] < 100
                if c.charger_continuation_pending:
                    c._continuation_read_finished()
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["sessions_today"] == 1
            assert c.data["last_session_duration"] == base + 3
    asyncio.run(exercise())


@pytest.mark.parametrize("samples, expected", [
    ((122, 122), 20),           # A duplicate adds no evidence before a stop.
    ((122, 122, 122), 20),
    ((122, 122, 32), 32),       # First good sample just before the stop.
    ((122, 122, 32, 36), 36),
    ((122, 126, 32), 32),       # Brief advancing burst on a stale timeline.
    ((122, 126, 129), 129),     # Genuine forward correction.
    ((122, 126, 1), 126),       # A random low is still untrusted.
    ((122, 126, 129, 36), 129), # Old timeline expires after one reading.
])
def test_timer_evidence_at_stop(samples, expected):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([0, 20]))
            for elapsed, seconds in zip((5, 4, 3, 4), samples):
                await h._advance(elapsed)
                await read("FF08", bytes(divmod(seconds, 60)))
                if seconds == 122:
                    assert 20 < c.data["time"] < 40
            await read("FF09", bytes([1, 0, 6]))
            assert c.data["sector"] == "sector_2"
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["last_session_duration"] == expected
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())


def test_duplicate_timer_can_recover_to_genuine_progress():
    timer = TimerValidator()
    assert timer.accept(20, 0)
    assert not timer.accept(122, 5)
    assert not timer.accept(122, 9)
    assert timer.accepted == (20, 0)
    assert timer.accept(125, 12)
    assert timer.accept(128, 15)


@pytest.mark.parametrize("latency", [0.33, 1.25, 1.4])
@pytest.mark.parametrize("first, retry", [
    (b"\xf0\x00\x01", True),
    (b"\xf0\x00\x06", True),
    (b"\x00\x00", True),
    (b"\x00\x00\x06", False),
    (b"\xff\x00\x06", False),  # FF means the configured last sector.
])
def test_first_sector_retry_uses_the_existing_slot(latency, first, retry):
    async def exercise():
        async with radio() as r:
            c = r.h.c
            r.response_delay = latency
            r.brush_status[OWN] = 4
            requests = []
            sectors = []

            def observe(client):
                if client.command == ChargerCommand.BRUSH_PASSTHROUGH:
                    requests.append(client.short_uuid)
                elif client.command == ChargerCommand.BRUSH_STATUS:
                    requests.append("BRUSH_STATUS")
                return False

            def sector():
                sectors.append(r.elapsed)
                if len(sectors) == 1:
                    return first
                elapsed = int(r.elapsed - sectors[0] + 6 * latency)
                return bytes([min(5, elapsed // 20), elapsed % 20, 6])

            r.drop_replies = observe
            r.brush_values[OWN, "FF09"] = sector
            r.brush_values[OWN, "FF05"] = bytes([63])
            r.brush_values[OWN, "FF26"] = bytes([20] * 6)
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(45)
            start = requests.index("FF0B")
            assert "FF26" not in requests
            aux = [
                "FF08", "FF07", "FF09", "BRUSH_STATUS",
                "FF09" if retry else "FF05", "FF08", "FF05" if retry else None,
                "FF09", "BRUSH_STATUS", "FF08", "FF09", "FF07",
                None if retry else "FF09", "BRUSH_STATUS", "FF08",
            ]
            expected = [item for slot in aux for item in ("FF0B", slot) if item]
            assert requests[start:start + len(expected)] == expected
            assert c.data["battery"] == 63
            assert c.data["sector_times"] is None
            if retry:
                assert sectors[1] - sectors[0] == pytest.approx(2 * max(1, 2 * latency))
                assert 1 in c._session_sectors
    asyncio.run(exercise())


def test_issue_70_first_minute_without_live_schedule_read():
    """Replay the 20 Dec B790 capture alongside independent display ticks."""
    # Milliseconds since the first run status at 01:01:34.578 UTC.
    # FF08 is still in minute zero. FF09 carries a zero-based sector and 0006.
    timers = (
        (1679, 2), (6695, 7), (10771, 11), (15873, 16), (18890, 19),
        (21812, 22), (22834, 23), (25767, 26), (27801, 28), (30938, 31),
        (32983, 33), (36876, 37), (39681, 40), (41818, 42), (44852, 45),
        (46746, 47), (48682, 49), (52839, 53), (53811, 54), (56935, 57),
        (58918, 59),
    )
    sectors = (
        (3725, 0), (8807, 0), (11914, 0), (13823, 0), (16843, 0),
        (20824, 1), (23859, 1), (26830, 1), (29082, 1), (32050, 1),
        (33894, 1), (38833, 1), (43775, 2), (47821, 2), (49869, 2),
        (51917, 2), (55026, 2), (57958, 2), (59905, 3),
    )
    running = (
        4445, 9665, 14540, 19700, 24575, 29737,
        34815, 40492, 45567, 50525, 55602, 60620,
    )
    events = [(ms, "FF08", bytes([0, value])) for ms, value in timers]
    events.extend((ms, "FF09", bytes([sector, 0, 6])) for ms, sector in sectors)
    events.extend((ms, "FF07", b"\x04") for ms in (2866, 12837, 42805))
    events.extend((ms, "run", None) for ms in running)
    events.extend((ms, "tick", None) for ms in range(1000, running[-1], 1000))

    async def exercise():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            start = h.clock.now
            shown = [c.data["time"]]
            for ms, event, raw in sorted(events):
                await h._advance(start + ms / 1000 - h.clock.now)
                if event == "run":
                    c._charger_status_polled(running=True)
                elif raw is not None:
                    await c._async_apply_charger_passthrough(event, raw)
                    if event == "FF08":
                        assert c._bridge_timer.accepted[0] == raw[1]
                    elif event == "FF09":
                        assert c.data["sector"] == f"sector_{raw[0] + 1}"
                if event != "tick":
                    c._advance_charger_timer()
                if c.data["time"] != shown[-1]:
                    shown.append(c.data["time"])
            assert shown == list(range(61))
            assert c.data["number_of_sectors"] == 6

    asyncio.run(exercise())


def test_issue_70_continuous_run_with_two_advancing_lower_samples(caplog):
    """Replay the 18 Dec FF08 timeline independently of the polling experiment."""
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            # Milliseconds from the first run status. The missing reply at
            # +38.092 s supplies no timer evidence and cannot confirm the drop.
            previous = 0
            for offset, raw in (
                (2253, "0003"), (16181, "0011"), (22734, "0018"),
                (29083, "0002"), (45058, "0012"), (46081, "0013"),
                (49562, "0016"), (51815, "0018"), (150326, "0203"),
                (153755, "0206"), (156468, "0206"),
            ):
                await h._advance((offset - previous) / 1000)
                previous = offset
                await read("FF08", bytes.fromhex(raw))
                if offset == 29083:
                    assert c._bridge_timer.accepted[0] == 24
                    assert c.data["time"] >= 24
                if offset == 45058:
                    assert c.data["time"] == 18
            c._charger_session_ended()
            await h._advance(21)
            assert c.data["last_session_duration"] == 126
            assert c.data["sessions_today"] == 1

    with caplog.at_level("DEBUG", logger="oralb_live.coordinator"):
        asyncio.run(exercise())
    assert "held suspect bridge timer 2" in caplog.text
    assert "to 18s (last accepted 24s, 22.3s ago)" in caplog.text


@pytest.mark.parametrize("duration, events, expected, poll_ms, summary", [
    (20, (
        (2163, 3), (4041, None), (5534, None), (6570, "run"), (8105, None),
        (9434, 10), (10491, None), (11694, None), (12622, "run"), (14976, 16),
        (16605, None), (18470, None), (19076, None), (21934, "timeout"),
        (23910, 20), (25006, None), (25856, None), (27351, 20), (28180, "idle"),
    ), [*range(15), *range(16, 23), 20], None, None),
    (25, (
        (1670, 4), (2777, None), (4086, None), (4898, "run"), (6079, None),
        (6954, 9), (8090, None), (9312, None), (10271, "run"), (13321, None),
        (16325, None), (17427, None), (18045, None), (19352, "run"),
        (20592, 23), (21603, None), (22726, None), (23753, 25), (24675, "idle"),
    ), [0, 1, *range(4, 26)], None, None),
    # Beta 5 Tongue Clean. Approximate the start of the idle request
    # by the preceding FF0B completion. Summary tuples give delay and time.
    (19, (
        (1431, 2), (2399, None), (3417, None), (4304, "run"), (5571, None),
        (6575, 7), (7497, None), (8502, None), (9533, "run"), (10584, 11),
        (11482, None), (12397, None), (13020, None), (14343, "run"),
        (15478, 16), (16612, None), (17520, None), (18539, 19), (19371, "idle"),
    ), list(range(20)), 19161, (29.692, 20)),
    (24, (
        (1342, 3), (2262, None), (3283, None), (4309, "run"), (5168, None),
        (6249, 7), (7397, None), (8411, None), (9323, "run"), (10559, 12),
        (11784, None), (12812, None), (13324, None), (14879, "run"),
        (16836, 18), (18955, None), (21507, None), (23558, 24), (25712, "idle"),
    ), [0, 1, *range(3, 11), *range(12, 26)], 24910, (34.109, 25)),
])
def test_recorded_bridge_display_and_saved_duration(
    duration, events, expected, poll_ms, summary,
):
    """Replay live poll completions in ms, interleaved with independent 1s ticks."""
    async def exercise():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            await c._async_apply_charger_passthrough("FF07", b"\x06")
            start = h.clock.now
            shown = [c.data["time"]]
            # None means no timer/status evidence, including the lost FF08
            # at +13.321s in the 25s run. The bridge still updates the display.
            ticks = [(ms, "tick") for ms in range(1000, events[-1][0], 1000)]
            for ms, event in sorted([*events, *ticks]):
                await h._advance(start + ms / 1000 - h.clock.now)
                if event == "idle":
                    sampled_at = None if poll_ms is None else start + poll_ms / 1000
                    c._charger_session_ended(sampled_at=sampled_at)
                elif event != "tick":
                    if isinstance(event, int):
                        await c._async_apply_charger_passthrough("FF08", bytes([0, event]))
                    elif event in ("timeout", "run"):
                        c._charger_status_polled(running=event == "run")
                    c._advance_charger_timer()
                if c.data["time"] != shown[-1]:
                    shown.append(c.data["time"])
            assert shown == expected
            await h._advance(21)
            assert [row.duration for row in c.history.rows] == [duration]
            assert c.data["sessions_today"] == 1
            if summary:
                delay, seconds = summary
                original = c.history.dump()[0]
                await h._advance(delay - 21)
                c._parse_advertisement(
                    _service_info(10, seconds, h.clock.now, mode=6, protocol=9)
                )
                assert c.data["last_session_duration"] == seconds
                assert c.history.dump() == [dict(original, duration=seconds)]
                assert c.data["sessions_today"] == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("status", [2, 3], ids=["idle", "charging"])
@pytest.mark.parametrize("latency, before, stopped", [
    (0.40, 25, 26),  # A full second was already due when the poll started.
    (0.55, 26, 26),  # The next second falls inside the Bluetooth wait.
    (0.90, 29, 29),  # The independent ticker already advanced during the wait.
])
def test_stop_excludes_reply_latency_without_rewinding(status, latency, before, stopped):
    """Drive the production request path, including the independent ticker."""
    async def exercise():
        async with radio() as r:
            c = r.h.c
            r.response_delay = latency
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = bytes([0, 24])
            observed = []

            def stop_on_next_status(client):
                if client.command == ChargerCommand.BRUSH_STATUS and c._session_active:
                    observed.append(c.data["time"])
                    r.brush_status[OWN] = status
                return False

            r.drop_replies = stop_on_next_status
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(12)
            assert observed == [before]
            assert not c.data["live"]
            assert c.data["time"] == stopped
            await r.advance(20)
            assert [row.duration for row in c.history.rows] == [24]
            assert c.data["sessions_today"] == 1

    asyncio.run(exercise())


def test_lost_status_and_timer_limit_ticks_until_running_reply():
    """Exercise an actual request timeout, then a successful run poll without FF08."""
    async def exercise():
        async with radio() as r:
            c = r.h.c
            r.brush_status[OWN] = 4
            r.brush_values[OWN, "FF08"] = lambda: b"\x00\x0a" if r.elapsed < 1 else b""
            r.drop_replies = lambda client: (
                client.command == ChargerCommand.BRUSH_STATUS and 2 < r.elapsed < 7
            )
            c.async_start()
            r.advert(OWN, bits=0x48)
            await r.advance(5.2)
            assert c.data["time"] == 15
            await r.advance(3)
            assert c.data["time"] == 15
            await r.advance(1)
            assert c.data["time"] == 19
            assert c._session_active
            assert not c.history.rows

    asyncio.run(exercise())


@pytest.mark.parametrize("recovery", ["timer", "run", "new_session"])
def test_late_timer_after_lost_status_waits_for_fresh_evidence(recovery):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([0, 16]))
            await h._advance(6)
            c._charger_status_polled(running=False)
            await h._advance(3)
            assert c.data["time"] == 22
            await read("FF08", bytes([0, 20]))
            assert c.data["time"] == 20
            await h._advance(0.2)
            await read("FF08", bytes([0, 20]))  # Fast duplicate.
            await read("FF08", bytes([0, 60]))  # Invalid.
            await read("FF08", bytes([1, 15]))  # Unconfirmed jump.
            c._charger_status_polled(running=False)
            await h._advance(2)
            assert c.data["time"] == 20
            if recovery == "new_session":
                c._charger_session_ended()
                await h._advance(21)
                assert [row.duration for row in c.history.rows] == [20]
                c._charger_session_started(confirmed=True)
                await h._advance(23)
                assert c.data["time"] == 23
            else:
                if recovery == "timer":
                    await read("FF08", bytes([0, 22]))
                else:
                    c._charger_status_polled(running=True)
                await h._advance(2.8)
                assert c.data["time"] == 24

    asyncio.run(exercise())


@pytest.mark.parametrize("seconds", [13, 14, 15])
def test_advancing_timer_within_jitter_after_missed_status(seconds):
    async def exercise():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            await c._async_apply_charger_passthrough("FF08", bytes([0, 10]))
            await h._advance(4)
            c._charger_status_polled(running=False)
            await h._advance(1)
            await c._async_apply_charger_passthrough("FF08", bytes([0, seconds]))
            assert c.data["time"] == 15
            await h._advance(3)
            assert c.data["time"] == seconds + 3

    asyncio.run(exercise())


@pytest.mark.parametrize("idle_delay", [0.926, 3.2])
def test_repeated_native_timer_corrects_overshoot_and_stops_speculative_ticks(idle_delay):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.async_start()
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF07", b"\x06")
            # Leave the ticker out of phase with the FF08 replies.
            await h._advance(0.9)
            await read("FF08", bytes([0, 20]))
            await h._advance(1.1)
            assert c.data["time"] == 21
            await h._advance(1.958)
            assert c.data["time"] == 22
            await read("FF08", bytes([0, 20]))
            assert c.data["time"] == 20
            # Even if the idle poll is delayed, don't count the same tail twice.
            duplicate_delay = 0.2 if idle_delay > 1 else 0
            if duplicate_delay:
                await h._advance(duplicate_delay)
                await read("FF08", bytes([0, 20]))
            await h._advance(idle_delay - duplicate_delay)
            assert c.data["time"] == 20
            c._charger_session_ended()
            assert c.data["time"] == 20
            await h._advance(29.022)
            await h._feed(10, 20, mode=6, protocol=9, connectable=False)
            assert c.data["state_raw"] == 10
            await h._feed(2, 0, mode=6, protocol=9, connectable=False)
            assert c.data["time"] == 0
            assert [row.duration for row in c.history.rows] == [20]
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())


@pytest.mark.parametrize("seconds, spacing", [(20, 0.5), (0, 3)])
def test_fast_duplicate_or_startup_zero_does_not_suspend_ticks(seconds, spacing):
    async def exercise():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            for _ in range(2):
                await c._async_apply_charger_passthrough("FF08", bytes([0, seconds]))
                await h._advance(spacing)
            await h._advance(2)
            assert c.data["time"] > seconds
    asyncio.run(exercise())


def test_stop_during_display_hold_keeps_native_duration():
    async def exercise():
        async with brush() as h:
            c = h.c
            c._charger_session_started(confirmed=True)
            await c._async_apply_charger_passthrough("FF08", bytes([0, 20]))
            await h._advance(5)
            await c._async_apply_charger_passthrough("FF08", bytes([0, 23]))
            assert c.data["time"] == 25
            c._charger_session_ended()
            await h._advance(20)
            assert c.data["last_session_duration"] == 23
            assert [row.duration for row in c.history.rows] == [23]
    asyncio.run(exercise())


@pytest.mark.parametrize("restart", [False, True])
def test_timer_ticks_resume_after_stall_or_new_run(restart):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([0, 20]))
            await h._advance(3)
            await read("FF08", bytes([0, 20]))
            if restart:
                c._charger_session_ended()
                await h._advance(21)
                c._charger_session_started(confirmed=True)
                await h._advance(2)
                assert c.data["time"] == 2
            else:
                await h._advance(2)
                assert c.data["time"] == 20
                await read("FF08", bytes([0, 22]))
                await h._advance(2)
                assert c.data["time"] == 24
    asyncio.run(exercise())


@pytest.mark.parametrize("native, displayed", [(21, 21), (23, 25), (24, 25), (26, 26)])
def test_advancing_native_clock_smooths_only_small_display_leads(native, displayed):
    async def exercise():
        async with brush() as h:
            c = h.c
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF08", bytes([0, 20]))
            await h._advance(5)
            assert c.data["time"] == 25
            await read("FF08", bytes([0, native]))
            assert c.data["time"] == displayed
            await h._advance(3)
            assert c.data["time"] == native + 3
            c._charger_session_ended()
            await h._advance(20)
            assert [row.duration for row in c.history.rows] == [native]
    asyncio.run(exercise())


@pytest.mark.parametrize("delay, tail, reported, expected", [
    (35.640, 5.425, 25, 25),  # Observed arrival time, simulated matching payload.
    (35.640, 5.425, 20, 20),  # Display alone cannot prove the extra five seconds.
    (35.640, 6.425, 26, 20),  # Plausible elapsed time, over the gain limit.
    (35.640, 3.425, 25, 20),  # Within the gain limit, past the stop.
    (40, 5.425, 25, 25),
    (40.001, 5.425, 25, 20),
])
def test_delayed_bridge_summary_requires_evidence_at_stop(delay, tail, reported, expected):
    async def exercise():
        async with brush() as h:
            c = h.c
            c.async_start()
            read = c._async_apply_charger_passthrough
            c._charger_session_started(confirmed=True)
            await read("FF07", b"\x06")
            await read("FF08", bytes([0, 6]))
            await h._advance(7.786)
            await read("FF08", bytes([0, 14]))
            await h._advance(5.334)
            await read("FF08", bytes([0, 20]))
            await h._advance(tail)
            c._charger_session_ended()
            assert c.data["time"] == 20 + int(tail)
            await h._advance(20)
            assert c.data["last_session_duration"] == 20
            start = c.data["last_session_start"]
            original = c.history.dump()[0]
            updates = []
            c.history.subscribe(lambda: updates.append(c.history.updated_at))
            await h._advance(delay - 20)
            for _ in range(2):
                await h._feed(10, reported, mode=6, protocol=9, connectable=False)
                assert c.data["state_raw"] == 10
                assert c.data["last_session_duration"] == expected
                assert c.data["last_session_start"] == start
                assert c.data["sessions_today"] == 1
                assert c.history.dump() == [dict(original, duration=expected)]
                assert len(updates) == (1 if expected > 20 else 0)
    asyncio.run(exercise())


async def _bridge_stop(h):
    """Model the final native sample and the separate display clock."""
    c = h.c
    c._charger_session_started(confirmed=True)
    await c._async_apply_charger_passthrough("FF07", b"\x06")
    # The charger joined late. The display first ticked to six before
    # the handle supplied the 13 s anchor, followed by 18 s near stop.
    await h._advance(6.97)
    await c._async_apply_charger_passthrough("FF08", bytes([0, 13]))
    await h._advance(4.82)
    await c._async_apply_charger_passthrough("FF08", bytes([0, 18]))
    await h._advance(3.82)
    c._charger_session_ended()
    await c._async_apply_charger_passthrough("FF0A", b"\x06")
    assert c.data["time"] == 21


def test_late_handle_summary_corrects_one_published_bridge_row():
    async def exercise():
        async with brush() as h:
            c = h.c
            await _bridge_stop(h)
            await h._advance(20)
            assert c.data["last_session_duration"] == 18
            start = c.data["last_session_start"]
            generation = c._session_generation
            original = c.history.dump()[0]
            marks = [c.history.updated_at]
            c.history.subscribe(lambda: marks.append(c.history.updated_at))
            await h._advance(7.95)
            for _ in range(2):
                c._parse_advertisement(_service_info(10, 20, h.clock.now, mode=6, protocol=9))
                assert c.data["time"] == 20
                assert c.data["last_session_duration"] == 20
                assert c.data["last_session_display_face"] == "special_6"
                assert c.data["sessions_today"] == 1
                assert c._session_generation == generation
                assert c._pending_passive_sessions == [(start, 20)]
                assert c.history.dump() == [dict(original, duration=20)]
                assert c._recent_finalized_session.duration == 20
                assert len(marks) == 2
                assert marks[1] > marks[0]
    asyncio.run(exercise())


@pytest.mark.parametrize("case", [
    "cached", "stale", "before_stop", "expired", "other_mode", "shorter",
    "zero", "jump", "beyond_stop", "idle", "docked", "menu", "new_run",
])
def test_unrelated_or_impossible_summary_does_not_change_history(case):
    async def exercise():
        async with brush() as h:
            c = h.c
            await _bridge_stop(h)
            await h._advance(40.001 if case == "expired" else 35.64)
            original = c.history.dump()
            if case in {"docked", "menu", "new_run"}:
                state = {"docked": 4, "menu": 8, "new_run": 3}[case]
                c._parse_advertisement(_service_info(state, 0, h.clock.now, mode=6))
            state = 2 if case == "idle" else 10
            seconds = {"shorter": 17, "zero": 0, "jump": 122, "beyond_stop": 23}.get(case, 20)
            sample = h.clock.now - {"before_stop": 36, "stale": 16}.get(case, 0)
            info = _service_info(state, seconds, sample, mode=1 if case == "other_mode" else 6)
            c._parse_advertisement(info, track_session=case != "cached")
            assert c.data["last_session_duration"] == 18
            assert c.history.dump() == original
    asyncio.run(exercise())


@pytest.mark.parametrize("delay", [19.9, 20.1, 28, 35.64])
@pytest.mark.parametrize("state", [9, 10])
def test_summary_either_side_of_grace_persists_once(delay, state):
    from tests.test_session_reconciliation import _brush, _reload

    async def exercise():
        async with _brush() as h:
            c = h.c
            await c.async_load_session_records()
            await _bridge_stop(h)
            await h._advance(delay)
            await h._feed(state, 20, mode=6, protocol=9, connectable=False)
            await h._advance(1)
            assert c.data["last_session_duration"] == 20
            assert c.data["sessions_today"] == 1
            assert c._history_dirty
            await _reload(h)
            await h.c.async_load_session_records()
            assert [row.duration for row in h.c.history.rows] == [20]
            assert h.c.data["last_session_duration"] == 20
            assert h.c.data["sessions_today"] == 1
    asyncio.run(exercise())


@pytest.mark.parametrize("retained_first", [False, True])
def test_retained_record_wins_over_late_bridge_summary(retained_first):
    from tests.test_session_reconciliation import _native_time, _record

    async def exercise():
        async with brush() as h:
            c = h.c
            await _bridge_stop(h)
            await h._advance(28)
            start = c.data["last_session_start"]
            rtc = _native_time(h.clock.utcnow()).to_bytes(4, "little")
            for retained in (retained_first, not retained_first):
                if retained:
                    c.data["protocol_version"] = 8
                    assert await c._async_apply_session_record(_record(start, 19), rtc) == "new"
                else:
                    c._parse_advertisement(_service_info(10, 20, h.clock.now, mode=6))
            assert c.data["last_session_duration"] == 19
            assert c.data["last_session_source"] == const.DATA_SOURCE_SESSION
            assert [row.duration for row in c.history.rows] == [19]
            assert c.data["sessions_today"] == 1
    asyncio.run(exercise())
