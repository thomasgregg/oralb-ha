"""Issue #63 regression contracts for retained brush sensor data."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntries
from homeassistant.const import (
    ATTR_ASSUMED_STATE,
    ATTR_UNIT_OF_MEASUREMENT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry, entity, entity_registry, restore_state
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity_platform import EntityPlatform

from custom_components.oralb_live import const, coordinator, sensor


ADDRESS = "AA:BB:CC:DD:EE:01"
OTHER_ADDRESS = "AA:BB:CC:DD:EE:02"
DESCRIPTIONS = {description.key: description for description in sensor.SENSORS}


async def _home(config_dir):
    hass = HomeAssistant(str(config_dir))
    # The entity registry waits for config entries during Core startup.
    hass.config_entries = ConfigEntries(hass, {})
    await hass.config_entries.async_initialize()
    entity.async_setup(hass)
    # Newer HA initializes the registry before loading it from storage.
    if setup := getattr(device_registry, "async_setup", None):
        setup(hass)
    await device_registry.async_load(hass)
    await entity_registry.async_load(hass)
    await restore_state.async_load(hass)
    return hass


def _brush(hass, mode=const.CONNECTION_MODE_CHARGER, address=ADDRESS):
    return coordinator.OralBLiveCoordinator(hass, address, "Test brush", mode)


async def _register(entity, brush, key, *, display_unit=None):
    platform = EntityPlatform(
        hass=brush.hass,
        logger=logging.getLogger(__name__),
        domain="sensor",
        platform_name=const.DOMAIN,
        platform=None,
        scan_interval=timedelta(seconds=30),
        entity_namespace=None,
    )
    entity.add_to_platform_start(brush.hass, platform, parallel_updates=None)
    entity.entity_id = f"sensor.brush_{brush.address[-2:]}_{key}"
    if display_unit is not None:
        entity._sensor_option_unit_of_measurement = display_unit
    await entity.add_to_platform_finish()


async def _add(brush, key, *, display_unit=None):
    entity = sensor.OralBLiveSensor(brush, DESCRIPTIONS[key])
    await _register(entity, brush, key, display_unit=display_unit)
    return entity


async def _previous_run(config_dir, key, value, unit=None, **attributes):
    """Use HA's real storage with the legacy RestoreEntity display-state format."""
    hass = await _home(config_dir)
    entity = restore_state.RestoreEntity()
    await _register(entity, _brush(hass), key)
    if unit is not None:
        attributes[ATTR_UNIT_OF_MEASUREMENT] = unit
    hass.states.async_set(entity.entity_id, value, attributes)
    await restore_state.RestoreStateData.async_save_persistent_states(hass)


async def _update(brush):
    # Other coordinator tests can replace the module's dispatcher directly.
    with patch.object(coordinator, "async_dispatcher_send", async_dispatcher_send):
        brush._push()
    await brush.hass.async_block_till_done()


def _state(entity):
    state = entity.hass.states.get(entity.entity_id)
    assert state is not None
    return state


def _assert_assumed(entity, native_value):
    assert entity.native_value == native_value
    assert _state(entity).state not in (STATE_UNAVAILABLE, STATE_UNKNOWN)
    assert _state(entity).attributes.get(ATTR_ASSUMED_STATE) is True


