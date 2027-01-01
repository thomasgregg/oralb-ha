"""Sensors for Oral-B Live.

Core entities mirror the official oralb integration so existing dashboards
keep working, with additional session, display, battery and brush diagnostics.
"""

from __future__ import annotations

from asyncio import TimerHandle
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorExtraStoredData,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    DEGREE,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, State, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import (
    CONNECTION_BLUETOOTH,
    DeviceInfo,
)
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import DurationConverter

from .availability import resolve_toothbrush_entity_availability
from .const import (
    BATTERY_DIAGNOSTICS,
    DOMAIN,
    MODES,
    SIGNAL_CHARGER_DISCOVERED,
    SIGNAL_CHARGER_UPDATE,
    SIGNAL_UPDATE,
    brush_device_name,
)
from .coordinator import OralBLiveCoordinator
from .history import RETENTION
from .protocol import oscillation_angle_degrees, zero_runtime_unavailable


MODE_ATTRIBUTES = ("mode_raw", "available_modes", "available_modes_raw")
BRUSHING_MODES = frozenset(MODES.values()) - {"off", "settings"}
RETAINED_READINGS = {"battery", "refill_days", "refill_brushing_time_hours", "ring_color"}


def _restore_timestamp(value: Any) -> datetime | None:
    """Accept only a valid timestamp with an explicit time zone."""
    if isinstance(value, str):
        try:
            value = dt_util.parse_datetime(value)
        except ValueError:
            return None
    return value if isinstance(value, datetime) and value.tzinfo is not None else None


@dataclass
class ModeRestoreData(SensorExtraStoredData):
    """Keep the last brushing mode even while the live brush reports Off."""

    mode_attributes: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {**super().as_dict(), "mode_attributes": self.mode_attributes}


@dataclass(frozen=True, kw_only=True)
class OralBSensorDescription(SensorEntityDescription):
    """Describes an Oral-B Live sensor."""

    data_key: str = ""
    restore: bool = False
    restore_snapshot: bool = False


