"""Contract tests for the card action, storage and FF29 reconciliation."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import voluptuous as vol
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.oralb_live import async_remove_entry, async_setup, sensor
from custom_components.oralb_live.const import DOMAIN
from custom_components.oralb_live.history import SessionHistory
from tests.test_sensor_restart import _brush as handle, _home, OTHER_ADDRESS
from tests.test_session_reconciliation import (
    _brush, _complete, _native_time, _record, _recover, _reload, _two_sessions,
)

NOW = datetime(2026, 12, 20, 12, tzinfo=UTC)


def test_retention_sorting_nulls_and_corrupt_storage():
    history = SessionHistory()
    oldest = NOW - timedelta(days=30)
    history.put(NOW, NOW, 28, 30, 0)
    history.put(NOW, oldest, 22, None, None)
    history.put(NOW, oldest - timedelta(microseconds=1), 20, 30, 1)
    history.put(NOW, NOW - timedelta(minutes=5), 26, 0, float("nan"))
    raw = history.dump()
    restored = SessionHistory()
    restored.restore(None, NOW)
    restored.restore(raw + [
        None, {}, dict(raw[0], duration=True), dict(raw[0], duration=0),
        dict(raw[0], started_at="2026-12-19"), dict(raw[0], key=[1, 2, 8]),
        dict(raw[0], started_at="0001-01-01T00:00:00+02:00"),
        dict(raw[0], started_at="2030-01-01T00:00:00Z"),
    ], NOW)
    rows = restored.sessions(NOW, None, None)
    assert [r["duration"] for r in rows] == [22, 26, 28]
    assert [r["pressure_seconds"] for r in rows] == [None, None, 0]
    assert [r["routine_length"] for r in rows] == [None, None, 30]
    assert restored.prune(NOW + timedelta(seconds=1))
    assert len(restored.dump()) == 2


def test_recover_after_reload_corrects_only_matching_older_observation():
    async def exercise():
        async with _brush() as h:
            await h.c.async_load_session_records()
            first, second = await _two_sessions(h)
            first_uid, second_uid = (row.uid for row in h.c.history.rows)
            assert len(h.c.history.rows) == 2
            assert h.c.history.rows[0].pressure_seconds == 0
            await _reload(h)
            await h.c.async_load_session_records()
            assert len(h.c.history.rows) == 2
            marks = [h.c.history.updated_at]
            h.c.history.subscribe(lambda: marks.append(h.c.history.updated_at))
            corrected = first - timedelta(seconds=3)
            await _recover(h, _record(corrected, 142))
            for duration in (142, 146):
                assert await h.c._async_apply_session_record(
                    _record(corrected, duration),
                    _native_time(h.clock.utcnow()).to_bytes(4, "little"),
                ) == "duplicate"
            assert len(marks) == 3  # First correction and longer copy only.
            assert marks[0] < marks[1] < marks[2]
            rows = h.c.history.sessions(h.clock.utcnow(), None, None)
            assert rows == [
                dict(session_uid=first_uid, started_at=corrected.isoformat(), duration=146,
                     routine_length=120, pressure_seconds=10.0),
                dict(session_uid=second_uid, started_at=second.isoformat(), duration=139,
                     routine_length=None, pressure_seconds=0),
            ]
            assert h.c.data["last_session_start"] == second
            assert h.c.data["sessions_today"] == 2
    asyncio.run(exercise())


def test_clock_required_for_unseen_session_and_no_overlap_guess():
    async def exercise():
        async with _brush() as h:
            await h.c.async_load_session_records()
            observed = await _complete(h, duration=29)
            earlier = observed - timedelta(seconds=30)
            raw = _record(earlier, 30)
            await _recover(h, raw, "missing")
            assert len(h.c.history.rows) == 1
            await _recover(h, raw)
            assert [r["duration"] for r in h.c.history.sessions(h.clock.utcnow(), None, None)] == [30, 29]
            assert h.c.data["sessions_today"] == 2
    asyncio.run(exercise())


def _assert_pressure(h, high, low):
    """Compare the recap attributes with the single public history row."""
    description = next(item for item in sensor.SENSORS if item.key == "last_session")
    entity = sensor.OralBLiveSensor(h.c, description)
    with patch.object(entity, "async_write_ha_state"):
        entity._handle_update(h.c.data)
    attrs = entity.extra_state_attributes
    assert attrs["high_pressure_seconds"] == high
    assert attrs["pressure_seconds"] == high
    assert attrs["low_pressure_seconds"] == low
    [row] = h.c.history.sessions(h.clock.utcnow(), None, None)
    assert row["pressure_seconds"] == high
    assert "high_pressure_seconds" not in row


@pytest.mark.parametrize(("pressure", "high", "low"), [
    (None, None, None),
    ("normal", 0, 0),
    ("low", 0, 15),
    ("high", 15, 0),
])
def test_session_pressure_distinguishes_missing_zero_and_measured(pressure, high, low):
    async def exercise():
        async with _brush() as h:
            await h.c.async_load_session_records()
            h.c._begin_session(confirmed=True)
            if pressure is not None:
                h.c._track_session_pressure(pressure)
            await h._advance(15)
            h.c._track_session_time(15, confirm_session=True)
            h.c._end_session()
            await h._advance(20)
            _assert_pressure(h, high, low)

    asyncio.run(exercise())


def test_late_pressure_correction_updates_recap_and_history_once():
    async def exercise():
        async with _brush() as h:
            start = await _complete(h, duration=120)
            _assert_pressure(h, 0, 0)
            before = h.c.history.updated_at
            record = _record(start, 120)
            await _recover(h, record)
            _assert_pressure(h, 10, 1)
            corrected = h.c.history.updated_at
            assert corrected > before

            rtc = _native_time(h.clock.utcnow()).to_bytes(4, "little")
            assert await h.c._async_apply_session_record(record, rtc) == "duplicate"
            _assert_pressure(h, 10, 1)
            assert h.c.history.updated_at == corrected
            assert h.c.data["sessions_today"] == 1

    asyncio.run(exercise())


def test_actual_store_and_home_assistant_action(tmp_path):
    async def exercise():
        hass = await _home(tmp_path)
        await async_setup(hass, {})
        registry = er.async_get(hass)
        brush = handle(hass)
        other = handle(hass, address=OTHER_ADDRESS)
        entry = SimpleNamespace(entry_id="brush", disabled_by=None, pref_disable_new_entities=False)
        def register(key, platform=DOMAIN):
            return registry.async_get_or_create(
                "sensor", platform, f"{brush.address}-{key}", config_entry=entry,
                suggested_object_id=f"test_{key}",
            ).entity_id

        with patch.object(hass.config_entries, "async_get_entry", return_value=entry):
            battery = register("battery")
            latest = register("last_session")
            history_sensor = register("session_history")
            charger = register("iosense-state")
            unrelated = register("other", "other")
        async def call(entity_id=battery, context=None, **data):
            return await hass.services.async_call(
                DOMAIN, "get_sessions", {"entity_id": entity_id, **data},
                blocking=True, return_response=True, context=context,
            )

        with pytest.raises(ServiceValidationError):
            await call()
        hass.data[DOMAIN] = {"brush": brush, "other": other}
        assert await call() == {"status": "ok", "sessions": []}
        now = dt_util.utcnow()
        start = now.replace(microsecond=0) - timedelta(hours=2)
        await brush._store.async_save({"last_session_ts": 1234})
        await brush.async_load_session_records()
        assert brush._last_synced_session_ts == 1234
        brush.history.put(now, start, 29, 30, None)
        brush.history.put(now, start + timedelta(hours=1), 30, 30, 0, key=(100, 1, 0))
        other.history.put(now, start, 99, 120, 0)
        first_uid, second_uid = (row.uid for row in brush.history.rows)
        brush._schedule_history_save()
        await brush.async_stop()
        replacement = handle(hass)
        await replacement.async_load_session_records()
        hass.data[DOMAIN]["brush"] = replacement
        assert replacement._last_synced_session_ts == 1234
        assert await call() == await call(latest) == await call(history_sensor)
        assert len((await call())["sessions"]) == 2
        offset = start + timedelta(hours=1)
        assert await call(start=start.isoformat().replace("+00:00", "Z"), end=offset.isoformat()) == {
            "status": "ok", "sessions": [dict(session_uid=first_uid, started_at=start.isoformat(), duration=29,
                                              routine_length=30, pressure_seconds=None)],
        }
        assert (await call(start=offset.isoformat()))["sessions"] == [
            dict(session_uid=second_uid, started_at=offset.isoformat(), duration=30, routine_length=30, pressure_seconds=0)
        ]
        replacement.history.put(now, offset, 30, 30, 12.5, key=(100, 1, 0))
        assert [row["pressure_seconds"] for row in (await call(history_sensor))["sessions"]] == [
            None, 12.5,
        ]
        for invalid in [charger, unrelated, "sensor.no_such_brush"]:
            with pytest.raises(ServiceValidationError):
                await call(invalid)
        with pytest.raises(ServiceValidationError):
            await call(start=offset.isoformat(), end=start.isoformat())
        for invalid in ["bad", "2026-12-01T00:00:00", "2026-12-01", True]:
            with pytest.raises(vol.Invalid):
                await call(start=invalid)
        user = Mock()
        user.permissions.check_entity.side_effect = lambda entity, policy: entity == battery
        with patch.object(hass, "auth", SimpleNamespace(async_get_user=AsyncMock(return_value=user)), create=True):
            with pytest.raises(Unauthorized):
                await call(context=Context(user_id="restricted"))
        await async_remove_entry(hass, SimpleNamespace(data={"address": brush.address}))
        removed = handle(hass)
        await removed.async_load_session_records()
        assert removed.history.rows == []
    asyncio.run(exercise())

def test_repeated_autumn_hour_uses_offset_and_exclusive_end():
    history = SessionHistory()
    first = datetime.fromisoformat("2026-10-25T02:15:00+02:00")
    second = datetime.fromisoformat("2026-10-25T02:15:00+01:00")
    now = second + timedelta(minutes=5)
    history.put(now, second, 30, 30, 0)
    history.put(now, first, 29, None, None)
    assert [r["duration"] for r in history.sessions(now, first, second)] == [29]
    assert [r["duration"] for r in history.sessions(now, second, None)] == [30]


def test_replay_does_not_count_again_after_identity_queue_wraps():
    async def exercise():
        async with _brush() as h:
            h.c.data["protocol_version"] = 7
            now = h.clock.utcnow()
            rtc = _native_time(now).to_bytes(4, "little")
            for index in range(65):
                start = now - timedelta(minutes=5 * (65 - index))
                result = await h.c._async_apply_session_record(_record(start, 30, index), rtc)
                assert result == "new"
            assert len(h.c.history.rows) == 65
            assert len(h.c._session_record_keys) == 64
            first = _record(now - timedelta(minutes=325), 30, 0)
            assert await h.c._async_apply_session_record(first, rtc) == "duplicate"
            assert h.c.data["sessions_today"] == 65
    asyncio.run(exercise())


def test_history_mark_ignores_replay_and_identity_only_changes():
    history = SessionHistory()
    listener = Mock()
    unsubscribe = history.subscribe(listener)
    start = NOW - timedelta(seconds=40)
    history.put(NOW, start, 18, None, None)
    mark = history.updated_at
    key = (12, 1, 0)
    history.put(NOW, start, 18, None, None, key=key, observation=start)
    history.put(NOW, start, 18, None, None, key=key)
    assert history.updated_at == mark == NOW
    listener.assert_called_once_with()
    for seconds, target, pressure in [(20, None, None), (20, 30, None), (20, 30, 0)]:
        history.put(NOW, start, seconds, target, pressure, key=key)
        assert len(history.rows) == 1
        assert history.updated_at > mark
        mark = history.updated_at
    assert listener.call_count == 4
    unsubscribe()
    history.put(NOW, start, 21, 30, 0, key=key)
    assert listener.call_count == 4


@pytest.mark.parametrize("stamp", [None, "bad", "2026-01-01", "9999-12-31T23:59:59Z", 5])
def test_history_upgrade_and_invalid_stamp(stamp):
    history = SessionHistory()
    history.put(NOW, NOW, 20, None, None)
    replacement = SessionHistory()
    replacement.restore(history.dump(), NOW, stamp)
    assert replacement.updated_at == NOW
    assert replacement.dump() == history.dump()


def test_history_sensor_tracks_corrections_expiry_restart_and_unload(tmp_path):
    from custom_components.oralb_live.sensor import SessionHistorySensor
    from tests.test_sensor_restart import _register, _state

    async def exercise():
        hass = await _home(tmp_path)
        brush = handle(hass)
        await brush.async_load_session_records()
        entity = SessionHistorySensor(brush)
        await _register(entity, brush, "session_history")
        assert entity.translation_key == "session_history"
        assert entity.entity_category == "diagnostic"
        assert entity.entity_registry_enabled_default
        assert entity.device_info["identifiers"] == {(DOMAIN, brush.address)}
        assert entity._unrecorded_attributes == {"updated_at"}
        assert _state(entity).state == "0"
        assert _state(entity).attributes["updated_at"] is None
        now = dt_util.utcnow()
        start = now - timedelta(minutes=2)
        handle(hass, address=OTHER_ADDRESS).history.put(now, start, 30, 30, 0)
        assert _state(entity).state == "0"
        brush.history.put(now, start, 18, 30, 0)
        old = _state(entity)
        assert old.state == "1"
        assert old.attributes["updated_at"] == now.isoformat()
        assert "sessions" not in old.attributes
        brush.history.put(now, start, 20, 30, 0)
        stamp = _state(entity).attributes["updated_at"]
        assert _state(entity).state == "1"
        assert stamp != old.attributes["updated_at"]
        assert not brush.available
        brush._schedule_history_save()
        expiry = entity._expiry
        await entity.async_remove()
        assert expiry.cancelled()
        await brush.async_stop()
        replacement = handle(hass)
        await replacement.async_load_session_records()
        restored = SessionHistorySensor(replacement)
        await _register(restored, replacement, "session_history")
        assert _state(restored).attributes["updated_at"] == stamp
        assert _state(restored).state == "1"
        with patch.object(dt_util, "utcnow", return_value=start + timedelta(days=30, seconds=1)):
            restored._expire()
            assert _state(restored).state == "0"
            assert _state(restored).attributes["updated_at"] != stamp
            assert restored._expiry is None
            assert replacement._history_dirty
        await restored.async_remove()
        await replacement.async_stop()
    asyncio.run(exercise())