@pytest.mark.parametrize("mode", (const.CONNECTION_MODE_CHARGER, const.CONNECTION_MODE_LIVE))
def test_sleeping_brush_restores_battery_estimate_after_restart(tmp_path, mode):
    async def exercise():
        hass = await _home(tmp_path)
        previous = _brush(hass, mode)
        other = _brush(hass, mode, OTHER_ADDRESS)
        previous._apply_battery_status(b"\x3b" + (4333).to_bytes(2, "little"))
        other._apply_battery_status(b"\x2c" + (1800).to_bytes(2, "little"))
        old = await _add(previous, "battery_time_remaining", display_unit=UnitOfTime.HOURS)
        await _add(other, "battery_time_remaining", display_unit=UnitOfTime.MINUTES)
        # Older HA rounds the converted display value. Native storage must
        # retain exactly 4333 seconds even if that value cannot round-trip.
        assert float(_state(old).state) == pytest.approx(4333 / 3600, abs=0.001)
        await restore_state.RestoreStateData.async_save_persistent_states(hass)

        restarted = await _home(tmp_path)
        sleeping = _brush(restarted, mode)
        other_sleeping = _brush(restarted, mode, OTHER_ADDRESS)
        estimate = await _add(sleeping, "battery_time_remaining", display_unit=UnitOfTime.MINUTES)
        other_estimate = await _add(other_sleeping, "battery_time_remaining")

        assert not sleeping.available
        _assert_assumed(estimate, 4333)
        assert estimate.native_unit_of_measurement == UnitOfTime.SECONDS
        assert _state(estimate).attributes[ATTR_UNIT_OF_MEASUREMENT] == UnitOfTime.MINUTES
        assert float(_state(estimate).state) == pytest.approx(4333 / 60, abs=0.05)
        _assert_assumed(other_estimate, 1800)

        # A second restart while still asleep must preserve the native sample.
        await restore_state.RestoreStateData.async_save_persistent_states(restarted)
        sleeping_again = _brush(await _home(tmp_path), mode)
        _assert_assumed(await _add(sleeping_again, "battery_time_remaining"), 4333)

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("stored", "unit", "seconds"),
    (
        ("1.20361111111111", "h", 4333),
        ("2.5", "min", 150),
        ("72", "s", 72),
        ("0", "s", 0),
        ("65534", "s", 65534),
    ),
)
def test_upgrade_restores_legacy_battery_estimate_in_its_original_unit(
    tmp_path, stored, unit, seconds,
):
    async def exercise():
        await _previous_run(tmp_path, "battery_time_remaining", stored, unit)
        brush = _brush(await _home(tmp_path))
        estimate = await _add(brush, "battery_time_remaining")
        _assert_assumed(estimate, seconds)
        assert type(estimate.native_value) is int

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("stored", "unit"),
    (
        (STATE_UNKNOWN, "s"),
        (STATE_UNAVAILABLE, "s"),
        ("", "s"),
        ("bad", "s"),
        ("NaN", "s"),
        ("inf", "s"),
        ("-1", "s"),
        ("65535", "s"),  # FF05 unavailable sentinel
        ("65536", "s"),
        ("1.2", "bogus"),
        ("1.2", None),
    ),
)
def test_invalid_legacy_estimate_does_not_create_a_reading(tmp_path, stored, unit):
    async def exercise():
        await _previous_run(tmp_path, "battery_time_remaining", stored, unit)
        estimate = await _add(_brush(await _home(tmp_path)), "battery_time_remaining")
        assert estimate.native_value is None
        assert _state(estimate).state == STATE_UNAVAILABLE
        assert ATTR_ASSUMED_STATE not in _state(estimate).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize("fresh_seconds", (0, 4333), ids=("zero", "same-value"))
def test_unrelated_availability_and_percent_only_update_leave_estimate_assumed(
    tmp_path, fresh_seconds,
):
    async def exercise():
        await _previous_run(tmp_path, "battery_time_remaining", "4333", "s")
        brush = _brush(await _home(tmp_path))
        estimate = await _add(brush, "battery_time_remaining")
        battery = await _add(brush, "battery")
        _assert_assumed(estimate, 4333)

        brush.charger = SimpleNamespace(available=True, address=OTHER_ADDRESS, data={})
        await brush._async_apply_charger_passthrough("FF02", bytes((0x31, 8, 36)))
        brush._apply_battery_status(b"\x17", const.DATA_SOURCE_CHARGER)
        await _update(brush)
        assert brush.available
        assert battery.native_value == 23
        _assert_assumed(estimate, 4333)

        brush._apply_battery_status(
            b"\x17" + fresh_seconds.to_bytes(2, "little"), const.DATA_SOURCE_CHARGER
        )
        await _update(brush)
        assert estimate.native_value == fresh_seconds
        assert _state(estimate).state == str(fresh_seconds)
        assert ATTR_ASSUMED_STATE not in _state(estimate).attributes

    asyncio.run(exercise())


def test_unsupported_estimate_is_unknown_when_source_is_reachable(tmp_path):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        estimate = await _add(brush, "battery_time_remaining")
        assert _state(estimate).state == STATE_UNAVAILABLE

        brush._direct_available = True
        brush._apply_battery_status(b"\x17")
        await _update(brush)
        assert _state(estimate).state == STATE_UNKNOWN
        assert ATTR_ASSUMED_STATE not in _state(estimate).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize(("protocol", "sentinel"), ((7, b"\xff\xff"), (6, b"\x00\x00")))
