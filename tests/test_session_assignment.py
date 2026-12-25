"""Shared-handle assignment tests using real HA services and coordinator fixtures."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
import voluptuous as vol
from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.core import Context
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from custom_components.oralb_live import async_setup
from custom_components.oralb_live.const import DOMAIN
from custom_components.oralb_live.history import SessionHistory
from tests.test_sensor_restart import _brush as handle, _home, OTHER_ADDRESS
from tests.test_session_reconciliation import (
    _brush, _complete, _native_time, _record, _recover, _reload, _two_sessions,
)

NOW = datetime(2026, 12, 25, 7, tzinfo=UTC)


@pytest.mark.parametrize("user", range(8))
def test_late_record_and_restart(user):
    async def exercise():
        async with _brush() as h:
            await h.c.async_load_session_records()
            first, second = await _two_sessions(h)
            a, b = h.c.history.rows
            h.c.assign_session(a.uid, "a" * 32)
            h.c.assign_session(b.uid, "b" * 32)
            await _reload(h)
            await h.c.async_load_session_records()
            corrected = first - timedelta(seconds=3)
            packed = (user << 13) | 8191
            await _recover(h, _record(corrected, 142, packed))
            for duration in (142, 146):
                assert await h.c._async_apply_session_record(
                    _record(corrected, duration, packed),
                    _native_time(h.clock.utcnow()).to_bytes(4, "little"),
                ) == "duplicate"
            rows = sorted(h.c.history.rows, key=lambda row: row.start)
            assert [(r.uid, r.start, r.person_ref) for r in rows] == [
                (a.uid, corrected, "a" * 32), (b.uid, second, "b" * 32)]
            assert rows[0].duration == 146
            assert rows[0].key[1:] == (8191, user)
            assert h.c.data["sessions_today"] == 2
            assert h.c.data["last_session_start"] == second
    asyncio.run(exercise())


def test_same_instant_different_keys_and_controlled_expiry():
    h = SessionHistory()
    for i in range(8):
        h.put(NOW, NOW, 120, 120, 0, key=(100, 0, i))
    assert len({r.uid for r in h.rows}) == 8
    uid = h.rows[-1].uid
    assert h.assign(NOW, uid, "a" * 32)
    stamp = h.updated_at
    assert not h.assign(NOW, uid, "a" * 32)
    assert h.updated_at == stamp
    h.put(NOW, NOW, 130, 120, 1, key=(100, 0, 7))
    assert [r.person_ref for r in h.rows] == [None] * 7 + ["a" * 32]
    assert h.assign(NOW + timedelta(days=30), uid, "b" * 32)
    expired = NOW + timedelta(days=30, microseconds=1)
    with pytest.raises(LookupError):
        h.assign(expired, uid, None)
    h.put(expired, expired, 120, 120, 0, key=(100, 0, 7))
    assert len(h.rows) == 1 and h.rows[0].person_ref is None and h.rows[0].uid != uid


def test_invalid_or_duplicate_uid_never_targets_an_arbitrary_row():
    h = SessionHistory()
    for offset in range(2):
        h.put(NOW, NOW - timedelta(minutes=offset), 40, 120, 5)
    raw = h.dump()
    for uid in ["1" * 32, "invalid", None, [], False]:
        restored = SessionHistory()
        restored.restore([dict(row, session_uid=uid, person_ref="a" * 32) for row in raw], NOW)
        assert len({r.uid for r in restored.rows}) == 2
        assert all(r.person_ref is None and r.uid != uid for r in restored.rows)


def test_same_session_on_different_brush_and_missing_clock():
    async def exercise():
        async with _brush() as h:
            await h.c.async_load_session_records()
            first, second = await _two_sessions(h)
            first_uid = h.c.history.rows[0].uid
            h.c.assign_session(first_uid, "a" * 32)
            foreign = SessionHistory()
            foreign.put(h.clock.utcnow(), first, 139, 120, None)
            with pytest.raises(LookupError):
                foreign.assign(h.clock.utcnow(), first_uid, "b" * 32)
            await _recover(h, _record(second, 140), "missing")
            assert [(r.start, r.person_ref) for r in h.c.history.rows] == [
                (first, "a" * 32), (second, None)]
    asyncio.run(exercise())


def test_actions_storage_permissions_and_legacy_migration(tmp_path):
    async def exercise():
        hass = await _home(tmp_path)
        await async_setup(hass, {})
        registry = er.async_get(hass)
        brush, other = handle(hass), handle(hass, address=OTHER_ADDRESS)
        hass.data[DOMAIN] = {"brush": brush, "other": other}

        def sensor(device, key, eid="brush"):
            entry = SimpleNamespace(entry_id=eid, disabled_by=None, pref_disable_new_entities=False)
            with patch.object(hass.config_entries, "async_get_entry", return_value=entry):
                return registry.async_get_or_create("sensor", DOMAIN, f"{device.address}-{key}",
                    config_entry=entry, suggested_object_id=f"{eid}_{key}").entity_id

        entity = sensor(brush, "battery")
        latest = sensor(brush, "last_session")
        charger = sensor(brush, "iosense-state")
        other_sensor = sensor(other, "battery", "other")
        for name in ("alex", "sam"):
            registry.async_get_or_create("person", "person", name, suggested_object_id=name)
        hass.states.async_set("person.alex", "unknown")
        hass.states.async_set("person.sam", "home")
        now = dt_util.utcnow()
        row = dict(started_at=(now - timedelta(hours=1)).isoformat(), duration=90,
                   routine_length=120, pressure_seconds=None)
        await brush._store.async_save({"session_history": [row]})
        await brush.async_load_session_records()
        await other.async_load_session_records()
        other.history.put(now, now - timedelta(hours=1), 90, 120, None)

        async def get(context=None, **data):
            answer = await hass.services.async_call(DOMAIN, "get_sessions",
                {"entity_id": entity, **data}, blocking=True, return_response=True, context=context)
            return answer["sessions"][0]

        uid = (await get())["session_uid"]
        assert await get() == dict(row, session_uid=uid)

        async def assign(person, target=entity, context=None, **data):
            await hass.services.async_call(DOMAIN, "assign_session",
                {"entity_id": target, "session_uid": uid, "person": person, **data},
                context=context, blocking=True)

        for bad_id in ("", "0" * 31, "f" * 32 + "\n", 123, None, ["a" * 32]):
            with pytest.raises(vol.Invalid):
                await assign("person.alex", session_uid=bad_id)
        with pytest.raises(ServiceValidationError):
            await assign("person.alex", session_uid="0" * 32)
        assert brush.history.rows[0].person_ref is None
        for target in [other_sensor, charger, "sensor.missing"]:
            with pytest.raises(ServiceValidationError):
                await assign("person.alex", target)
        for person in ["person.missing", "light.test", "person.", "all"]:
            with pytest.raises((ServiceValidationError, vol.Invalid)):
                await assign(person)

        stamp = brush.history.updated_at
        await assign("person.alex")
        assert brush.history.updated_at > stamp
        stamp = brush.history.updated_at
        await assign("person.alex")
        assert brush.history.updated_at == stamp
        assert await get() == dict(row, session_uid=uid, person="person.alex")

        await brush.async_stop()
        replacement = handle(hass)
        await replacement.async_load_session_records()
        hass.data[DOMAIN]["brush"] = replacement
        assert await get() == dict(row, session_uid=uid, person="person.alex")

        user = Mock()
        context = Context(user_id="limited")
        auth = SimpleNamespace(async_get_user=AsyncMock(return_value=user))
        with patch.object(hass, "auth", auth, create=True):
            auth.async_get_user.return_value = None
            with pytest.raises(Unauthorized):
                await assign("person.sam", context=context)
            auth.async_get_user.return_value = user
            user.permissions.check_entity.side_effect = lambda name, policy: (
                policy == POLICY_READ and name in (entity, latest))
            assert await get(context) == dict(row, session_uid=uid)
            with pytest.raises(Unauthorized):
                await assign("", context=context)
            user.permissions.check_entity.side_effect = lambda name, policy: name != latest
            with pytest.raises(Unauthorized):
                await assign(None, context=context)
            user.permissions.check_entity.side_effect = lambda name, policy: name != "person.sam"
            with pytest.raises(ServiceValidationError):
                await assign("person.sam", context=context)
            user.permissions.check_entity.side_effect = lambda name, policy: (
                name in (latest, entity) or (name == "person.sam" and policy == POLICY_READ)
            )
            await assign("person.sam", context=context)
        assert (await get())["person"] == "person.sam"

        stamp = replacement.history.updated_at
        registry.async_update_entity("person.alex", new_entity_id="person.alexander")
        await hass.async_block_till_done()
        assert replacement.history.updated_at == stamp
        registry.async_update_entity("person.sam", new_entity_id="person.samantha")
        await hass.async_block_till_done()
        assert replacement.history.updated_at > stamp
        stamp = replacement.history.updated_at
        assert (await get())["person"] == "person.samantha"
        registry.async_update_entity("person.samantha", disabled_by=er.RegistryEntryDisabler.USER)
        await hass.async_block_till_done()
        assert replacement.history.updated_at > stamp
        assert await get() == dict(row, session_uid=uid)
        registry.async_update_entity("person.samantha", disabled_by=None)
        await hass.async_block_till_done()
        assert (await get())["person"] == "person.samantha"
        stamp = replacement.history.updated_at
        registry.async_remove("person.samantha")
        await hass.async_block_till_done()
        assert replacement.history.updated_at > stamp
        assert replacement.history.rows[0].person_ref is None
        registry.async_get_or_create("person", "person", "someone_else",
                                     suggested_object_id="samantha")
        assert await get() == dict(row, session_uid=uid)
        await assign("person.alexander")
        await assign("")
        assert await get() == dict(row, session_uid=uid)
        await assign("person.alexander")
        await hass.services.async_call(
            DOMAIN, "assign_session", {"entity_id": entity, "session_uid": uid}, blocking=True,
        )
        assert await get() == dict(row, session_uid=uid)
        await assign("person.alexander")
        await assign(None)
        assert await get() == dict(row, session_uid=uid)
        await replacement.async_stop()
        with pytest.raises(ServiceValidationError):
            await assign("person.alexander")
        await other.async_stop()
    asyncio.run(exercise())


@pytest.mark.parametrize("retained", [False, True])
def test_assignment_survives_late_continuation(retained):
    async def exercise():
        async with _brush() as h:
            await h.c.async_load_session_records()
            start = await _complete(h, duration=120)
            [row] = h.c.history.rows
            h.c.assign_session(row.uid, "a" * 32)
            if retained:
                start -= timedelta(seconds=2)
                await _recover(h, _record(start, 120))
                assert h.c.history.rows[0].key is not None
            await h._feed(8, 120)
            await h._advance(1)
            await h._feed(3, 121)
            await h._advance(8)
            await h._feed(9, 129)
            await h._advance(20)
            [extended] = h.c.history.rows
            assert extended.start == start
            assert extended.duration == 129
            assert (extended.uid, extended.person_ref) == (row.uid, "a" * 32)
            assert h.c.data["sessions_today"] == 1
    asyncio.run(exercise())


def test_history_sensor_refreshes_only_on_changes_and_keeps_people_private(tmp_path):
    from custom_components.oralb_live.sensor import SessionHistorySensor
    from tests.test_sensor_restart import _register, _state

    async def exercise():
        hass = await _home(tmp_path)
        brush = handle(hass)
        await brush.async_load_session_records()
        sensor = SessionHistorySensor(brush)
        await _register(sensor, brush, "session_history")
        now = dt_util.utcnow()
        brush.history.put(now, now - timedelta(minutes=3), 120, 120, 0)
        [row] = brush.history.rows
        before = _state(sensor)
        brush.assign_session(row.uid, "a" * 32)
        after = _state(sensor)
        assert before.state == after.state == "1"
        assert before.attributes["updated_at"] != after.attributes["updated_at"]
        assert "person" not in after.attributes and "person_ref" not in after.attributes
        brush.assign_session(row.uid, "a" * 32)
        assert _state(sensor).attributes == after.attributes
        brush.assign_session(row.uid, None)
        assert _state(sensor).attributes["updated_at"] != after.attributes["updated_at"]
        await sensor.async_remove()
        await brush.async_stop()
    asyncio.run(exercise())


def test_migration_saves_unassigned_uids_without_another_brushing(tmp_path):
    async def exercise():
        hass = await _home(tmp_path)
        brush = handle(hass)
        start = dt_util.utcnow() - timedelta(minutes=5)
        await brush._store.async_save({
            "session_history": [{"started_at": start.isoformat(), "duration": 120}],
        })
        await brush.async_load_session_records()
        [row] = brush.history.rows
        assert brush._history_dirty
        await brush.async_stop()
        replacement = handle(hass)
        await replacement.async_load_session_records()
        assert replacement.history.rows == [row]
        assert not replacement._history_dirty
        await replacement.async_stop()
    asyncio.run(exercise())


def test_bad_person_reference_cannot_resolve_to_an_entity_name():
    history = SessionHistory()
    history.put(NOW, NOW, 20, 120, None)
    [row] = history.dump()
    restored = SessionHistory()
    restored.restore([dict(row, person_ref="person.alex")], NOW)
    assert restored.rows == history.rows
    resolver = Mock()
    assert "person" not in restored.sessions(NOW, None, None, resolver)[0]
    resolver.assert_not_called()
