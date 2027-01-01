"""Hybrid coordinator for direct-brush and charger-compatible operation.

The default mode leaves the brush's single BLE slot to its iO Sense charger or
phone app. A locally matched iO Sense becomes a read-only live bridge; passive
advertisements and retained-session reads remain automatic fallbacks. The
direct mode instead owns the brush slot and receives notification-rate data.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from typing import Any, Literal
from weakref import WeakKeyDictionary

from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak_retry_connector import (
    BleakClientWithServiceCache,
    BleakError,
    establish_connection,
)
from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import (
    BluetoothChange,
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
)
from homeassistant.components.bluetooth.match import BluetoothCallbackMatcher
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .charger import IOSenseBridge
from .client_cleanup import ClientCleanup, is_current_client
from .const import (
    ADV_IDX_FIRMWARE,
    ADV_IDX_MODE,
    ADV_IDX_MODEL,
    ADV_IDX_PRESSURE,
    ADV_IDX_PROTOCOL,
    ADV_IDX_SECTOR,
    ADV_IDX_SECTOR_TIMER,
    ADV_IDX_STATE,
    ADV_IDX_TIME_HI,
    ADV_IDX_TIME_LO,
    ADV_IDX_TOTAL_SECTORS,
    AWAKE_STATES,
    BATTERY_DIAGNOSTICS,
    BLE_NOTIFY_TIMEOUT_SECONDS,
    CHAR_AVAILABLE_MODES,
    CHAR_BRUSH_TIME,
    CHAR_MODE,
    CHAR_MODEL_ID,
    CHAR_PACER,
    CHAR_PRESSURE,
    CHAR_REFILL_REMAINDER,
    CHAR_RING_COLOR,
    CHAR_RTC,
    CHAR_SECTOR,
    CHAR_SESSION_DATA,
    CHAR_SMILEY,
    CHAR_STATE,
    CHAR_STATUS_BLOB,
    CONNECT_RETRIES,
    CHARGER_BRIDGE_INTERVAL_SECONDS,
    CHARGER_LIVE_RESPONSE_TIMEOUT_SECONDS,
    CHARGER_BRUSH_STATUS_EVERY_TICKS,
    CHARGER_CONTINUATION_TIMER_ATTEMPTS,
    CONNECTION_MODE_CHARGER,
    CONNECTION_MODE_LIVE,
    DATA_SOURCE_ADVERTISEMENT,
    DATA_SOURCE_CHARGER,
    DATA_SOURCE_DIRECT,
    DATA_SOURCE_SESSION,
    DOMAIN,
    MAX_SESSION_SECONDS,
    MENU_EXPIRY_SECONDS,
    MIN_PASSIVE_SESSION_SECONDS,
    MODEL_NAMES,
    MODES,
    NOTIFY_CHARS,
    OPTIONAL_NOTIFY_CHARS,
    ORALB_MANUFACTURER_ID,
    PASSIVE_SESSION_ACTIVE_STATES,
    PERIODIC_SYNC_INTERVAL_SECONDS,
    PRESSURE_STATES,
    RECONNECT_INTERVAL_SECONDS,
    REFILL_STATES,
    RELEASE_GRACE_SECONDS,
    RELEASE_STATES,
    RUNNING_STATE,
    SESSION_DISPLAY_FACE_CAPTURE_WINDOW_SECONDS,
    SESSION_DISPLAY_FACE_PRE_END_GRACE_SECONDS,
    SESSION_DISPLAY_FACE_READ_RETRY_DELAYS,
    SESSION_DISPLAY_FACE_RESULT_MIN_RAW,
    SESSION_LATE_CONTINUATION_WINDOW_SECONDS,
    SESSION_PAUSE_GRACE_SECONDS,
    SESSION_RECONCILE_WINDOW_SECONDS,
    SESSION_RECORD_HISTORY_SIZE,
    SESSION_RECORD_SETTLE_SECONDS,
    SESSION_SEEN_STATES,
    SESSION_SYNC_RETRY_BACKOFF_SECONDS,
    SESSION_TIMER_RESET_MAX_SECONDS,
    SIGNAL_UPDATE,
    SMILEYS,
    STALE_CONNECTION_SECONDS,
    STATES,
    STORAGE_VERSION,
    SYNC_ADVERTISEMENT_MAX_AGE_SECONDS,
    SYNC_CONNECTION_TIMEOUT_SECONDS,
    SYNC_DISCONNECT_TIMEOUT_SECONDS,
    SYNC_MIN_INTERVAL_SECONDS,
    SYNC_READ_TIMEOUT_SECONDS,
    SYNC_RETRY_ATTEMPTS,
    SYNC_RETRY_DELAY_SECONDS,
    SYNC_STATES,
    brush_firmware_version,
)
from .history import SessionHistory, record_key
from .protocol import (
    BrushIdentity,
    advance_pacer_progress,
    advance_session_timer_evidence,
    decode_advertisement_pressure,
    decode_display_face,
    decode_ff09_sector,
    decode_sector,
    decode_session_record,
    derive_pacer_progress,
    parse_available_modes,
    parse_battery_status,
    parse_device_info,
    parse_pacer,
    parse_pressure_sample,
    parse_refill_remainder,
    parse_ring_color,
    pressure_exceeds_duration,
    zero_runtime_unavailable,
)
from .head_reset import reset_head
from .protocol6_probe import inspect_records
from .sync_transport import (
    SLOW_CONNECT_SECONDS, ManualError, SlowConnectClient, manual_step, timer_diagnostic,
)
from .validation import (
    BRIDGE_SUMMARY_WINDOW_SECONDS,
    SectorValidator,
    SummaryWindow,
    TimerValidator,
)

_LOGGER = logging.getLogger(__name__)
_SESSION_SYNC_RESOLVED_RESULTS = frozenset(("new", "unsupported"))

_PRESSURE_FRESHNESS_SECONDS = 3 * CHARGER_BRIDGE_INTERVAL_SECONDS
_BRIDGE_DISPLAY_JITTER_SECONDS = 2


def session_store(hass: HomeAssistant, address: str) -> Store:
    """Use the existing per-handle store across upgrades."""
    slug = address.replace(":", "").replace("-", "_").lower()
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{slug}", private=True)


def _advertised_identity(payload: bytes) -> BrushIdentity:
    return BrushIdentity(
        payload[ADV_IDX_MODEL], payload[ADV_IDX_PROTOCOL], payload[ADV_IDX_FIRMWARE]
    )


def _decode_time(hi: int, lo: int) -> int:
    """Brush time frames are [minutes, seconds]."""
    return hi * 60 + lo


def _matches_observation(
    start: datetime, duration: int, observed: datetime, observed_duration: int | None
) -> bool:
    """Allow clock drift without merging two disjoint brushing intervals."""
    offset = (start - observed).total_seconds()
    if abs(offset) > SESSION_RECONCILE_WINDOW_SECONDS:
        return False
    if offset < 0:
        return -offset < duration
    return observed_duration is None or offset < observed_duration


@dataclass
class _PendingSession:
    """A physically stopped session awaiting its logical boundary."""

    face_generation: int
    start: datetime
    duration: int
    mode: str | None
    sectors: set[int]
    high_pressure: int
    low_pressure: int
    high_pressure_time: float
    low_pressure_time: float
    pressure_samples: int
    pressure_force_total: int
    pressure_force_samples: int
    pressure_force_max: int | None
    target_duration: int | None
    source: str | None
    duration_source: str
    display_face: str | None = None
    display_face_source: str | None = None
    logical_generation: int = 0
    counted: bool = False


@dataclass(frozen=True)
class _SyncOutcome:
    """Independent results from one short brush connection."""

    session_result: str = "failed"
    battery_refreshed: bool = False
    any_value_read: bool = False


class OralBLiveCoordinator:
    """Owns all brush state and the BLE connection lifecycle."""

    def __init__(self, hass: HomeAssistant, address: str, name: str, mode: str) -> None:
        self.hass = hass
        self.address = address
        self.name = name
        self.mode = mode
        self.data: dict[str, Any] = {
            "sync_status": "inactive" if mode == CONNECTION_MODE_LIVE else "waiting",
            "last_successful_sync": None,
            "state": None,
            "state_raw": None,
            "time": None,
            "pressure": None,
            "pressure_raw": None,
            "pressure_source": None,
            "mode": None,
            "mode_raw": None,
            "available_modes": None,
            "available_modes_raw": None,
            "sector": None,
            "sector_raw": None,
            "sector_timer": None,
            "number_of_sectors": None,
            "sector_times": None,
            "target_duration": None,
            "pacer_observed_count": None,
            "pacer_configuration_read": False,
            "smiley": None,
            "smiley_raw": None,
            "smiley_source": None,
            "battery": None,
            "battery_time_remaining": None,
            "battery_voltage": None,
            "battery_current": None,
            "battery_temperature": None,
            "battery_updated_at": None,
            "battery_source": None,
            "refill_state": None,
            "refill_state_raw": None,
            "refill_days": None,
            "refill_brushing_time": None,
            "refill_brushing_time_hours": None,
            "ring_color": None,
            "ring_color_fourth_byte": None,
            "model_id": None,
            "model_name": None,
            "protocol_version": None,
            "firmware_revision": None,
            "firmware_version": None,
            "second_controller_version": None,
            "media_content_version": None,
            "rssi": None,
            "live": False,
            "connection_mode": mode,
            "data_source": DATA_SOURCE_ADVERTISEMENT,
            "charger_address": None,
            "charger_bridge_latency_ms": None,
            "pressure_force": None,
            "motor_angle_raw": None,
            "motor_target_raw": None,
            "last_session_start": None,
            "last_session_duration": None,
            "last_session_mode": None,
            "last_session_display_face": None,
            "last_session_face_current": None,
            "last_session_display_face_source": None,
            "last_session_sectors": None,
            "last_session_high_pressure": None,
            "last_session_low_pressure": None,
            "last_session_high_pressure_time": None,
            "last_session_low_pressure_time": None,
            "last_session_average_pressure": None,
            "last_session_maximum_pressure": None,
            "last_session_battery_end": None,
            "last_session_target_duration": None,
            "last_session_id": None,
            "last_session_source": None,
            "sessions_today": None,
        }
        self.available = False
        self._latest_handle_sample: float | None = None
        self._deferred_records: set[asyncio.Task] = set()
        self._menu_timer: asyncio.TimerHandle | None = None
        self._menu_sample: float | None = None
        self._expired_menu_timer: tuple[float, int] | None = None
        self._dock_sample: float | None = None
        self._bridge_idle_since: float | None = None
        self._pending_bridge_stop = 0.0
        self._summary_window: SummaryWindow | None = None
        self._last_linked_run: float | None = None
        self._pending_bridge_loss = False
        self._live_dock: float | None = None
        self._live_pickup: float | None = None
        self._charger_state_fresh: bool | None = None
        self._bridge_mode_pending = False
        self._bridge_timer = TimerValidator()
        self._bridge_sector = SectorValidator()
        self._continuation_reads = 0
        self._continuation_overdue = False
        self._bridge_resumed_at: float | None = None
        self._pickup_sample: float | None = None
        self._expired_menu_sample: float | None = None
        self._direct_menu_seconds: int | None = None
        self._advertisement_available = False
        self._direct_available = False
        self._client: BleakClientWithServiceCache | None = None
        self._direct_state_seen = False
        self._direct_notification_versions: dict[str, int] = {}
        self._watchdog_task: asyncio.Task | None = None
        self._client_cleanup = ClientCleanup(self.hass)
        self._connect_lock = asyncio.Lock()
        self._connect_task: asyncio.Task | None = None
        self._disconnect_task: asyncio.Task | None = None
        self._reconnect_task: asyncio.Task | None = None
        self._last_activity = 0.0
        self._unsub_bluetooth: callback | None = None
        self._unsub_unavailable: callback | None = None
        self._unsub_midnight: callback | None = None
        self._stopping = False
        # --- session tracking (live mode / passive adverts) ---
        self._session_active = False
        self._session_confirmed = False
        self._session_timer_baseline: int | None = None
        self._session_start: Any = None
        self._session_started_monotonic: float | None = None
        self._session_max_time = 0
        self._session_sectors: set[int] = set()
        self._session_high_pressure = 0
        self._session_low_pressure = 0
        self._session_high_pressure_time = 0.0
        self._session_low_pressure_time = 0.0
        self._session_pressure_state_started: float | None = None
        self._pressure_deadline: float | None = None
        self._session_pressure_samples = 0
        self._session_pressure_force_total = 0
        self._session_pressure_force_samples = 0
        self._session_pressure_force_max: int | None = None
        self._session_mode: str | None = None
        self._last_pressure: str | None = None
        self._pending_passive_sessions: list[tuple[datetime, int]] = []
        self._pending_session: _PendingSession | None = None
        self._session_finalize_task: asyncio.Task | None = None
        self._session_pause_grace_seconds = SESSION_PAUSE_GRACE_SECONDS
        self._resume_timer_baseline: int | None = None
        self._resume_at_deadline: _PendingSession | None = None
        self._resume_saw_selection_menu = False
        self._session_generation_marked = False
        self._session_started_via_selection_menu = False
        self._session_already_counted = False
        self._session_base_display_face: str | None = None
        self._session_base_display_face_source: str | None = None
        self._late_continuation_candidate: _PendingSession | None = None
        self._recent_finalized_session: _PendingSession | None = None
        self._recent_finalized_at = 0.0
        # FF0A and FF04 are independent characteristics, and advertisements
        # carry both fields in one packet only on the passive path. Correlate a
        # transient result with exactly one completed session regardless of
        # which transport delivers it.
        self._session_face_generation = 0
        self._pending_session_face_generation: int | None = None
        self._pending_session_face_deadline = 0.0
        self._last_smiley_sample_raw: int | None = None
        self._last_smiley_sample_monotonic: float | None = None
        self._last_smiley_sample_generation: int | None = None
        self._last_smiley_sample_source: str | None = None
        self._session_face_read_task: asyncio.Task | None = None
        # Negative FF0A evidence belongs to one client/service discovery, not
        # a model or protocol. Weak keys do not retain discarded BLE clients.
        self._missing_smiley_services: WeakKeyDictionary = WeakKeyDictionary()
        # Keep session-edge tracking separate from the displayed last-known
        # state.  A cached advertisement may seed the latter after restart,
        # but must not consume the next genuine state transition.
        self._tracked_state_raw: int | None = None
        self._last_motor_sample_at: float | None = None
        self._gap_reset_baseline: int | None = None
        # --- charger-priority sync state ---
        self._sync_task: asyncio.Task | None = None
        self._manual_task: asyncio.Task | None = None
        self._sync_wakeup: asyncio.TimerHandle | None = None
        self._registering_bluetooth = False
        self._sync_started_at: float | None = None
        self._fresh_advertisement_seen = False
        self._sync_waiting = False
        self._maintenance_revision = 0
        self._stop_timer: dict[str, Any] = {}
        self._session_record_not_before = 0.0
        self._session_pending_sync = True  # seed on startup
        self._last_sync_attempt = 0.0
        self._last_sync_ok = 0.0
        self._last_synced_session_ts: int | None = None
        self._session_record_keys: list[tuple[int, int, int]] = []
        self._latest_session_record_key: tuple[int, int, int] | None = None
        self.history = SessionHistory()
        self._session_records_loaded = False
        self._history_dirty = False
        self._session_record_lock = asyncio.Lock()
        self._session_generation = 0
        self._processed_session_generation = 0
        self._session_sync_retry_count = 0
        self._session_sync_retry_not_before = 0.0
        self._maintenance_pending = True
        self._maintenance_sync_retry_count = 0
        self._maintenance_sync_retry_not_before = 0.0
        self._sessions_today_date: date | None = None
        self._sessions_today_changed = False
        self._pending_legacy_sessions_today: int | None = None
        self._last_session_restore_complete = False
        self._last_protocol6_session_record: bytes | None = None
        self._charger_timer_anchor: tuple[int, float] | None = None
        self._charger_timer_stalled = False
        self._charger_estimate_limit: int | None = None
        self._bridge_join: tuple[datetime, float] | None = None
        self._charger_tick_task: asyncio.Task | None = None
        self._pacer_anchor: tuple[int, int, int] | None = None
        self._pacer_count_from_advertisement = False
        self._pending_battery_runtime_zero = False
        self.observed_fields: set[str] = set()
        self.last_battery_measurements: dict[str, tuple[int | float, str]] = {}
        self._battery_field_versions: dict[str, int] = {}
        self._charger_session_record: bytes | None = None
        self._charger_session_record_sampled_at: datetime | None = None
        self._charger_session_rtc: bytes | None = None
        self._charger_session_rtc_sampled_at: datetime | None = None
        self._charger_association_generation = 0
        self._charger_record_generation: tuple[int, int] | None = None
        self.charger: IOSenseBridge | None = (
            IOSenseBridge(self) if mode == CONNECTION_MODE_CHARGER else None
        )
        self._store = session_store(hass, address)

    # ------------------------------------------------------------------ setup
    @callback
    def async_start(self) -> None:
        """Register passive advertisement listeners."""
        self._sync_started_at = time.monotonic()
        # Registration synchronously replays cached packets in Home Assistant.
        self._registering_bluetooth = True
        try:
            self._unsub_bluetooth = bluetooth.async_register_callback(
                self.hass,
                self._async_advertisement,
                BluetoothCallbackMatcher(address=self.address, connectable=False),
                BluetoothScanningMode.PASSIVE,
            )
        finally:
            self._registering_bluetooth = False
        self._unsub_unavailable = bluetooth.async_track_unavailable(
            self.hass, self._async_unavailable, self.address, connectable=False
        )
        self._unsub_midnight = async_track_time_change(
            self.hass,
            self._async_reset_sessions_today,
            hour=0,
            minute=0,
            second=0,
        )
        # Seed from the most recent advertisement, if any.
        if service_info := bluetooth.async_last_service_info(
            self.hass, self.address, connectable=False
        ):
            # The cached packet can be several minutes old.  It is useful for
            # identity and last-known values, but must never open a new local
            # session after an integration reload.
            self._parse_advertisement(service_info, track_session=False)
        if self.mode != CONNECTION_MODE_LIVE:
            self._arm_sync_wakeup()
        if self.charger:
            self.charger.async_start()
        if self.mode == CONNECTION_MODE_LIVE:
            # The brush stops advertising while a client (for example an
            # iO Sense charger) holds its single slot, so advertisements
            # alone are not a reliable trigger. Poll for a connection.
            self._reconnect_task = self.hass.async_create_background_task(
                self._reconnect_loop(), "oralb_live_reconnect_loop"
            )

    @callback
    def publish_stopped_session(self) -> None:
        """Publish a physical stop before HA snapshots and removes the sensors."""
        if not (self._session_active and self._session_confirmed) and self._finalize_pending_session():
            self._push()

    async def async_stop(self) -> None:
        self._stopping = True
        self._cancel_menu_timer()
        sync_task = self._sync_task
        manual_task = self._manual_task
        if manual_task and not manual_task.done():
            manual_task.cancel()
            await asyncio.gather(manual_task, return_exceptions=True)
        if self._sync_wakeup:
            self._sync_wakeup.cancel()
            self._sync_wakeup = None
        # Do not lose an already stopped session merely because the integration
        # is being reloaded during its pause grace period.
        self._finalize_pending_session()
        for task in (
            self._connect_task,
            self._disconnect_task,
            self._reconnect_task,
            self._sync_task,
            self._charger_tick_task,
            self._session_face_read_task,
            self._session_finalize_task,
        ):
            if task:
                task.cancel()
        self._reconnect_task = None
        self._sync_task = None
        self._charger_tick_task = None
        self._session_face_read_task = None
        self._session_finalize_task = None
        if self._unsub_bluetooth:
            self._unsub_bluetooth()
            self._unsub_bluetooth = None
        if self._unsub_unavailable:
            self._unsub_unavailable()
            self._unsub_unavailable = None
        if self._unsub_midnight:
            self._unsub_midnight()
            self._unsub_midnight = None
        if self.charger:
            await self.charger.async_stop()
        if self._connect_task:
            await asyncio.gather(self._connect_task, return_exceptions=True)
        await self._async_disconnect()
        if sync_task and sync_task is not asyncio.current_task():
            # The brief client is local to its task. Wait for its bounded
            # disconnect before allowing a replacement coordinator to start.
            await asyncio.gather(sync_task, return_exceptions=True)
        if self._history_dirty:
            await self._async_save_session_records()

    # -------------------------------------------------------------- passive
    @callback
    def _async_advertisement(
        self, service_info: BluetoothServiceInfoBleak, change: BluetoothChange
    ) -> None:
        if self._stopping:
            return
        if not self._registering_bluetooth:
            self._fresh_advertisement_seen = True
        self._parse_advertisement(
            service_info, track_session=not self._registering_bluetooth
        )

    def _parse_advertisement(
        self,
        service_info: BluetoothServiceInfoBleak,
        *,
        track_session: bool = True,
    ) -> None:
        payload = service_info.manufacturer_data.get(ORALB_MANUFACTURER_ID)
        if not payload or len(payload) < 11:
            return
        sample = getattr(service_info, "time", None)
        state_raw = payload[ADV_IDX_STATE]
        now = time.monotonic()
        if (
            self._summary_window
            and now > self._summary_window.received + BRIDGE_SUMMARY_WINDOW_SECONDS
        ):
            self._summary_window = None
        if not isinstance(sample, (int, float)):
            if track_session and self._summary_window and state_raw in {9, 10}:
                return
            sample = now
        if not math.isfinite(sample):
            return
        if (
            track_session
            and self._summary_window
            and state_raw in {9, 10}
            and (
                not self._summary_window.received <= sample <= now
                or now - sample > SYNC_ADVERTISEMENT_MAX_AGE_SECONDS
                or payload[ADV_IDX_TIME_LO] >= 60
            )
        ):
            return
        self._advertisement_available = True
        self.data["rssi"] = service_info.rssi
        self._apply_device_identity(*_advertised_identity(payload))
        if self._dock_sample is not None and sample < self._dock_sample:
            self._push()
            return
        if self._menu_sample is not None and sample < self._menu_sample:
            self._push()
            return
        if self._pickup_sample is not None and sample < self._pickup_sample:
            self._push()
            return
        if self._expired_menu_sample is not None and sample < self._expired_menu_sample:
            self._push()
            return
        # A provisional pre_run can outlive pickup, docking or the first motor
        # frame. Only a confirmed owner supersedes fresh handle evidence.
        if self._direct_state_seen or self.data["live"] or (
            self.charger and self.charger.confirmed
        ):
            self._push()
            return
        if track_session:
            if self._latest_handle_sample is not None and sample < self._latest_handle_sample:
                return
            self._latest_handle_sample = min(sample, now)
        if state_raw == 4:
            self._dock_sample = sample
        self._expired_menu_sample = None
        seconds = _decode_time(payload[ADV_IDX_TIME_HI], payload[ADV_IDX_TIME_LO])
        if seconds > MAX_SESSION_SECONDS:
            # Keep the state edge even when its timer bytes are unusable.
            seconds = self._session_max_time if self._session_active else 0
        # A summary can be the first evidence of brushing after a menu.
        # Remember this before timer progress (or expired-menu recovery)
        # confirms the session. A mode observed during a run takes precedence.
        summary_after_menu = (
            track_session
            and state_raw in {9, 10}
            and (self._tracked_state_raw == 8 or self._expired_menu_timer is not None)
            and not self._session_confirmed
            and self._pending_session is None
            and self._resume_at_deadline is None
            and self._late_continuation_candidate is None
        )
        expired, self._expired_menu_timer = self._expired_menu_timer, None
        if (
            track_session and expired and state_raw in {9, 10}
            and not self._session_active and self._pending_session is None
            and expired[1] < seconds <= MAX_SESSION_SECONDS
            and abs((sample - expired[0]) - (seconds - expired[1])) <= SESSION_TIMER_RESET_MAX_SECONDS
        ):
            # HA can deduplicate the initial zero timer on the next pickup.
            # A matching summary proves progress even after the UI timeout.
            self._begin_session(confirmed=True, initial_seconds=seconds)
            self._tracked_state_raw = RUNNING_STATE
        if track_session and self._hold_if_timer_reset(state_raw, seconds):
            self._push()
            return
        matched_summary = (
            track_session and state_raw in {9, 10} and payload[ADV_IDX_TIME_LO] < 60
            and self._match_late_bridge_summary(sample, seconds, payload[ADV_IDX_MODE])
        )
        pending = self._pending_session
        # A rejected bridge tail can still update the display. Never offer it
        # to either generic timer update or advance the stored record generation.
        if track_session and not self._session_active and not matched_summary:
            if self._summary_window and state_raw in {9, 10}:
                track_session = False
            elif (
                state_raw not in PASSIVE_SESSION_ACTIVE_STATES
                and pending is not None
                and pending.source == DATA_SOURCE_CHARGER
                and pending.logical_generation == self._session_generation
                and pending.face_generation == self._session_face_generation
            ):
                if (
                    sample < self._pending_bridge_stop
                    or not 0 <= now - sample <= SYNC_ADVERTISEMENT_MAX_AGE_SECONDS
                ):
                    return
                track_session = False
        self.data["data_source"] = DATA_SOURCE_ADVERTISEMENT
        if state_raw in {8, 9, 10}:
            self._menu_sample = sample
        self.data["time"] = seconds
        # Capture the final timer from a quiet advertisement before the state
        # transition ends the session.
        if self._session_active or state_raw not in PASSIVE_SESSION_ACTIVE_STATES:
            self._track_session_time(self.data["time"], confirm_session=track_session)
        if summary_after_menu and self._session_active and self._session_confirmed:
            # _apply_state snapshots the session before _apply_mode runs.
            summary_mode = MODES.get(payload[ADV_IDX_MODE])
            if summary_mode not in (None, "off", "settings"):
                self._session_mode = summary_mode
        self._apply_state(
            state_raw,
            track_session=track_session,
            session_seconds=self.data["time"],
            matched_summary=matched_summary,
        )
        self._apply_advertisement_pressure(
            payload[ADV_IDX_PRESSURE], current=track_session
        )
        # The state transition may also open a session. Offer it the first
        # timer sample again so the tracker can keep it.
        self._track_session_time(self.data["time"], confirm_session=track_session)
        self._apply_mode(payload[ADV_IDX_MODE], observed=track_session)
        self._apply_smiley(
            bytes((decode_display_face(payload[ADV_IDX_SECTOR]),)),
            source=DATA_SOURCE_ADVERTISEMENT,
            capture_result=track_session and state_raw in SYNC_STATES,
        )
        self._apply_sector(
            payload[ADV_IDX_SECTOR],
            payload[ADV_IDX_TOTAL_SECTORS],
            payload[ADV_IDX_SECTOR_TIMER],
            track_session=track_session,
        )
        if track_session and self._session_active:
            self._last_motor_sample_at = time.monotonic()
        self._push()

        if self._stopping or not track_session:
            return
        if self.mode == CONNECTION_MODE_LIVE:
            if state_raw in AWAKE_STATES:
                self._schedule_connect()
        else:
            # Charger priority: never compete for the slot. Note that a
            # session happened in _apply_state(), and sync only in quiet
            # states -- which is also the only time the brush may have a
            # free connection slot.
            if state_raw in SYNC_STATES:
                self._maybe_schedule_sync()

    def _match_late_bridge_summary(self, sample: float, seconds: int, mode: int) -> bool:
        """Use the same evidence for pending and already published bridge sessions."""
        window = self._summary_window
        recent = self._pending_session or self._recent_finalized_session
        if (
            window is None
            or self._session_active
            or recent is None
            or window.association != self._charger_association_generation
            or recent.source != DATA_SOURCE_CHARGER
            or recent.duration_source != "brush timer"
            or recent.logical_generation != self._session_generation
            or recent.face_generation != self._session_face_generation
            or recent.mode in (None, "off", "settings")
            or MODES.get(mode) != recent.mode
            or seconds < recent.duration
            or not window.accepts(seconds, sample, time.monotonic())
        ):
            return False
        _LOGGER.debug(
            "%s: plausible bridge summary %ss after %.3fs, native %ss, last run %s, lost %s",
            self.name,
            seconds,
            sample - window.received,
            window.anchor[0],
            window.last_run,
            window.lost,
        )
        if self._pending_session is not None:
            return True
        if (
            self.data["last_session_source"] != DATA_SOURCE_CHARGER
            or self.data["last_session_start"] != recent.start
            or self.data["last_session_duration"] != recent.duration
            or (recent.start, recent.duration) not in self._pending_passive_sessions
        ):
            return False
        delta = seconds - recent.duration
        if delta:
            index = self._pending_passive_sessions.index((recent.start, recent.duration))
            self._pending_passive_sessions[index] = (recent.start, seconds)
            recent.duration = seconds
            self.data["last_session_duration"] = seconds
            self.history.put(
                dt_util.utcnow(), recent.start, seconds, self.data["last_session_target_duration"],
                self.data["last_session_high_pressure_time"],
            )
            self._schedule_history_save()
            _LOGGER.debug(
                "%s: late handle summary extended bridge duration by %ss", self.name, delta
            )
        return True

    def _cancel_menu_timer(self) -> None:
        if self._menu_timer is not None:
            self._menu_timer.cancel()
            self._menu_timer = None
        self._menu_sample = None

    def _unconfirmed_menu(self) -> bool:
        return (
            not self._stopping and self.data["state_raw"] == 8
            and not (self._session_active and self._session_confirmed)
            and not (self.charger and self.charger.confirmed)
        )

    def _transient_display(self) -> bool:
        return self._unconfirmed_menu() or (
            not self._stopping
            and self.data["state_raw"] in {9, 10}
            and not self._session_active
            and not (self.charger and self.charger.confirmed)
        )

    def _arm_menu_timer(self) -> None:
        sample = self._menu_sample
        self._cancel_menu_timer()
        if not self._transient_display():
            return
        now = time.monotonic()
        self._menu_sample = sample if sample is not None else now
        delay = max(0, self._menu_sample + MENU_EXPIRY_SECONDS - now)
        self._menu_timer = self.hass.loop.call_later(
            delay, self._expire_menu, self._menu_sample
        )

    @callback
    def _expire_menu(self, sample: float) -> None:
        if sample != self._menu_sample or not self._transient_display():
            return
        self._direct_menu_seconds = None
        if self._session_active and self._session_timer_baseline is not None:
            self._expired_menu_timer = (sample, self._session_timer_baseline)
        self._expired_menu_sample = sample
        self._cancel_menu_timer()
        self._discard_unconfirmed_session()
        self.data.update(
            state=None, state_raw=None, time=None, sector=None,
            sector_raw=None, sector_timer=None,
        )
        _LOGGER.debug("%s: expired transient brush state", self.name)
        self._push()

    def _observe_pickup(self, sample: float) -> None:
        """A verified charging-to-connected edge invalidates stale charging."""
        if self._live_dock is not None and sample > self._live_dock:
            self._live_pickup = sample
        if (
            self.data["state_raw"] != 4 or self._dock_sample is None
            or sample <= self._dock_sample or self._stopping
            or self._direct_state_seen or self.data["live"]
        ):
            return
        # The handle can repeat its previous menu advertisement verbatim.
        # Wait for actual state evidence instead of guessing menu or motor.
        self._pickup_sample = sample
        self._charger_state_fresh = False
        self.data.update(state=None, state_raw=None)
        self._push()

    def _observe_bridge_menu(self, raw: int, sample: float) -> None:
        """Handle a verified provisional FF04, including a deduplicated pickup."""
        if raw == 4:
            self._settle_menu(sample, DATA_SOURCE_CHARGER)
        elif (
            raw == 8 and self._pickup_sample is not None
            and sample >= self._pickup_sample
            and not self._stopping and not self._direct_state_seen
            and not self.data["live"]
        ):
            self._menu_sample = sample
            self.data["data_source"] = DATA_SOURCE_CHARGER
            self._apply_state(8)
            self._charger_state_fresh = True
            self._push()

    def _settle_menu(self, sample: float, source: str) -> None:
        """Resolve a quiet state or remember a dock between live status polls."""
        if self._stopping or self._direct_state_seen:
            return
        if (
            self.data["state_raw"] in {9, 10}
            and self._menu_sample is not None
            and sample <= self._menu_sample
        ):
            return
        if self._summary_window and sample > self._summary_window.received:
            self._summary_window = None
        if self._pending_bridge_loss and sample > self._pending_bridge_stop:
            self._pending_bridge_loss = False
        if self.data["live"] or (self.charger and self.charger.confirmed):
            timer = self._bridge_timer.accepted
            if (
                source == DATA_SOURCE_CHARGER and self.charger and self.charger.confirmed
                and timer is not None and sample >= timer[1]
                and (self._live_dock is None or sample > self._live_dock)
                and (self._live_pickup is None or sample > self._live_pickup)
            ):
                self._live_dock = sample
                self._live_pickup = None
            return
        wake = self._menu_sample
        if self.data["state_raw"] == 2 and source == DATA_SOURCE_CHARGER:
            wake = self._bridge_idle_since
        elif self.data["state_raw"] is None:
            wake = self._expired_menu_sample
            if wake is None:
                wake = self._pickup_sample
        elif not self._transient_display():
            if (
                self.data["state_raw"] == 4 and not self._stopping
                and (self._dock_sample is None or sample > self._dock_sample)
            ):
                self._dock_sample = sample
            return
        if wake is None or sample < wake:
            return
        self._discard_unconfirmed_session()
        self._dock_sample = sample
        self.data["data_source"] = source
        self._apply_state(4, track_session=False)
        self._charger_state_fresh = True if source == DATA_SOURCE_CHARGER else None
        _LOGGER.debug("%s: transient state cleared by charging via %s", self.name, source)
        self._push()

    def live_field_available(self, key: str) -> bool:
        """A reachable charger alone cannot refresh unrelated handle values."""
        if key == "sync_status":
            return True
        if key == "mode" and self._bridge_mode_pending:
            return False
        if key == "toothbrush_state" and self._charger_state_fresh is not None:
            return self._charger_state_fresh
        if key in {
            "toothbrush_state", "time", "sector", "sector_timer", "mode",
            "pressure", "motor_angle_raw", "motor_target_raw",
        }:
            return bool(
                self._advertisement_available or self._direct_available or self.data["live"]
            )
        return self.available

    @callback
    def _async_unavailable(self, _service_info: BluetoothServiceInfoBleak) -> None:
        if self._stopping:
            return
        self._advertisement_available = False
        # Losing advertisements is normal while a live connection owns the
        # slot. Once detached, either transport can bound a missed stop.
        if (
            not self._direct_state_seen
            and not self.data["live"]
            and not (self.charger and self.charger.session_running)
        ):
            last_sample = self._last_motor_sample_at
            if (
                self._session_active
                and self._session_confirmed
                and last_sample is not None
                and time.monotonic() - last_sample >= self._session_pause_grace_seconds
            ):
                _LOGGER.debug(
                    "%s: lost advertisements during a confirmed session", self.name
                )
                self._end_session(last_passive_sample=last_sample)
            else:
                self._discard_unconfirmed_session()
        self._push()

    def _hold_if_timer_reset(self, state: int, seconds: int) -> bool:
        """Wait for forward progress after a possible reset without a stop edge."""
        last_sample = self._last_motor_sample_at
        if (
            last_sample is None
            or not self._session_active
            or not self._session_confirmed
            or self._pending_session is not None
            or state not in PASSIVE_SESSION_ACTIVE_STATES
            or time.monotonic() - last_sample < self._session_pause_grace_seconds
            or self._session_max_time <= SESSION_TIMER_RESET_MAX_SECONDS
        ):
            self._gap_reset_baseline = None
            return False

        baseline = self._gap_reset_baseline
        if baseline is not None and baseline < seconds < self._session_max_time:
            _LOGGER.debug("%s: observed a new brush timer after a missed stop", self.name)
            self._end_session(last_passive_sample=last_sample)
            self._begin_session(
                confirmed=True,
                selection_menu_route=state == 8,
                initial_seconds=seconds,
            )
            return False
        if 0 <= seconds <= SESSION_TIMER_RESET_MAX_SECONDS:
            self._gap_reset_baseline = seconds
            return True
        self._gap_reset_baseline = None
        return False

    def _discard_unconfirmed_session(self) -> None:
        """Forget a menu wake without finalizing its pending predecessor."""
        if not self._session_active or self._session_confirmed:
            return
        self._session_active = False
        self._last_motor_sample_at = None
        self._gap_reset_baseline = None
        self._session_started_monotonic = None
        self._session_timer_baseline = None
        self._session_max_time = 0
        self._late_continuation_candidate = None
        self._resume_timer_baseline = None
        self._resume_saw_selection_menu = False
        self._session_generation_marked = False
        self._tracked_state_raw = None
        self._cancel_charger_ticker()
        self._clear_pressure()
        # Keep the predecessor's finalizer and result token intact. A later
        # timer can still prove continuation during its original pause grace.

    # ---------------------------------------------------------- daily count
    @callback
    def _async_reset_sessions_today(self, now: datetime) -> None:
        """Reset the daily counter at Home Assistant's local midnight."""
        self.prune_history()
        self._sessions_today_date = now.date()
        self._sessions_today_changed = True
        self._pending_legacy_sessions_today = None
        self.data["sessions_today"] = 0
        self._push()

    def _normalize_sessions_today(self, today: date | None = None) -> date:
        """Ensure the in-memory counter belongs to the current local day."""
        local_today = today or dt_util.now().date()
        if self._sessions_today_date != local_today:
            self._sessions_today_date = local_today
            self._sessions_today_changed = True
            self._pending_legacy_sessions_today = None
            self.data["sessions_today"] = 0
        elif self.data.get("sessions_today") is None:
            self.data["sessions_today"] = 0
        return local_today

    def _count_session_for_today(
        self, start: datetime, *, already_counted: bool = False
    ) -> None:
        """Count a newly identified session only on its physical local day."""
        today = self._normalize_sessions_today()
        if already_counted or dt_util.as_local(start).date() != today:
            return
        self.data["sessions_today"] = int(self.data.get("sessions_today") or 0) + 1
        self._sessions_today_changed = True

    def restore_sessions_today(
        self, count: int, count_date: str | date | None
    ) -> None:
        """Restore a date-scoped daily count, including legacy state migration."""
        if self._sessions_today_changed:
            return
        restored_date: date | None = None
        if isinstance(count_date, date):
            restored_date = count_date
        elif isinstance(count_date, str):
            try:
                restored_date = date.fromisoformat(count_date)
            except ValueError:
                restored_date = None

        today = dt_util.now().date()
        if restored_date is not None:
            self._sessions_today_date = today
            self.data["sessions_today"] = count if restored_date == today else 0
            return
        if not self._last_session_restore_complete:
            self._pending_legacy_sessions_today = count
            return
        self._restore_legacy_sessions_today(count, today)

    def complete_last_session_restore(self) -> None:
        """Finish migration once the legacy last-session timestamp is known."""
        self._last_session_restore_complete = True
        if self._pending_legacy_sessions_today is not None and not self._sessions_today_changed:
            count = self._pending_legacy_sessions_today
            self._pending_legacy_sessions_today = None
            self._restore_legacy_sessions_today(count, dt_util.now().date())
        self._push()

    def _restore_legacy_sessions_today(self, count: int, today: date) -> None:
        """Scope an old undated count using its restored last-session time."""
        previous_start = self.data.get("last_session_start")
        keep = (
            isinstance(previous_start, datetime)
            and dt_util.as_local(previous_start).date() == today
        )
        self._sessions_today_date = today
        self.data["sessions_today"] = count if keep else 0

    @property
    def sessions_today_date(self) -> date | None:
        """Return the local date represented by the daily session counter."""
        return self._sessions_today_date

    # --------------------------------------------------------------- active
    @staticmethod
    def _core_gatt_service_is_present(client: BleakClientWithServiceCache) -> bool:
        """Return whether discovery contains the mandatory brush state value."""
        services = getattr(client, "services", None)
        if services is None:
            # Some test/future clients expose services lazily. Let the actual
            # operation decide instead of forcing a destructive rediscovery.
            return True
        get_characteristic = getattr(services, "get_characteristic", None)
        if not callable(get_characteristic):
            return True
        try:
            return get_characteristic(CHAR_STATE) is not None
        except (BleakError, RuntimeError):
            return True

    async def _async_establish_brush_connection(
        self,
        ble_device: Any,
        *,
        disconnected_callback: Any = None,
        max_attempts: int,
        client_class: type[BleakClientWithServiceCache] = BleakClientWithServiceCache,
    ) -> BleakClientWithServiceCache:
        """Connect and perform one uncached rediscovery for a stale GATT table."""
        client = await establish_connection(
            client_class,
            ble_device,
            self.name,
            disconnected_callback=disconnected_callback,
            max_attempts=max_attempts,
        )
        self._missing_smiley_services.pop(client, None)
        handed_off = False
        try:
            if self._core_gatt_service_is_present(client):
                handed_off = True
                return client

            _LOGGER.debug(
                "%s: mandatory FF04 characteristic is absent; refreshing services once",
                self.name,
            )
            clear_cache = getattr(client, "clear_cache", None)
            if callable(clear_cache):
                try:
                    await clear_cache()
                except (BleakError, TimeoutError, RuntimeError) as err:
                    _LOGGER.debug("%s: service cache clear failed: %s", self.name, err)
            await self._async_close_brief_client(client)
            client = None
            client = await establish_connection(
                client_class,
                ble_device,
                self.name,
                disconnected_callback=disconnected_callback,
                max_attempts=max_attempts,
                use_services_cache=False,
            )
            self._missing_smiley_services.pop(client, None)
            if self._core_gatt_service_is_present(client):
                handed_off = True
                return client
            raise BleakError(
                "Mandatory Oral-B FF04 characteristic missing after service rediscovery"
            )
        finally:
            # A timeout/unload can cancel cache recovery before its client is
            # returned to the caller. The helper still owns that connection.
            if client is not None and not handed_off:
                await self._async_close_brief_client(client)

    async def _async_close_brief_client(self, client: BleakClientWithServiceCache) -> None:
        """Release a temporary connection without an unbounded disconnect wait."""
        try:
            async with asyncio.timeout(SYNC_DISCONNECT_TIMEOUT_SECONDS):
                await client.disconnect()
        except (BleakError, TimeoutError) as err:
            _LOGGER.debug("%s: temporary disconnect failed: %s", self.name, err)

    def _schedule_connect(self) -> None:
        if self._stopping:
            return
        if self._client and self._client.is_connected:
            return
        if self._connect_task and not self._connect_task.done():
            return
        self._connect_task = self.hass.async_create_task(self._async_connect())

    def _owns_client(self, client: BleakClientWithServiceCache | None) -> bool:
        return not self._stopping and is_current_client(client, self._client)

    async def _async_connect(self) -> None:
        async with self._connect_lock:
            if self._stopping:
                return
            if self._client and self._client.is_connected:
                return
            if self._client is not None:
                self._detach_direct_client()
            await self._client_cleanup.wait()
            if self._stopping:
                return
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if ble_device is None:
                _LOGGER.debug("%s: no connectable path available", self.name)
                return
            try:
                client = await self._async_establish_brush_connection(
                    ble_device,
                    disconnected_callback=self._on_disconnect,
                    max_attempts=CONNECT_RETRIES,
                )
            except (BleakError, TimeoutError) as err:
                # The single slot is taken (charger or phone app).
                _LOGGER.debug(
                    "%s: could not win connection (%s); staying passive",
                    self.name,
                    err,
                )
                return
            if self._stopping or not client.is_connected:
                self._client_cleanup.start(client)
                await self._client_cleanup.wait()
                return
            self._client = client
            self._direct_state_seen = False
            self._direct_notification_versions.clear()
            self._last_activity = time.monotonic()
            try:
                await self._async_subscribe(client)
                await self._async_initial_reads(client)
            except asyncio.CancelledError:
                await self._async_disconnect()
                raise
            except (BleakError, TimeoutError) as err:
                _LOGGER.debug("%s: setup after connect failed: %s", self.name, err)
                await self._async_disconnect()
                return
            if not self._owns_client(client):
                if self._client is client:
                    await self._async_disconnect()
                return
            self._direct_available = True
            self.data["live"] = True
            self.data["data_source"] = DATA_SOURCE_DIRECT
            self._push()
            _LOGGER.debug("%s: live notifications active", self.name)
            self._watchdog()

    async def _async_subscribe(self, client: BleakClientWithServiceCache) -> None:
        def receive(char: BleakGATTCharacteristic, payload: bytearray) -> None:
            if self._owns_client(client):
                self._on_notify(char, payload)

        for char_uuid in NOTIFY_CHARS:
            if not self._owns_client(client):
                return
            async with asyncio.timeout(BLE_NOTIFY_TIMEOUT_SECONDS):
                await client.start_notify(char_uuid, receive)
        for char_uuid in OPTIONAL_NOTIFY_CHARS:
            if not self._owns_client(client):
                return
            try:
                async with asyncio.timeout(BLE_NOTIFY_TIMEOUT_SECONDS):
                    await client.start_notify(char_uuid, receive)
            except (BleakError, TimeoutError) as err:
                _LOGGER.debug(
                    "%s: optional notification %s unavailable: %s",
                    self.name,
                    char_uuid[4:8],
                    err,
                )

    async def _async_initial_reads(self, client: BleakClientWithServiceCache) -> None:
        async def read(
            uuid: str, label: str, *, session_value: bool = False
        ) -> bytearray | None:
            if not self._owns_client(client):
                return None
            version = self._direct_notification_versions.get(uuid)
            face_generation = self._session_face_generation
            value = await self._async_sync_read(client, uuid, label)
            if (
                self._owns_client(client)
                and self._direct_notification_versions.get(uuid) == version
                and (not session_value or self._session_face_generation == face_generation)
            ):
                return value
            return None

        battery_versions = self._battery_field_versions.copy()
        status = await read(CHAR_STATUS_BLOB, "status")
        if self._apply_battery_status(
            status, DATA_SOURCE_DIRECT, read_versions=battery_versions
        ):
            self._mark_maintenance_sync_success()
        self._apply_device_info(await read(CHAR_MODEL_ID, "device info"))
        self._apply_pacer(await read(CHAR_PACER, "pacer"))
        self._apply_available_modes(await read(CHAR_AVAILABLE_MODES, "available modes"))
        self._apply_refill(await read(CHAR_REFILL_REMAINDER, "refill remainder"))
        self._apply_ring_color(await read(CHAR_RING_COLOR, "SmartRing color"))
        self._apply_smiley(
            await read(CHAR_SMILEY, "smiley", session_value=True), source=DATA_SOURCE_DIRECT
        )
        self._apply_pressure(
            await read(CHAR_PRESSURE, "pressure", session_value=True), DATA_SOURCE_DIRECT
        )
        brushing_time = await read(CHAR_BRUSH_TIME, "brushing time", session_value=True)
        if brushing_time is not None and len(brushing_time) >= 2:
            self.data["time"] = _decode_time(brushing_time[0], brushing_time[1])

    def _on_notify(self, char: BleakGATTCharacteristic, payload: bytearray) -> None:
        self._last_activity = time.monotonic()
        uuid = str(char.uuid)
        if (
            payload
            and uuid != CHAR_STATUS_BLOB
            and (uuid != CHAR_BRUSH_TIME or len(payload) >= 2)
        ):
            self._mark_direct_sample(uuid)
        if uuid == CHAR_BRUSH_TIME and len(payload) >= 2:
            seconds = _decode_time(payload[0], payload[1])
            # Preserve the direct path's existing minute carry handling.
            # An out-of-range timer must not poison the maximum at stop.
            if seconds > MAX_SESSION_SECONDS:
                return
            if self._session_active:
                if self._hold_if_timer_reset(RUNNING_STATE, seconds):
                    return
                self._last_motor_sample_at = self._last_activity
            self.data["time"] = seconds
            if payload[1] < 60 and self._direct_state_seen and self._unconfirmed_menu():
                if self._direct_menu_seconds is not None and seconds > self._direct_menu_seconds:
                    self._menu_sample = time.monotonic()
                    self._arm_menu_timer()
                self._direct_menu_seconds = seconds
            self._track_session_time(self.data["time"], confirm_session=True)
            self._update_pacer_progress()
        elif uuid == CHAR_STATE and payload:
            self._direct_state_seen = True
            self.data["data_source"] = DATA_SOURCE_DIRECT
            self._apply_state(payload[0])
            if self._session_active and self._last_motor_sample_at is None:
                self._last_motor_sample_at = self._last_activity
            if payload[0] in RELEASE_STATES:
                self._schedule_release()
            elif payload[0] in AWAKE_STATES:
                self._cancel_direct_task("_disconnect_task")
        elif uuid == CHAR_MODE and payload:
            self._apply_mode(payload[0])
        elif uuid == CHAR_SECTOR and payload:
            self._apply_ff09_sector(
                payload[0],
                payload[2] if len(payload) >= 3 else None,
                payload[1] if len(payload) >= 2 else None,
            )
        elif uuid == CHAR_PRESSURE and payload:
            self._apply_pressure(payload, DATA_SOURCE_DIRECT)
        elif uuid == CHAR_STATUS_BLOB:
            if self._apply_battery_status(payload, DATA_SOURCE_DIRECT):
                self._mark_maintenance_sync_success()
        elif uuid == CHAR_SMILEY:
            # A real notification contradicts earlier missing-table evidence.
            if self._client is not None:
                self._missing_smiley_services.pop(self._client, None)
            self._apply_smiley(payload, source=DATA_SOURCE_DIRECT)
        self._push()

    def _mark_direct_sample(self, uuid: str) -> None:
        self._direct_notification_versions[uuid] = (
            self._direct_notification_versions.get(uuid, 0) + 1
        )

    # ------------------------------------------------------ iO Sense bridge
    def _charger_discovered(self, charger: IOSenseBridge) -> None:
        """Attach a locally verified iO Sense paired to this brush."""
        self._charger_association_generation += 1
        self._clear_charger_record()
        self.data["sync_status"] = "inactive"
        self._stop_timer.clear()
        self.data["charger_address"] = charger.address
        self._push()

    def _charger_unmatched(self) -> None:
        """Resume the normal passive fallback when pairing is no longer verified."""
        self._charger_association_generation += 1
        self._clear_charger_record()
        if self.mode != CONNECTION_MODE_LIVE:
            self.data["sync_status"] = "waiting"
        self._arm_sync_wakeup()
        self._push()

    @property
    def charger_continuation_pending(self) -> bool:
        """Return whether a resumed stream still needs native timer evidence."""
        return (
            self._session_active and self._pending_session is not None
            and self._continuation_reads < CHARGER_CONTINUATION_TIMER_ATTEMPTS
        )

    def plausible_recovery(
        self, owner: _PendingSession | None, initial: int, current: int, now: float
    ) -> bool:
        """Accept continuing progress or a clear reset within the existing pause grace."""
        anchor = self._charger_timer_anchor
        if (
            owner is not self._pending_session
            or owner is None
            or anchor is None
            or not self._pending_bridge_loss
        ):
            return False
        if initial < owner.duration:
            return (
                current < owner.duration
                and initial <= now - self._pending_bridge_stop + SESSION_TIMER_RESET_MAX_SECONDS
                and (
                    initial <= SESSION_TIMER_RESET_MAX_SECONDS
                    or owner.duration - current > SESSION_TIMER_RESET_MAX_SECONDS
                )
            )
        return (
            initial > owner.duration
            and current <= anchor[0] + now - anchor[1] + SESSION_TIMER_RESET_MAX_SECONDS
        )

    def _continuation_read_finished(self) -> None:
        """Count attempts, including missing packets, against the existing budget."""
        self._continuation_reads += 1
        if self._continuation_overdue and not self.charger_continuation_pending:
            self._continuation_overdue = False
            self._finalize_pending_session()

    def _charger_session_started(self, *, confirmed: bool = False) -> None:
        """Start session tracking from charger-native state."""
        self.data["data_source"] = DATA_SOURCE_CHARGER
        self.data["live"] = True
        # Keep ticking from the predecessor until native evidence arrives.
        # Neither the displayed estimate nor its ticks enter session history.
        pending = self._pending_session
        takeover = self._session_active and self._session_confirmed
        fresh_menu = self.data["state_raw"] == 8 and not takeover and pending is None
        now = time.monotonic()
        self._live_dock = self._live_pickup = None
        self._bridge_resumed_at = now if pending else None
        seconds = (self.data.get("time") or 0) if pending or takeover else 0
        self.data["time"] = seconds
        if not takeover:
            self.data["sector"] = "no_sector"
            self.data["sector_timer"] = 0
            self._pacer_anchor = None
        self._charger_timer_anchor = (seconds, now)
        self._last_linked_run = None
        self._charger_timer_stalled = False
        self._charger_estimate_limit = None
        self._apply_state(RUNNING_STATE, confirm_session=confirmed)
        # Without a known start this may be a late join. Accept its first
        # native timer immediately, even when already minutes into the run.
        baseline = (seconds, now) if fresh_menu or takeover else None
        if pending:
            # Even a continuing timer cannot have advanced by more than
            # the pause window. Lower reset samples go to the tracker below.
            baseline = (pending.duration, now - self._session_pause_grace_seconds)
        self._bridge_join = (
            (self._session_start, now)
            if baseline is None and not self._session_started_via_selection_menu
            else None
        )
        self._bridge_timer = TimerValidator(accepted=baseline)
        self._bridge_sector = SectorValidator()
        self._continuation_reads = 0
        self._continuation_overdue = False
        self._bridge_mode_pending = True
        self._session_mode = None
        self._start_charger_ticker()
        self._push()

    def _charger_session_ended(
        self, *, sampled_at: float | None = None, lost: bool = False
    ) -> None:
        """Finish the locally reconstructed charger-bridge session."""
        quiet_state = (
            4 if self.charger and self.charger.data.get("brush_charging") else 2
        )
        # Don't add the wait for a quiet reply to the display. Keep ticks
        # already shown and use receipt time for the grace and summary windows.
        self._advance_charger_timer(sampled_at=sampled_at)
        self._cancel_charger_ticker()
        self._apply_state(quiet_state)
        self._pending_bridge_stop = time.monotonic()
        observed = self._pending_bridge_stop if sampled_at is None else sampled_at
        anchor = self._charger_timer_anchor
        self._summary_window = None
        if quiet_state == 2 and anchor and anchor[0] > 0 and not self._live_dock:
            self._summary_window = SummaryWindow(
                anchor=anchor,
                observed=observed,
                received=self._pending_bridge_stop,
                lost=lost,
                last_run=self._last_linked_run,
                association=self._charger_association_generation,
            )
        self._pending_bridge_loss = lost
        if quiet_state == 2:
            self._bridge_idle_since = self._pending_bridge_stop
        self._live_dock = self._live_pickup = None
        self._charger_state_fresh = True if quiet_state == 4 else None
        self._bridge_timer = TimerValidator()
        self._bridge_sector = SectorValidator()
        self._bridge_resumed_at = None
        self._bridge_join = None
        self.data["live"] = False
        self._push()

    async def _async_apply_charger_passthrough(
        self, short_uuid: str, payload: bytes | bytearray
    ) -> None:
        """Apply a read-only brush value forwarded by the iO Sense."""
        if self._stopping:
            return
        raw = bytes(payload)
        if short_uuid == "FF29" or (short_uuid == "FF22" and len(raw) >= 4):
            generation = (self._session_generation, self._session_face_generation)
            if self._charger_record_generation != generation:
                self._clear_charger_record()
                self._charger_record_generation = generation
        self.data["data_source"] = DATA_SOURCE_CHARGER
        if short_uuid == "FF04" and raw:
            self._apply_state(raw[0])
        elif short_uuid == "FF02":
            self._apply_device_info(raw)
        elif short_uuid == "FF05":
            if self._apply_battery_status(raw, DATA_SOURCE_CHARGER):
                self._mark_maintenance_sync_success()
        elif short_uuid == "FF07" and raw:
            if MODES.get(raw[0]) not in (None, "off", "settings"):
                self._apply_mode(raw[0])
        elif short_uuid == "FF08" and len(raw) >= 2:
            seconds = _decode_time(raw[0], raw[1])
            if raw[1] >= 60 or seconds > MAX_SESSION_SECONDS:
                _LOGGER.debug("%s: invalid bridge timer %s", self.name, raw.hex())
                return
            now = time.monotonic()
            previous = self._bridge_timer.accepted
            pending = self._pending_session
            if self._session_active and self._session_confirmed:
                if pending and previous:
                    if previous[0] < pending.duration <= seconds:
                        # Discard an isolated low before the continuation.
                        self._resume_timer_baseline = None
                        self._bridge_timer = TimerValidator(
                            accepted=(pending.duration, previous[1])
                        )
                    elif seconds < previous[0]:
                        # The tracker itself needs both reset samples. Do not
                        # consume the first one in a second rollback filter.
                        self._bridge_timer = TimerValidator()
                candidate = self._bridge_timer.candidate
                if not self._bridge_timer.accept(seconds, now):
                    _LOGGER.debug("%s: held suspect bridge timer %s", self.name, seconds)
                    return
                corrected = previous is not None and seconds < previous[0] and pending is None
                dock, pickup = self._live_dock, self._live_pickup
                if pickup is not None:
                    self._live_dock = self._live_pickup = None
                if (
                    corrected and dock is not None and pickup is not None
                    # A final timer reply can coincide with docking or
                    # arrive while docked, before the next pickup.
                    and previous[1] <= pickup
                    and candidate is not None and candidate[1] >= pickup
                    and previous[0] - seconds > SESSION_TIMER_RESET_MAX_SECONDS
                    and seconds <= now - pickup + SESSION_TIMER_RESET_MAX_SECONDS
                ):
                    # The motor stopped and restarted between status reads.
                    # Only a validated reset after both edges separates runs.
                    self._end_session(last_passive_sample=dock)
                    self._bridge_mode_pending = True
                    self._bridge_join = self._bridge_resumed_at = None
                    self._bridge_sector = SectorValidator()
                    self.data.update(sector="no_sector", sector_timer=0)
                    self._pacer_anchor = None
                    self._begin_session(confirmed=True, initial_seconds=seconds)
                    self._start_charger_ticker()
                elif corrected:
                    # The native timer changed course without a session boundary.
                    _LOGGER.debug(
                        "%s: bridge timer correction from %ss displayed to %ss "
                        "(last accepted %ss, %.1fs ago)",
                        self.name, self.data.get("time"), seconds, previous[0],
                        now - previous[1],
                    )
                    self._session_max_time = seconds
                if self._bridge_join is not None and (previous is None or corrected):
                    # Only the native clock can date a late join. Subtract the
                    # read delay and undo the estimate if that clock rolls back.
                    joined, observed = self._bridge_join
                    offset = max(0, seconds - round(now - observed))
                    self._session_start = joined - timedelta(seconds=offset)
                    self._session_started_monotonic = observed - offset
            self._track_session_time(seconds, confirm_session=True)
            if (
                self._pending_session is None or seconds >= self._pending_session.duration
                or (previous is not None and previous[0] < seconds)
            ):
                # A pending resume can use a synthetic baseline from the old run.
                same_run = self._session_active and self._session_confirmed and pending is None
                self._set_charger_timer(seconds, now, previous if same_run else None)
        elif short_uuid == "FF09" and len(raw) >= 3:
            if not (self._session_active and self._session_confirmed) or self._bridge_sector.accept(
                raw[0], raw[2], self.data.get("number_of_sectors")
            ):
                self._apply_ff09_sector(raw[0], raw[2], raw[1])
        elif short_uuid == "FF0A":
            self._apply_smiley(raw, source=DATA_SOURCE_CHARGER)
        elif short_uuid == "FF0B" and raw:
            self._apply_pressure(raw, DATA_SOURCE_CHARGER)
        elif short_uuid == "FF22" and len(raw) >= 4:
            self._charger_session_rtc = raw
            self._charger_session_rtc_sampled_at = dt_util.utcnow()
        elif short_uuid == "FF25":
            self._apply_available_modes(raw)
        elif short_uuid == "FF26":
            self._apply_pacer(raw)
        elif short_uuid == "FF29":
            self._charger_session_record = raw
            self._charger_session_record_sampled_at = dt_util.utcnow()
        elif short_uuid == "FF2B":
            self._apply_ring_color(raw)
        elif short_uuid == "FF2D":
            self._apply_refill(raw)

        if (
            self._charger_session_record
            and self._charger_session_rtc
            and self._pending_session is None
        ):
            record, rtc = self._charger_session_record, self._charger_session_rtc
            record_sampled_at = self._charger_session_record_sampled_at
            rtc_sampled_at = self._charger_session_rtc_sampled_at
            generation = self._charger_record_generation
            self._clear_charger_record()
            await self._async_apply_deferred_charger_session_record(
                record,
                rtc,
                record_sampled_at,
                rtc_sampled_at,
                generation=generation,
                association=self._charger_association_generation,
            )
        self._push()

    @property
    def _brush_identity(self) -> BrushIdentity:
        return BrushIdentity(
            self.data["model_id"], self.data["protocol_version"], self.data["firmware_revision"]
        )

    def needs_charger_record_retry(self) -> bool:
        """Check the pending stop without publishing or consuming the cached pair."""
        pending = self._pending_session
        if (
            self._stopping
            or self._session_active
            or self._pending_bridge_loss
            or pending is None
            or pending.source != DATA_SOURCE_CHARGER
            or pending.logical_generation != self._session_generation
            or pending.face_generation != self._session_face_generation
        ):
            return False
        if self._brush_identity.features.decoder is None:
            return False
        return not self._matches_pending_record(
            self._charger_session_record,
            self._charger_session_rtc,
            self._charger_session_rtc_sampled_at,
        )

    def _matches_pending_record(
        self, payload: bytes | None, clock: bytes | None, sampled_at: datetime | None
    ) -> bool:
        """Check record identity and start time using the same clock as reconciliation."""
        pending = self._pending_session
        if not payload or not clock or len(clock) < 4 or sampled_at is None or pending is None:
            return False
        record = decode_session_record(
            payload,
            protocol_version=self.data.get("protocol_version"),
            model_id=self.data.get("model_id"),
            firmware_revision=self.data.get("firmware_revision"),
        ).value
        if not record:
            return False
        stamp = int(record["session_timestamp"])
        duration = int(record["duration"])
        age = int.from_bytes(clock[:4], "little") - stamp
        if stamp <= 0 or not 0 < duration <= MAX_SESSION_SECONDS or age < duration:
            return False
        key = (stamp, int(record["session_id"]), int(record["user_id"]))
        return key not in self._session_record_keys and _matches_observation(
            sampled_at - timedelta(seconds=age), duration, pending.start, pending.duration
        )

    def accept_charger_retry(self, record: bytes, clock: bytes, record_at: datetime) -> None:
        """Keep the replacement pair only if it resolves this pending stop."""
        now = dt_util.utcnow()
        if not self._matches_pending_record(record, clock, now):
            return
        self._charger_session_record = record
        self._charger_session_rtc = clock
        self._charger_session_record_sampled_at = record_at
        self._charger_session_rtc_sampled_at = now
        self._charger_record_generation = (self._session_generation, self._session_face_generation)

    def _clear_charger_record(self) -> None:
        self._charger_session_record = None
        self._charger_session_record_sampled_at = None
        self._charger_session_rtc = None
        self._charger_session_rtc_sampled_at = None
        self._charger_record_generation = None

    def _schedule_deferred_charger_session_record(self) -> None:
        """Apply a charger record only after its physical stop is finalized."""
        if (
            self._pending_session is not None
            or not self._charger_session_record
            or not self._charger_session_rtc
            or self._stopping
        ):
            return
        record, rtc = self._charger_session_record, self._charger_session_rtc
        record_sampled_at = self._charger_session_record_sampled_at
        rtc_sampled_at = self._charger_session_rtc_sampled_at
        generation = self._charger_record_generation or (
            self._session_generation, self._session_face_generation
        )
        self._clear_charger_record()
        task = self.hass.async_create_background_task(
            self._async_apply_deferred_charger_session_record(
                record,
                rtc,
                record_sampled_at,
                rtc_sampled_at,
                generation=generation,
                association=self._charger_association_generation,
            ),
            "oralb_live_deferred_session_record",
        )
        self._deferred_records.add(task)
        task.add_done_callback(self._deferred_records.discard)

    async def async_prepare_unload(self) -> None:
        """Let an already received record refine the stop before sensors unload."""
        self.publish_stopped_session()
        if self._deferred_records:
            await asyncio.gather(*self._deferred_records)

    async def _async_apply_deferred_charger_session_record(
        self,
        record: bytes,
        rtc: bytes,
        record_sampled_at: datetime | None,
        rtc_sampled_at: datetime | None,
        *,
        generation: tuple[int, int] | None = None,
        association: int | None = None,
    ) -> None:
        """Reconcile one retained charger record after logical finalization."""
        current = (self._session_generation, self._session_face_generation)
        generation = current if generation is None else generation
        if self._stopping or generation != current:
            return
        if association is None:
            association = self._charger_association_generation
        if association != self._charger_association_generation:
            return
        result = await self._async_apply_session_record(
            record,
            rtc,
            record_sampled_at=record_sampled_at,
            rtc_sampled_at=rtc_sampled_at,
            charger_association=association,
        )
        if (
            result in _SESSION_SYNC_RESOLVED_RESULTS
            and self._session_generation == generation[0]
            and self._charger_association_generation == association
        ):
            self._session_pending_sync = False
            self._processed_session_generation = generation[0]
            self._reset_session_sync_retry()
            self._push()

    def _charger_status_polled(self, *, running: bool, sampled_at: float | None = None) -> None:
        """Limit estimates after a missed poll without inferring a motor stop."""
        if running:
            when = time.monotonic() if sampled_at is None else sampled_at
            # Require positive motor samples all the way from the timer.
            # A single run reply after a long gap cannot fill that gap.
            if self._last_linked_run is not None:
                if when > self._last_linked_run + CHARGER_LIVE_RESPONSE_TIMEOUT_SECONDS:
                    self._last_linked_run = None
                elif self._last_linked_run < when <= time.monotonic():
                    self._last_linked_run = when
            self._charger_estimate_limit = None
        elif self._charger_estimate_limit is None and self._charger_timer_anchor:
            # Allow one normal status interval from the latest timer reading.
            # Further missed polls cannot extend this allowance.
            interval = CHARGER_BRUSH_STATUS_EVERY_TICKS * CHARGER_BRIDGE_INTERVAL_SECONDS
            self._charger_estimate_limit = self._charger_timer_anchor[0] + int(interval)

    def _set_charger_timer(
        self, seconds: int, now: float, previous: tuple[int, float] | None
    ) -> None:
        """Rebase on every accepted FF08, keeping display ticks out of history."""
        displayed = self.data.get("time") or 0
        # After a missed status, a timer that advanced much less than wall
        # time may already be final. Correct once and wait for progress or run.
        late_correction = (
            self._charger_estimate_limit is not None
            and previous is not None and 0 < previous[0] < seconds < displayed
            and now - previous[1] - (seconds - previous[0]) > _BRIDGE_DISPLAY_JITTER_SECONDS
        )
        # A quick duplicate cannot lift a limit on its own.
        if previous is None or seconds != previous[0]:
            self._charger_estimate_limit = seconds if late_correction else None
        # A repeat after several ticks can be the final value before the
        # motor status poll. Correct it once and wait for native progress.
        self._charger_timer_stalled = (
            previous is not None and seconds == previous[0] and seconds > 0
            and (
                self._charger_timer_stalled
                or now - previous[1] >= _BRIDGE_DISPLAY_JITTER_SECONDS
            )
        )
        self._charger_timer_anchor = (seconds, now)
        self._last_linked_run = now
        # With actual forward progress, let the clock catch up to a small
        # display lead. Never mask a native rollback or a session boundary.
        hold_display = (
            not late_correction and previous is not None and 0 < previous[0] < seconds
            and 0 < displayed - seconds <= _BRIDGE_DISPLAY_JITTER_SECONDS
        )
        if previous is not None and previous[0] <= seconds < displayed:
            _LOGGER.debug(
                "%s: bridge display %ss, native timer %ss after %.3fs, "
                "holding display %s, estimates paused %s",
                self.name, displayed, seconds, now - previous[1],
                hold_display, self._charger_timer_stalled or late_correction,
            )
        self.data["time"] = displayed if hold_display else seconds
        self._update_pacer_progress()

    def _advance_charger_timer(self, *, sampled_at: float | None = None) -> None:
        """Advance the display independently of history reconciliation."""
        if (
            not self._session_active or self._charger_timer_anchor is None
            or self._charger_timer_stalled
        ):
            return
        anchor, observed = self._charger_timer_anchor
        now = time.monotonic() if sampled_at is None else sampled_at
        estimated = anchor + int(now - observed)
        if self._charger_estimate_limit is not None:
            estimated = min(estimated, self._charger_estimate_limit)
        if estimated > (self.data.get("time") or 0):
            self.data["time"] = estimated
        self._update_pacer_progress()

    def _start_charger_ticker(self) -> None:
        """Advance time and pacer state independently of BLE request latency."""
        if self._charger_tick_task and not self._charger_tick_task.done():
            return
        self._charger_tick_task = self.hass.async_create_task(
            self._async_charger_tick_loop()
        )

    def _cancel_charger_ticker(self) -> None:
        if self._charger_tick_task and not self._charger_tick_task.done():
            self._charger_tick_task.cancel()
        self._charger_tick_task = None

    async def _async_charger_tick_loop(self) -> None:
        """Publish a stable one-second timer even while bridge reads are slow."""
        next_tick = time.monotonic()
        try:
            while not self._stopping and self._session_active:
                next_tick += 1.0
                await asyncio.sleep(max(0.0, next_tick - time.monotonic()))
                if self._stopping or not self._session_active:
                    return
                self._expire_pressure(time.monotonic())
                self._advance_charger_timer()
                self.data["data_source"] = DATA_SOURCE_CHARGER
                self.data["live"] = True
                self._push()
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------- charger-priority sync
    def _reset_session_sync_retry(self) -> None:
        """Reset deferred retry state after success or a new generation."""
        self._session_sync_retry_count = 0
        self._session_sync_retry_not_before = 0.0

    def _reset_maintenance_sync_retry(self) -> None:
        """Reset battery/status retry state after a fresh valid FF05."""
        self._maintenance_sync_retry_count = 0
        self._maintenance_sync_retry_not_before = 0.0

    def _maintenance_sync_due(self, now: float) -> bool:
        """Return whether current-value maintenance is due."""
        return (
            self._maintenance_pending
            or self._last_sync_ok == 0.0
            or now - self._last_sync_ok >= PERIODIC_SYNC_INTERVAL_SECONDS
        )

    def _mark_maintenance_sync_success(self) -> None:
        """Record a fresh valid battery/status read independently of FF29."""
        self._last_sync_ok = time.monotonic()
        self._maintenance_pending = False
        self._reset_maintenance_sync_retry()
        if self._session_generation == 0:
            self._session_pending_sync = False

    def _defer_maintenance_sync(self) -> None:
        """Back off a failed maintenance read without losing session state."""
        retry_index = min(
            self._maintenance_sync_retry_count,
            len(SESSION_SYNC_RETRY_BACKOFF_SECONDS) - 1,
        )
        retry_delay = SESSION_SYNC_RETRY_BACKOFF_SECONDS[retry_index]
        self._maintenance_sync_retry_count = min(
            self._maintenance_sync_retry_count + 1,
            len(SESSION_SYNC_RETRY_BACKOFF_SECONDS),
        )
        self._maintenance_sync_retry_not_before = time.monotonic() + retry_delay
        self._maintenance_pending = True

    def _session_sync_resolved(self) -> bool:
        """Return whether the current observed generation was applied."""
        return (
            self._session_generation > 0
            and self._processed_session_generation >= self._session_generation
        )

    def _maybe_schedule_sync(self) -> None:
        """Rate-limited trigger for a post-session / periodic sync."""
        if self._stopping or (self.charger and self.charger.address):
            return
        if self._sync_task and not self._sync_task.done():
            return
        self._arm_sync_wakeup()
        now = time.monotonic()
        if now - self._last_sync_attempt < SYNC_MIN_INTERVAL_SECONDS:
            return
        session_due = (
            self._session_generation > self._processed_session_generation
            and now >= self._session_sync_retry_not_before
            and now >= self._session_record_not_before
        )
        maintenance_due = (
            self._maintenance_sync_due(now)
            and now >= self._maintenance_sync_retry_not_before
        )
        if not session_due and not maintenance_due:
            return
        maintenance_revision = self._maintenance_revision
        self._sync_task = self.hass.async_create_background_task(
            self._async_sync_sequence(), "oralb_live_sync_sequence"
        )
        self._sync_task.add_done_callback(
            lambda task: self._sync_finished(task, maintenance_revision)
        )

    def _sync_finished(self, _task: asyncio.Task, maintenance_revision: int) -> None:
        # Only a newer request can trigger immediately. An unavailable device
        # with recent history must not turn task completion into a busy loop.
        if (
            self._maintenance_revision != maintenance_revision
            and self._fresh_sync_window()
        ):
            self._maybe_schedule_sync()
        else:
            self._arm_sync_wakeup()

    @property
    def stop_timer(self) -> dict[str, Any]:
        """Return the optional automatic sample for the current stop."""
        return self._stop_timer.copy()

    def _set_sync_status(self, state: str) -> None:
        """Report automatic brief sync independently of session imports."""
        if self._stopping or self.mode == CONNECTION_MODE_LIVE or (
            self.charger and self.charger.address
        ):
            return
        if self.data["sync_status"] != state:
            self.data["sync_status"] = state
            self._push()

    def _request_battery_refresh(self) -> None:
        """A new stop must not be consumed by an older read or retry wait."""
        self._maintenance_revision += 1
        self._stop_timer.clear()
        if not (self.charger and self.charger.address):
            self.data["sync_status"] = "waiting"
        self._maintenance_pending = True
        self._reset_maintenance_sync_retry()
        if self._sync_waiting and self._sync_task and not self._sync_task.done():
            self._sync_task.cancel()

    async def _async_sync_delay(self, seconds: float) -> None:
        self._sync_waiting = True
        try:
            await asyncio.sleep(seconds)
        finally:
            self._sync_waiting = False

    def _arm_sync_wakeup(self) -> None:
        """Recheck history even when HA suppresses unchanged advertisements."""
        if self._sync_wakeup:
            self._sync_wakeup.cancel()
            self._sync_wakeup = None
        if self._stopping or self.mode == CONNECTION_MODE_LIVE:
            return
        if self.charger and self.charger.address:
            return
        now = time.monotonic()
        cooldown = self._last_sync_attempt + SYNC_MIN_INTERVAL_SECONDS
        maintenance_at = (
            self._maintenance_sync_retry_not_before
            if self._maintenance_sync_due(now)
            else self._last_sync_ok + PERIODIC_SYNC_INTERVAL_SECONDS
        )
        deadlines = [max(cooldown, maintenance_at)]
        if self._session_generation > self._processed_session_generation:
            deadlines.append(
                max(
                    cooldown,
                    self._session_record_not_before,
                    self._session_sync_retry_not_before,
                )
            )
        delay = min(deadlines) - now
        # When already due but asleep/stale, poll history at a bounded cadence.
        # There is no connection without a new, recent quiet packet.
        if delay <= 0:
            delay = SYNC_ADVERTISEMENT_MAX_AGE_SECONDS
        self._sync_wakeup = self.hass.loop.call_later(delay, self._sync_history_wakeup)

    @callback
    def _sync_history_wakeup(self) -> None:
        self._sync_wakeup = None
        if self._fresh_sync_window():
            self._maybe_schedule_sync()
        else:
            self._arm_sync_wakeup()

    def _fresh_sync_window(self) -> bool:
        """Authorize a short read only from recent quiet, connectable history."""
        return self._sync_window_blocker() is None

    def _owns_brief_sync(self, association: int) -> bool:
        """Retain direct maintenance authority across an awaited read."""
        return (
            not self._stopping
            and self._charger_association_generation == association
            and not (self.charger and self.charger.address)
        )

    def _sync_window_blocker(
        self, *, expected: BrushIdentity | None = None, connected: bool = False,
        charging_only: bool = False,
    ) -> str | None:
        if self._stopping or self.mode == CONNECTION_MODE_LIVE:
            return "brief sync is inactive"
        if self.charger and self.charger.address:
            return "iO Sense owns brush sync"
        # A connected handle may stop advertising. Still reject conflicting
        # packets and rely on FF02 and FF04 before selecting any record.
        allow_silence = expected is not None and connected
        max_age = float("inf") if allow_silence else SYNC_ADVERTISEMENT_MAX_AGE_SECONDS
        for connectable in (False, True):
            info = bluetooth.async_last_service_info(
                self.hass, self.address, connectable=connectable
            )
            history = "connectable" if connectable else "overall"
            if info is None:
                if allow_silence:
                    continue
                return f"no {history} advertisement"
            if (
                self._sync_started_at is not None
                and not self._fresh_advertisement_seen
                and info.time <= self._sync_started_at
            ):
                return f"{history} advertisement is from before setup"
            age = time.monotonic() - info.time
            payload = info.manufacturer_data.get(ORALB_MANUFACTURER_ID)
            if not 0 <= age <= max_age:
                return f"{history} advertisement age is {age:.1f}s"
            if not payload or len(payload) < 11:
                return f"{history} advertisement lacks brush data"
            if expected is not None and _advertised_identity(payload) != expected:
                return "conflicting brush identity"
            if expected is not None and payload[ADV_IDX_STATE] == 8:
                return "the mode menu is open (state 8). Put the handle on its regular charger."
            if charging_only and payload[ADV_IDX_STATE] != 4:
                return "place the handle on its regular charger and wait for charging"
            if payload[ADV_IDX_STATE] not in SYNC_STATES:
                return f"{history} advertisement has brush state {payload[ADV_IDX_STATE]}"
        return None

    async def async_probe_protocol6(self, *, include_older: bool) -> dict[str, Any]:
        """Compare selected sessions without importing them."""
        return await self._async_manual_operation("selection", include_older=include_older)

    async def async_reset_brush_head(self) -> dict[str, Any]:
        """Reset a newly replaced head on a supported handle."""
        return await self._async_manual_operation("head_reset")

    async def _async_manual_operation(
        self, operation: Literal["selection", "head_reset"], *, include_older: bool = False
    ) -> dict[str, Any]:
        """Reserve one connection now or fail. Never queue a future write."""
        resetting = operation == "head_reset"
        if self._sync_waiting:
            if self.data["sync_status"] == "retrying":
                raise ManualError("Background sync is waiting to retry. Check Sync status.")
            raise ManualError("Waiting for the brushing session to settle.")
        if self._manual_task is not None or self._connect_lock.locked() or (
            self._sync_task and not self._sync_task.done()
        ):
            raise ManualError("Brush is busy. Wait for the current sync to finish.")
        if self.mode != CONNECTION_MODE_CHARGER:
            raise ManualError("Select Charger/app compatible mode first.")
        generation = self._session_generation
        association = self._charger_association_generation

        info = bluetooth.async_last_service_info(self.hass, self.address, connectable=True)
        payload = info.manufacturer_data.get(ORALB_MANUFACTURER_ID) if info else None
        if not payload or len(payload) < 11:
            raise ManualError("Wake the handle and place it on its regular charger.")
        expected = _advertised_identity(payload)
        if resetting and not expected.features.head_reset:
            raise ManualError("Brush head reset is unavailable on this model or firmware.")
        if not resetting and not expected.features.manual_selection:
            raise ManualError("Session selection is unavailable on this model or firmware.")

        def guard(*, connected: bool = True) -> None:
            if blocker := self._sync_window_blocker(
                expected=expected, connected=connected, charging_only=resetting
            ):
                raise ManualError(f"Cannot test now: {blocker}")
            if (
                not self._owns_brief_sync(association)
                or self._session_generation != generation
                or self._session_active or self._pending_session is not None
                or time.monotonic() < self._session_record_not_before
            ):
                raise ManualError("Wait for the handle and session to settle.")

        async def run() -> dict[str, Any]:
            if self._connect_lock.locked() or (self._sync_task and not self._sync_task.done()):
                raise ManualError("Brush is busy. Wait for the current sync to finish.")
            async with self._connect_lock:
                guard(connected=False)
                if time.monotonic() - self._last_sync_attempt < SYNC_MIN_INTERVAL_SECONDS:
                    raise ManualError("Wait at least 60 seconds after the last connection attempt.")
                device = bluetooth.async_ble_device_from_address(
                    self.hass, self.address, connectable=True
                )
                if device is None:
                    raise ManualError("No connectable brush found.")
                self._last_sync_attempt = time.monotonic()
                client = None
                try:
                    async with manual_step("connecting to the brush", SLOW_CONNECT_SECONDS):
                        client = await self._async_establish_brush_connection(
                            device, max_attempts=1, client_class=SlowConnectClient
                        )
                    if resetting:
                        report, reading = await reset_head(client, guard, expected)
                        self._apply_refill(reading)
                        self._push()
                        return report
                    report = await inspect_records(
                        client, guard, include_older=include_older, expected=expected,
                    )
                    guard()
                    # Compare only the local observation still owned by this generation.
                    # Never create a date or a candidate identity from duration alone.
                    recent = self._recent_finalized_session
                    if (
                        recent is not None
                        and recent.logical_generation == generation
                        and recent.source == DATA_SOURCE_ADVERTISEMENT
                        and recent.start == self.data["last_session_start"]
                        and recent.duration == self.data["last_session_duration"]
                    ):
                        # Opening the mode menu retires a display face, but
                        # only confirmed brushing advances logical generation.
                        report["local_duration"] = recent.duration
                        report.update({f"sync_{key}": value for key, value in self._stop_timer.items()})
                        latest = report["records"][0]
                        if latest["status"] == "candidate":
                            report["selected_minus_local_seconds"] = (
                                latest["duration"] - recent.duration
                            )
                            if recent.mode not in (None, "off", "settings"):
                                report["mode_matches_local"] = (
                                    MODES.get(latest["mode"]) == recent.mode
                                )
                    return report
                finally:
                    if client is not None:
                        await self._async_close_brief_client(client)

        self._manual_task = self.hass.async_create_task(
            run(), f"oralb_live_{operation}", eager_start=False
        )
        try:
            return await self._manual_task
        except (BleakError, TimeoutError, OSError, RuntimeError) as err:
            if resetting:
                raise ManualError("Bluetooth interrupted. Check the counters before trying again.") from err
            raise ManualError("Bluetooth test interrupted. No records were imported.") from err
        finally:
            self._manual_task = None

    async def _async_sync_sequence(self) -> None:
        """Sync every session generation, including back-to-back sessions."""
        while not self._stopping:
            now = time.monotonic()
            target_generation = self._session_generation
            session_outstanding = (
                target_generation > self._processed_session_generation
            )
            session_requested = (
                session_outstanding and now >= self._session_sync_retry_not_before
            )
            maintenance_requested = (
                self._maintenance_sync_due(now)
                and now >= self._maintenance_sync_retry_not_before
            )
            maintenance_revision = self._maintenance_revision
            if not session_requested and not maintenance_requested:
                return
            deferred_retry = session_requested and self._session_sync_retry_count > 0
            attempts = (
                1
                if deferred_retry
                else SYNC_RETRY_ATTEMPTS if session_requested else 1
            )
            outcome = _SyncOutcome()
            battery_refreshed = False

            if (
                session_requested
                and not deferred_retry
                and not maintenance_requested
                and self._session_record_not_before == 0.0
            ):
                _LOGGER.debug(
                    "%s: waiting %ss for session generation %s to settle",
                    self.name,
                    SESSION_RECORD_SETTLE_SECONDS,
                    target_generation,
                )
                await self._async_sync_delay(SESSION_RECORD_SETTLE_SECONDS)

            # The iO Sense can finish the same generation while this task is
            # settling. It can also be verified after the direct task was
            # scheduled. Re-check both facts before touching the brush slot.
            if self._session_generation > target_generation:
                continue
            if self._session_sync_resolved() and not maintenance_requested:
                self._session_pending_sync = False
                self._reset_session_sync_retry()
                return
            if self.charger and self.charger.address:
                return

            for attempt in range(1, attempts + 1):
                # A newer brushing session can begin during the settle/retry
                # window. Never connect until the latest advertisement is
                # quiet again.
                if self.data.get("state_raw") not in SYNC_STATES:
                    _LOGGER.debug(
                        "%s: brief sync deferred in brush state %s (generation %s)",
                        self.name, self.data.get("state_raw"), target_generation,
                    )
                    return
                if self._stopping:
                    return
                if self._session_generation > target_generation:
                    break
                if self._session_sync_resolved() and not maintenance_requested:
                    break
                if self.charger and self.charger.address:
                    return

                outcome = await self._async_sync_once()
                battery_refreshed = (
                    battery_refreshed or outcome.battery_refreshed
                )
                if (
                    outcome.session_result in _SESSION_SYNC_RESOLVED_RESULTS
                    or outcome.session_result in {"settling", "deferred"}
                    or not session_requested
                    or self._processed_session_generation >= target_generation
                    or self._session_generation > target_generation
                ):
                    break
                if attempt < attempts:
                    retry_delay = max(
                        SYNC_RETRY_DELAY_SECONDS,
                        self._last_sync_attempt
                        + SYNC_MIN_INTERVAL_SECONDS
                        - time.monotonic(),
                    )
                    _LOGGER.debug(
                        "%s: generation %s session record %s; retrying in %ss (%s/%s)",
                        self.name,
                        target_generation,
                        outcome.session_result,
                        retry_delay,
                        attempt,
                        attempts,
                    )
                    self._set_sync_status("retrying")
                    await self._async_sync_delay(retry_delay)

            if (
                battery_refreshed
                and self._maintenance_revision == maintenance_revision
            ):
                self._mark_maintenance_sync_success()
            elif (
                maintenance_requested
                and not battery_refreshed
                and self._maintenance_revision == maintenance_revision
                and outcome.session_result != "deferred"
            ):
                self._defer_maintenance_sync()

            if self._maintenance_revision == maintenance_revision:
                if outcome.session_result == "deferred" or self._session_active:
                    self._set_sync_status("waiting")
                else:
                    self._set_sync_status("success" if battery_refreshed else "failed")

            if outcome.session_result in _SESSION_SYNC_RESOLVED_RESULTS:
                self._processed_session_generation = max(
                    self._processed_session_generation, target_generation
                )
                self._reset_session_sync_retry()

            # A concurrent charger passthrough can turn the direct read into a
            # duplicate. Trust the generation marker the charger advanced,
            # rather than resurrecting an already resolved pending sync.
            if self._session_sync_resolved():
                self._session_pending_sync = False
                self._reset_session_sync_retry()
                return

            if self._session_generation > target_generation:
                _LOGGER.debug(
                    "%s: newer session generation %s arrived while syncing "
                    "%s; continuing",
                    self.name,
                    self._session_generation,
                    target_generation,
                )
                continue

            if not session_requested:
                if target_generation == 0:
                    self._session_pending_sync = False
                return

            if outcome.session_result in {"settling", "deferred"}:
                return

            retry_index = min(
                self._session_sync_retry_count,
                len(SESSION_SYNC_RETRY_BACKOFF_SECONDS) - 1,
            )
            retry_delay = SESSION_SYNC_RETRY_BACKOFF_SECONDS[retry_index]
            self._session_sync_retry_count = min(
                self._session_sync_retry_count + 1,
                len(SESSION_SYNC_RETRY_BACKOFF_SECONDS),
            )
            self._session_sync_retry_not_before = time.monotonic() + retry_delay
            self._session_pending_sync = True
            _LOGGER.debug(
                "%s: session generation %s record %s after %s attempts; "
                "leaving it pending for a later advertisement in %ss",
                self.name,
                target_generation,
                outcome.session_result,
                attempts,
                retry_delay,
            )
            return

    async def _async_silent_battery(
        self, client: BleakClientWithServiceCache, expected: BrushIdentity,
        current: Callable[[], bool],
    ) -> bytes | bytearray | None:
        """Only recover FF05 on a previously authorized link that went quiet."""
        if not current():
            return None
        identity = await self._async_sync_read(client, CHAR_MODEL_ID, "verify identity")
        if not current() or not identity or len(identity) != 3 or BrushIdentity(*identity) != expected:
            return None
        state = await self._async_sync_read(client, CHAR_STATE, "verify quiet state")
        if not current() or not state or state[0] not in SYNC_STATES:
            return None
        status = await self._async_sync_read(client, CHAR_STATUS_BLOB, "status")
        return status if current() else None

    async def _sample_stop_timer(
        self, client: BleakClientWithServiceCache, current: Callable[[], bool],
    ) -> None:
        """Observe FF08 on the existing connection, never as session evidence."""
        if not current():
            return
        try:
            timer = client.services.get_characteristic(CHAR_BRUSH_TIME)
            if timer is None or "read" not in timer.properties:
                self._stop_timer = {"timer_status": "unavailable"}
                return
            raw = await self._async_sync_read(client, CHAR_BRUSH_TIME, "post-stop timer")
        except (AttributeError, BleakError, OSError, RuntimeError):
            raw = None
        if current():
            self._stop_timer = timer_diagnostic(raw)

    async def _async_sync_once(self) -> _SyncOutcome:
        """Publish current battery first, then recover a settled retained record."""
        record = rtc = status = refill = None
        model_info = pacer = available_modes = ring_color = None
        record_sampled_at = rtc_sampled_at = None
        battery_refreshed = False
        face_read = False
        target_generation = self._session_generation
        result = "missing"
        async with self._connect_lock:
            # Bind any silent-link exception to both fresh advertisements before connecting.
            identity = self._brush_identity
            verify = identity.features.verify_silent_battery
            blocker = self._sync_window_blocker(expected=identity if verify else None)
            if blocker is not None:
                _LOGGER.debug("%s: brief sync deferred: %s", self.name, blocker)
                return _SyncOutcome("deferred")
            if time.monotonic() - self._last_sync_attempt < SYNC_MIN_INTERVAL_SECONDS:
                return _SyncOutcome("deferred")
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if ble_device is None:
                _LOGGER.debug("%s: brief sync deferred: no connectable device", self.name)
                return _SyncOutcome("deferred")
            self._last_sync_attempt = time.monotonic()
            association = self._charger_association_generation
            client = None
            stage = "connection and service discovery"
            revision = self._maintenance_revision
            slow = identity.features.slow_connect
            deadline = SLOW_CONNECT_SECONDS if slow else SYNC_CONNECTION_TIMEOUT_SECONDS
            self._set_sync_status("connecting")
            try:
                async with asyncio.timeout(deadline):
                    if slow:
                        client = await self._async_establish_brush_connection(
                            ble_device, max_attempts=1, client_class=SlowConnectClient,
                        )
                    else:
                        client = await self._async_establish_brush_connection(
                            ble_device, max_attempts=2,
                        )
                elapsed = time.monotonic() - self._last_sync_attempt
                if elapsed >= deadline:
                    raise TimeoutError
                remaining = deadline - elapsed
                silent = verify and not self._fresh_sync_window()
                if verify and (
                    self._brush_identity != identity
                    or self._sync_window_blocker(expected=identity, connected=True)
                    or not self._owns_brief_sync(association)
                    or self._session_generation != target_generation
                    or revision != self._maintenance_revision
                ):
                    return _SyncOutcome("deferred")

                def current() -> bool:
                    """Check the same stop and connection before and after each read."""
                    return (
                        client.is_connected and self._owns_brief_sync(association)
                        and self._brush_identity == identity
                        and self._session_generation == target_generation
                        and self._maintenance_revision == revision
                        and not self._session_active
                        and self._sync_window_blocker(expected=identity, connected=silent) is None
                    )

                sample_timer = (
                    identity.features.sample_stop_timer and self._maintenance_pending
                    and target_generation > 0 and self._session_record_not_before > 0
                    and not self._stop_timer
                )
                # Retain the shared deadline for ordinary clients. Bound
                # FF02/04/05 and optional FF08 separately on verified quiet links.
                budget = SYNC_CONNECTION_TIMEOUT_SECONDS if slow else remaining
                if silent:
                    budget = (3 + int(sample_timer)) * SYNC_READ_TIMEOUT_SECONDS
                self._set_sync_status("reading")
                async with asyncio.timeout(budget):
                    maintenance_revision = self._maintenance_revision
                    battery_versions = self._battery_field_versions.copy()
                    stage = "FF05 battery"
                    if silent:
                        status = await self._async_silent_battery(client, identity, current)
                    else:
                        status = await self._async_quiet_read(client, CHAR_STATUS_BLOB, "status")
                    if not self._owns_brief_sync(association):
                        return _SyncOutcome("deferred")
                    battery_refreshed = self._apply_battery_status(
                        status, DATA_SOURCE_DIRECT, read_versions=battery_versions
                    )
                    if battery_refreshed:
                        if self._maintenance_revision == maintenance_revision:
                            self._mark_maintenance_sync_success()
                            self.data["last_successful_sync"] = dt_util.utcnow()
                        self._push()
                    settling = (
                        self._session_active
                        or self._pending_session is not None
                        or time.monotonic() < self._session_record_not_before
                    )
                    # FF0A is transient: read/apply it before FF29 settlement
                    # and before other optional reads can consume its window.
                    if not silent and (
                        self._pending_session_face_generation is not None or not settling
                    ):
                        stage = "FF0A display face"
                        face_read = await self._async_quiet_display_face(client)
                    if battery_refreshed and sample_timer:
                        stage = "FF08 post-stop diagnostic"
                        await self._sample_stop_timer(client, current)
                    # Re-check settlement after I/O; a new motor stop may have
                    # happened while the face read was outstanding.
                    if (
                        self._session_active
                        or self._pending_session is not None
                        or time.monotonic() < self._session_record_not_before
                    ):
                        result = "settling"
                    elif not silent:
                        stage = "FF29 retained session"
                        record = await self._async_quiet_read(
                            client, CHAR_SESSION_DATA, "session record"
                        )
                        record_sampled_at = (
                            dt_util.utcnow() if record is not None else None
                        )
                        stage = "FF22 brush clock"
                        rtc = await self._async_quiet_read(client, CHAR_RTC, "RTC")
                        rtc_sampled_at = dt_util.utcnow() if rtc is not None else None
                        stage = "optional brush values"
                        refill = await self._async_quiet_read(
                            client, CHAR_REFILL_REMAINDER, "refill remainder"
                        )
                        if self.data["model_id"] is None:
                            model_info = await self._async_quiet_read(
                                client, CHAR_MODEL_ID, "device info"
                            )
                        if self.data["sector_times"] is None:
                            pacer = await self._async_quiet_read(
                                client, CHAR_PACER, "pacer"
                            )
                        if self.data["available_modes"] is None:
                            available_modes = await self._async_quiet_read(
                                client, CHAR_AVAILABLE_MODES, "available modes"
                            )
                        ring_color = await self._async_quiet_read(
                            client, CHAR_RING_COLOR, "SmartRing color"
                        )
            except (BleakError, TimeoutError) as err:
                _LOGGER.debug("%s: brief sync failed during %s: %r", self.name, stage, err)
            finally:
                if client is not None:
                    await self._async_close_brief_client(client)
        if not self._owns_brief_sync(association):
            return _SyncOutcome("deferred", battery_refreshed)
        self._apply_refill(refill)
        self._apply_device_info(model_info)
        self._apply_pacer(pacer)
        self._apply_available_modes(available_modes)
        self._apply_ring_color(ring_color)
        # Maintenance does not replace the fresh passive state or create edges.
        if record is not None:
            if (
                self._session_generation != target_generation
                or self._session_active
                or self._pending_session is not None
                or time.monotonic() < self._session_record_not_before
            ):
                result = "settling"
            else:
                result = await self._async_apply_session_record(
                    record,
                    rtc,
                    record_sampled_at=record_sampled_at,
                    rtc_sampled_at=rtc_sampled_at,
                    battery_sample=status,
                    charger_association=association,
                )
        # A diagnostic-only record cannot improve a local session. An early
        # FF05 can finish sync without finalizing the pending pause. A resumed
        # motor will request a fresh battery read at its next physical stop.
        if (
            result in {"missing", "settling"} and identity.features.capture == "once"
            and battery_refreshed and self._brush_identity == identity
            and target_generation == self._session_generation
            and revision == self._maintenance_revision and not self._session_active
        ):
            result = "unsupported"
        any_value_read = face_read or any(
            value is not None
            for value in (
                record, rtc, status, refill,
                model_info, pacer, available_modes, ring_color,
            )
        )
        self._push()
        return _SyncOutcome(result, battery_refreshed, any_value_read)

    async def _async_quiet_display_face(
        self, client: BleakClientWithServiceCache
    ) -> bool:
        """Read one display result promptly, retaining its original token."""
        face_generation = self._session_face_generation
        capture_generation = self._pending_session_face_generation
        association = self._charger_association_generation
        any_value_read = False
        delays = (
            SESSION_DISPLAY_FACE_READ_RETRY_DELAYS
            if capture_generation is not None
            else (0.0,)
        )
        for delay in delays:
            if delay:
                await asyncio.sleep(delay)
            if (
                not self._fresh_sync_window()
                or self._session_face_generation != face_generation
                or self._pending_session_face_generation != capture_generation
                or (
                    capture_generation is not None
                    and not self._session_display_face_capture_is_open(capture_generation)
                )
            ):
                return any_value_read
            smiley = await self._async_quiet_read(client, CHAR_SMILEY, "smiley")
            any_value_read = any_value_read or smiley is not None
            # A read belongs to the token at request time, even if another
            # session starts/stops or an advertisement supplies its face first.
            if (
                not self._owns_brief_sync(association)
                or self._session_face_generation != face_generation
                or self._pending_session_face_generation != capture_generation
                or (
                    capture_generation is not None
                    and not self._session_display_face_capture_is_open(capture_generation)
                )
            ):
                return any_value_read
            self._apply_smiley(smiley, source=DATA_SOURCE_DIRECT)
            self._push()
            if (
                capture_generation is None
                or self._pending_session_face_generation != capture_generation
                or self._smiley_is_unavailable(client)
            ):
                return any_value_read
        return any_value_read

    async def _async_quiet_read(
        self,
        client: BleakClientWithServiceCache,
        char_uuid: str,
        label: str,
    ) -> bytearray | None:
        """Bound each optional read and stop reading when the quiet window ends."""
        blocker = self._sync_window_blocker()
        if blocker is not None:
            _LOGGER.debug("%s: %s read deferred: %s", self.name, label, blocker)
            return None
        return await self._async_sync_read(client, char_uuid, label)

    @staticmethod
    def _absent_smiley_services(client: BleakClientWithServiceCache) -> Any:
        """Return a usable table that specifically lacks optional FF0A.

        A lazy/failed discovery or an all-missing table cannot establish an
        optional capability. Require both mandatory state and battery entries.
        This alone is not enough to suppress reads: a matching not-found
        error from that same table must corroborate the absence first.
        """
        try:
            services = client.services
            lookup = getattr(services, "get_characteristic", None)
            if (
                client.is_connected
                and callable(lookup)
                and lookup(CHAR_STATE) is not None
                and lookup(CHAR_STATUS_BLOB) is not None
                and lookup(CHAR_SMILEY) is None
            ):
                return services
        except (AttributeError, BleakError, RuntimeError):
            pass
        return None

    def _smiley_is_unavailable(self, client: BleakClientWithServiceCache) -> bool:
        """Revalidate negative evidence, including in-place table changes."""
        services = self._absent_smiley_services(client)
        if services is not None and self._missing_smiley_services.get(client) is services:
            return True
        self._missing_smiley_services.pop(client, None)
        return False

    async def _async_sync_read(
        self,
        client: BleakClientWithServiceCache,
        char_uuid: str,
        label: str,
    ) -> bytearray | None:
        """Read one characteristic within its deadline and handle FF0A absence."""
        absent_services = None
        if char_uuid == CHAR_SMILEY:
            if self._smiley_is_unavailable(client):
                return None
            absent_services = self._absent_smiley_services(client)
        try:
            async with asyncio.timeout(SYNC_READ_TIMEOUT_SECONDS):
                value = await client.read_gatt_char(char_uuid)
            if char_uuid == CHAR_SMILEY:
                self._missing_smiley_services.pop(client, None)
            return value
        except TimeoutError:
            _LOGGER.debug("%s: %s read timed out", self.name, label)
            return None
        except BleakError as err:
            # Bleak 0.21 uses BleakError; newer versions use its dedicated
            # characteristic-not-found subclass with this same message. Do
            # not classify arbitrary errors containing "not found" as absence.
            if (
                char_uuid == CHAR_SMILEY
                and str(err).rstrip("!.").casefold()
                == f"Characteristic {CHAR_SMILEY} was not found".casefold()
                and absent_services is not None
                and self._absent_smiley_services(client) is absent_services
            ):
                self._missing_smiley_services[client] = absent_services
            _LOGGER.debug("%s: %s read failed: %s", self.name, label, err)
            return None

    async def _async_apply_session_record(
        self,
        record: bytes | bytearray,
        rtc: bytes | bytearray | None,
        *,
        record_sampled_at: datetime | None = None,
        rtc_sampled_at: datetime | None = None,
        battery_sample: bytes | bytearray | None = None,
        charger_association: int | None = None,
    ) -> str:
        """Serialize identity loading, reconciliation and persistence."""
        generation = (self._session_generation, self._session_face_generation)
        async with self._session_record_lock:
            return await self._async_reconcile_session_record(
                record,
                rtc,
                generation,
                record_sampled_at=record_sampled_at,
                rtc_sampled_at=rtc_sampled_at,
                battery_sample=battery_sample,
                charger_association=charger_association,
            )

    async def async_load_session_records(self) -> None:
        """Read old timestamp-only stores and the bounded identity history."""
        if self._session_records_loaded:
            return
        stored = (
            await self._store.async_load()
            if self._last_synced_session_ts is None
            else {}
        )
        stored = stored if isinstance(stored, dict) else {}
        if self._last_synced_session_ts is None:
            timestamp = stored.get("last_session_ts", 0)
            self._last_synced_session_ts = (
                timestamp if type(timestamp) is int and timestamp >= 0 else 0
            )
        records = stored.get("session_records", [])
        if isinstance(records, list):
            for value in records[-SESSION_RECORD_HISTORY_SIZE:]:
                if (key := record_key(value)) is not None:
                    if key not in self._session_record_keys:
                        self._session_record_keys.append(key)
        self._latest_session_record_key = record_key(
            stored.get("last_session_key")
        )
        self.history.restore(
            stored.get("session_history"), dt_util.utcnow(), stored.get("history_updated_at")
        )
        self._session_records_loaded = True
        if self.history.rows and stored.get("session_history") != self.history.dump():
            # Persist generated IDs for pre-existing history as well.
            self._schedule_history_save()

    def assign_session(self, uid: str, person_ref: str | None) -> None:
        """Update a completed session without waking the handle."""
        if self._stopping or not self._session_records_loaded:
            raise LookupError("Brush unavailable")
        if self.history.assign(dt_util.utcnow(), uid, person_ref):
            self._schedule_history_save()

    def people_changed(self, changed: str | None, removed: set[str]) -> None:
        """Refresh cached history after a person is renamed, disabled or deleted."""
        if not self._stopping and self.history.people_changed(dt_util.utcnow(), changed, removed):
            self._schedule_history_save()

    async def _async_save_session_records(self) -> None:
        """Persist record identities alongside the backwards-compatible marker."""
        await self._store.async_save(self._session_store_data())

    def prune_history(self) -> bool:
        """Expire old rows and persist the change even while the brush sleeps."""
        if not self.history.prune(dt_util.utcnow()):
            return False
        self._schedule_history_save()
        return True

    def _schedule_history_save(self) -> None:
        """Coalesce local writes and let HA flush on shutdown."""
        if self._session_records_loaded:
            self._history_dirty = True
            self._store.async_delay_save(self._session_store_data, 1)

    def _session_store_data(self) -> dict[str, Any]:
        self._history_dirty = False
        return {
            "session_history": self.history.dump(),
            "history_updated_at": (
                self.history.updated_at.isoformat() if self.history.updated_at else None
            ),
            "last_session_ts": self._last_synced_session_ts,
            "last_session_key": (
                list(self._latest_session_record_key)
                if self._latest_session_record_key is not None
                else None
            ),
            "session_records": [list(value) for value in self._session_record_keys],
        }

    async def _async_reconcile_session_record(
        self,
        record: bytes | bytearray,
        rtc: bytes | bytearray | None,
        generation: tuple[int, int],
        *,
        record_sampled_at: datetime | None = None,
        rtc_sampled_at: datetime | None = None,
        battery_sample: bytes | bytearray | None = None,
        charger_association: int | None = None,
    ) -> str:
        """Parse the ff29 last-session record and log new sessions.

        The brush clock drifts (observed ~8 days off wall time), so the
        start time is derived RELATIVE to the matching RTC sample:
        wall_start = wall_at_rtc_read - (rtc - record_ts). Keeping the wall
        timestamp with the RTC also makes a delayed charger pair accurate.
        A timestamp/session/user identity is persisted so older replays and
        brush-clock resets do not masquerade as new or duplicate sessions.
        """
        if charger_association is not None and (
            self._stopping or self._charger_association_generation != charger_association
        ):
            return "settling"
        raw_record = bytes(record)
        raw_hex = raw_record.hex(" ")
        decoded = decode_session_record(
            raw_record,
            protocol_version=self.data.get("protocol_version"),
            model_id=self.data.get("model_id"),
            firmware_revision=self.data.get("firmware_revision"),
        )
        if decoded.status != "decoded":
            if self._brush_identity.features.capture != "off":
                previous = self._last_protocol6_session_record
                # Known protocol-6 captures are at least 20 bytes. Keep
                # shorter samples visible for research but retry an incomplete
                # pair without interpreting any of the record's offsets.
                usable_record = len(raw_record) >= 20 and any(raw_record)
                usable_clock = rtc is not None and len(rtc) >= 4 and any(rtc[:4])
                changed = (
                    previous != raw_record
                    if usable_record and previous is not None
                    else None
                )
                if usable_record:
                    self._last_protocol6_session_record = raw_record
                _LOGGER.debug(
                    "%s: protocol-6 capture generation=%s FF29_at=%s FF29=%s "
                    "changed=%s FF22_at=%s FF22=%s FF05=%s complete_pair=%s local_start=%s "
                    "local_duration=%s local_mode=%s",
                    self.name,
                    self._session_generation,
                    record_sampled_at.isoformat() if record_sampled_at else None,
                    raw_hex,
                    changed,
                    rtc_sampled_at.isoformat() if rtc_sampled_at else None,
                    bytes(rtc).hex(" ") if rtc is not None else None,
                    bytes(battery_sample).hex(" ") if battery_sample is not None else None,
                    usable_record and usable_clock,
                    self.data.get("last_session_start"),
                    self.data.get("last_session_duration"),
                    self.data.get("last_session_mode"),
                )
                if not usable_record or not usable_clock:
                    return "missing"
            _LOGGER.debug(
                "%s: FF29 decode %s: %s",
                self.name,
                decoded.status,
                decoded.reason or "no reason provided",
            )
            return decoded.status
        parsed = decoded.value
        if parsed is None:  # Defensive guard for future decoder implementations.
            return "invalid"
        if pressure_exceeds_duration(parsed):
            parsed = dict(parsed, high_pressure_time=None, low_pressure_time=None)
        session_ts = int(parsed["session_timestamp"])
        duration = int(parsed["duration"])
        mode_raw = int(parsed["mode_raw"])
        if session_ts == 0 or not 0 < duration <= MAX_SESSION_SECONDS:
            _LOGGER.debug(
                "%s: invalid ff29 record (timestamp=%s, duration=%s): %s",
                self.name,
                session_ts,
                duration,
                raw_hex,
            )
            return "invalid"
        await self.async_load_session_records()
        if (
            self._stopping
            or generation != (self._session_generation, self._session_face_generation)
            or (
                charger_association is not None
                and self._charger_association_generation != charger_association
            )
            or self._session_active
            or self._pending_session is not None
        ):
            return "settling"
        key = (session_ts, int(parsed["session_id"]), int(parsed["user_id"]))
        battery_end = parsed.get("battery_end")
        battery_measured_at = None
        start = None
        if rtc is not None and len(rtc) >= 4:
            rtc_value = int.from_bytes(rtc[:4], "little")
            if rtc_value >= session_ts + duration:
                start = (rtc_sampled_at or dt_util.utcnow()) - timedelta(
                    seconds=rtc_value - session_ts
                )
                battery_measured_at = start + timedelta(seconds=duration)
        previous_battery_at = self.data.get("battery_updated_at")
        if isinstance(battery_end, int) and (
            self.data.get("battery") is None
            or (
                battery_measured_at is not None
                and isinstance(previous_battery_at, datetime)
                and previous_battery_at.tzinfo is not None
                and battery_measured_at > previous_battery_at
            )
        ):
            # FF29 is historical, including on duplicate reads. Use its actual
            # end time, and never make it look fresh merely because it was read.
            # Without a usable RTC it can only fill an unknown value.
            self.data["battery"] = battery_end
            self.data["battery_updated_at"] = battery_measured_at
            self.data["battery_source"] = DATA_SOURCE_SESSION
            self.observed_fields.add("battery")
        current_duration = self.data.get("last_session_duration")
        previous_start = self.data.get("last_session_start")
        current_identity = (
            self._latest_session_record_key == key
            or (
                self._latest_session_record_key is None
                and self._last_synced_session_ts == session_ts
            )
        ) and (
            self.data.get("last_session_source") == DATA_SOURCE_SESSION
            and self.data.get("last_session_id") == parsed["session_id"]
        )
        refines_same_timestamp = (
            current_identity
            and isinstance(current_duration, int)
            and duration > current_duration
        )
        retained = self.history.by_key(key)
        candidate = None
        if start is not None and not refines_same_timestamp and retained is None:
            # Include older observations and those made before a reload.
            observations = set(self._pending_passive_sessions)
            observations.update(
                (row.start, row.duration) for row in self.history.rows if row.key is None
            )
            candidate = min(
                (entry for entry in observations if _matches_observation(start, duration, *entry)),
                key=lambda entry: (abs((start - entry[0]).total_seconds()), entry[0]),
                default=None,
            )
        matched_passive_start = candidate[0] if candidate is not None else None

        legacy_duplicate = (
            not self._session_record_keys
            and session_ts == self._last_synced_session_ts
            and self.data.get("last_session_id") in (None, parsed["session_id"])
            and matched_passive_start is None
        )
        if (
            retained is not None or key in self._session_record_keys or legacy_duplicate
        ) and not refines_same_timestamp:
            if current_identity and duration == current_duration:
                # The same session can supply previously missing fields
                # without changing its duration or contributing another count.
                if self.data["last_session_sectors"] is None and parsed["number_of_sectors"]:
                    self.data["last_session_sectors"] = parsed["number_of_sectors"]
                if self.data["last_session_battery_end"] is None:
                    self.data["last_session_battery_end"] = battery_end
            if retained is not None and duration > retained.duration:
                # A longer copy of an older record must not replace Last session.
                self.history.put(
                    dt_util.utcnow(), retained.start, duration, parsed["target_duration"],
                    parsed["high_pressure_time"], key=key,
                )
                await self._async_save_session_records()
            if legacy_duplicate:
                # Migrate the known record even when no new summary is needed.
                # Otherwise the first newer record would erase this identity,
                # allowing a later replay to be counted again.
                self._session_record_keys.append(key)
                self._latest_session_record_key = key
                await self._async_save_session_records()
            _LOGGER.debug(
                "%s: ff29 still contains the previous session "
                "(timestamp=%s, duration=%ss)",
                self.name,
                session_ts,
                duration,
            )
            return "duplicate"
        if refines_same_timestamp:
            # Identity already ties this refinement to a counted session.
            start = previous_start
        if start is None:
            # A read time is not a session start. Keep recovery pending until
            # a usable clock can date this unseen record without inventing a
            # count, changing its day or attaching it to an arbitrary session.
            _LOGGER.debug("%s: FF29 identity %s needs a usable clock", self.name, key)
            return "missing"
        reconciles_passive_session = (
            refines_same_timestamp or matched_passive_start is not None
        )
        if candidate is not None:
            if candidate in self._pending_passive_sessions:
                self._pending_passive_sessions.remove(candidate)
        elif (
            not refines_same_timestamp
            and previous_start is not None
            and self.data.get("last_session_id") is None
        ):
            # After an integration reload only the most recent passive session
            # is restored, not the in-memory queue.
            reconciles_passive_session = _matches_observation(
                start, duration, previous_start, current_duration
            )

        if not reconciles_passive_session:
            self._count_session_for_today(start)
        else:
            # The retained clock can move a counted start across local midnight.
            # Only adjust this matching observation, never replayed identities.
            original = matched_passive_start or previous_start
            if original is not None and dt_util.as_local(original).date() != dt_util.as_local(start).date():
                today = self._normalize_sessions_today()
                if dt_util.as_local(original).date() == today:
                    self.data["sessions_today"] = max(0, self.data["sessions_today"] - 1)
                    self._sessions_today_changed = True
                else:
                    self._count_session_for_today(start)

        updates_latest_session = (
            previous_start is None
            or (
                matched_passive_start is not None
                and matched_passive_start.replace(microsecond=0) == previous_start.replace(microsecond=0)
            )
            or (matched_passive_start is None and reconciles_passive_session)
            or start >= previous_start
        )
        if updates_latest_session:
            if not reconciles_passive_session:
                # FF29 has no display-face field. A genuinely newer retained
                # session must not inherit the face captured for its predecessor.
                self._invalidate_session_display_face_capture(
                    advance_generation=True
                )
                self.data["last_session_display_face"] = None
                self.data["last_session_display_face_source"] = None
            self.data["last_session_start"] = start
            self.data["last_session_duration"] = duration
            self.data["last_session_mode"] = MODES.get(mode_raw, f"mode_{mode_raw}")
            self.data["last_session_id"] = parsed["session_id"]
            self.data["last_session_target_duration"] = parsed["target_duration"]
            if parsed["number_of_sectors"] or not reconciles_passive_session:
                self.data["last_session_sectors"] = parsed["number_of_sectors"] or None
            self.data["last_session_high_pressure"] = parsed["high_pressure_events"]
            self.data["last_session_low_pressure"] = parsed["low_pressure_events"]
            self.data["last_session_high_pressure_time"] = parsed["high_pressure_time"]
            self.data["last_session_low_pressure_time"] = parsed["low_pressure_time"]
            self.data["last_session_average_pressure"] = parsed["average_pressure"]
            self.data["last_session_maximum_pressure"] = parsed["maximum_pressure"]
            self.data["last_session_battery_end"] = parsed.get("battery_end")
            self.data["last_session_source"] = DATA_SOURCE_SESSION
            self._last_synced_session_ts = session_ts
            self._latest_session_record_key = key
        self.history.put(
            dt_util.utcnow(), start, duration, parsed["target_duration"],
            parsed["high_pressure_time"], key=key,
            observation=matched_passive_start,
        )
        if key not in self._session_record_keys:
            self._session_record_keys.append(key)
            self._session_record_keys = self._session_record_keys[
                -SESSION_RECORD_HISTORY_SIZE:
            ]
        await self._async_save_session_records()
        if reconciles_passive_session:
            if updates_latest_session:
                _LOGGER.debug(
                    "%s: reconciled passive session with brush record: "
                    "%ss, mode %s, started %s",
                    self.name,
                    duration,
                    self.data["last_session_mode"],
                    start,
                )
            else:
                _LOGGER.debug(
                    "%s: reconciled older passive session started %s without "
                    "replacing newer session %s",
                    self.name,
                    start,
                    previous_start,
                )
        else:
            _LOGGER.debug(
                "%s: synced session from brush: %ss, mode %s, started %s",
                self.name,
                duration,
                self.data["last_session_mode"],
                start,
            )
        return "new"

    # ---------------------------------------------------------- state maps
    def _apply_state(
        self,
        raw: int,
        *,
        track_session: bool = True,
        confirm_session: bool | None = None,
        session_seconds: int | None = None,
        matched_summary: bool = False,
    ) -> bool:
        """Apply brush state and report whether it recorded a completed session."""
        session_recorded = False
        previous_tracked = self._tracked_state_raw
        was_recent_tail_candidate = self._late_continuation_candidate is not None
        self._charger_state_fresh = None
        self._bridge_idle_since = None
        if raw not in (9, 10):
            self._summary_window = None
        self._expired_menu_sample = None
        self._pickup_sample = None
        if raw != 8:
            self._direct_menu_seconds = None
            self._expired_menu_timer = None
            if raw not in {9, 10}:
                self._cancel_menu_timer()
        self.data["state_raw"] = raw
        self.data["state"] = STATES.get(raw, f"unknown_state_{raw}")

        session_states = (
            PASSIVE_SESSION_ACTIVE_STATES
            if self.mode != CONNECTION_MODE_LIVE
            else {RUNNING_STATE}
        )
        if track_session:
            self._tracked_state_raw = raw
            confirms_brushing = (
                raw == RUNNING_STATE if confirm_session is None else confirm_session
            )
            if raw in session_states and not self._session_active:
                self._begin_session(
                    confirmed=confirms_brushing,
                    selection_menu_route=(raw == 8 or previous_tracked == 8),
                    initial_seconds=session_seconds,
                )
            elif raw in session_states and confirms_brushing:
                self._confirm_session()
            elif raw not in session_states and previous_tracked in session_states:
                session_recorded = self._end_session()

        if raw in {8, 9, 10}:
            if self.mode == CONNECTION_MODE_LIVE and self._direct_state_seen:
                self._menu_sample = time.monotonic()
            self._arm_menu_timer()
        if raw != RUNNING_STATE:
            self.data["sector"] = "no_sector"
            self.data["sector_timer"] = None
            self._pacer_anchor = None

        if not self.is_brushing(raw):
            # Pressure is transient contact feedback, not a retained handle
            # property. Clear it after session accounting has consumed the
            # final sample so an untouched brush never reports a brushing
            # judgement merely because its transport changed.
            self._clear_pressure()

        summary_state = raw in SESSION_SEEN_STATES and raw not in session_states
        summary_only_edge = previous_tracked not in SESSION_SEEN_STATES
        unconfirmed_menu_summary = (
            previous_tracked == 8
            and not self._session_generation_marked
            and not was_recent_tail_candidate
        )
        if (
            track_session
            and self.mode != CONNECTION_MODE_LIVE
            and summary_state
            and not matched_summary
            and (summary_only_edge or unconfirmed_menu_summary)
        ):
            # Summary-only observations still need retained-session recovery
            # when the active running/menu edge was missed entirely.
            if self._session_generation_marked:
                self._session_generation_marked = False
            self._mark_session_generation()
            self._session_record_not_before = (
                time.monotonic() + SESSION_RECORD_SETTLE_SECONDS
            )
            _LOGGER.debug(
                "%s: observed summary-only session generation %s in state %s",
                self.name,
                self._session_generation,
                self.data["state"],
            )

        return session_recorded

    def is_brushing(self, raw: int | None = None) -> bool:
        """Return whether the brush state supports live timer and pressure feedback."""
        state_raw = self.data.get("state_raw") if raw is None else raw
        if state_raw == RUNNING_STATE:
            return True
        if self.mode == CONNECTION_MODE_LIVE:
            return False
        # Some passive firmware remains in selection_menu while its motor is
        # running, but an ordinary mode-button press uses the same state. Only
        # expose pressure after forward timer progress has confirmed that the
        # provisional menu observation is a real brushing session.
        return (
            state_raw in PASSIVE_SESSION_ACTIVE_STATES
            and self._session_active
            and self._session_confirmed
        )

    # ---------------------------------------------------------- sessions
    def _cancel_session_display_face_read(self) -> None:
        """Cancel a direct FF0A retry sequence without closing association."""
        task = self._session_face_read_task
        if task and not task.done():
            task.cancel()
        self._session_face_read_task = None

    def _invalidate_session_display_face_capture(
        self, *, advance_generation: bool = False
    ) -> None:
        """Prevent delayed face data from attaching to the wrong session."""
        self._cancel_session_display_face_read()
        if advance_generation:
            self._session_face_generation += 1
        self._pending_session_face_generation = None
        self._pending_session_face_deadline = 0.0

    def _session_display_face_capture_is_open(
        self, generation: int, *, now: float | None = None
    ) -> bool:
        """Return whether a result can still belong to this session token."""
        if self._pending_session_face_generation != generation:
            return False
        observed_at = time.monotonic() if now is None else now
        if observed_at > self._pending_session_face_deadline:
            self._pending_session_face_generation = None
            self._pending_session_face_deadline = 0.0
            return False
        return True

    def _capture_session_display_face(
        self,
        raw: int,
        *,
        generation: int,
        source: str | None,
        observed_at: float | None = None,
        provisional: bool = False,
    ) -> bool:
        """Attach one real result face to its still-current completed session."""
        if raw < SESSION_DISPLAY_FACE_RESULT_MIN_RAW:
            return False
        now = time.monotonic() if observed_at is None else observed_at
        if not self._session_display_face_capture_is_open(generation, now=now):
            return False
        face = SMILEYS.get(raw, f"face_{raw}")
        if (
            self._pending_session is not None
            and self._pending_session.face_generation == generation
        ):
            self._pending_session.display_face = face
            self._pending_session.display_face_source = source
        else:
            self.data["last_session_display_face"] = face
            self.data["last_session_display_face_source"] = source
        if not provisional:
            self._pending_session_face_generation = None
            self._pending_session_face_deadline = 0.0
        _LOGGER.debug(
            "%s: attached %sdisplay face %s to session generation %s from %s",
            self.name,
            "provisional " if provisional else "",
            face,
            generation,
            source or "unknown source",
        )
        return True

    def _open_session_display_face_capture(self) -> None:
        """Open the bounded result window for the session just recorded."""
        generation = self._session_face_generation
        now = time.monotonic()
        self._pending_session_face_generation = generation
        self._pending_session_face_deadline = (
            now + SESSION_DISPLAY_FACE_CAPTURE_WINDOW_SECONDS
        )

        # Notifications from different GATT characteristics have no ordering
        # guarantee. Accept a result face sampled just before the quiet-state
        # edge. An active advertisement face is provisional because the next
        # quiet advertisement can carry a different completed-session verdict.
        pre_stop_advertisement = (
            self._last_smiley_sample_source == DATA_SOURCE_ADVERTISEMENT
        )
        if (
            self._last_smiley_sample_raw is not None
            and self._last_smiley_sample_generation == generation
            and self._last_smiley_sample_monotonic is not None
            and 0.0
            <= now - self._last_smiley_sample_monotonic
            <= SESSION_DISPLAY_FACE_PRE_END_GRACE_SECONDS
            and self._capture_session_display_face(
                self._last_smiley_sample_raw,
                generation=generation,
                source=self._last_smiley_sample_source,
                observed_at=now,
                provisional=pre_stop_advertisement,
            )
            and not pre_stop_advertisement
        ):
            return

        client = self._client
        if (
            self.mode == CONNECTION_MODE_LIVE
            and client is not None
            and client.is_connected
        ):
            self._session_face_read_task = self.hass.async_create_background_task(
                self._async_read_session_display_face(generation, client),
                "oralb_live_session_display_face",
            )

    async def _async_read_session_display_face(
        self,
        generation: int,
        client: BleakClientWithServiceCache,
    ) -> None:
        """Best-effort direct FF0A reads while retaining the brush connection."""
        current_task = asyncio.current_task()
        try:
            for delay in SESSION_DISPLAY_FACE_READ_RETRY_DELAYS:
                if delay:
                    await asyncio.sleep(delay)
                if (
                    self._stopping
                    or client is not self._client
                    or not client.is_connected
                    or not self._session_display_face_capture_is_open(generation)
                ):
                    return
                smiley = await self._async_sync_read(
                    client, CHAR_SMILEY, "post-session smiley"
                )
                # Re-check after I/O: a new session may have started while the
                # BLE read was outstanding.
                if (
                    not self._owns_client(client)
                    or not self._session_display_face_capture_is_open(generation)
                ):
                    return
                self._apply_smiley(smiley, source=DATA_SOURCE_DIRECT)
                self._push()
                if (
                    self._pending_session_face_generation != generation
                    or self._smiley_is_unavailable(client)
                ):
                    return
        except asyncio.CancelledError:
            pass
        finally:
            if self._session_face_read_task is current_task:
                self._session_face_read_task = None

    def _mark_session_generation(self) -> None:
        """Record one charger-priority sync generation per logical session."""
        if self._session_generation_marked:
            return
        self._session_generation_marked = True
        # Keep the historical face intact for automations. Retire it for all
        # dashboards when brushing is confirmed, even if the timer is missing.
        if self._session_active and self._session_confirmed:
            self.data["last_session_face_current"] = False
        if self.mode == CONNECTION_MODE_LIVE:
            return
        self._session_generation += 1
        self._session_pending_sync = True
        self._reset_session_sync_retry()
        self._request_battery_refresh()
        _LOGGER.debug(
            "%s: observed logical session generation %s",
            self.name,
            self._session_generation,
        )

    def _cancel_session_finalize(self) -> None:
        """Cancel a bounded pending-session timeout."""
        task, self._session_finalize_task = self._session_finalize_task, None
        if task and not task.done():
            try:
                current_task = asyncio.current_task()
            except RuntimeError:
                current_task = None
            if task is not current_task:
                task.cancel()

    def _schedule_pending_session_finalize(self) -> bool:
        """Finalize immediately in tests or after the production pause grace."""
        pending = self._pending_session
        if pending is None:
            return False
        if self._session_pause_grace_seconds <= 0:
            return self._finalize_pending_session(pending.face_generation)
        self._cancel_session_finalize()
        self._session_finalize_task = self.hass.async_create_background_task(
            self._async_finalize_pending_session(pending.face_generation),
            "oralb_live_session_pause_grace",
        )
        return False

    async def _async_finalize_pending_session(self, generation: int) -> None:
        """Finalize a stopped logical session if it did not resume in time."""
        try:
            await asyncio.sleep(self._session_pause_grace_seconds)
            if self._stopping:
                return
            if (
                self.data["live"] and self._session_confirmed
                and self._bridge_resumed_at is not None
                and self.charger_continuation_pending
                and self._pending_session is not None
                and self._pending_session.face_generation == generation
            ):
                # Motor already resumed inside the grace. Finish the existing
                # three reads, including losses, without adding another sleep.
                self._continuation_overdue = True
                return
            if self._finalize_pending_session(generation, allow_late_resume=True):
                self._push()
        except asyncio.CancelledError:
            pass
        finally:
            if self._session_finalize_task is asyncio.current_task():
                self._session_finalize_task = None

    def _finalize_pending_session(
        self, generation: int | None = None, *, allow_late_resume: bool = False
    ) -> bool:
        """Publish one pending logical session and increment its count once."""
        pending = self._pending_session
        if pending is None or (
            generation is not None and pending.face_generation != generation
        ):
            return False
        self._cancel_session_finalize()
        self._pending_session = None

        was_counted = pending.counted
        self._count_session_for_today(
            pending.start,
            already_counted=was_counted,
        )
        self.data["last_session_start"] = pending.start
        previous_duration = self.data.get("last_session_duration")
        self.data["last_session_duration"] = (
            max(previous_duration, pending.duration)
            if was_counted and isinstance(previous_duration, int)
            else pending.duration
        )
        if was_counted:
            self.data["last_session_mode"] = (
                self.data.get("last_session_mode") or pending.mode
            )
        else:
            self.data["last_session_mode"] = pending.mode
        # A previous stop can finalize while the next run is already active.
        self.data["last_session_face_current"] = not (
            self._session_active and self._session_confirmed
        )
        self.data["last_session_display_face"] = pending.display_face
        self.data["last_session_display_face_source"] = pending.display_face_source
        previous_sectors = self.data.get("last_session_sectors")
        self.data["last_session_sectors"] = (
            max(previous_sectors, len(pending.sectors))
            if was_counted and isinstance(previous_sectors, int)
            else len(pending.sectors)
        )
        has_pressure_samples = pending.pressure_samples > 0
        high_pressure = (
            pending.high_pressure if has_pressure_samples else None
        )
        low_pressure = pending.low_pressure if has_pressure_samples else None
        high_pressure_time = (
            round(pending.high_pressure_time, 1) if has_pressure_samples else None
        )
        low_pressure_time = (
            round(pending.low_pressure_time, 1) if has_pressure_samples else None
        )
        if (
            pending.source == DATA_SOURCE_CHARGER
            and round(pending.high_pressure_time + pending.low_pressure_time, 1) > pending.duration
        ):
            high_pressure_time = low_pressure_time = None
        average_pressure = (
            round(pending.pressure_force_total / pending.pressure_force_samples)
            if pending.pressure_force_samples
            else None
        )
        pressure_updates = {
            "last_session_high_pressure": high_pressure,
            "last_session_low_pressure": low_pressure,
            "last_session_high_pressure_time": high_pressure_time,
            "last_session_low_pressure_time": low_pressure_time,
            "last_session_maximum_pressure": pending.pressure_force_max,
        }
        for key, value in pressure_updates.items():
            previous = self.data.get(key)
            self.data[key] = (
                max(previous, value)
                if was_counted and previous is not None and value is not None
                else previous if was_counted and previous is not None else value
            )
        if not was_counted or self.data.get("last_session_average_pressure") is None:
            self.data["last_session_average_pressure"] = average_pressure
        if not was_counted:
            self.data["last_session_battery_end"] = None
            self.data["last_session_target_duration"] = pending.target_duration
            self.data["last_session_id"] = None
            self.data["last_session_source"] = pending.source
        else:
            if self.data.get("last_session_target_duration") is None:
                self.data["last_session_target_duration"] = pending.target_duration
            if self.data.get("last_session_source") is None:
                self.data["last_session_source"] = pending.source
        if not was_counted:
            self._pending_passive_sessions.append((pending.start, pending.duration))
            self._pending_passive_sessions = self._pending_passive_sessions[-10:]
        else:
            # A late continuation can lengthen a still-unmatched observation.
            self._pending_passive_sessions = [
                (start, max(duration, pending.duration)) if start == pending.start
                else (start, duration)
                for start, duration in self._pending_passive_sessions
            ]

        # A late menu continuation may follow an authoritative FF29 correction.
        # Keep that identity and its corrected start when extending the row.
        retained_key = None
        if was_counted and self.data.get("last_session_source") == DATA_SOURCE_SESSION:
            retained_key = self._latest_session_record_key
        retained = self.history.by_key(retained_key) if retained_key is not None else None
        if retained is not None:
            self.data["last_session_start"] = retained.start
        self.history.put(
            dt_util.utcnow(), self.data["last_session_start"],
            self.data["last_session_duration"], self.data["last_session_target_duration"],
            self.data["last_session_high_pressure_time"], key=retained_key,
        )
        self._schedule_history_save()
        pending.counted = True
        self._recent_finalized_session = replace(
            pending,
            sectors=set(pending.sectors),
        )
        self._recent_finalized_at = time.monotonic()

        if was_counted and self.mode != CONNECTION_MODE_LIVE:
            # A late continuation can finish after an earlier maintenance read.
            # Request one ordinary refresh without reopening or renumbering the
            # already resolved logical session.
            self._request_battery_refresh()

        # Publish on time. If the motor already resumed on a non-bridge
        # transport, let the same native evidence decide the boundary even
        # when the second sample arrives after publication.
        if (
            self._session_active
            and self._session_confirmed
            and not self._session_generation_marked
        ):
            if allow_late_resume and self._bridge_resumed_at is None:
                self._resume_at_deadline = pending
            else:
                self._mark_session_generation()
            if self.data["live"] and self._bridge_resumed_at is not None:
                # The read budget expired without proof of a continuation.
                # Stop extrapolating from the predecessor even if FF08 is lost.
                native = self._bridge_timer.accepted
                self._charger_timer_anchor = (
                    native if native and native[1] >= self._bridge_resumed_at
                    else (0, self._bridge_resumed_at)
                )
                self.data["time"] = self._charger_timer_anchor[0]
                self._advance_charger_timer()
        if (
            self._session_active
            and self._session_face_generation != pending.face_generation
        ):
            self._invalidate_session_display_face_capture()
        _LOGGER.debug(
            "%s: session finalized from %s: %ss, mode %s, %s quadrants, "
            "%s high-pressure events",
            self.name,
            pending.duration_source,
            pending.duration,
            pending.mode,
            len(pending.sectors),
            pending.high_pressure,
        )
        self._schedule_deferred_charger_session_record()
        return True

    def _merge_pending_session(self, resumed_seconds: int) -> None:
        """Merge a timer-continuing resumed fragment into its predecessor."""
        pending = self._pending_session or self._resume_at_deadline
        if pending is None:
            return
        self._cancel_session_finalize()
        self._pending_session = None
        self._resume_at_deadline = None
        self._session_already_counted = pending.counted
        self._invalidate_session_display_face_capture()
        self._session_start = pending.start
        self._session_max_time = max(pending.duration, resumed_seconds)
        self._session_sectors |= pending.sectors
        self._session_high_pressure += pending.high_pressure
        self._session_low_pressure += pending.low_pressure
        self._session_high_pressure_time += pending.high_pressure_time
        self._session_low_pressure_time += pending.low_pressure_time
        self._session_pressure_samples += pending.pressure_samples
        self._session_pressure_force_total += pending.pressure_force_total
        self._session_pressure_force_samples += pending.pressure_force_samples
        if pending.pressure_force_max is not None:
            self._session_pressure_force_max = (
                pending.pressure_force_max
                if self._session_pressure_force_max is None
                else max(
                    pending.pressure_force_max,
                    self._session_pressure_force_max,
                )
            )
        self._session_mode = self._session_mode or pending.mode
        self._session_confirmed = True
        self._session_generation_marked = True
        self._resume_timer_baseline = None
        self._resume_saw_selection_menu = False
        # Any charger-retained record read at the interim stop is provisional.
        self._clear_charger_record()
        _LOGGER.debug(
            "%s: resumed logical session at %ss after a temporary pause",
            self.name,
            resumed_seconds,
        )

    def _begin_session(
        self,
        *,
        confirmed: bool = False,
        selection_menu_route: bool = False,
        initial_seconds: int | None = None,
    ) -> None:
        """Start a physical fragment, pending timer-based boundary evidence."""
        self._resume_at_deadline = None
        resuming_pending = self._pending_session is not None
        if resuming_pending:
            # Keep the predecessor's provisional face capture open until the
            # timer decides whether this is a continuation or a new session.
            self._session_face_generation += 1
        else:
            self._invalidate_session_display_face_capture(advance_generation=True)
        self._session_active = True
        self._session_confirmed = confirmed
        self._last_motor_sample_at = None
        self._gap_reset_baseline = None
        self._session_timer_baseline = None
        self._session_start = dt_util.utcnow()
        self._session_started_monotonic = time.monotonic()
        if (
            confirmed
            and not resuming_pending
            and initial_seconds is not None
            and 0 <= initial_seconds <= MAX_SESSION_SECONDS
        ):
            # The first advertisement can arrive near the end of a session.
            # Its native timer dates the start before HA first saw the brush.
            self._session_start -= timedelta(seconds=initial_seconds)
            self._session_started_monotonic -= initial_seconds
        self._session_max_time = 0
        self._session_sectors = set()
        self._session_high_pressure = 0
        self._session_low_pressure = 0
        self._session_high_pressure_time = 0.0
        self._session_low_pressure_time = 0.0
        self._session_pressure_state_started = None
        self._pressure_deadline = None
        self._session_pressure_samples = 0
        self._session_pressure_force_total = 0
        self._session_pressure_force_samples = 0
        self._session_pressure_force_max = None
        self._session_mode = None if self._bridge_mode_pending else self.data.get("mode")
        self._last_pressure = None
        self._resume_timer_baseline = None
        self._resume_saw_selection_menu = (
            selection_menu_route if resuming_pending else False
        )
        self._session_generation_marked = False
        self._session_started_via_selection_menu = selection_menu_route
        self._session_already_counted = False
        self._session_base_display_face = None
        self._session_base_display_face_source = None
        self._late_continuation_candidate = None
        if not resuming_pending and confirmed:
            self._mark_session_generation()
        label = "session" if confirmed else "session candidate"
        _LOGGER.debug(
            "%s: %s started", self.name, "resume candidate" if resuming_pending else label
        )

    def _confirm_session(self) -> None:
        """Mark a provisional charger/menu observation as real brushing."""
        if self._session_active and not self._session_confirmed:
            self._cancel_menu_timer()
            self._expire_late_continuation_candidate()
            if self._late_continuation_candidate is not None:
                self._resume_finalized_session(
                    self._late_continuation_candidate,
                    int(self.data.get("time") or 0),
                )
                return
            if (
                self._session_started_via_selection_menu
                and self._pending_session is None
            ):
                # Settings/menu time is not brushing time. Motor state or
                # advancing native timer evidence dates the actual session,
                # even when HA has not declared the old menu unavailable yet.
                seconds = int(self.data.get("time") or 0)
                seconds = seconds if 0 <= seconds <= MAX_SESSION_SECONDS else 0
                self._session_start = dt_util.utcnow() - timedelta(seconds=seconds)
                self._session_started_monotonic = time.monotonic() - seconds
            self._session_confirmed = True
            self._mark_session_generation()
            _LOGGER.debug("%s: session confirmed by brush data", self.name)

    def _expire_late_continuation_candidate(self) -> None:
        """Do not let a retained menu timer extend the matching window."""
        if (
            self._late_continuation_candidate is not None
            and time.monotonic() - self._recent_finalized_at
            > SESSION_LATE_CONTINUATION_WINDOW_SECONDS
        ):
            self._late_continuation_candidate = None
            self._session_timer_baseline = None

    def _recent_session_matching_timer(
        self, seconds: int
    ) -> _PendingSession | None:
        """Return a just-published session matching a retained menu timer."""
        recent = self._recent_finalized_session
        if (
            not self._session_started_via_selection_menu
            or recent is None
            or time.monotonic() - self._recent_finalized_at
            > SESSION_LATE_CONTINUATION_WINDOW_SECONDS
            or abs(seconds - recent.duration) > SESSION_TIMER_RESET_MAX_SECONDS
        ):
            return None
        return recent

    def _resume_finalized_session(
        self, recent: _PendingSession, resumed_seconds: int
    ) -> None:
        """Reopen a recently counted session when its timer continues."""
        self._session_start = recent.start
        self._session_max_time = max(recent.duration, resumed_seconds)
        self._session_sectors |= recent.sectors
        self._session_high_pressure += recent.high_pressure
        self._session_low_pressure += recent.low_pressure
        self._session_high_pressure_time += recent.high_pressure_time
        self._session_low_pressure_time += recent.low_pressure_time
        self._session_pressure_samples += recent.pressure_samples
        self._session_pressure_force_total += recent.pressure_force_total
        self._session_pressure_force_samples += recent.pressure_force_samples
        if recent.pressure_force_max is not None:
            self._session_pressure_force_max = (
                recent.pressure_force_max
                if self._session_pressure_force_max is None
                else max(recent.pressure_force_max, self._session_pressure_force_max)
            )
        self._session_mode = self._session_mode or recent.mode
        self._session_confirmed = True
        self._session_generation_marked = True
        self._session_already_counted = True
        self.data["last_session_face_current"] = False
        same_published_session = self.data.get("last_session_start") == recent.start
        self._session_base_display_face = (
            self.data.get("last_session_display_face")
            if same_published_session
            else recent.display_face
        )
        self._session_base_display_face_source = (
            self.data.get("last_session_display_face_source")
            if same_published_session
            else recent.display_face_source
        )
        self._session_timer_baseline = resumed_seconds
        self._late_continuation_candidate = None
        _LOGGER.debug(
            "%s: reopened counted session generation %s at %ss",
            self.name,
            recent.logical_generation,
            resumed_seconds,
        )

    def _end_session(self, *, last_passive_sample: float | None = None) -> bool:
        """Hold a physical stop provisionally until its pause grace expires.

        Prefer the brush's advertised/notified timer. If it stays at
        zero, use elapsed wall time between the observed running and
        quiet states. This passive fallback needs no connection and is
        later reconciled with ff29 if that record becomes available.
        """
        if not self._session_active:
            return False
        # A resumed fragment that stopped before supplying decisive timer
        # evidence cannot replace the older pending stop. Finalize the older
        # logical session, then treat this fragment as its own candidate.
        if self._pending_session is not None:
            self._finalize_pending_session()
            self._invalidate_session_display_face_capture()
        if self._resume_at_deadline is not None:
            # No advancing pair before the new stop. The published predecessor
            # stands and the current motor run needs its own sync generation.
            self._resume_at_deadline = None
            self._mark_session_generation()
        observed_stop = (
            time.monotonic() if last_passive_sample is None else last_passive_sample
        )
        self._accumulate_session_pressure_time(observed_stop)
        self._session_active = False
        self._last_motor_sample_at = None
        self._gap_reset_baseline = None
        self._cancel_charger_ticker()
        if last_passive_sample is not None:
            self._clear_pressure()
        if not self._session_confirmed:
            self._session_started_monotonic = None
            self._late_continuation_candidate = None
            _LOGGER.debug(
                "%s: provisional session ended without brush evidence; ignored",
                self.name,
            )
            return False
        if self.mode != CONNECTION_MODE_LIVE:
            self._session_record_not_before = (
                time.monotonic() + SESSION_RECORD_SETTLE_SECONDS
            )
            self._request_battery_refresh()
        duration = self._session_max_time or 0
        duration_source = "brush timer"
        if duration <= 0 and self._session_started_monotonic is not None:
            duration = round(observed_stop - self._session_started_monotonic)
            duration_source = "passive elapsed time"
        self._session_started_monotonic = None
        if duration <= 0:
            _LOGGER.debug("%s: session ended with no duration; ignored", self.name)
            return False
        if duration > MAX_SESSION_SECONDS:
            _LOGGER.debug(
                "%s: session duration %ss exceeds the maximum; ignored",
                self.name,
                duration,
            )
            return False
        if (
            duration_source == "passive elapsed time"
            and duration < MIN_PASSIVE_SESSION_SECONDS
        ):
            _LOGGER.debug(
                "%s: %ss passive session is shorter than the %ss minimum; ignored",
                self.name,
                duration,
                MIN_PASSIVE_SESSION_SECONDS,
            )
            return False

        self._pending_session = _PendingSession(
            face_generation=self._session_face_generation,
            start=self._session_start,
            duration=duration,
            mode=self._session_mode or (
                None if self._bridge_mode_pending else self.data.get("mode")
            ),
            sectors=set(self._session_sectors),
            high_pressure=self._session_high_pressure,
            low_pressure=self._session_low_pressure,
            high_pressure_time=self._session_high_pressure_time,
            low_pressure_time=self._session_low_pressure_time,
            pressure_samples=self._session_pressure_samples,
            pressure_force_total=self._session_pressure_force_total,
            pressure_force_samples=self._session_pressure_force_samples,
            pressure_force_max=self._session_pressure_force_max,
            target_duration=self.data.get("target_duration"),
            source=self.data.get("data_source"),
            duration_source=duration_source,
            display_face=self._session_base_display_face,
            display_face_source=self._session_base_display_face_source,
            logical_generation=self._session_generation,
            counted=self._session_already_counted,
        )
        if last_passive_sample is None:
            self._open_session_display_face_capture()
        _LOGGER.debug(
            "%s: physical session stop pending for %ss: %ss from %s",
            self.name,
            self._session_pause_grace_seconds,
            duration,
            duration_source,
        )
        if last_passive_sample is not None:
            return self._finalize_pending_session()
        return self._schedule_pending_session_finalize()

    def _track_session_time(
        self, seconds: int, *, confirm_session: bool = False
    ) -> None:
        if not self._session_active:
            # FF04 and FF08 are independent notifications. A final timer sample
            # can arrive just after the quiet-state edge that opened the grace.
            if (
                confirm_session
                and self._pending_session is not None
                and seconds > self._pending_session.duration
            ):
                self._pending_session.duration = seconds
            return
        if (
            self._resume_at_deadline is not None
            and time.monotonic() - self._recent_finalized_at
            > SESSION_LATE_CONTINUATION_WINDOW_SECONDS
        ):
            self._resume_at_deadline = None
            self._mark_session_generation()
        predecessor = self._pending_session or self._resume_at_deadline
        if predecessor is not None:
            # Charger-mode display ticks are locally extrapolated and reset to
            # zero on every physical restart. Only an advertisement or FF08
            # sample may decide whether the toothbrush timer itself reset.
            if not confirm_session:
                return
            baseline = self._resume_timer_baseline
            if baseline is None or seconds < baseline:
                self._resume_timer_baseline = seconds
                self._session_max_time = seconds
                return
            if seconds == baseline:
                return

            pending_duration = predecessor.duration
            timer_dropped = baseline < pending_duration
            timer_near_zero = baseline <= SESSION_TIMER_RESET_MAX_SECONDS
            starts_new_session = (
                timer_dropped
                and (
                    timer_near_zero or self._resume_saw_selection_menu
                    or (
                        self.data["live"] and self._bridge_timer.accepted is not None
                        and pending_duration - seconds > SESSION_TIMER_RESET_MAX_SECONDS
                    )
                )
            ) or (
                self._resume_saw_selection_menu and timer_near_zero
            )
            if starts_new_session:
                self._session_max_time = seconds
                self._session_timer_baseline = baseline
                self._confirm_session()
                if self._resume_at_deadline is not None:
                    self._resume_at_deadline = None
                    self._mark_session_generation()
                else:
                    self._finalize_pending_session()
                # Once a new timer is proven, no delayed predecessor face can
                # attach to the session that is now actively brushing.
                self._invalidate_session_display_face_capture()
                self._resume_timer_baseline = None
                self._resume_saw_selection_menu = False
                return

            if baseline < pending_duration:
                # A slightly lower packet can be delayed predecessor data, not
                # a reset. Once samples return above the ending timer, require
                # another forward step before accepting continuation.
                if seconds > pending_duration:
                    self._resume_timer_baseline = seconds
                self._session_max_time = seconds
                return

            self._merge_pending_session(seconds)
            return
        if confirm_session and not self._session_confirmed:
            self._expire_late_continuation_candidate()
            previous_baseline = self._session_timer_baseline
            if self._late_continuation_candidate is not None:
                if seconds < (previous_baseline or 0):
                    recent_duration = self._late_continuation_candidate.duration
                    if (
                        seconds <= SESSION_TIMER_RESET_MAX_SECONDS
                        or abs(seconds - recent_duration)
                        > SESSION_TIMER_RESET_MAX_SECONDS
                    ):
                        # A coherent reset or a substantially different timer
                        # wins over a superficially matching retained value.
                        self._late_continuation_candidate = None
                    self._session_timer_baseline = seconds
                    self._session_max_time = 0
                    return
                if previous_baseline is not None and seconds > previous_baseline:
                    self._resume_finalized_session(
                        self._late_continuation_candidate,
                        seconds,
                    )
                    return
                return
            if previous_baseline is None:
                recent = self._recent_session_matching_timer(seconds)
                if recent is not None:
                    self._late_continuation_candidate = recent
                    self._session_timer_baseline = seconds
                    self._session_max_time = 0
                    return
            self._session_timer_baseline, timer_advanced = (
                advance_session_timer_evidence(previous_baseline, seconds)
            )
            if not timer_advanced:
                # The first value may be a retained previous timer. Establish
                # a baseline (or recognize a reset) and require later progress.
                if previous_baseline is None or seconds < previous_baseline:
                    self._session_max_time = 0
                return
            self._confirm_session()
        if self._session_active and seconds > self._session_max_time:
            self._session_max_time = seconds

    def _accumulate_session_pressure_time(self, observed: float) -> None:
        """Accumulate time spent in the previous sampled pressure state."""
        if self._session_pressure_state_started is None:
            return
        if self._pressure_deadline is not None:
            observed = min(self._pressure_deadline, observed)
        elapsed = max(0.0, observed - self._session_pressure_state_started)
        if self._last_pressure == "high":
            self._session_high_pressure_time += elapsed
        elif self._last_pressure == "low":
            self._session_low_pressure_time += elapsed
        self._session_pressure_state_started = observed

    def _expire_pressure(self, now: float) -> None:
        """Stop accumulating a stale bridge reading even if the ticker was delayed."""
        if self._pressure_deadline is not None and now > self._pressure_deadline:
            self._accumulate_session_pressure_time(self._pressure_deadline)
            self._session_pressure_state_started = self._last_pressure = None
            self._clear_pressure()

    def _track_session_pressure(self, pressure: str, force: int | None = None) -> None:
        """Track a locally sampled pressure summary for the active session."""
        if not self._session_active:
            return
        observed = time.monotonic()
        self._session_pressure_samples += 1
        if pressure != self._last_pressure:
            self._accumulate_session_pressure_time(observed)
            if pressure == "high":
                self._session_high_pressure += 1
            elif pressure == "low":
                self._session_low_pressure += 1
            self._last_pressure = pressure
            self._session_pressure_state_started = observed
        elif self._session_pressure_state_started is None:
            self._session_pressure_state_started = observed
        # FF0B can report a short negative settling transient when the motor
        # starts. Keep tracking its pressure state, but do not let a value
        # that is not applied brushing force distort the session summary.
        if force is not None and force >= 0:
            self._session_pressure_force_total += force
            self._session_pressure_force_samples += 1
            self._session_pressure_force_max = (
                force
                if self._session_pressure_force_max is None
                else max(self._session_pressure_force_max, force)
            )

    def _apply_mode(self, raw: int, *, observed: bool = True) -> None:
        self.data["mode_raw"] = raw
        self.data["mode"] = MODES.get(raw, f"mode_{raw}")
        if observed:
            self.observed_fields.add("mode")
            self._bridge_mode_pending = False
        if self._session_active:
            self._session_mode = self.data["mode"]

    def _apply_sector(
        self,
        raw: int,
        total: int | None,
        sector_timer: int | None = None,
        *,
        track_session: bool = True,
    ) -> None:
        self.data["sector_raw"] = raw
        running = self.data["state_raw"] == RUNNING_STATE
        current_total = self.data["number_of_sectors"]
        # A fresh running frame can correct an earlier advertisement hint.
        # Keep a schedule or FF09 count authoritative across transport changes.
        accept_total = current_total is None or (
            self._pacer_count_from_advertisement and track_session and running
        )
        sector, quadrant, decoded_total = decode_sector(
            raw, total if accept_total else None, current_total
        )
        self.data["sector"] = sector if running else "no_sector"
        if (
            track_session
            and self._session_active
            and self._session_confirmed
            and quadrant is not None
        ):
            self._session_sectors.add(quadrant)
        if decoded_total is not None and (quadrant is None or quadrant <= decoded_total):
            if decoded_total != current_total:
                self.data["number_of_sectors"] = decoded_total
                self._pacer_count_from_advertisement = True
            if accept_total and track_session and running and (total or 0) & 0x07:
                self.data["pacer_observed_count"] = decoded_total
        self._apply_pacer_anchor(quadrant, sector_timer)

    def _apply_ff09_sector(
        self, raw: int, total: int | None, sector_timer: int | None = None
    ) -> None:
        """Apply a zero-based quadrant value from FF09."""
        self.data["sector_raw"] = raw
        # A complete FF26 schedule outranks FF09. An explicit empty FF26
        # also rules out FF09's firmware-dependent slot-count hint.
        quadrant_index = raw & 0x07
        has_quadrant = raw not in (0xF0, 0xFF)
        accepts_total = (
            not self.data["pacer_configuration_read"]
            and total is not None
            and 1 <= total <= 8
            and not (
                self._session_active and self._session_confirmed
                and total < max(self._session_sectors, default=0)
            )
            and (not has_quadrant or quadrant_index < total)
            # Eight may describe capacity until FF26 or the brush actually
            # reaching the eighth sector confirms it.
            and (total < 8 or (has_quadrant and quadrant_index == 7))
        )
        running = self.data["state_raw"] == RUNNING_STATE
        sector, quadrant, decoded_total = decode_ff09_sector(
            raw,
            total if accepts_total else None,
            None if accepts_total else self.data["number_of_sectors"],
        )
        self.data["sector"] = sector if running else "no_sector"
        if accepts_total:
            self.data["number_of_sectors"] = decoded_total
            self._pacer_count_from_advertisement = False
            self.data["pacer_observed_count"] = decoded_total
        if self._session_active and quadrant is not None:
            self._session_sectors.add(quadrant)
        self._apply_pacer_anchor(quadrant, sector_timer)

    def _apply_pacer_anchor(
        self, quadrant: int | None, sector_timer: int | None
    ) -> None:
        """Anchor local pacer advancement to a brush-provided FF09 sample."""
        if self.data.get("state_raw") != RUNNING_STATE:
            self.data["sector_timer"] = None
            self._pacer_anchor = None
            return
        if quadrant is None or sector_timer is None:
            return
        elapsed = int(self.data.get("time") or 0)
        self.data["sector_timer"] = sector_timer
        self._pacer_anchor = (quadrant, sector_timer, elapsed)

    def _update_pacer_progress(self) -> None:
        """Advance sector and sector timer from the configured FF26 schedule."""
        if not self._session_active or self.data.get("state_raw") != RUNNING_STATE:
            return
        sector_times = self.data.get("sector_times")
        elapsed = self.data.get("time")
        if not isinstance(sector_times, list) or not isinstance(elapsed, int):
            return

        if self._pacer_anchor is not None:
            anchor_sector, anchor_timer, anchor_elapsed = self._pacer_anchor
            sector, sector_timer = advance_pacer_progress(
                anchor_sector,
                anchor_timer,
                max(0, elapsed - anchor_elapsed),
                sector_times,
            )
        else:
            sector, sector_timer = derive_pacer_progress(elapsed, sector_times)

        if sector is None or sector_timer is None:
            return
        self.data["sector"] = f"sector_{sector}"
        self.data["sector_timer"] = sector_timer

    def _apply_battery_status(
        self,
        payload: bytes | bytearray | None,
        source: str | None = None,
        *,
        read_versions: dict[str, int] | None = None,
    ) -> bool:
        if payload is None:
            return False
        parsed = parse_battery_status(
            payload,
            protocol_version=self.data.get("protocol_version"),
        )
        if read_versions is not None:
            parsed = {
                key: value
                for key, value in parsed.items()
                if read_versions.get(key) == self._battery_field_versions.get(key)
            }
        for key in parsed:
            self._battery_field_versions[key] = self._battery_field_versions.get(key, 0) + 1
        if "battery_time_remaining" in parsed:
            # FF05 can arrive before FF02. Zero is ambiguous until we know the
            # protocol, but the percentage can be published immediately.
            self._pending_battery_runtime_zero = (
                parsed["battery_time_remaining"] == 0
                and self.data["protocol_version"] is None
            )
            if self._pending_battery_runtime_zero:
                del parsed["battery_time_remaining"]
        received_at = dt_util.utcnow()
        for key in BATTERY_DIAGNOSTICS:
            value = parsed.get(key)
            if value is not None:
                self.last_battery_measurements[key] = (value, received_at.isoformat())
        self.data.update(parsed)
        self.observed_fields.update(parsed)
        if self._brush_identity.features.capture != "off":
            _LOGGER.debug(
                "%s: protocol-6 FF05 capture at %s from %s: %s "
                "(battery=%s, remaining=%s)",
                self.name,
                dt_util.utcnow().isoformat(),
                source or self.data.get("data_source"),
                bytes(payload).hex(" "),
                parsed.get("battery"),
                parsed.get("battery_time_remaining"),
            )
        if "battery" not in parsed:
            return False
        self.data["battery_updated_at"] = received_at
        self.data["battery_source"] = source or self.data.get("data_source")
        return True

    def _apply_device_info(self, payload: bytes | bytearray | None) -> None:
        if payload is None:
            return
        parsed = parse_device_info(payload)
        if parsed:
            self._apply_device_identity(
                parsed["model_id"],
                parsed["protocol_version"],
                parsed["firmware_revision"],
            )

    def _apply_device_identity(
        self,
        model_id: int,
        protocol_version: int,
        firmware_revision: int,
        *,
        second_controller_version: int | None = None,
        media_content_version: int | None = None,
    ) -> None:
        self.data["model_id"] = model_id
        self.data["model_name"] = MODEL_NAMES.get(
            model_id, f"Oral-B model 0x{model_id:02x}"
        )
        self.data["protocol_version"] = protocol_version
        if self._pending_battery_runtime_zero:
            self._pending_battery_runtime_zero = False
            self.data["battery_time_remaining"] = None if zero_runtime_unavailable(protocol_version) else 0
            self.observed_fields.add("battery_time_remaining")
        self.data["firmware_revision"] = firmware_revision
        if second_controller_version is not None:
            self.data["second_controller_version"] = second_controller_version
        if media_content_version is not None:
            self.data["media_content_version"] = media_content_version
        self.data["firmware_version"] = brush_firmware_version(
            firmware_revision,
            self.data.get("second_controller_version"),
            self.data.get("media_content_version"),
        )

    def _apply_pacer(self, payload: bytes | bytearray | None) -> None:
        if payload is None:
            return
        parsed = parse_pacer(payload)
        self.data["pacer_configuration_read"] = True
        self._pacer_count_from_advertisement = False
        if not parsed:
            # A successful all-zero/empty FF26 read means no timer schedule is
            # configured.  Clear any retained schedule and do not let FF09's
            # firmware-specific slot-count hint replace it.
            self.data["number_of_sectors"] = None
            self.data["sector_times"] = None
            self.data["target_duration"] = None
            return
        self.data["number_of_sectors"] = parsed.pop("number_of_sectors")
        self.data.update(parsed)
        self._update_pacer_progress()

    def _apply_available_modes(self, payload: bytes | bytearray | None) -> None:
        if payload is None:
            return
        raw_modes = parse_available_modes(payload)
        if raw_modes:
            self.data["available_modes_raw"] = raw_modes
            self.data["available_modes"] = [
                MODES.get(raw, f"mode_{raw}") for raw in raw_modes
            ]
            self.observed_fields.add("available_modes")

    def _apply_refill(self, payload: bytes | bytearray | None) -> None:
        if payload is None:
            return
        parsed = parse_refill_remainder(payload)
        if parsed:
            self.data.update(parsed)
            seconds = parsed["refill_brushing_time"]
            self.data["refill_brushing_time_hours"] = (
                seconds / 3600 if seconds is not None else None
            )
            self.observed_fields.update(("refill_days", "refill_brushing_time_hours"))
            state_raw = parsed["refill_state_raw"]
            self.data["refill_state"] = REFILL_STATES.get(
                state_raw, f"state_{state_raw}"
            )

    def _apply_ring_color(self, payload: bytes | bytearray | None) -> None:
        if payload is not None:
            parsed = parse_ring_color(payload)
            self.data.update(parsed)
            self.observed_fields.update(parsed)

    def _apply_smiley(
        self,
        payload: bytes | bytearray | None,
        *,
        source: str | None = None,
        capture_result: bool = True,
    ) -> None:
        """Apply the live display and correlate a real result when bounded."""
        if not payload:
            return
        raw = payload[0]
        observed_at = time.monotonic()
        self.data["smiley_raw"] = raw
        self.data["smiley"] = SMILEYS.get(raw, f"face_{raw}")
        self.data["smiley_source"] = source or self.data.get("data_source")
        self._last_smiley_sample_raw = raw
        self._last_smiley_sample_monotonic = observed_at
        self._last_smiley_sample_generation = (
            self._session_face_generation if self._session_active else None
        )
        self._last_smiley_sample_source = self.data["smiley_source"]
        pending_generation = self._pending_session_face_generation
        if capture_result and pending_generation is not None and (
            not self._session_active
            or self._session_face_generation == pending_generation
        ):
            self._capture_session_display_face(
                raw,
                generation=pending_generation,
                source=self._last_smiley_sample_source,
                observed_at=observed_at,
            )

    def _apply_pressure(
        self,
        payload: bytes | bytearray | None,
        source: str | None = None,
    ) -> None:
        """Apply a native FF0B sample from either a direct or bridge path."""
        if not payload:
            return
        if source:
            self.data["data_source"] = source
        if not self.is_brushing():
            self._clear_pressure()
            return
        self._expire_pressure(time.monotonic())
        raw = bytes(payload)
        parsed = parse_pressure_sample(raw)
        self.data["pressure_raw"] = raw.hex()
        pressure_state_raw = int(parsed["pressure_state_raw"])
        self.data["pressure"] = PRESSURE_STATES.get(
            pressure_state_raw, f"pressure_{pressure_state_raw}"
        )
        self.data["pressure_force"] = parsed["pressure_force"]
        self.data["motor_angle_raw"] = parsed["motor_angle_raw"]
        self.data["motor_target_raw"] = parsed["motor_target_raw"]
        self.data["pressure_source"] = source or self.data.get("data_source")
        self._track_session_pressure(self.data["pressure"], self.data["pressure_force"])
        self._pressure_deadline = (
            time.monotonic() + _PRESSURE_FRESHNESS_SECONDS
            if source == DATA_SOURCE_CHARGER
            else None
        )

    def _apply_advertisement_pressure(self, status: int, *, current: bool) -> None:
        """Apply active contact feedback from advertisement status byte 4."""
        if not current or not self.is_brushing():
            self._clear_pressure()
            return
        self.data["pressure"] = decode_advertisement_pressure(status)
        self.data["pressure_raw"] = f"{status:02x}"
        self.data["pressure_source"] = DATA_SOURCE_ADVERTISEMENT
        self.data["pressure_force"] = None
        self.data["motor_angle_raw"] = None
        self.data["motor_target_raw"] = None
        self._track_session_pressure(self.data["pressure"])

    def _clear_pressure(self) -> None:
        """Clear transient pressure and source-specific live diagnostics."""
        self._pressure_deadline = None
        self.data["pressure"] = None
        self.data["pressure_raw"] = None
        self.data["pressure_source"] = None
        self.data["pressure_force"] = None
        self.data["motor_angle_raw"] = None
        self.data["motor_target_raw"] = None

    # ------------------------------------------------------------- teardown
    async def _reconnect_loop(self) -> None:
        """Live mode: keep trying to hold the connection.

        The brush has a single connection slot and stops advertising
        while any client holds it, so advertisement callbacks alone
        cannot trigger reconnects. It also drops idle clients after
        ~30 s of its own accord; _on_disconnect reconnects immediately
        when that happens, and this loop is the backstop.
        """
        try:
            while not self._stopping:
                await asyncio.sleep(RECONNECT_INTERVAL_SECONDS)
                if self._stopping:
                    return
                if self._client and self._client.is_connected:
                    continue
                if self.data.get("state_raw") in RELEASE_STATES:
                    continue
                self._schedule_connect()
        except asyncio.CancelledError:
            pass

    def _watchdog(self) -> None:
        client = self._client

        async def _watch() -> None:
            while self._owns_client(client):
                await asyncio.sleep(30)
                if not self._owns_client(client):
                    return
                if time.monotonic() - self._last_activity > STALE_CONNECTION_SECONDS:
                    _LOGGER.debug("%s: connection stale, rebuilding", self.name)
                    await self._async_disconnect()
                    return

        self._watchdog_task = self.hass.async_create_task(_watch())

    def _schedule_release(self) -> None:
        if self._disconnect_task and not self._disconnect_task.done():
            return

        client = self._client

        async def _release() -> None:
            await asyncio.sleep(RELEASE_GRACE_SECONDS)
            if self._owns_client(client):
                await self._async_disconnect()

        self._disconnect_task = self.hass.async_create_task(_release())

    def _on_disconnect(self, client: BleakClientWithServiceCache) -> None:
        self.hass.loop.call_soon_threadsafe(self._handle_client_disconnect, client)

    @callback
    def _handle_client_disconnect(self, client: BleakClientWithServiceCache) -> None:
        if client is not self._client:
            return
        self._detach_direct_client()
        if self._stopping:
            return
        self._push()
        if (
            self.mode == CONNECTION_MODE_LIVE
            and self.data.get("state_raw") not in RELEASE_STATES
        ):
            # _async_connect waits for this client's backend cleanup first.
            self._schedule_connect()

    def _cancel_direct_task(self, attribute: str) -> None:
        task = getattr(self, attribute)
        setattr(self, attribute, None)
        if task is not None and not task.done() and task is not asyncio.current_task():
            task.cancel()

    def _detach_direct_client(self) -> None:
        client, self._client = self._client, None
        self._cancel_session_display_face_read()
        self._cancel_direct_task("_disconnect_task")
        self._cancel_direct_task("_watchdog_task")
        self._direct_state_seen = False
        self._direct_available = False
        self.data["live"] = False
        if client is not None:
            self._client_cleanup.start(client)

    async def _async_disconnect(self) -> None:
        self._detach_direct_client()
        await self._client_cleanup.wait()
        self._push()

    # --------------------------------------------------------------- update
    def _push(self) -> None:
        if self._charger_state_fresh and not (self.charger and self.charger.available):
            self._charger_state_fresh = False
        self.available = (
            self._advertisement_available
            or self._direct_available
            or bool(self.charger and self.charger.available)
        )
        if self.charger:
            self.data["charger_address"] = self.charger.address
            self.data["charger_bridge_latency_ms"] = self.charger.data.get(
                "last_response_latency_ms"
            )
        async_dispatcher_send(self.hass, f"{SIGNAL_UPDATE}_{self.address}", self.data)