def test_fresh_no_estimate_clears_value_and_survives_another_restart(tmp_path, protocol, sentinel):
    async def exercise():
        await _previous_run(tmp_path, "battery_time_remaining", "4333", "s")
        brush = _brush(await _home(tmp_path))
        estimate = await _add(brush, "battery_time_remaining")
        brush.data["protocol_version"] = protocol
        brush._direct_available = True
        brush._apply_battery_status(b"\x17" + (1500).to_bytes(2, "little"))
        await _update(brush)
        assert estimate.native_value == 1500

        brush._apply_battery_status(b"\x17" + sentinel)
        await _update(brush)
        assert estimate.native_value is None
        assert _state(estimate).state == STATE_UNKNOWN
        assert ATTR_ASSUMED_STATE not in _state(estimate).attributes
        await restore_state.RestoreStateData.async_save_persistent_states(brush.hass)

        restarted = await _add(_brush(await _home(tmp_path)), "battery_time_remaining")
        assert _state(restarted).state == STATE_UNAVAILABLE
        assert restarted.native_value is None

    asyncio.run(exercise())


@pytest.mark.parametrize(("protocol", "expected"), ((6, None), (8, 0)))
def test_startup_battery_zero_uses_protocol_from_device_identity(tmp_path, protocol, expected):
    async def exercise():
        await _previous_run(tmp_path, "battery_time_remaining", "4333", "s")
        brush = _brush(await _home(tmp_path), const.CONNECTION_MODE_LIVE)
        estimate = await _add(brush, "battery_time_remaining")
        assert brush.data["protocol_version"] is None
        client = brush._client = SimpleNamespace(is_connected=True)
        replies = {
            const.CHAR_STATUS_BLOB: b"\x17\x00\x00",
            const.CHAR_MODEL_ID: bytes((0x31, protocol, 36)),
        }
        with patch.object(
            brush, "_async_sync_read", AsyncMock(side_effect=lambda _, uuid, __: replies.get(uuid))
        ):
            await brush._async_initial_reads(client)
        brush._direct_available = True
        await _update(brush)

        assert brush.data["battery"] == 23
        assert estimate.native_value == expected
        assert _state(estimate).state == (STATE_UNKNOWN if expected is None else str(expected))
        assert ATTR_ASSUMED_STATE not in _state(estimate).attributes

    asyncio.run(exercise())


def test_fresh_runtime_supersedes_pending_zero_before_protocol_is_known(tmp_path):
    async def exercise():
        await _previous_run(tmp_path, "battery_time_remaining", "4333", "s")
        brush = _brush(await _home(tmp_path))
        brush.charger = SimpleNamespace(available=True, address=OTHER_ADDRESS, data={})
        estimate = await _add(brush, "battery_time_remaining")

        with patch.object(coordinator, "async_dispatcher_send", async_dispatcher_send):
            await brush._async_apply_charger_passthrough("FF05", b"\x17\x00\x00")
            await brush.hass.async_block_till_done()
            assert brush.data["battery"] == 23
            _assert_assumed(estimate, 4333)

            await brush._async_apply_charger_passthrough(
                "FF05", b"\x17" + (1500).to_bytes(2, "little")
            )
            await brush._async_apply_charger_passthrough("FF02", bytes((0x31, 6, 36)))
            await brush.hass.async_block_till_done()

        assert estimate.native_value == 1500
        assert ATTR_ASSUMED_STATE not in _state(estimate).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("key", "prior", "unit", "characteristic", "payload"),
    (
        ("battery_time_remaining", "4333", "s", "FF05", b"\x17\xff\xff"),
        ("target_duration", "120", "s", "FF26", bytes(4)),
        ("number_of_sectors", "4", None, "FF26", bytes(4)),
    ),
)
def test_charger_clear_before_entity_setup_wins_over_saved_value(
    tmp_path, key, prior, unit, characteristic, payload,
):
    async def exercise():
        await _previous_run(tmp_path, key, prior, unit)
        brush = _brush(await _home(tmp_path))
        brush.charger = SimpleNamespace(available=True, address=OTHER_ADDRESS, data={})
        await brush._async_apply_charger_passthrough(characteristic, payload)

        entity = await _add(brush, key)
        assert entity.native_value is None
        assert _state(entity).state == STATE_UNKNOWN
        assert ATTR_ASSUMED_STATE not in _state(entity).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize("seconds", (1500, None), ids=("fresh-estimate", "explicit-clear"))