SENSORS: tuple[OralBSensorDescription, ...] = (
    OralBSensorDescription(
        key="toothbrush_state",
        translation_key="toothbrush_state",
        name=None,  # main entity carries the device name
        data_key="state",
    ),
    OralBSensorDescription(
        key="sync_status",
        data_key="sync_status",
        translation_key="sync_status",
        device_class=SensorDeviceClass.ENUM,
        options=["inactive", "waiting", "connecting", "reading", "retrying", "success", "failed"],
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:sync",
    ),
    OralBSensorDescription(
        key="time",
        # Toothbrush Card gives an explicit brushing-time key precedence over
        # the integration's other duration-class diagnostics.
        translation_key="brushing_time",
        name="Time",
        data_key="time",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    OralBSensorDescription(
        key="pressure",
        translation_key="pressure",
        name="Pressure",
        data_key="pressure",
    ),
    OralBSensorDescription(
        key="motor_angle_raw",
        translation_key="motor_angle_raw",
        name="Oscillation angle",
        data_key="motor_angle_raw",
        native_unit_of_measurement=DEGREE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="motor_target_raw",
        translation_key="motor_target_raw",
        name="Drive target (raw)",
        data_key="motor_target_raw",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="mode",
        translation_key="mode",
        name="Mode",
        data_key="mode",
        restore_snapshot=True,
    ),
    OralBSensorDescription(
        key="sector",
        translation_key="sector",
        name="Pacer sector",
        data_key="sector",
    ),
    OralBSensorDescription(
        key="sector_timer",
        translation_key="sector_timer",
        name="Pacer sector timer",
        data_key="sector_timer",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    OralBSensorDescription(
        key="number_of_sectors",
        translation_key="number_of_sectors",
        name="Pacer sector count",
        data_key="number_of_sectors",
        entity_category=EntityCategory.DIAGNOSTIC,
        restore_snapshot=True,
    ),
    OralBSensorDescription(
        key="target_duration",
        # Toothbrush Card discovers a device's routine target through this
        # translation key. The stable entity key/unique ID remains
        # ``target_duration`` for existing installations.
        translation_key="routine_length",
        name="Target duration",
        data_key="target_duration",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        restore_snapshot=True,
    ),
    OralBSensorDescription(
        key="smiley",
        translation_key="smiley",
        name="Smiley",
        data_key="smiley",
    ),
    OralBSensorDescription(
        key="last_session",
        translation_key="last_session",
        name="Last session",
        data_key="last_session_start",
        device_class=SensorDeviceClass.TIMESTAMP,
        restore=True,
    ),
    OralBSensorDescription(
        key="last_session_duration",
        translation_key="last_session_duration",
        name="Last session duration",
        data_key="last_session_duration",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        restore=True,
    ),
    OralBSensorDescription(
        key="sessions_today",
        translation_key="sessions_today",
        name="Sessions today",
        data_key="sessions_today",
        state_class=SensorStateClass.TOTAL,
        restore=True,
    ),
    OralBSensorDescription(
        key="battery",
        translation_key="battery",
        name="Battery",
        data_key="battery",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.BATTERY,
        state_class=SensorStateClass.MEASUREMENT,
        restore=True,
    ),
    OralBSensorDescription(
        key="battery_time_remaining",
        translation_key="battery_time_remaining",
        name="Battery time remaining",
        data_key="battery_time_remaining",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        restore_snapshot=True,
    ),
    OralBSensorDescription(
        key="ring_color",
        translation_key="ring_color",
        name="SmartRing color",
        data_key="ring_color",
        entity_category=EntityCategory.DIAGNOSTIC,
        restore=True,
    ),
    OralBSensorDescription(
        key="battery_voltage",
        translation_key="battery_voltage",
        name="Battery voltage",
        data_key="battery_voltage",
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="battery_current",
        translation_key="battery_current",
        name="Battery current",
        data_key="battery_current",
        native_unit_of_measurement=UnitOfElectricCurrent.MILLIAMPERE,
        device_class=SensorDeviceClass.CURRENT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="battery_temperature",
        translation_key="battery_temperature",
        name="Battery temperature",
        data_key="battery_temperature",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="refill_days",
        translation_key="refill_days",
        name="Brush head remaining",
        data_key="refill_days",
        native_unit_of_measurement=UnitOfTime.DAYS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        restore=True,
    ),
    OralBSensorDescription(
        key="refill_brushing_time",
        translation_key="refill_brushing_time",
        name="Brush head brushing time remaining",
        data_key="refill_brushing_time_hours",
        native_unit_of_measurement=UnitOfTime.HOURS,
        device_class=SensorDeviceClass.DURATION,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        restore=True,
    ),
)


CHARGER_SENSORS: tuple[OralBSensorDescription, ...] = (
    OralBSensorDescription(
        key="charger_state",
        translation_key="charger_state",
        name=None,
        data_key="state",
    ),
    OralBSensorDescription(
        key="charger_session_status",
        translation_key="charger_session_status",
        name="Session status",
        data_key="session_status",
    ),
    OralBSensorDescription(
        key="charger_brush_status",
        translation_key="charger_brush_status",
        name="Brush status",
        data_key="brush_status",
    ),
    OralBSensorDescription(
        key="charger_wifi_status",
        translation_key="charger_wifi_status",
        name="Wi-Fi status",
        data_key="wifi_status",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_cloud_status",
        translation_key="charger_cloud_status",
        name="Cloud connection",
        data_key="cloud_status",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_internet_type",
        translation_key="charger_internet_type",
        name="Internet type",
        data_key="internet_type",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_wifi_rssi",
        translation_key="charger_wifi_rssi",
        name="Wi-Fi signal",
        data_key="wifi_rssi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_clock",
        translation_key="charger_clock",
        name="Displayed time",
        data_key="clock_text",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_clock_brightness",
        translation_key="charger_clock_brightness",
        name="Clock brightness",
        data_key="clock_brightness",
        native_unit_of_measurement=PERCENTAGE,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_clock_mode",
        translation_key="charger_clock_mode",
        name="Clock format",
        data_key="clock_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_date_show_mode",
        translation_key="charger_date_show_mode",
        name="Date display format",
        data_key="date_show_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_timezone",
        translation_key="charger_timezone",
        name="Timezone",
        data_key="timezone",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_night_light_mode",
        translation_key="charger_night_light_mode",
        name="Night-light mode",
        data_key="night_light_mode",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_ring_color",
        translation_key="charger_ring_color",
        name="Ring color",
        data_key="ring_color",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    OralBSensorDescription(
        key="charger_uptime",
        translation_key="charger_uptime",
        name="Uptime",
        data_key="uptime",
        native_unit_of_measurement=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="charger_auto_update",
        translation_key="charger_auto_update",
        name="Automatic updates",
        data_key="auto_update",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="charger_touchpad_status",
        translation_key="charger_touchpad_status",
        name="Touchpad status",
        data_key="touchpad_status",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
    OralBSensorDescription(
        key="charger_brush_connection_policy",
        translation_key="charger_brush_connection_policy",
        name="Brush connection policy",
        data_key="brush_connection_policy",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensors from a config entry."""
    coordinator: OralBLiveCoordinator = hass.data[DOMAIN][entry.entry_id]
    # Remove short-lived experimental/renamed entities from older development
    # builds. They are no longer produced, and leaving them in the registry
    # creates misleading Unknown/Unavailable duplicates on the device page.
    registry = er.async_get(hass)
    for suffix in (
        "mouth_sector",
        "position",
        "position_confidence",
        "position_model_status",
        "pacer_sector",
        "pacer_sector_count",
    ):
        if entity_id := registry.async_get_entity_id(
            "sensor", DOMAIN, f"{coordinator.address}-{suffix}"
        ):
            registry.async_remove(entity_id)
    device_registry = dr.async_get(hass)
    brush_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, coordinator.address)},
        connections={(CONNECTION_BLUETOOTH, coordinator.address)},
        name=brush_device_name(
            coordinator.address,
            coordinator.data.get("model_name"),
        ),
        manufacturer="Oral-B",
        model=coordinator.data.get("model_name"),
        sw_version=coordinator.data.get("firmware_version"),
        hw_version=(
            f"BLE protocol {coordinator.data['protocol_version']}"
            if coordinator.data.get("protocol_version") is not None
            else None
        ),
    )
    async_add_entities(
        [OralBLiveSensor(coordinator, description) for description in SENSORS]
        + [SessionHistorySensor(coordinator)]
    )
    charger_added = False

    @callback
    def _async_add_charger() -> None:
        nonlocal charger_added
        if not coordinator.charger or not coordinator.charger.address:
            return
        # Charger entities follow the brush config entry. A physical charger
        # can move to another brush, so its current MAC is a state attribute.
        charger_device = device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, f"{coordinator.address}-iosense")},
            name=coordinator.charger.name,
            manufacturer="Oral-B",
            model="iO Sense",
            sw_version=coordinator.charger.data.get("firmware"),
            hw_version=(
                str(coordinator.charger.data["hardware_version"])
                if coordinator.charger.data.get("hardware_version") is not None
                else None
            ),
        )
        device_registry.async_update_device(
            charger_device.id,
            via_device_id=brush_device.id,
        )
        if charger_added:
            return
        charger_added = True
        async_add_entities(
            IOSenseSensor(coordinator, description) for description in CHARGER_SENSORS
        )

    _async_add_charger()
    entry.async_on_unload(
        async_dispatcher_connect(
            hass,
            f"{SIGNAL_CHARGER_DISCOVERED}_{coordinator.address}",
            _async_add_charger,
        )
    )


class SessionHistorySensor(SensorEntity):
    """Report only the local history count and a change timestamp."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "session_history"
    _unrecorded_attributes = frozenset({"updated_at"})

    def __init__(self, coordinator: OralBLiveCoordinator) -> None:
        self.coordinator = coordinator
        self._attr_unique_id = f"{coordinator.address}-session_history"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, coordinator.address)})
        self._expiry: TimerHandle | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.coordinator.history.subscribe(self._publish))
        self.async_on_remove(self._cancel_expiry)
        self._expire()

    def _cancel_expiry(self) -> None:
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None

    @callback
    def _expire(self) -> None:
        # A change already notifies the listener.
        if not self.coordinator.prune_history():
            self._publish()

    @callback
    def _publish(self) -> None:
        history = self.coordinator.history
        self._cancel_expiry()
        if history.rows:
            # The lower bound is inclusive. Expire just after it, even
            # while the brush is sleeping, without polling the handle.
            expires = min(row.start for row in history.rows) + RETENTION
            delay = max(0, (expires - dt_util.utcnow()).total_seconds()) + 0.001
            self._expiry = self.hass.loop.call_later(delay, self._expire)
        self._attr_native_value = len(history.rows)
        self._attr_extra_state_attributes = {
            "updated_at": history.updated_at.isoformat() if history.updated_at else None,
        }
        self.async_write_ha_state()


class OralBLiveSensor(RestoreSensor):
    """A single Oral-B Live sensor."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: OralBLiveCoordinator,
        description: OralBSensorDescription,
    ) -> None:
        self.coordinator = coordinator
        self.entity_description: OralBSensorDescription = description
        self._attr_unique_id = f"{coordinator.address}-{description.key}"
        self._attr_native_value = self._native_value(coordinator.data)
        self._restored_snapshot: tuple[Any, dict[str, Any]] | None = None
        self._last_usable_mode: tuple[str, dict[str, Any]] | None = None
        self._retained_reading = False
        self._last_device_identity: tuple[Any, ...] | None = None
        self._attr_device_info = self._device_info(coordinator.data)

    def _native_value(self, data: dict[str, Any]) -> Any:
        """Return the entity value, applying validated wire-unit scaling."""
        value = data.get(self.entity_description.data_key)
        if self.entity_description.key == "motor_angle_raw":
            return oscillation_angle_degrees(value)
        return value

    def _device_info(self, data: dict[str, Any]) -> DeviceInfo:
        """Build current toothbrush registry metadata."""
        return DeviceInfo(
            identifiers={(DOMAIN, self.coordinator.address)},
            connections={(CONNECTION_BLUETOOTH, self.coordinator.address)},
            name=brush_device_name(self.coordinator.address, data.get("model_name")),
            manufacturer="Oral-B",
            model=data.get("model_name"),
            sw_version=data.get("firmware_version"),
            hw_version=(
                f"BLE protocol {data['protocol_version']}"
                if data.get("protocol_version") is not None
                else None
            ),
        )

    async def _async_restored_value(self, last: State) -> Any:
        """Restore a native duration or convert a legacy display state."""
        description = self.entity_description
        if description.device_class is SensorDeviceClass.TIMESTAMP:
            return _restore_timestamp(last.state)
        if description.device_class is SensorDeviceClass.DURATION:
            native_unit = description.native_unit_of_measurement
            stored = await self.async_get_last_sensor_data()
            if stored is not None:
                raw, unit = stored.native_value, stored.native_unit_of_measurement
            else:
                raw = last.state
                unit = last.attributes.get("unit_of_measurement")
                if unit is None and description.restore:
                    unit = native_unit
            if unit not in DurationConverter.VALID_UNITS:
                return None
            try:
                value = DurationConverter.convert(float(raw), unit, native_unit)
            except (TypeError, ValueError, OverflowError):
                return None
            if not isfinite(value) or value < 0:
                return None
            if description.key == "refill_brushing_time":
                return value
            seconds_or_days = round(value)
            if description.key == "battery_time_remaining" and seconds_or_days >= 0xFFFF:
                return None
            return seconds_or_days
        if description.key in ("sessions_today", "battery", "number_of_sectors"):
            try:
                value = float(last.state)
            except (TypeError, ValueError, OverflowError):
                return None
            if not isfinite(value) or value < 0:
                return None
            if description.key == "number_of_sectors" and (value < 1 or not value.is_integer()):
                return None
            if description.key == "battery" and value > 100:
                return None
            return int(value)
        return last.state

    def _snapshot_attributes(self, value: Any, last: State) -> dict[str, Any]:
        """Keep only attributes that describe the restored reading."""
        key = self.entity_description.key
        if key in ("number_of_sectors", "target_duration"):
            times = last.attributes.get("sector_times_seconds")
            if (
                isinstance(times, list)
                and times
                and all(type(duration) is int and 0 < duration < 255 for duration in times)
                and (len(times) == value if key == "number_of_sectors" else sum(times) == value)
            ):
                return {"sector_times_seconds": times, "target_duration_seconds": sum(times)}
            return {"target_duration_seconds": value} if key == "target_duration" else {}
        return {}

    def _snapshot_superseded(
        self, data: dict[str, Any], value: Any, attributes: dict[str, Any]
    ) -> bool:
        """Check whether this field was confirmed, replaced, or cleared."""
        key = self.entity_description.key
        if key == "battery_time_remaining":
            return key in self.coordinator.observed_fields or (
                value == 0 and zero_runtime_unavailable(data["protocol_version"])
            )
        if key == "mode":
            return key in self.coordinator.observed_fields
        if data["pacer_configuration_read"]:
            return True
        observed_count = data["pacer_observed_count"]
        if key == "number_of_sectors":
            return observed_count is not None
        times = attributes.get("sector_times_seconds")
        return observed_count is not None and times is not None and len(times) != observed_count

    @property
    def extra_restore_state_data(self) -> SensorExtraStoredData:
        if self.entity_description.key == "mode":
            mode, attributes = self._last_usable_mode or (None, {})
            return ModeRestoreData(mode, None, attributes)
        return super().extra_restore_state_data

    def _restore_battery_measurements(self, last: State) -> None:
        """Restore historical samples separately from session and live state."""
        for key in BATTERY_DIAGNOSTICS:
            if key in self.coordinator.last_battery_measurements:
                continue
            value = last.attributes.get(key)
            timestamp = last.attributes.get(f"{key}_read_at")
            if type(value) not in (int, float) or not isinstance(timestamp, str):
                continue
            if key == "battery_voltage":
                valid = 0 < value < 10
            elif key == "battery_current":
                valid = type(value) is int and -32768 <= value <= 32767 and value != -1
            else:
                valid = type(value) is int and -40 <= value <= 125
            if valid and _restore_timestamp(timestamp) is not None:
                self.coordinator.last_battery_measurements[key] = (value, timestamp)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        description = self.entity_description
        last = (
            await self.async_get_last_state()
            if description.restore or description.restore_snapshot
            else None
        )
        if description.key == "mode" and last is not None:
            extra = await self.async_get_last_extra_data()
            stored = extra.as_dict() if extra is not None else {}
            if isinstance(stored.get("mode_attributes"), dict):
                mode = stored.get("native_value")
                attributes = stored["mode_attributes"]
            else:
                mode, attributes = last.state, last.attributes
            if isinstance(mode, str) and mode in BRUSHING_MODES:
                self._last_usable_mode = (
                    mode, {attr: attributes.get(attr) for attr in MODE_ATTRIBUTES}
                )
                self._restored_snapshot = self._last_usable_mode
        value = (
            await self._async_restored_value(last)
            if (
                last is not None
                and description.key != "mode"
                and last.state not in (None, STATE_UNKNOWN, STATE_UNAVAILABLE)
            )
            else None
        )
        if description.restore_snapshot and value is not None and last is not None:
            self._restored_snapshot = (value, self._snapshot_attributes(value, last))
        elif value is not None and last is not None:
            # Restore into the shared coordinator too. This lets a later
            # ff29 read recognize and refine a passively recorded session
            # after an integration reload, instead of counting it twice.
            restored_into_coordinator = (
                self.coordinator.data.get(self.entity_description.data_key) is None
                and self.entity_description.data_key not in self.coordinator.observed_fields
            )
            if restored_into_coordinator:
                self._attr_native_value = value
                self.coordinator.data[self.entity_description.data_key] = (
                    self._attr_native_value
                )
                self._retained_reading = description.data_key in RETAINED_READINGS
            if self.entity_description.key == "battery" and restored_into_coordinator:
                self.coordinator.data["battery_updated_at"] = _restore_timestamp(
                    last.attributes.get("last_read")
                )
                self.coordinator.data["battery_source"] = (
                    last.attributes.get("source") or "restored"
                )
            elif (
                self.entity_description.key == "last_session"
                and self.coordinator.data["last_session_start"] == value
            ):
                restored_attributes = {
                    "last_session_duration": last.attributes.get("duration_seconds"),
                    "last_session_mode": last.attributes.get("mode"),
                    "last_session_display_face": last.attributes.get("display_face"),
                    "last_session_face_current": last.attributes.get("display_face_current"),
                    "last_session_display_face_source": last.attributes.get(
                        "display_face_source"
                    ),
                    "last_session_sectors": last.attributes.get("quadrants_covered"),
                    "last_session_high_pressure": last.attributes.get(
                        "high_pressure_events"
                    ),
                    "last_session_low_pressure": last.attributes.get(
                        "low_pressure_events"
                    ),
                    # v0.8.0 saved only the card alias. Preserve an explicit
                    # zero or None when the primary attribute is present.
                    "last_session_high_pressure_time": last.attributes.get(
                        "high_pressure_seconds", last.attributes.get("pressure_seconds")
                    ),
                    "last_session_low_pressure_time": last.attributes.get(
                        "low_pressure_seconds"
                    ),
                    "last_session_average_pressure": last.attributes.get(
                        "average_pressure_millinewtons"
                    ),
                    "last_session_maximum_pressure": last.attributes.get(
                        "maximum_pressure_millinewtons"
                    ),
                    "last_session_battery_end": last.attributes.get(
                        "battery_percent_at_end"
                    ),
                    "last_session_target_duration": last.attributes.get(
                        "target_duration_seconds"
                    ),
                    "last_session_id": last.attributes.get("session_id"),
                    "last_session_source": last.attributes.get("source"),
                }
                for key, attribute in restored_attributes.items():
                    # The duration bundled with this timestamp outranks a
                    # standalone legacy duration loaded earlier.
                    if attribute is not None and (
                        (key == "last_session_duration" and restored_into_coordinator)
                        or self.coordinator.data.get(key) is None
                    ):
                        self.coordinator.data[key] = attribute
            if self.entity_description.key == "sessions_today":
                self.coordinator.restore_sessions_today(
                    int(value),
                    last.attributes.get("count_date"),
                )
                if self.coordinator.data.get("sessions_today") is not None:
                    self._attr_native_value = self.coordinator.data["sessions_today"]
            elif self.entity_description.key in (
                "refill_days",
                "refill_brushing_time",
            ) and restored_into_coordinator:
                for key in ("refill_state", "refill_state_raw"):
                    value = last.attributes.get(key)
                    if value is not None and self.coordinator.data.get(key) is None:
                        self.coordinator.data[key] = value
        elif self.entity_description.key == "sessions_today":
            self.coordinator.restore_sessions_today(0, None)
        if description.key == "last_session":
            if last is not None:
                self._restore_battery_measurements(last)
            self.coordinator.complete_last_session_restore()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_UPDATE}_{self.coordinator.address}",
                self._handle_update,
            )
        )
        self._handle_update(self.coordinator.data)

    @callback
    def _handle_update(self, data: dict[str, Any]) -> None:
        key = self.entity_description.key
        observed_fields = self.coordinator.observed_fields
        if self.entity_description.data_key in observed_fields:
            self._retained_reading = False
        if key == "mode":
            if "mode" in observed_fields and data["mode"] in BRUSHING_MODES:
                self._last_usable_mode = (
                    data["mode"], {attr: data[attr] for attr in MODE_ATTRIBUTES}
                )
            if self._last_usable_mode is not None and "available_modes" in observed_fields:
                _, attributes = self._last_usable_mode
                for attr in ("available_modes", "available_modes_raw"):
                    attributes[attr] = data[attr]
        if self._restored_snapshot is not None:
            restored_value, restored_attributes = self._restored_snapshot
            if not self._snapshot_superseded(data, restored_value, restored_attributes):
                self._attr_native_value = restored_value
                self._attr_extra_state_attributes = restored_attributes
                self.async_write_ha_state()
                return
            self._restored_snapshot = None
        value = self._native_value(data)
        # Restored session values must not be wiped by a fresh coordinator
        # that has not seen a session yet.
        if (
            value is None
            and self.entity_description.restore
            and key != "last_session"
            and self.entity_description.data_key not in observed_fields
        ):
            self.async_write_ha_state()
            return
        self._attr_native_value = value
        if key == "sync_status":
            self._attr_extra_state_attributes = {
                "last_successful_sync": data.get("last_successful_sync"),
                **self.coordinator.stop_timer,
            }
        if self.entity_description.key == "last_session":
            high_pressure_seconds = data.get("last_session_high_pressure_time")
            self._attr_extra_state_attributes = {
                "duration_seconds": data.get("last_session_duration"),
                "mode": data.get("last_session_mode"),
                "display_face": data.get("last_session_display_face"),
                "display_face_current": (
                    data.get("last_session_display_face") is not None
                    and data.get("last_session_face_current") is not False
                ),
                "display_face_source": data.get("last_session_display_face_source"),
                "quadrants_covered": data.get("last_session_sectors"),
                "high_pressure_events": data.get("last_session_high_pressure"),
                "low_pressure_events": data.get("last_session_low_pressure"),
                "high_pressure_seconds": high_pressure_seconds,
                "low_pressure_seconds": data.get("last_session_low_pressure_time"),
                # Toothbrush Card reads the same key as get_sessions.
                "pressure_seconds": high_pressure_seconds,
                "average_pressure_millinewtons": data.get(
                    "last_session_average_pressure"
                ),
                "maximum_pressure_millinewtons": data.get(
                    "last_session_maximum_pressure"
                ),
                "battery_percent_at_end": data.get("last_session_battery_end"),
                "target_duration_seconds": data.get("last_session_target_duration"),
                "session_id": data.get("last_session_id"),
                "source": data.get("last_session_source"),
            }
            measurements = self.coordinator.last_battery_measurements
            for field, (measurement, timestamp) in measurements.items():
                self._attr_extra_state_attributes[field] = measurement
                self._attr_extra_state_attributes[f"{field}_read_at"] = timestamp
        if self.entity_description.key == "toothbrush_state":
            identity = (
                data.get("model_name"),
                data.get("firmware_revision"),
                data.get("firmware_version"),
                data.get("protocol_version"),
            )
            if identity != self._last_device_identity and any(
                value is not None for value in identity
            ):
                self._attr_device_info = self._device_info(data)
                if device := self.device_entry:
                    self._last_device_identity = identity
                    registry = dr.async_get(self.hass)
                    registry.async_update_device(
                        device.id,
                        name=brush_device_name(
                            self.coordinator.address, data.get("model_name")
                        ),
                        model=data.get("model_name"),
                        sw_version=data.get("firmware_version"),
                        hw_version=(
                            f"BLE protocol {data['protocol_version']}"
                            if data.get("protocol_version") is not None
                            else None
                        ),
                    )
            self._attr_extra_state_attributes = {
                "brushing_active": self.coordinator.is_brushing(),
                "live_connection": data.get("live"),
                "connection_mode": data.get("connection_mode"),
                "data_source": data.get("data_source"),
                "charger_address": data.get("charger_address"),
                "charger_bridge_latency_ms": data.get("charger_bridge_latency_ms"),
                "rssi": data.get("rssi"),
                "state_raw": data.get("state_raw"),
                "mode_raw": data.get("mode_raw"),
                "model": data.get("model_name"),
                "model_id": data.get("model_id"),
                "protocol_version": data.get("protocol_version"),
                "firmware_revision": data.get("firmware_revision"),
                "firmware_version": data.get("firmware_version"),
                "second_controller_version": data.get("second_controller_version"),
                "media_content_version": data.get("media_content_version"),
            }
        elif self.entity_description.key == "mode":
            self._attr_extra_state_attributes = {attr: data[attr] for attr in MODE_ATTRIBUTES}
        elif self.entity_description.key in (
            "number_of_sectors",
            "target_duration",
        ):
            self._attr_extra_state_attributes = {
                "sector_times_seconds": data.get("sector_times"),
                "target_duration_seconds": data.get("target_duration"),
            }
        elif self.entity_description.key == "sector":
            self._attr_extra_state_attributes = {
                "sector_raw": data.get("sector_raw"),
                "sector_timer_seconds": data.get("sector_timer"),
                "measurement_type": "timed_pacer",
                "sector_semantics": "timed_pacer",
                "supports_revisits": False,
            }
        elif self.entity_description.key == "battery":
            self._attr_extra_state_attributes = {
                "last_read": data.get("battery_updated_at"),
                "source": data.get("battery_source"),
            }
        elif self.entity_description.key == "sessions_today":
            self._attr_extra_state_attributes = {
                "count_date": (
                    self.coordinator.sessions_today_date.isoformat()
                    if self.coordinator.sessions_today_date is not None
                    else None
                )
            }
        elif self.entity_description.key == "smiley":
            self._attr_extra_state_attributes = {
                "smiley_raw": data.get("smiley_raw"),
                "source": data.get("smiley_source"),
            }
        elif self.entity_description.key == "ring_color":
            self._attr_extra_state_attributes = {
                "fourth_byte": data.get("ring_color_fourth_byte"),
            }
        elif self.entity_description.key == "pressure":
            self._attr_extra_state_attributes = {
                "force": data.get("pressure_force"),
                "raw": data.get("pressure_raw"),
                "source": data.get("pressure_source"),
            }
        elif self.entity_description.key == "motor_angle_raw":
            self._attr_extra_state_attributes = {
                "raw": data.get("motor_angle_raw"),
            }
        elif self.entity_description.key in (
            "refill_days",
            "refill_brushing_time",
        ):
            self._attr_extra_state_attributes = {
                "refill_state": data.get("refill_state"),
                "refill_state_raw": data.get("refill_state_raw"),
                "brushing_time_remaining_seconds": data.get("refill_brushing_time"),
            }
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        if self.entity_description.restore:
            # Restored values stay readable even before fresh brush data arrives.
            return True
        available, _assumed = resolve_toothbrush_entity_availability(
            self.coordinator.live_field_available(self.entity_description.key),
            self._attr_native_value is not None
        )
        return available

    @property
    def assumed_state(self) -> bool:
        if self._restored_snapshot is not None or self._retained_reading:
            return True
        _available, assumed = resolve_toothbrush_entity_availability(
            self.coordinator.live_field_available(self.entity_description.key),
            self._attr_native_value is not None
        )
        return assumed


class IOSenseSensor(SensorEntity):
    """A diagnostic sensor belonging to the matched iO Sense device."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: OralBLiveCoordinator,
        description: OralBSensorDescription,
    ) -> None:
        assert coordinator.charger and coordinator.charger.address
        self.coordinator = coordinator
        self.charger = coordinator.charger
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.address}-iosense-{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{coordinator.address}-iosense")},
            name=self.charger.name,
            manufacturer="Oral-B",
            model="iO Sense",
            sw_version=self.charger.data.get("firmware"),
            hw_version=(
                str(self.charger.data["hardware_version"])
                if self.charger.data.get("hardware_version") is not None
                else None
            ),
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                f"{SIGNAL_CHARGER_UPDATE}_{self.coordinator.address}",
                self._handle_update,
            )
        )
        self._handle_update(self.charger.data)

    @callback
    def _handle_update(self, data: dict[str, Any]) -> None:
        self._attr_native_value = data.get(self.entity_description.data_key)
        if self.entity_description.key == "charger_state":
            self._attr_extra_state_attributes = {
                "address": data.get("address"),
                "mac": data.get("mac"),
                "rssi": data.get("rssi"),
                "firmware": data.get("firmware"),
                "hardware_version": data.get("hardware_version"),
                "body_color": data.get("body_color"),
                "server_mode": data.get("server_mode"),
                "internet_connected": data.get("internet_connected"),
                "cloud_connected": data.get("cloud_connected"),
                "brush_connected": data.get("brush_connected"),
                "brush_charging": data.get("brush_charging"),
                "brush_paired": data.get("brush_paired"),
                "bridge_connected": data.get("bridge_connected"),
                "last_response_latency_ms": data.get("last_response_latency_ms"),
            }
        self.async_write_ha_state()

    @property
    def available(self) -> bool:
        if self.entity_description.key == "charger_state":
            return self.charger.available
        return self.charger.available and self._attr_native_value is not None