def test_fresh_value_or_explicit_clear_wins_during_restore(tmp_path, seconds):
    async def exercise():
        await _previous_run(tmp_path, "battery_time_remaining", "4333", "s")
        brush = _brush(await _home(tmp_path))
        get_last_state = restore_state.RestoreEntity.async_get_last_state
        field = (0xFFFF if seconds is None else seconds).to_bytes(2, "little")

        async def load_snapshot(entity):
            previous = await get_last_state(entity)
            brush._direct_available = True
            brush._apply_battery_status(b"\x17" + field)
            await _update(brush)
            return previous

        # Interleave a real FF05 decode with HA's legacy-state lookup.
        with patch.object(restore_state.RestoreEntity, "async_get_last_state", load_snapshot):
            estimate = await _add(brush, "battery_time_remaining")
        assert estimate.native_value == seconds
        assert _state(estimate).state == (STATE_UNKNOWN if seconds is None else str(seconds))
        assert ATTR_ASSUMED_STATE not in _state(estimate).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize("fresh_before_add", (False, True))
def test_cached_pacer_count_cannot_override_a_live_advertisement(tmp_path, fresh_before_add):
    async def exercise():
        await _previous_run(tmp_path, "number_of_sectors", "4", sector_times_seconds=[30] * 4)
        brush = _brush(await _home(tmp_path))

        async def running_sample():
            brush._advertisement_available = True
            brush.data["state_raw"] = const.RUNNING_STATE
            brush._apply_sector(1, 6)
            await _update(brush)

        if fresh_before_add:
            await running_sample()
        count = await _add(brush, "number_of_sectors")
        if not fresh_before_add:
            _assert_assumed(count, 4)
            assert brush.data["number_of_sectors"] is None
            assert brush.data["sector_times"] is None
            await running_sample()
        assert brush.data["number_of_sectors"] == 6
        assert count.native_value == 6
        assert ATTR_ASSUMED_STATE not in _state(count).attributes

    asyncio.run(exercise())


def test_pacer_schedule_restore_replaces_and_clears_with_ff26(tmp_path):
    async def exercise():
        await _previous_run(tmp_path, "target_duration", "2", "min", sector_times_seconds=[30] * 4)
        brush = _brush(await _home(tmp_path))
        target = await _add(brush, "target_duration")
        count = await _add(brush, "number_of_sectors")
        _assert_assumed(target, 120)
        assert _state(target).attributes["sector_times_seconds"] == [30] * 4
        assert _state(target).attributes["target_duration_seconds"] == 120
        assert brush.data["target_duration"] is None
        assert brush.data["sector_times"] is None
        assert count.native_value is None

        brush._direct_available = True
        brush._apply_pacer(bytes([40] * 6))
        await _update(brush)
        assert target.native_value == 240
        assert count.native_value == 6
        assert _state(target).attributes["sector_times_seconds"] == [40] * 6
        assert ATTR_ASSUMED_STATE not in _state(target).attributes

        brush._apply_pacer(bytes(6))
        await _update(brush)
        for entity in (target, count):
            assert entity.native_value is None
            assert _state(entity).state == STATE_UNKNOWN
            assert _state(entity).attributes.get("sector_times_seconds") is None

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("state_raw", "replayed", "expected_target"),
    ((3, False, None), (3, True, 120), (8, False, 120)),
    ids=("live-running", "cached-running", "quiet-menu"),
)
def test_only_fresh_running_advertisement_invalidates_restored_schedule(
    tmp_path, state_raw, replayed, expected_target,
):
    async def exercise():
        await _previous_run(
            tmp_path, "target_duration", "2", "min", sector_times_seconds=[30] * 4
        )
        brush = _brush(await _home(tmp_path))
        frame = SimpleNamespace(
            manufacturer_data={
                const.ORALB_MANUFACTURER_ID: bytes((7, 0x31, 36, state_raw, 0, 0, 5, 0, 1, 0, 6)),
            },
            rssi=-60,
        )
        if replayed:
            # The Bluetooth manager replays cached packets synchronously at registration.
            brush._registering_bluetooth = True
            brush._async_advertisement(frame, coordinator.BluetoothChange.ADVERTISEMENT)
            brush._registering_bluetooth = False

        target = await _add(brush, "target_duration")
        if not replayed:
            _assert_assumed(target, 120)
            with patch.object(coordinator, "async_dispatcher_send", async_dispatcher_send):
                brush._async_advertisement(frame, coordinator.BluetoothChange.ADVERTISEMENT)
            await brush.hass.async_block_till_done()

        assert brush.data["number_of_sectors"] == 6
        if expected_target is None:
            assert target.native_value is None
            assert _state(target).state == STATE_UNKNOWN
            assert _state(target).attributes.get("sector_times_seconds") is None
        else:
            _assert_assumed(target, expected_target)
        if replayed:
            assert not brush._session_active

    asyncio.run(exercise())


def test_retained_mode_never_becomes_a_new_session_mode(tmp_path):
    async def exercise():
        await _previous_run(tmp_path, "mode", "sensitive", mode_raw=1)
        brush = _brush(await _home(tmp_path))
        mode = await _add(brush, "mode")
        _assert_assumed(mode, "sensitive")
        assert _state(mode).attributes["mode_raw"] == 1
        assert brush.data["mode"] is None
        assert brush.data["mode_raw"] is None

        brush._direct_available = True
        brush._apply_mode(2)
        await _update(brush)
        assert mode.native_value == const.MODES[2]
        assert _state(mode).attributes["mode_raw"] == 2
        assert ATTR_ASSUMED_STATE not in _state(mode).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize("mode_raw", (7, 8, 9), ids=("off", "settings", "alternate-off"))
def test_saved_non_brushing_mode_does_not_restore_as_selected_mode(tmp_path, mode_raw):
    async def exercise():
        await _previous_run(tmp_path, "mode", const.MODES[mode_raw], mode_raw=mode_raw)
        brush = _brush(await _home(tmp_path))
        entity = await _add(brush, "mode")
        assert entity.native_value is None
        assert _state(entity).state == STATE_UNAVAILABLE
        assert ATTR_ASSUMED_STATE not in _state(entity).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("key", "old_value", "unit"),
    (
        ("toothbrush_state", "running", None),
        ("time", "45", "s"),
        ("sector", "sector_2", None),
        ("sector_timer", "6", "s"),
        ("pressure", "high", None),
        ("motor_angle_raw", "10", None),
        ("motor_target_raw", "120", None),
        ("smiley", "special_6", None),
        ("battery_voltage", "3.9", "V"),
        ("battery_current", "-12", "mA"),
        ("battery_temperature", "31", "°C"),
    ),
)
def test_restart_does_not_publish_stale_live_values(tmp_path, key, old_value, unit):
    async def exercise():
        await _previous_run(tmp_path, key, old_value, unit)
        brush = _brush(await _home(tmp_path))
        entity = await _add(brush, key)
        assert entity.native_value is None
        assert _state(entity).state == STATE_UNAVAILABLE
        assert ATTR_ASSUMED_STATE not in _state(entity).attributes

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("key", "stored", "unit", "expected"),
    (
        ("last_session_duration", "2.5", "min", 150),
        ("refill_days", "72", "h", 3),
        ("refill_brushing_time", "90", "min", 1.5),
        ("refill_brushing_time", "5400", "s", 1.5),
    ),
)
def test_existing_restored_durations_keep_their_native_units(tmp_path, key, stored, unit, expected):
    async def exercise():
        await _previous_run(tmp_path, key, stored, unit)
        entity = await _add(_brush(await _home(tmp_path)), key)
        _assert_assumed(entity, expected)

    asyncio.run(exercise())


@pytest.mark.parametrize("mode", (const.CONNECTION_MODE_LIVE, const.CONNECTION_MODE_CHARGER))
@pytest.mark.parametrize("seed", ("cached advertisement", "earlier FF09"))
def test_ff09_updates_restored_count_and_rejects_conflicting_schedule(tmp_path, mode, seed):
    async def exercise():
        old = _brush(await _home(tmp_path), mode)
        old._apply_pacer(bytes([30] * 4))
        await _add(old, "number_of_sectors")
        await _add(old, "target_duration")
        await restore_state.RestoreStateData.async_save_persistent_states(old.hass)

        brush = _brush(await _home(tmp_path), mode)
        count = await _add(brush, "number_of_sectors")
        target = await _add(brush, "target_duration")
        _assert_assumed(count, 4)
        _assert_assumed(target, 120)
        brush.data["state_raw"] = const.RUNNING_STATE
        brush._direct_available = True

        async def sample(raw, total):
            payload = bytearray((raw, 0, total))
            if mode == const.CONNECTION_MODE_LIVE:
                brush._on_notify(SimpleNamespace(uuid=const.CHAR_SECTOR), payload)
            else:
                await brush._async_apply_charger_passthrough("FF09", payload)
            await _update(brush)

        if seed == "cached advertisement":
            brush._apply_sector(1, 4, track_session=False)
        else:
            await sample(0, 4)
            assert ATTR_ASSUMED_STATE not in _state(count).attributes
            _assert_assumed(target, 120)

        await sample(4, 2)
        assert brush.data["number_of_sectors"] == 4
        _assert_assumed(target, 120)

        await sample(4, 6)
        assert brush.data["sector"] == "sector_5"
        assert count.native_value == 6
        assert ATTR_ASSUMED_STATE not in _state(count).attributes
        assert _state(target).state == STATE_UNKNOWN

    asyncio.run(exercise())


def test_mode_metadata_refreshes_and_last_brushing_mode_survives_off(tmp_path):
    async def exercise():
        await _previous_run(
            tmp_path, "mode", "sensitive", mode_raw=1, available_modes_raw=[1, 2]
        )
        brush = _brush(await _home(tmp_path))
        mode = await _add(brush, "mode")
        brush._apply_available_modes(bytes((3, 4)))
        await _update(brush)
        _assert_assumed(mode, "sensitive")
        assert _state(mode).attributes["available_modes_raw"] == [3, 4]
        brush._apply_mode(3)
        await _update(brush)
        brush._apply_mode(7)
        await _update(brush)
        assert mode.native_value == "off"
        await restore_state.RestoreStateData.async_save_persistent_states(brush.hass)

        restored = await _add(_brush(await _home(tmp_path)), "mode")
        _assert_assumed(restored, const.MODES[3])
        assert _state(restored).attributes["mode_raw"] == 3
        assert _state(restored).attributes["available_modes_raw"] == [3, 4]

    asyncio.run(exercise())


@pytest.mark.parametrize(
    ("key", "stored", "unit", "payload", "updated"),
    (
        ("battery", "40", "%", ("FF05", "28"), 40),
        ("ring_color", "#010203", None, ("FF2B", "01 02 03 00"), "#010203"),
        ("refill_days", "30", "d", ("FF2D", "01 ff ff 20 1c"), None),
        ("refill_brushing_time", "2", "h", ("FF2D", "01 1e 00 ff ff"), None),
    ),
)
def test_unrelated_data_leaves_retained_reading_assumed(tmp_path, key, stored, unit, payload, updated):
    async def exercise():
        await _previous_run(tmp_path, key, stored, unit)
        brush = _brush(await _home(tmp_path))
        reading = await _add(brush, key)
        old_reading = reading.native_value
        brush._direct_available = True
        brush._apply_mode(3)
        await _update(brush)
        _assert_assumed(reading, old_reading)

        characteristic, hex_payload = payload
        await brush._async_apply_charger_passthrough(characteristic, bytes.fromhex(hex_payload))
        await _update(brush)
        assert reading.native_value == updated
        assert ATTR_ASSUMED_STATE not in _state(reading).attributes
        if updated is None:
            assert _state(reading).state == STATE_UNKNOWN
            restarted = _brush(await _home(tmp_path))
            await restarted._async_apply_charger_passthrough(
                characteristic, bytes.fromhex(hex_payload)
            )
            reading = await _add(restarted, key)
            assert reading.native_value is None

    asyncio.run(exercise())


@pytest.mark.parametrize(("attributes", "expected"), [
    ({}, None),
    ({"high_pressure_seconds": None}, None),
    ({"high_pressure_seconds": 0}, 0),
    ({"high_pressure_seconds": 15.5}, 15.5),
    ({"pressure_seconds": None}, None),
    ({"pressure_seconds": 0}, 0),
    ({"pressure_seconds": 15.5}, 15.5),
    ({"high_pressure_seconds": 0, "pressure_seconds": 15.5}, 0),
    ({"high_pressure_seconds": None, "pressure_seconds": 15.5}, None),
    ({"high_pressure_seconds": 15.5, "pressure_seconds": 0}, 15.5),
])
def test_last_session_restores_high_pressure_and_card_alias(tmp_path, attributes, expected):
    async def exercise():
        await _previous_run(
            tmp_path, "last_session", "2026-12-01T10:00:00+00:00",
            duration_seconds=121, low_pressure_seconds=7.5, **attributes,
        )
        # Check both the upgrade and the next restart with the new state.
        for _ in range(2):
            brush = _brush(await _home(tmp_path))
            summary = await _add(brush, "last_session")
            restored = _state(summary).attributes
            assert restored["high_pressure_seconds"] == expected
            assert restored["pressure_seconds"] == expected
            assert restored["low_pressure_seconds"] == 7.5
            await restore_state.RestoreStateData.async_save_persistent_states(brush.hass)

    asyncio.run(exercise())


@pytest.mark.parametrize("duration_first", (True, False))
def test_timestamped_session_duration_wins_independent_of_restore_order(tmp_path, duration_first):
    async def exercise():
        hass = await _home(tmp_path)
        old_brush = _brush(hass)
        old_duration, old_last_session = restore_state.RestoreEntity(), restore_state.RestoreEntity()
        await _register(old_duration, old_brush, "last_session_duration")
        await _register(old_last_session, old_brush, "last_session")
        hass.states.async_set(
            old_duration.entity_id, 40, {ATTR_UNIT_OF_MEASUREMENT: "s"}
        )
        hass.states.async_set(
            old_last_session.entity_id, "2026-12-02T18:00:00+00:00",
            {"duration_seconds": 125},
        )
        await restore_state.RestoreStateData.async_save_persistent_states(hass)

        brush = _brush(await _home(tmp_path))
        keys = ("last_session_duration", "last_session")
        if not duration_first:
            keys = keys[::-1]
        with patch.object(coordinator, "async_dispatcher_send", async_dispatcher_send):
            entities = {key: await _add(brush, key) for key in keys}
            await brush.hass.async_block_till_done()
        assert _state(entities["last_session"]).attributes["duration_seconds"] == 125
        assert entities["last_session_duration"].native_value == 125

    asyncio.run(exercise())


@pytest.mark.parametrize("transport", ("direct", "charger"))
def test_summary_restores_each_battery_sample_without_populating_live_rows(tmp_path, transport):
    async def exercise():
        await _previous_run(
            tmp_path, "last_session", "2026-12-01T10:00:00+00:00",
            duration_seconds=121, display_face="standard",
        )
        brush = _brush(await _home(tmp_path))
        summary = await _add(brush, "last_session")

        async def sample(wire, when):
            payload = bytearray.fromhex(wire)
            with patch.object(coordinator.dt_util, "utcnow", return_value=when):
                if transport == "direct":
                    brush._on_notify(SimpleNamespace(uuid=const.CHAR_STATUS_BLOB), payload)
                else:
                    await brush._async_apply_charger_passthrough("FF05", payload)
            await _update(brush)

        first = coordinator.dt_util.utcnow()
        second = first + timedelta(seconds=5)
        await sample("50 01 00 a0 0f 00 00 fb", first)
        await sample("51 02 00 04 10 ff ff", second)
        await sample("52 00 00 ff ff ff ff 7f", second + timedelta(seconds=5))
        await sample("53", second + timedelta(seconds=10))
        assert brush.data["battery_current"] is None
        await restore_state.RestoreStateData.async_save_persistent_states(brush.hass)

        sleeping = _brush(await _home(tmp_path))
        restored = await _add(sleeping, "last_session")
        state = _state(restored)
        assert state.state == "2026-12-01T10:00:00+00:00"
        assert state.attributes["duration_seconds"] == 121
        assert state.attributes["display_face"] == "standard"
        expected = (
            ("battery_voltage", 4.1, second),
            ("battery_current", 0, first),
            ("battery_temperature", -5, first),
        )
        for field, value, when in expected:
            assert state.attributes[field] == value
            assert state.attributes[f"{field}_read_at"] == when.isoformat()
            assert _state(summary).attributes[field] == value
            assert _state(await _add(sleeping, field)).state == STATE_UNAVAILABLE
        other = await _add(_brush(sleeping.hass, address=OTHER_ADDRESS), "last_session")
        assert not any(field in _state(other).attributes for field in const.BATTERY_DIAGNOSTICS)

    asyncio.run(exercise())


def test_readings_before_first_session_survive_restart_and_startup_race(tmp_path):
    async def exercise():
        brush = _brush(await _home(tmp_path))
        summary = await _add(brush, "last_session")
        brush._apply_battery_status(bytes.fromhex("ff 00 00 a0 0f fe ff 00"))
        await _update(brush)
        assert _state(summary).state == STATE_UNKNOWN
        first = _state(summary).attributes
        await restore_state.RestoreStateData.async_save_persistent_states(brush.hass)

        restarted = _brush(await _home(tmp_path))
        versions = restarted._battery_field_versions.copy()
        restarted._apply_battery_status(bytes.fromhex("60 00 00 04 10"))
        # The delayed read may contribute only fields untouched while it was pending.
        restarted._apply_battery_status(
            bytes.fromhex("40 00 00 a0 0f fd ff"), read_versions=versions
        )
        result = await _add(restarted, "last_session")
        attributes = _state(result).attributes
        assert _state(result).state == STATE_UNKNOWN
        assert attributes["battery_voltage"] == 4.1
        assert attributes["battery_current"] == -3
        assert attributes["battery_temperature"] == 0
        assert attributes["battery_temperature_read_at"] == first["battery_temperature_read_at"]
        assert restarted.data["battery_temperature"] is None
        await restore_state.RestoreStateData.async_save_persistent_states(restarted.hass)
        again = await _add(_brush(await _home(tmp_path)), "last_session")
        assert _state(again).attributes == attributes

    asyncio.run(exercise())


@pytest.mark.parametrize(("current", "timestamp"), (
    (12, None), (12, "invalid"), (12, "2026-02-31T12:00:00Z"),
    (12, "2026-12-01T12:00:00"), (True, "2026-12-01T12:00:00Z"),
    (-1, "2026-12-01T12:00:00Z"), (32768, "2026-12-01T12:00:00Z"),
))
def test_malformed_summary_field_does_not_hide_valid_history(tmp_path, current, timestamp):
    async def exercise():
        await _previous_run(
            tmp_path, "last_session", "2026-02-31T12:00:00Z",
            battery_current=current, battery_current_read_at=timestamp,
            battery_voltage=4.0, battery_voltage_read_at="2026-12-01T12:00:00Z",
        )
        summary = await _add(_brush(await _home(tmp_path)), "last_session")
        state = _state(summary)
        assert state.state == STATE_UNKNOWN
        assert state.attributes["battery_voltage"] == 4
        assert "battery_current" not in state.attributes
        assert "battery_current_read_at" not in state.attributes

    asyncio.run(exercise())


@pytest.mark.parametrize("with_menu", [True, False])
def test_reload_during_pause_snapshots_stopped_session(tmp_path, with_menu):
    """Use real RestoreEntity removal and registration in the same HA instance."""
    from custom_components.oralb_live import async_unload_entry

    async def exercise():
        hass = await _home(tmp_path)
        c = _brush(hass)
        entry = SimpleNamespace(entry_id="brush")
        hass.data[const.DOMAIN] = {entry.entry_id: c}
        keys = ("last_session", "last_session_duration", "sessions_today")
        entities = [await _add(c, key) for key in keys]
        c._apply_state(3)
        started = c._session_start
        c._track_session_time(60, confirm_session=True)
        c._apply_state(2)
        if with_menu:
            c._apply_state(8)
        assert c._pending_session is not None

        async def remove(*args):
            for item in entities:
                await item.async_remove()
            return True

        with (
            patch.object(coordinator, "async_dispatcher_send", async_dispatcher_send),
            patch.object(ConfigEntries, "async_unload_platforms", side_effect=remove),
        ):
            assert await async_unload_entry(hass, entry)
        replacement = _brush(hass)
        for key in keys:
            await _add(replacement, key)
        # Core serializes timestamp sensor states at whole-second precision.
        assert replacement.data["last_session_start"] == started.replace(microsecond=0)
        assert replacement.data["last_session_duration"] == 60
        assert replacement.data["sessions_today"] == 1

    asyncio.run(exercise())


@pytest.mark.parametrize("mode,initial", [
    (const.CONNECTION_MODE_CHARGER, "waiting"), (const.CONNECTION_MODE_LIVE, "inactive"),
])
def test_sync_status_remains_visible_without_advertisements(tmp_path, mode, initial):
    async def exercise():
        brush = _brush(await _home(tmp_path), mode=mode)
        entity = await _add(brush, "sync_status")
        assert _state(entity).state == initial
        assert not entity.assumed_state
        assert _state(entity).attributes["last_successful_sync"] is None
        if mode == const.CONNECTION_MODE_CHARGER:
            brush.data["sync_status"] = "success"
            brush._stop_timer = {"timer_status": "zero", "timer_seconds": 0}
            await _update(brush)
            assert _state(entity).state == "success"
            assert _state(entity).attributes["timer_seconds"] == 0
            brush._request_battery_refresh()
            await _update(brush)
            assert "timer_seconds" not in _state(entity).attributes
    asyncio.run(exercise())
