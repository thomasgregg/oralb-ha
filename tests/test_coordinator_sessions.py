"""Regression tests for passively tracked session durations."""

from __future__ import annotations

import asyncio
import importlib
import pathlib
import sys
import types
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

COMPONENT_PATH = (
    pathlib.Path(__file__).parents[1] / "custom_components" / "oralb_live"
)

# Import the modules without executing the integration's __init__.py, which
# would pull in the whole Home Assistant setup stack for a decoder test.
_PACKAGE = types.ModuleType("oralb_live")
_PACKAGE.__path__ = [str(COMPONENT_PATH)]
sys.modules.setdefault("oralb_live", _PACKAGE)

# These imports intentionally fail collection when the Home Assistant test
# dependencies are absent. Silently skipping this module would hide the
# integration's coordinator, session and restore regressions behind a green
# test run.
const = importlib.import_module("oralb_live.const")
coordinator = importlib.import_module("oralb_live.coordinator")
sensor = importlib.import_module("oralb_live.sensor")


def _advertisement(payload: bytes):
    """A minimal stand-in for what the bluetooth callback hands over."""
    return types.SimpleNamespace(
        manufacturer_data={const.ORALB_MANUFACTURER_ID: payload},
        rssi=-60,
        address="AA:BB:CC:DD:EE:FF",
    )


def _payload(
    state: int,
    seconds: int,
    sector: int = 1,
    face: int = 0,
    pressure: int = 0x72,
) -> bytes:
    """Build a protocol 6 advertisement carrying a state and a timer."""
    return bytes(
        [
            0x06,  # protocol
            0x31,  # model type
            0x32,  # firmware
            state,
            pressure,  # pressure/status flags
            seconds // 60,  # minutes
            seconds % 60,  # seconds
            0x00,  # mode
            sector | (face << 3),
            0x00,  # sector timer
            0x00,  # total sectors
        ]
    )


class PassiveSessionDurationTests(unittest.TestCase):
    """The recorded duration has to match what the brush displayed."""

    def _coordinator(self, mode: str = const.CONNECTION_MODE_CHARGER):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        c = coordinator.OralBLiveCoordinator(
            MagicMock(), "AA:BB:CC:DD:EE:FF", "test", mode
        )
        c._session_pause_grace_seconds = 0
        c._maybe_schedule_sync = lambda *args, **kwargs: None
        c._schedule_connect = lambda *args, **kwargs: None
        return c

    def test_final_timer_of_the_ending_advertisement_is_recorded(self) -> None:
        """The quiet advertisement carries the session's highest timer value.

        A brush advertises roughly every ten seconds, and the value it sends
        alongside idle is the one it stopped at. Losing it leaves the record
        up to a full advertising interval short of the reported time.
        """
        c = self._coordinator()
        for seconds in (5, 60, 123):
            c._parse_advertisement(_advertisement(_payload(3, seconds)))
        c._parse_advertisement(_advertisement(_payload(2, 130)))

        self.assertEqual(c.data["time"], 130)
        self.assertEqual(c.data["last_session_duration"], 130)

    def test_first_running_advertisement_still_starts_the_session(self) -> None:
        """A session seen for a single advertisement keeps that timer."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 42)))
        c._parse_advertisement(_advertisement(_payload(2, 42)))

        self.assertEqual(c.data["last_session_duration"], 42)

    def test_pressure_sample_exposes_raw_motor_diagnostics(self) -> None:
        c = self._coordinator()
        c._apply_state(const.RUNNING_STATE)
        c._apply_pressure(
            bytes.fromhex("01 34 12 78 56 bc 9a f0 de aa"),
            const.DATA_SOURCE_CHARGER,
        )

        self.assertEqual(c.data["pressure"], "normal")
        self.assertEqual(c.data["pressure_force"], 0x5678)
        self.assertEqual(c.data["motor_angle_raw"], 0x9ABC)
        self.assertEqual(c.data["motor_target_raw"], 0xDEF0)

        c._apply_pressure(bytes([0]), const.DATA_SOURCE_DIRECT)

        self.assertEqual(c.data["pressure"], "low")
        self.assertIsNone(c.data["pressure_force"])
        self.assertIsNone(c.data["motor_angle_raw"])
        self.assertIsNone(c.data["motor_target_raw"])

    def test_negative_startup_force_is_excluded_from_session_summary(self) -> None:
        samples = (
            (0, -2000),
            (1, -510),
            (2, -23),
            (0, 163),
            (1, 2200),
            (2, 5463),
        )

        for source in (const.DATA_SOURCE_DIRECT, const.DATA_SOURCE_CHARGER):
            with self.subTest(source=source):
                c = self._coordinator(const.CONNECTION_MODE_LIVE)
                c._apply_state(const.RUNNING_STATE)
                c._track_session_time(10, confirm_session=True)
                for pressure_state, force in samples:
                    payload = bytes((pressure_state, 0, 0)) + force.to_bytes(
                        2, "little", signed=True
                    )
                    c._apply_pressure(payload, source)

                self.assertEqual(c._session_pressure_samples, len(samples))
                self.assertEqual(c._session_pressure_force_samples, 3)
                self.assertEqual(c._session_pressure_force_total, 7826)
                self.assertEqual(c._session_pressure_force_max, 5463)
                self.assertEqual(c._session_high_pressure, 2)
                self.assertEqual(c._session_low_pressure, 2)

                c._apply_state(2)
                self.assertEqual(c.data["last_session_average_pressure"], 2609)
                self.assertEqual(c.data["last_session_maximum_pressure"], 5463)

    def test_idle_pressure_is_unknown_across_source_changes(self) -> None:
        """Reconnects cannot turn an untouched handle into a pressure reading."""
        c = self._coordinator()

        c._parse_advertisement(_advertisement(_payload(2, 0, pressure=0x72)))
        self.assertIsNone(c.data["pressure"])
        self.assertIsNone(c.data["pressure_raw"])
        self.assertIsNone(c.data["pressure_source"])

        c._apply_pressure(bytes([0]), const.DATA_SOURCE_DIRECT)
        self.assertIsNone(c.data["pressure"])
        self.assertIsNone(c.data["pressure_raw"])
        self.assertIsNone(c.data["pressure_source"])

        c._parse_advertisement(_advertisement(_payload(2, 0, pressure=0x52)))
        self.assertIsNone(c.data["pressure"])
        self.assertIsNone(c.data["pressure_raw"])
        self.assertIsNone(c.data["pressure_source"])
        self.assertIsNone(c.data["last_session_duration"])

    def test_active_advertisement_pressure_uses_status_high_bit(self) -> None:
        """Normal, button-only and high-bit advertisement values stay distinct."""
        c = self._coordinator()

        c._parse_advertisement(_advertisement(_payload(3, 1, pressure=0x72)))
        self.assertEqual(c.data["pressure"], "normal")
        self.assertEqual(c.data["pressure_raw"], "72")
        self.assertEqual(c.data["pressure_source"], const.DATA_SOURCE_ADVERTISEMENT)

        c._parse_advertisement(_advertisement(_payload(3, 2, pressure=0x38)))
        self.assertEqual(c.data["pressure"], "normal")

        c._parse_advertisement(_advertisement(_payload(3, 3, pressure=0xF2)))
        self.assertEqual(c.data["pressure"], "high")

    def test_ending_session_clears_pressure_after_accounting(self) -> None:
        """The quiet edge clears live pressure without inventing a low event."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 20, pressure=0x72)))
        c._parse_advertisement(_advertisement(_payload(2, 21, pressure=0x72)))

        self.assertIsNone(c.data["pressure"])
        self.assertIsNone(c.data["pressure_source"])
        self.assertEqual(c.data["last_session_low_pressure"], 0)
        self.assertEqual(c.data["last_session_high_pressure"], 0)

    def test_cached_advertisement_does_not_restore_transient_pressure(self) -> None:
        """A startup cache may seed identity but never live contact feedback."""
        c = self._coordinator()
        c._parse_advertisement(
            _advertisement(_payload(3, 20, pressure=0xF2)), track_session=False
        )

        self.assertIsNone(c.data["pressure"])
        self.assertIsNone(c.data["pressure_raw"])
        self.assertIsNone(c.data["pressure_source"])

    def test_selection_menu_pressure_waits_for_session_confirmation(self) -> None:
        """An idle mode-button press cannot become retained normal pressure."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(8, 0, pressure=0xF2)))
        c._parse_advertisement(_advertisement(_payload(8, 0, pressure=0x72)))

        self.assertIsNone(c.data["pressure"])
        self.assertIsNone(c.data["pressure_raw"])
        self.assertIsNone(c.data["pressure_source"])
        self.assertTrue(c._session_active)
        self.assertFalse(c._session_confirmed)

    def test_confirmed_selection_menu_session_carries_pressure(self) -> None:
        """Timer progress enables pressure for firmware that stays in its menu."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(8, 0, pressure=0x72)))
        c._parse_advertisement(_advertisement(_payload(8, 1, pressure=0xF2)))

        self.assertTrue(c._session_confirmed)
        self.assertEqual(c.data["pressure"], "high")
        self.assertEqual(c.data["pressure_raw"], "f2")
        self.assertEqual(c.data["pressure_source"], const.DATA_SOURCE_ADVERTISEMENT)

    def test_direct_mode_requires_running_for_pressure(self) -> None:
        """Direct selection_menu is not the passive firmware brushing quirk."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        c._parse_advertisement(_advertisement(_payload(8, 0, pressure=0xF2)))
        self.assertIsNone(c.data["pressure"])

        c._parse_advertisement(_advertisement(_payload(3, 1, pressure=0xF2)))
        self.assertEqual(c.data["pressure"], "high")

        for raw, expected in ((0, "low"), (1, "normal"), (2, "high")):
            with self.subTest(raw=raw):
                c._apply_pressure(bytes([raw]), const.DATA_SOURCE_DIRECT)
                self.assertEqual(c.data["pressure"], expected)
                self.assertEqual(c.data["pressure_source"], const.DATA_SOURCE_DIRECT)

        c._apply_state(2)
        self.assertIsNone(c.data["pressure"])
        self.assertIsNone(c.data["pressure_source"])

    def test_ending_advertisement_keeps_face_with_session(self) -> None:
        """The result face belongs to the session that just ended."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 60)))
        c._parse_advertisement(_advertisement(_payload(2, 69, face=5)))

        self.assertEqual(c.data["smiley"], "special_5")
        self.assertEqual(c.data["smiley_source"], const.DATA_SOURCE_ADVERTISEMENT)
        self.assertEqual(c.data["last_session_display_face"], "special_5")
        self.assertEqual(
            c.data["last_session_display_face_source"],
            const.DATA_SOURCE_ADVERTISEMENT,
        )

    def test_ending_advertisement_without_result_keeps_face_unknown(self) -> None:
        """Display-off is not a substitute for a missing session verdict."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 60)))
        c._parse_advertisement(_advertisement(_payload(2, 69, face=0)))

        self.assertEqual(c.data["smiley"], "off")
        self.assertIsNone(c.data["last_session_display_face"])

    def test_ending_advertisement_keeps_standard_result_with_session(self) -> None:
        """Raw face 1 is the lowest verdict, not an unavailable placeholder."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 20, face=0)))
        c._parse_advertisement(_advertisement(_payload(2, 21, face=1)))

        self.assertEqual(c.data["smiley"], "standard")
        self.assertEqual(c.data["last_session_display_face"], "standard")

    def test_result_on_next_quiet_advertisement_is_still_captured(self) -> None:
        """The result may appear one packet after the state-ending packet."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 60)))
        c._parse_advertisement(_advertisement(_payload(2, 69, face=0)))
        c._parse_advertisement(_advertisement(_payload(2, 69, face=5)))

        self.assertEqual(c.data["last_session_display_face"], "special_5")

    def test_later_live_face_does_not_overwrite_session_result(self) -> None:
        """Waking the selection menu changes Smiley, not Last session."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 60)))
        c._parse_advertisement(_advertisement(_payload(2, 69, face=5)))

        c._parse_advertisement(_advertisement(_payload(8, 0, face=0)))
        c._parse_advertisement(_advertisement(_payload(2, 0, face=0)))

        self.assertEqual(c.data["smiley"], "off")
        self.assertEqual(c.data["smiley_source"], const.DATA_SOURCE_ADVERTISEMENT)
        self.assertEqual(c.data["last_session_display_face"], "special_5")
        self.assertEqual(
            c.data["last_session_display_face_source"],
            const.DATA_SOURCE_ADVERTISEMENT,
        )

    def test_ignored_provisional_session_does_not_replace_result_face(self) -> None:
        """A menu-only transition cannot attach its face to the last session."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 30)))
        c._parse_advertisement(_advertisement(_payload(2, 30, face=4)))

        c._parse_advertisement(_advertisement(_payload(8, 0, face=2)))
        c._parse_advertisement(_advertisement(_payload(4, 0, face=2)))

        self.assertEqual(c.data["last_session_display_face"], "special_4")

    def test_back_to_back_sessions_keep_only_the_latest_result_face(self) -> None:
        """A newly completed session replaces the previous session's face."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 30)))
        c._parse_advertisement(_advertisement(_payload(2, 30, face=4)))
        c._parse_advertisement(_advertisement(_payload(3, 1)))
        c._parse_advertisement(_advertisement(_payload(3, 45)))
        c._parse_advertisement(_advertisement(_payload(2, 45, face=7)))

        self.assertEqual(c.data["last_session_display_face"], "special_7")

    def test_back_to_back_session_without_result_does_not_inherit_face(self) -> None:
        """The next passive session stays unknown when it has no verdict."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 30)))
        c._parse_advertisement(_advertisement(_payload(2, 30, face=4)))
        c._parse_advertisement(_advertisement(_payload(3, 1)))
        c._parse_advertisement(_advertisement(_payload(3, 45)))
        c._parse_advertisement(_advertisement(_payload(2, 45, face=0)))

        self.assertIsNone(c.data["last_session_display_face"])

    def test_new_session_without_correlated_face_clears_previous_result(self) -> None:
        """A direct session must not inherit an older advertisement result."""
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        c = coordinator.OralBLiveCoordinator(
            MagicMock(), "AA:BB:CC:DD:EE:FF", "test", const.CONNECTION_MODE_LIVE
        )
        c._session_pause_grace_seconds = 0
        c.data["last_session_display_face"] = "special_5"

        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(30, confirm_session=True)
        c._apply_state(2)

        self.assertIsNone(c.data["last_session_display_face"])

    def test_a_quiet_brush_does_not_invent_a_session(self) -> None:
        """Idle advertisements on their own record nothing."""
        c = self._coordinator()
        for _ in range(3):
            c._parse_advertisement(_advertisement(_payload(2, 0)))

        self.assertIsNone(c.data["last_session_duration"])

    def test_menu_only_observation_remains_provisional(self) -> None:
        """Opening the mode menu without timer progress is not brushing."""
        c = self._coordinator()
        c._session_pending_sync = False
        c._parse_advertisement(_advertisement(_payload(8, 0)))
        c._parse_advertisement(_advertisement(_payload(4, 0)))

        self.assertIsNone(c.data["last_session_duration"])
        self.assertEqual(c._session_generation, 0)
        self.assertFalse(c._session_pending_sync)

    def test_invalid_session_record_does_not_overwrite_battery(self) -> None:
        """An uncommitted all-zero FF29 buffer is not a battery reading."""
        c = self._coordinator()
        c.data["protocol_version"] = 8
        c.data["battery"] = 76
        c.data["battery_updated_at"] = "previous-update"
        c.data["battery_source"] = const.DATA_SOURCE_DIRECT

        result = asyncio.run(c._async_apply_session_record(bytes(21), None))

        self.assertEqual(result, "invalid")
        self.assertEqual(c.data["battery"], 76)
        self.assertEqual(c.data["battery_updated_at"], "previous-update")
        self.assertEqual(c.data["battery_source"], const.DATA_SOURCE_DIRECT)

    def test_battery_entity_exposes_only_stable_metadata(self) -> None:
        """Temporary protocol-capture fields do not leak into stable entities."""
        c = self._coordinator()
        c._apply_battery_status(bytes.fromhex("5b 00 00 00"), const.DATA_SOURCE_DIRECT)

        description = next(item for item in sensor.SENSORS if item.key == "battery")
        entity = sensor.OralBLiveSensor(c, description)
        with patch.object(entity, "async_write_ha_state"):
            entity._handle_update(c.data)

        self.assertEqual(
            entity.extra_state_attributes,
            {
                "last_read": c.data["battery_updated_at"],
                "source": const.DATA_SOURCE_DIRECT,
            },
        )

    def test_protocol_6_ff29_cannot_override_ff05_battery(self) -> None:
        """Protocol 6 keeps its valid FF05 value and local session summary."""
        c = self._coordinator()
        c.data["protocol_version"] = 6
        c.data["last_session_duration"] = 120
        c.data["last_session_source"] = const.DATA_SOURCE_ADVERTISEMENT
        c._apply_battery_status(
            bytes.fromhex("5b 00 00 00"), const.DATA_SOURCE_DIRECT
        )
        record = bytes.fromhex(
            "ff 02 02 00 00 01 03 02 04 05 07 07 06 01 00 00 00 00 00 00"
        )

        result = asyncio.run(
            c._async_apply_session_record(record, bytes.fromhex("02 56 3c 32"))
        )

        self.assertEqual(result, "unsupported")
        self.assertEqual(c.data["battery"], 91)
        self.assertIsNone(c.data["battery_time_remaining"])
        self.assertEqual(c.data["battery_source"], const.DATA_SOURCE_DIRECT)
        self.assertEqual(c.data["last_session_duration"], 120)
        self.assertEqual(
            c.data["last_session_source"], const.DATA_SOURCE_ADVERTISEMENT
        )
        self.assertNotIn("battery_status_raw", c.data)
        self.assertNotIn("battery_status_source", c.data)
        self.assertNotIn("last_session_record_raw", c.data)

    def test_valid_duplicate_session_record_fills_unknown_battery(self) -> None:
        """A previously counted real record remains useful for battery state."""
        c = self._coordinator()
        c.data["protocol_version"] = 8
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        c._last_synced_session_ts = int.from_bytes(record[0:4], "little")
        c._store.async_save = AsyncMock()

        result = asyncio.run(c._async_apply_session_record(record, None))

        self.assertEqual(result, "duplicate")
        self.assertEqual(c.data["battery"], 94)
        # No RTC means the measurement time is unknown, not the read time.
        self.assertIsNone(c.data["battery_updated_at"])
        self.assertEqual(c.data["battery_source"], const.DATA_SOURCE_SESSION)
        c._store.async_save.assert_awaited_once()

    def test_same_timestamp_longer_record_refines_without_recounting(self) -> None:
        """A final FF29 may extend an interim record from the same timer run."""
        c = self._coordinator()
        c.data["protocol_version"] = 8
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        session_ts = int.from_bytes(record[0:4], "little")
        now = coordinator.dt_util.utcnow()
        c._last_synced_session_ts = session_ts
        c.data["last_session_start"] = now
        c.data["last_session_duration"] = 100
        c.data["last_session_display_face"] = "special_5"
        c.data["last_session_id"] = 353
        c.data["last_session_source"] = const.DATA_SOURCE_SESSION
        c.data["sessions_today"] = 1
        c._store.async_save = AsyncMock()

        result = asyncio.run(
            c._async_apply_session_record(
                record,
                record[:4],
                rtc_sampled_at=now,
            )
        )

        self.assertEqual(result, "new")
        self.assertEqual(c.data["last_session_duration"], 128)
        self.assertEqual(c.data["last_session_display_face"], "special_5")
        self.assertEqual(c.data["sessions_today"], 1)

    def test_old_same_timestamp_record_cannot_replace_newer_local_session(self) -> None:
        c = self._coordinator()
        c.data["protocol_version"] = 8
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        c._last_synced_session_ts = int.from_bytes(record[0:4], "little")
        c._store.async_save = AsyncMock()
        c.data["last_session_duration"] = 50
        c.data["last_session_id"] = None
        c.data["last_session_source"] = const.DATA_SOURCE_ADVERTISEMENT

        result = asyncio.run(c._async_apply_session_record(record, None))

        self.assertEqual(result, "duplicate")
        self.assertEqual(c.data["last_session_duration"], 50)

    def test_retained_record_preserves_face_when_reconciling_same_session(self) -> None:
        """FF29 refines a passive record but has no replacement face."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 110)))
        c._parse_advertisement(_advertisement(_payload(2, 120, face=6)))
        c.data["protocol_version"] = 8
        passive_start = c.data["last_session_start"]
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        c._last_synced_session_ts = 0
        c._store.async_save = AsyncMock()

        result = asyncio.run(
            c._async_apply_session_record(
                record,
                (int.from_bytes(record[:4], "little") + 128).to_bytes(4, "little"),
                rtc_sampled_at=passive_start + timedelta(seconds=128),
            )
        )

        self.assertEqual(result, "new")
        self.assertEqual(c.data["last_session_source"], const.DATA_SOURCE_SESSION)
        self.assertEqual(c.data["last_session_display_face"], "special_6")

    def test_reconciled_record_keeps_window_open_for_late_face(self) -> None:
        """FF29 may arrive before FF0A without losing same-session association."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 110)))
        c._parse_advertisement(_advertisement(_payload(2, 120, face=0)))
        c.data["protocol_version"] = 8
        passive_start = c.data["last_session_start"]
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        c._last_synced_session_ts = 0
        c._store.async_save = AsyncMock()

        result = asyncio.run(
            c._async_apply_session_record(
                record,
                (int.from_bytes(record[:4], "little") + 128).to_bytes(4, "little"),
                rtc_sampled_at=passive_start + timedelta(seconds=128),
            )
        )
        c._apply_smiley(b"\x06", source=const.DATA_SOURCE_CHARGER)

        self.assertEqual(result, "new")
        self.assertEqual(c.data["last_session_display_face"], "special_6")

    def test_new_retained_record_does_not_inherit_previous_face(self) -> None:
        """A newer FF29-only session has an unknown face, not a stale one."""
        c = self._coordinator()
        c.data["protocol_version"] = 8
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        c._last_synced_session_ts = 0
        c._store.async_save = AsyncMock()
        now = coordinator.dt_util.utcnow()
        c.data["last_session_start"] = now - timedelta(hours=1)
        c.data["last_session_display_face"] = "special_5"

        result = asyncio.run(
            c._async_apply_session_record(
                record,
                (int.from_bytes(record[:4], "little") + 128).to_bytes(4, "little"),
                rtc_sampled_at=now + timedelta(seconds=128),
            )
        )

        self.assertEqual(result, "new")
        self.assertIsNone(c.data["last_session_display_face"])

    def test_new_retained_record_closes_old_face_capture_window(self) -> None:
        """Delayed FF0A for a predecessor cannot modify a newer FF29 record."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 60)))
        c._parse_advertisement(_advertisement(_payload(2, 60, face=0)))
        c.data["protocol_version"] = 8
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        c._last_synced_session_ts = 0
        c._store.async_save = AsyncMock()
        newer_wall_time = c.data["last_session_start"] + timedelta(minutes=10)

        result = asyncio.run(
            c._async_apply_session_record(
                record,
                (int.from_bytes(record[:4], "little") + 128).to_bytes(4, "little"),
                rtc_sampled_at=newer_wall_time + timedelta(seconds=128),
            )
        )
        c._apply_smiley(b"\x06", source=const.DATA_SOURCE_DIRECT)

        self.assertEqual(result, "new")
        self.assertIsNone(c.data["last_session_display_face"])


class PauseResumeSessionTests(unittest.TestCase):
    """One continuing handle timer remains one logical brushing session."""

    def _coordinator(self, mode: str = const.CONNECTION_MODE_CHARGER):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        c = coordinator.OralBLiveCoordinator(
            MagicMock(), "AA:BB:CC:DD:EE:FF", "test", mode
        )
        c._session_pause_grace_seconds = 20
        c._schedule_pending_session_finalize = lambda: False
        c._maybe_schedule_sync = lambda *args, **kwargs: None
        c._schedule_connect = lambda *args, **kwargs: None
        return c

    def test_multiple_continuing_fragments_finalize_once_with_final_face(self) -> None:
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 60)))
        original_start = c._session_start
        c._parse_advertisement(_advertisement(_payload(2, 69, face=3)))

        self.assertIsNone(c.data["last_session_start"])
        self.assertEqual(c._pending_session.display_face, "special_3")

        c._parse_advertisement(_advertisement(_payload(3, 69)))
        c._parse_advertisement(_advertisement(_payload(3, 70)))
        c._parse_advertisement(_advertisement(_payload(2, 80, face=3)))
        c._parse_advertisement(_advertisement(_payload(3, 80)))
        c._parse_advertisement(_advertisement(_payload(3, 81)))
        c._parse_advertisement(_advertisement(_payload(2, 101, face=4)))

        self.assertTrue(c._finalize_pending_session())
        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_start"], original_start)
        self.assertEqual(c.data["last_session_duration"], 101)
        self.assertEqual(c.data["last_session_display_face"], "special_4")
        self.assertEqual(c._session_generation, 1)
        self.assertEqual(len(c._pending_passive_sessions), 1)

    def test_late_selection_menu_tail_refines_published_session_once(self) -> None:
        """The issue-33 127->128 tail cannot replace the real session summary."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 127, sector=4)))
        original_start = c._session_start
        c._session_sectors = {1, 2, 3, 4}
        c._session_pressure_samples = 40
        c._session_high_pressure = 39
        c._session_high_pressure_time = 12.5
        c._parse_advertisement(_advertisement(_payload(2, 127, face=6)))
        c._finalize_pending_session()

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c._session_generation, 1)

        c._parse_advertisement(_advertisement(_payload(8, 127, sector=1)))
        self.assertEqual(c._session_generation, 1)
        c._parse_advertisement(_advertisement(_payload(8, 128, sector=1)))
        c._parse_advertisement(_advertisement(_payload(2, 128, face=6)))
        c._finalize_pending_session()

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_start"], original_start)
        self.assertEqual(c.data["last_session_duration"], 128)
        self.assertEqual(c.data["last_session_sectors"], 4)
        self.assertEqual(c.data["last_session_high_pressure"], 39)
        self.assertEqual(c.data["last_session_high_pressure_time"], 12.5)
        self.assertEqual([row.duration for row in c.history.rows], [128])
        self.assertEqual(c.data["last_session_display_face"], "special_6")
        self.assertEqual(c._session_generation, 1)
        self.assertEqual(len(c._pending_passive_sessions), 1)

    def test_late_menu_tail_with_timer_reset_is_a_new_session(self) -> None:
        """A real near-zero reset still wins inside the reconciliation window."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 30)))
        c._parse_advertisement(_advertisement(_payload(2, 30)))
        c._finalize_pending_session()

        c._parse_advertisement(_advertisement(_payload(8, 30)))
        c._parse_advertisement(_advertisement(_payload(8, 0)))
        c._parse_advertisement(_advertisement(_payload(8, 1)))
        c._parse_advertisement(_advertisement(_payload(2, 5)))
        c._finalize_pending_session()

        self.assertEqual(c.data["sessions_today"], 2)
        self.assertEqual(c.data["last_session_duration"], 5)
        self.assertEqual(c._session_generation, 2)

    def test_slightly_lower_late_tail_does_not_create_a_session(self) -> None:
        """One out-of-order tail packet cannot defeat recent-session matching."""
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 80)))
        c._parse_advertisement(_advertisement(_payload(2, 80)))
        c._finalize_pending_session()

        c._parse_advertisement(_advertisement(_payload(8, 80)))
        c._parse_advertisement(_advertisement(_payload(8, 79)))
        c._parse_advertisement(_advertisement(_payload(8, 81)))
        c._parse_advertisement(_advertisement(_payload(2, 81)))
        c._finalize_pending_session()

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_duration"], 81)
        self.assertEqual(c._session_generation, 1)

    def test_recent_menu_tail_without_progress_does_not_create_generation(self) -> None:
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 40)))
        c._parse_advertisement(_advertisement(_payload(2, 40)))
        c._finalize_pending_session()

        c._parse_advertisement(_advertisement(_payload(8, 40)))
        c._parse_advertisement(_advertisement(_payload(9, 40)))

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c._session_generation, 1)
        self.assertFalse(c._session_active)

    def test_late_tail_cannot_downgrade_retained_session_details(self) -> None:
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 127)))
        c._session_sectors = {1, 2, 3, 4}
        c._session_pressure_samples = 40
        c._session_high_pressure = 39
        c._parse_advertisement(_advertisement(_payload(2, 127, face=6)))
        c._finalize_pending_session()
        c.data.update(
            {
                "last_session_sectors": 6,
                "last_session_high_pressure": 40,
                "last_session_average_pressure": 1900,
                "last_session_maximum_pressure": 3300,
                "last_session_battery_end": 94,
                "last_session_target_duration": 120,
                "last_session_id": 353,
                "last_session_source": const.DATA_SOURCE_SESSION,
            }
        )

        c._parse_advertisement(_advertisement(_payload(8, 127)))
        c._parse_advertisement(_advertisement(_payload(8, 128)))
        c._parse_advertisement(_advertisement(_payload(2, 128, face=6)))
        c._finalize_pending_session()

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_sectors"], 6)
        self.assertEqual(c.data["last_session_high_pressure"], 40)
        self.assertEqual(c.data["last_session_average_pressure"], 1900)
        self.assertEqual(c.data["last_session_maximum_pressure"], 3300)
        self.assertEqual(c.data["last_session_battery_end"], 94)
        self.assertEqual(c.data["last_session_target_duration"], 120)
        self.assertEqual(c.data["last_session_id"], 353)
        self.assertEqual(c.data["last_session_source"], const.DATA_SOURCE_SESSION)

    def test_sectors_and_pressure_summaries_merge_without_idle_time(self) -> None:
        c = self._coordinator(const.CONNECTION_MODE_LIVE)
        with patch.object(coordinator.time, "monotonic", return_value=100.0):
            c._apply_state(const.RUNNING_STATE)
            c._track_session_time(10, confirm_session=True)
            c._apply_ff09_sector(0, 4)
        with patch.object(coordinator.time, "monotonic", return_value=101.0):
            c._apply_pressure(bytes((2, 0, 0, 100, 0)), const.DATA_SOURCE_DIRECT)
        with patch.object(coordinator.time, "monotonic", return_value=102.0):
            c._apply_state(2)

        with patch.object(coordinator.time, "monotonic", return_value=110.0):
            c._apply_state(const.RUNNING_STATE)
            c._track_session_time(10, confirm_session=True)
            c._track_session_time(11, confirm_session=True)
            c._apply_ff09_sector(1, 4)
        with patch.object(coordinator.time, "monotonic", return_value=111.0):
            c._apply_pressure(bytes((0, 0, 0, 44, 1)), const.DATA_SOURCE_DIRECT)
        with patch.object(coordinator.time, "monotonic", return_value=113.0):
            c._apply_state(2)

        c._finalize_pending_session()
        self.assertEqual(c.data["last_session_sectors"], 2)
        self.assertEqual(c.data["last_session_high_pressure"], 1)
        self.assertEqual(c.data["last_session_low_pressure"], 1)
        self.assertEqual(c.data["last_session_high_pressure_time"], 1.0)
        self.assertEqual(c.data["last_session_low_pressure_time"], 2.0)
        self.assertEqual(c.data["last_session_average_pressure"], 200)
        self.assertEqual(c.data["last_session_maximum_pressure"], 300)

    def test_selection_menu_and_coherent_reset_create_a_new_session(self) -> None:
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 30)))
        c._parse_advertisement(_advertisement(_payload(2, 30, face=4)))

        c._parse_advertisement(_advertisement(_payload(8, 0)))
        c._parse_advertisement(_advertisement(_payload(3, 1)))

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_duration"], 30)
        self.assertEqual(c.data["last_session_display_face"], "special_4")
        self.assertEqual(c._session_generation, 2)

        c._parse_advertisement(_advertisement(_payload(2, 5, face=7)))
        c._finalize_pending_session()
        self.assertEqual(c.data["sessions_today"], 2)
        self.assertEqual(c.data["last_session_duration"], 5)
        self.assertEqual(c.data["last_session_display_face"], "special_7")

    def test_selection_menu_does_not_override_a_large_continuing_timer(self) -> None:
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 30)))
        original_start = c._session_start
        c._parse_advertisement(_advertisement(_payload(2, 30, face=3)))

        c._parse_advertisement(_advertisement(_payload(8, 30)))
        c._parse_advertisement(_advertisement(_payload(3, 31)))

        self.assertIsNone(c._pending_session)
        self.assertEqual(c._session_start, original_start)
        self.assertIsNone(c.data["sessions_today"])

    def test_selection_menu_disambiguates_overlapping_very_short_timers(self) -> None:
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 3)))
        c._parse_advertisement(_advertisement(_payload(2, 3, face=1)))

        c._parse_advertisement(_advertisement(_payload(8, 3)))
        c._parse_advertisement(_advertisement(_payload(3, 4)))

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_duration"], 3)
        self.assertEqual(c._session_generation, 2)

    def test_equal_short_timer_without_menu_route_can_continue(self) -> None:
        c = self._coordinator(const.CONNECTION_MODE_LIVE)
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(3, confirm_session=True)
        original_start = c._session_start
        c._apply_state(2)

        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(3, confirm_session=True)
        c._track_session_time(4, confirm_session=True)

        self.assertIsNone(c._pending_session)
        self.assertEqual(c._session_start, original_start)

    def test_summary_only_observation_still_requests_retained_session(self) -> None:
        c = self._coordinator()

        c._apply_state(9)

        self.assertEqual(c._session_generation, 1)
        self.assertTrue(c._session_pending_sync)
        self.assertFalse(c._session_active)

    def test_stale_high_timer_before_reset_cannot_merge_sessions(self) -> None:
        c = self._coordinator(const.CONNECTION_MODE_LIVE)
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(80, confirm_session=True)
        c._apply_state(2)

        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(81, confirm_session=True)  # delayed predecessor
        c._track_session_time(0, confirm_session=True)
        c._track_session_time(1, confirm_session=True)

        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_duration"], 80)
        self.assertEqual(c._session_max_time, 1)

    def test_slightly_lower_stale_timer_can_recover_to_continuation(self) -> None:
        c = self._coordinator(const.CONNECTION_MODE_LIVE)
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(80, confirm_session=True)
        original_start = c._session_start
        c._apply_state(2)

        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(79, confirm_session=True)
        c._track_session_time(82, confirm_session=True)
        self.assertIsNotNone(c._pending_session)
        c._track_session_time(83, confirm_session=True)

        self.assertIsNone(c._pending_session)
        self.assertEqual(c._session_start, original_start)
        self.assertEqual(c._session_max_time, 83)

    def test_final_timer_after_idle_updates_the_pending_duration(self) -> None:
        c = self._coordinator(const.CONNECTION_MODE_LIVE)
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(60, confirm_session=True)
        c._apply_state(2)

        c._track_session_time(62, confirm_session=True)
        c._finalize_pending_session()

        self.assertEqual(c.data["last_session_duration"], 62)

    def test_wrong_timeout_generation_cannot_finalize_current_pending_stop(self) -> None:
        c = self._coordinator(const.CONNECTION_MODE_LIVE)
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(20, confirm_session=True)
        c._apply_state(2)
        generation = c._pending_session.face_generation

        self.assertFalse(c._finalize_pending_session(generation + 1))
        self.assertIsNotNone(c._pending_session)
        self.assertTrue(c._finalize_pending_session(generation))
        self.assertEqual(c.data["sessions_today"], 1)

    def test_charger_synthetic_zero_is_not_timer_reset_evidence(self) -> None:
        c = self._coordinator()
        c._start_charger_ticker = lambda: None
        c._cancel_charger_ticker = lambda: None
        c._advance_charger_timer = lambda *, sampled_at=None: None
        c._charger_session_started(confirmed=True)
        original_start = c._session_start
        c._track_session_time(20, confirm_session=True)
        c._charger_session_ended()

        c._charger_session_started(confirmed=True)
        self.assertEqual(c.data["time"], 0)
        c._charger_timer_anchor = (0, 100.0)
        with patch.object(coordinator.time, "monotonic", return_value=102.0):
            coordinator.OralBLiveCoordinator._advance_charger_timer(c)
        self.assertIsNotNone(c._pending_session)
        self.assertIsNone(c._resume_timer_baseline)
        asyncio.run(c._async_apply_charger_passthrough("FF08", b"\x00\x14"))
        asyncio.run(c._async_apply_charger_passthrough("FF08", b"\x00\x15"))

        self.assertIsNone(c._pending_session)
        self.assertEqual(c._session_start, original_start)
        self.assertEqual(c._session_max_time, 21)
        self.assertEqual(c._session_generation, 1)

    def test_final_ff29_refines_combined_session_without_recounting(self) -> None:
        c = self._coordinator()
        c._parse_advertisement(_advertisement(_payload(3, 110)))
        c._parse_advertisement(_advertisement(_payload(2, 120, face=3)))
        c._parse_advertisement(_advertisement(_payload(3, 120)))
        c._parse_advertisement(_advertisement(_payload(3, 121)))
        c._parse_advertisement(_advertisement(_payload(2, 128, face=6)))
        c._finalize_pending_session()
        c.data["protocol_version"] = 8
        local_start = c.data["last_session_start"]
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")
        c._last_synced_session_ts = 0
        c._store.async_save = AsyncMock()

        result = asyncio.run(
            c._async_apply_session_record(
                record,
                (int.from_bytes(record[:4], "little") + 128).to_bytes(4, "little"),
                rtc_sampled_at=local_start + timedelta(seconds=128),
            )
        )

        self.assertEqual(result, "new")
        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_duration"], 128)
        self.assertEqual(c.data["last_session_display_face"], "special_6")
        self.assertEqual(c.data["last_session_source"], const.DATA_SOURCE_SESSION)


class PauseResumeTimeoutTests(unittest.IsolatedAsyncioTestCase):
    """A real stop still finalizes after the bounded pause grace."""

    async def test_unresumed_stop_finalizes_after_timeout(self) -> None:
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        hass = MagicMock()
        tasks: list[asyncio.Task] = []

        def _create_background_task(coro, name):
            task = asyncio.create_task(coro, name=name)
            tasks.append(task)
            return task

        hass.async_create_background_task.side_effect = _create_background_task
        c = coordinator.OralBLiveCoordinator(
            hass,
            "AA:BB:CC:DD:EE:FF",
            "test",
            const.CONNECTION_MODE_LIVE,
        )
        c._session_pause_grace_seconds = 0.01
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(12, confirm_session=True)
        c._apply_state(2)

        self.assertIsNone(c.data["last_session_duration"])
        await asyncio.gather(*tasks)
        self.assertEqual(c.data["last_session_duration"], 12)
        self.assertEqual(c.data["sessions_today"], 1)

    async def test_charger_ff29_waits_for_logical_finalization(self) -> None:
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        hass = MagicMock()
        tasks: list[asyncio.Task] = []

        def _create_background_task(coro, name):
            task = asyncio.create_task(coro, name=name)
            tasks.append(task)
            return task

        hass.async_create_background_task.side_effect = _create_background_task
        c = coordinator.OralBLiveCoordinator(
            hass,
            "AA:BB:CC:DD:EE:FF",
            "test",
            const.CONNECTION_MODE_CHARGER,
        )
        c._session_pause_grace_seconds = 20
        c._schedule_pending_session_finalize = lambda: False
        c._store.async_save = AsyncMock()
        c._last_synced_session_ts = 0
        c.data["protocol_version"] = 8
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(128, confirm_session=True)
        c._apply_state(2)
        record = bytes.fromhex("26e4ff3161017800800064000a001321280201045e")

        await c._async_apply_charger_passthrough("FF29", record)
        # A completed record needs a clock at/after its end, with a matching
        # wall sample. A clock equal to its start is an uncommitted pair.
        with patch.object(
            coordinator.dt_util, "utcnow",
            return_value=c._session_start + timedelta(seconds=128),
        ):
            await c._async_apply_charger_passthrough(
                "FF22", (int.from_bytes(record[:4], "little") + 128).to_bytes(4, "little"),
            )
        self.assertIsNone(c.data["last_session_duration"])
        self.assertIsNotNone(c._charger_session_record)

        c._finalize_pending_session()
        await asyncio.gather(*tasks)
        self.assertEqual(c.data["sessions_today"], 1)
        self.assertEqual(c.data["last_session_duration"], 128)
        self.assertEqual(c.data["last_session_source"], const.DATA_SOURCE_SESSION)


class SessionsTodayDateTests(unittest.TestCase):
    """Daily counts are scoped to Home Assistant's local calendar day."""

    def _coordinator(self):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        return coordinator.OralBLiveCoordinator(
            MagicMock(),
            "AA:BB:CC:DD:EE:FF",
            "test",
            const.CONNECTION_MODE_CHARGER,
        )

    def test_dated_restore_discards_yesterdays_count(self) -> None:
        c = self._coordinator()
        now = datetime(2026, 9, 18, 8, tzinfo=timezone.utc)

        with patch.object(coordinator.dt_util, "now", return_value=now):
            c.restore_sessions_today(2, "2026-09-17")

        self.assertEqual(c.data["sessions_today"], 0)
        self.assertEqual(c.sessions_today_date.isoformat(), "2026-09-18")

    def test_legacy_restore_survives_only_when_last_session_is_today(self) -> None:
        now = datetime(2026, 9, 18, 8, tzinfo=timezone.utc)
        for last_start, expected in (
            (datetime(2026, 9, 18, 6, tzinfo=timezone.utc), 2),
            (datetime(2026, 9, 17, 22, tzinfo=timezone.utc), 0),
        ):
            with self.subTest(last_start=last_start):
                c = self._coordinator()
                c.data["last_session_start"] = last_start
                with patch.object(coordinator.dt_util, "now", return_value=now):
                    c.complete_last_session_restore()
                    c.restore_sessions_today(2, None)
                self.assertEqual(c.data["sessions_today"], expected)

    def test_midnight_reset_publishes_zero(self) -> None:
        c = self._coordinator()
        c.data["sessions_today"] = 3
        c._sessions_today_date = datetime(2026, 9, 17).date()
        c._push = MagicMock()

        c._async_reset_sessions_today(datetime(2026, 9, 18))

        self.assertEqual(c.data["sessions_today"], 0)
        self.assertEqual(c.sessions_today_date.isoformat(), "2026-09-18")
        c._push.assert_called_once()

    def test_yesterdays_delayed_session_is_not_counted_today(self) -> None:
        c = self._coordinator()
        now = datetime(2026, 9, 18, 8, tzinfo=timezone.utc)
        start = datetime(2026, 9, 17, 22, tzinfo=timezone.utc)

        with patch.object(coordinator.dt_util, "now", return_value=now):
            c._count_session_for_today(start)

        self.assertEqual(c.data["sessions_today"], 0)


class ConnectedSessionDisplayFaceRegressionTests(unittest.TestCase):
    """Reproduce display-face loss on connected delivery paths from issue 18."""

    def _coordinator(self, mode: str):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        c = coordinator.OralBLiveCoordinator(
            MagicMock(), "AA:BB:CC:DD:EE:FF", "test", mode
        )
        c._session_pause_grace_seconds = 0
        c._maybe_schedule_sync = lambda *args, **kwargs: None
        c._schedule_connect = lambda *args, **kwargs: None
        c.data["data_source"] = (
            const.DATA_SOURCE_DIRECT
            if mode == const.CONNECTION_MODE_LIVE
            else const.DATA_SOURCE_CHARGER
        )
        return c

    @staticmethod
    def _notify(c, uuid: str, payload: bytes) -> None:
        char = types.SimpleNamespace(uuid=uuid)
        c._on_notify(char, bytearray(payload))

    def _complete_session(self, c) -> None:
        self._notify(c, const.CHAR_STATE, bytes((const.RUNNING_STATE,)))
        self._notify(c, const.CHAR_BRUSH_TIME, b"\x00\x3e")
        self._notify(c, const.CHAR_STATE, b"\x02")

    def test_direct_ff0a_notification_is_attached_to_completed_session(self) -> None:
        """Match the reported special_3 notification at the direct idle edge."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        self._complete_session(c)
        self._notify(c, const.CHAR_SMILEY, b"\x03")

        self.assertEqual(c.data["smiley"], "special_3")
        self.assertEqual(c.data["smiley_source"], const.DATA_SOURCE_DIRECT)
        self.assertEqual(c.data["last_session_display_face"], "special_3")
        self.assertEqual(
            c.data["last_session_display_face_source"], const.DATA_SOURCE_DIRECT
        )

    def test_direct_session_without_ff0a_remains_unknown(self) -> None:
        """No notification is a normal unavailable result, not a placeholder."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)
        c._apply_smiley(b"\x00")

        self._complete_session(c)

        self.assertEqual(c.data["smiley"], "off")
        self.assertIsNone(c.data["last_session_display_face"])

    def test_direct_standard_notification_is_attached_to_completed_session(
        self,
    ) -> None:
        """A directly notified raw face 1 is a genuine low-score verdict."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        self._complete_session(c)
        self._notify(c, const.CHAR_SMILEY, b"\x01")

        self.assertEqual(c.data["smiley"], "standard")
        self.assertEqual(c.data["last_session_display_face"], "standard")

    def test_standard_notification_just_before_idle_is_still_correlated(self) -> None:
        """Raw face 1 follows the same cross-character ordering rules as higher faces."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        with patch.object(coordinator.time, "monotonic", return_value=100.0):
            self._notify(c, const.CHAR_STATE, bytes((const.RUNNING_STATE,)))
            self._notify(c, const.CHAR_BRUSH_TIME, b"\x00\x15")
            self._notify(c, const.CHAR_SMILEY, b"\x01")
        with patch.object(coordinator.time, "monotonic", return_value=101.0):
            self._notify(c, const.CHAR_STATE, b"\x02")

        self.assertEqual(c.data["last_session_display_face"], "standard")

    def test_result_notification_just_before_idle_is_still_correlated(self) -> None:
        """FF0A and FF04 ordering cannot decide whether the result is kept."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        with patch.object(coordinator.time, "monotonic", return_value=100.0):
            self._notify(c, const.CHAR_STATE, bytes((const.RUNNING_STATE,)))
            self._notify(c, const.CHAR_BRUSH_TIME, b"\x00\x3e")
            self._notify(c, const.CHAR_SMILEY, b"\x06")
        with patch.object(coordinator.time, "monotonic", return_value=101.0):
            self._notify(c, const.CHAR_STATE, b"\x02")

        self.assertEqual(c.data["last_session_display_face"], "special_6")

    def test_old_in_session_face_is_not_mistaken_for_the_result(self) -> None:
        """Only a sample close to the state edge may cross notification order."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        with patch.object(coordinator.time, "monotonic", return_value=100.0):
            self._notify(c, const.CHAR_STATE, bytes((const.RUNNING_STATE,)))
            self._notify(c, const.CHAR_BRUSH_TIME, b"\x00\x3e")
            self._notify(c, const.CHAR_SMILEY, b"\x06")
        with patch.object(coordinator.time, "monotonic", return_value=103.0):
            self._notify(c, const.CHAR_STATE, b"\x02")

        self.assertIsNone(c.data["last_session_display_face"])

    def test_first_result_is_frozen_against_later_display_changes(self) -> None:
        """A captured verdict cannot become another face or display-off."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        self._complete_session(c)
        self._notify(c, const.CHAR_SMILEY, b"\x03")
        self._notify(c, const.CHAR_SMILEY, b"\x04")
        self._notify(c, const.CHAR_SMILEY, b"\x00")

        self.assertEqual(c.data["smiley"], "off")
        self.assertEqual(c.data["last_session_display_face"], "special_3")

    def test_standard_result_is_frozen_against_later_display_changes(self) -> None:
        """The lowest verdict has the same immutability as every higher result."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        self._complete_session(c)
        self._notify(c, const.CHAR_SMILEY, b"\x01")
        self._notify(c, const.CHAR_SMILEY, b"\x03")
        self._notify(c, const.CHAR_SMILEY, b"\x00")

        self.assertEqual(c.data["smiley"], "off")
        self.assertEqual(c.data["last_session_display_face"], "standard")

    def test_result_after_capture_window_is_not_attached(self) -> None:
        """A later menu face must not leak into the completed session."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        with patch.object(coordinator.time, "monotonic", return_value=100.0):
            self._complete_session(c)
        with patch.object(
            coordinator.time,
            "monotonic",
            return_value=(
                100.0 + const.SESSION_DISPLAY_FACE_CAPTURE_WINDOW_SECONDS + 0.1
            ),
        ):
            self._notify(c, const.CHAR_SMILEY, b"\x05")

        self.assertEqual(c.data["smiley"], "special_5")
        self.assertIsNone(c.data["last_session_display_face"])

    def test_standard_after_capture_window_is_not_attached(self) -> None:
        """Accepting raw face 1 must not weaken the bounded-session guard."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        with patch.object(coordinator.time, "monotonic", return_value=100.0):
            self._complete_session(c)
        with patch.object(
            coordinator.time,
            "monotonic",
            return_value=(
                100.0 + const.SESSION_DISPLAY_FACE_CAPTURE_WINDOW_SECONDS + 0.1
            ),
        ):
            self._notify(c, const.CHAR_SMILEY, b"\x01")

        self.assertEqual(c.data["smiley"], "standard")
        self.assertIsNone(c.data["last_session_display_face"])

    def test_new_session_invalidates_previous_capture_window(self) -> None:
        """A delayed result from a predecessor cannot attach after a new start."""
        c = self._coordinator(const.CONNECTION_MODE_LIVE)

        self._complete_session(c)
        self._notify(c, const.CHAR_STATE, bytes((const.RUNNING_STATE,)))
        self._notify(c, const.CHAR_SMILEY, b"\x05")

        self.assertIsNone(c.data["last_session_display_face"])

    def test_charger_forwarded_ff0a_is_attached_to_completed_session(self) -> None:
        """The iO Sense FF0A path must associate the same way as direct GATT."""
        c = self._coordinator(const.CONNECTION_MODE_CHARGER)
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(62, confirm_session=True)
        c._apply_state(2)

        asyncio.run(c._async_apply_charger_passthrough("FF0A", b"\x04"))

        self.assertEqual(c.data["smiley"], "special_4")
        self.assertEqual(c.data["smiley_source"], const.DATA_SOURCE_CHARGER)
        self.assertEqual(c.data["last_session_display_face"], "special_4")
        self.assertEqual(
            c.data["last_session_display_face_source"], const.DATA_SOURCE_CHARGER
        )

    def test_charger_forwarded_standard_is_attached_to_completed_session(self) -> None:
        """The iO Sense path must retain raw face 1 as a valid verdict."""
        c = self._coordinator(const.CONNECTION_MODE_CHARGER)
        c._apply_state(const.RUNNING_STATE)
        c._track_session_time(21, confirm_session=True)
        c._apply_state(2)

        asyncio.run(c._async_apply_charger_passthrough("FF0A", b"\x01"))

        self.assertEqual(c.data["smiley"], "standard")
        self.assertEqual(c.data["last_session_display_face"], "standard")


class ConnectedSessionDisplayFaceReadTests(unittest.IsolatedAsyncioTestCase):
    """Verify the best-effort direct read fallback and its safety bounds."""

    def _coordinator(self):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        tasks: list[asyncio.Task] = []
        hass = MagicMock()

        def _create_background_task(coro, name):
            task = asyncio.create_task(coro, name=name)
            tasks.append(task)
            return task

        hass.async_create_background_task.side_effect = _create_background_task
        hass.async_create_task.side_effect = asyncio.create_task
        c = coordinator.OralBLiveCoordinator(
            hass,
            "AA:BB:CC:DD:EE:FF",
            "test",
            const.CONNECTION_MODE_LIVE,
        )
        c._session_pause_grace_seconds = 0
        c.data["data_source"] = const.DATA_SOURCE_DIRECT
        return c, tasks

    @staticmethod
    def _notify(c, uuid: str, payload: bytes) -> None:
        char = types.SimpleNamespace(uuid=uuid)
        c._on_notify(char, bytearray(payload))

    def _complete_session(self, c) -> None:
        self._notify(c, const.CHAR_STATE, bytes((const.RUNNING_STATE,)))
        self._notify(c, const.CHAR_BRUSH_TIME, b"\x00\x3e")
        self._notify(c, const.CHAR_STATE, b"\x02")

    async def test_reads_retry_from_off_to_result_without_disconnect(self) -> None:
        """Reproduce missing notifications and recover the transient by FF0A read."""
        c, tasks = self._coordinator()
        client = MagicMock()
        client.is_connected = True
        client.read_gatt_char = AsyncMock(side_effect=(b"\x00", b"\x03"))
        client.disconnect = AsyncMock()
        c._client = client

        with patch.object(
            coordinator, "SESSION_DISPLAY_FACE_READ_RETRY_DELAYS", (0.0, 0.0, 0.0)
        ):
            self._complete_session(c)
            await tasks[-1]

        self.assertEqual(client.read_gatt_char.await_count, 2)
        self.assertEqual(c.data["smiley"], "special_3")
        self.assertEqual(c.data["last_session_display_face"], "special_3")
        client.disconnect.assert_not_awaited()

    async def test_reads_retry_from_off_to_standard_result(self) -> None:
        """A later raw face 1 read ends retries and supplies the session verdict."""
        c, tasks = self._coordinator()
        client = MagicMock()
        client.is_connected = True
        client.read_gatt_char = AsyncMock(
            side_effect=(coordinator.BleakError("missed"), b"\x00", b"\x01")
        )
        client.disconnect = AsyncMock()
        c._client = client

        with patch.object(
            coordinator, "SESSION_DISPLAY_FACE_READ_RETRY_DELAYS", (0.0, 0.0, 0.0)
        ):
            self._complete_session(c)
            await tasks[-1]

        self.assertEqual(client.read_gatt_char.await_count, 3)
        self.assertEqual(c.data["smiley"], "standard")
        self.assertEqual(c.data["last_session_display_face"], "standard")
        client.disconnect.assert_not_awaited()

    async def test_failed_and_off_reads_leave_literal_null(self) -> None:
        """Errors and display-off still mean honest result unavailability."""
        c, tasks = self._coordinator()
        client = MagicMock()
        client.is_connected = True
        client.read_gatt_char = AsyncMock(
            side_effect=(coordinator.BleakError("missed"), b"\x00", b"\x00")
        )
        client.disconnect = AsyncMock()
        c._client = client

        with patch.object(
            coordinator, "SESSION_DISPLAY_FACE_READ_RETRY_DELAYS", (0.0, 0.0, 0.0)
        ):
            self._complete_session(c)
            await tasks[-1]

        self.assertEqual(client.read_gatt_char.await_count, 3)
        self.assertEqual(c.data["smiley"], "off")
        self.assertIsNone(c.data["last_session_display_face"])
        client.disconnect.assert_not_awaited()

    async def test_notification_closes_capture_before_fallback_reads(self) -> None:
        """A delivered FF0A notification makes active reads unnecessary."""
        c, tasks = self._coordinator()
        client = MagicMock()
        client.is_connected = True
        client.read_gatt_char = AsyncMock(return_value=b"\x07")
        c._client = client

        with patch.object(
            coordinator, "SESSION_DISPLAY_FACE_READ_RETRY_DELAYS", (0.0,)
        ):
            self._complete_session(c)
            self._notify(c, const.CHAR_SMILEY, b"\x03")
            await tasks[-1]

        client.read_gatt_char.assert_not_awaited()
        self.assertEqual(c.data["last_session_display_face"], "special_3")

    async def test_new_session_cancels_predecessor_read_sequence(self) -> None:
        """Back-to-back sessions cannot leave an old retry task running."""
        c, tasks = self._coordinator()
        client = MagicMock()
        client.is_connected = True
        client.read_gatt_char = AsyncMock(return_value=b"\x07")
        c._client = client

        with patch.object(
            coordinator, "SESSION_DISPLAY_FACE_READ_RETRY_DELAYS", (60.0,)
        ):
            self._complete_session(c)
            old_task = tasks[-1]
            self._notify(c, const.CHAR_STATE, bytes((const.RUNNING_STATE,)))
            with self.assertRaises(asyncio.CancelledError):
                await old_task

        client.read_gatt_char.assert_not_awaited()
        self.assertIsNone(c.data["last_session_display_face"])

    async def test_stop_cancels_pending_read_sequence(self) -> None:
        """Integration shutdown leaves no FF0A background task behind."""
        c, tasks = self._coordinator()
        client = MagicMock()
        client.is_connected = True
        client.read_gatt_char = AsyncMock(return_value=b"\x07")
        client.disconnect = AsyncMock()
        c._client = client

        with patch.object(
            coordinator, "SESSION_DISPLAY_FACE_READ_RETRY_DELAYS", (60.0,)
        ):
            self._complete_session(c)
            read_task = tasks[-1]
            await c.async_stop()
            with self.assertRaises(asyncio.CancelledError):
                await read_task

        self.assertTrue(read_task.done())
        client.read_gatt_char.assert_not_awaited()


class SessionSyncRetryTests(unittest.TestCase):
    """Unresolved generations remain recoverable without connection storms."""

    def _coordinator(self):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        c = coordinator.OralBLiveCoordinator(
            MagicMock(), "AA:BB:CC:DD:EE:FF", "test", const.CONNECTION_MODE_CHARGER
        )
        c.data["state_raw"] = 2
        c._maintenance_pending = False
        c._last_sync_ok = 1000.0
        return c

    def _run_sequence(self, c) -> None:
        with (
            patch.object(coordinator, "SESSION_RECORD_SETTLE_SECONDS", 0),
            patch.object(coordinator, "SYNC_RETRY_DELAY_SECONDS", 0),
            patch.object(
                coordinator,
                "SESSION_SYNC_RETRY_BACKOFF_SECONDS",
                (60, 300, 21600),
            ),
            patch.object(coordinator.time, "monotonic", return_value=1000.0),
        ):
            asyncio.run(c._async_sync_sequence())

    def test_failed_generation_stays_pending_and_unprocessed(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._async_sync_once = AsyncMock(return_value=coordinator._SyncOutcome())

        self._run_sequence(c)

        self.assertEqual(c._async_sync_once.await_count, const.SYNC_RETRY_ATTEMPTS)
        self.assertEqual(c._processed_session_generation, 0)
        self.assertTrue(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 1)
        self.assertEqual(c._session_sync_retry_not_before, 1060.0)

    def test_deferred_retry_uses_one_attempt_and_advances_backoff(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._session_sync_retry_count = 1
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("duplicate")
        )

        self._run_sequence(c)

        c._async_sync_once.assert_awaited_once()
        self.assertEqual(c._processed_session_generation, 0)
        self.assertTrue(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 2)
        self.assertEqual(c._session_sync_retry_not_before, 1300.0)

    def test_retry_backoff_caps_at_periodic_interval(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._session_sync_retry_count = 3
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("invalid")
        )

        self._run_sequence(c)

        c._async_sync_once.assert_awaited_once()
        self.assertEqual(c._session_sync_retry_count, 3)
        self.assertEqual(c._session_sync_retry_not_before, 22600.0)

    def test_new_record_resolves_generation_and_retry_state(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._session_sync_retry_count = 2
        c._session_sync_retry_not_before = 999.0
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("new")
        )

        self._run_sequence(c)

        c._async_sync_once.assert_awaited_once()
        self.assertEqual(c._processed_session_generation, 1)
        self.assertFalse(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 0)
        self.assertEqual(c._session_sync_retry_not_before, 0.0)

    def test_unsupported_record_resolves_generation_without_retry(self) -> None:
        """Known unsupported FF29 layouts keep the local session without retries."""
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("unsupported")
        )

        self._run_sequence(c)

        c._async_sync_once.assert_awaited_once()
        self.assertEqual(c._processed_session_generation, 1)
        self.assertFalse(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 0)
        self.assertEqual(c._session_sync_retry_not_before, 0.0)

    def test_unsupported_record_does_not_hide_failed_battery_refresh(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._maintenance_pending = True
        c._last_sync_ok = 0.0
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("unsupported", False, True)
        )

        self._run_sequence(c)

        self.assertEqual(c._processed_session_generation, 1)
        self.assertFalse(c._session_pending_sync)
        self.assertTrue(c._maintenance_pending)
        self.assertEqual(c._maintenance_sync_retry_count, 1)
        self.assertEqual(c._maintenance_sync_retry_not_before, 1060.0)

    def test_unsupported_record_and_fresh_battery_resolve_independently(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._maintenance_pending = True
        c._last_sync_ok = 0.0
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("unsupported", True, True)
        )

        self._run_sequence(c)

        self.assertEqual(c._processed_session_generation, 1)
        self.assertFalse(c._session_pending_sync)
        self.assertFalse(c._maintenance_pending)
        self.assertEqual(c._last_sync_ok, 1000.0)

    def test_fresh_battery_does_not_resolve_a_missing_session_record(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._maintenance_pending = True
        c._last_sync_ok = 0.0
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("missing", True, True)
        )

        self._run_sequence(c)

        self.assertEqual(c._processed_session_generation, 0)
        self.assertTrue(c._session_pending_sync)
        self.assertFalse(c._maintenance_pending)
        self.assertEqual(c._async_sync_once.await_count, const.SYNC_RETRY_ATTEMPTS)

    def test_concurrent_charger_resolution_does_not_resurrect_pending(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True

        async def _charger_wins():
            c._processed_session_generation = 1
            c._session_pending_sync = False
            return coordinator._SyncOutcome("duplicate")

        c._async_sync_once = AsyncMock(side_effect=_charger_wins)

        self._run_sequence(c)

        c._async_sync_once.assert_awaited_once()
        self.assertEqual(c._processed_session_generation, 1)
        self.assertFalse(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 0)
        self.assertEqual(c._session_sync_retry_not_before, 0.0)

    def test_newer_generation_is_processed_before_deferring(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True

        async def _new_generation_then_record():
            if c._session_generation == 1:
                c._session_generation = 2
                c._session_sync_retry_count = 0
                c._session_sync_retry_not_before = 0.0
                return coordinator._SyncOutcome()
            return coordinator._SyncOutcome("new")

        c._async_sync_once = AsyncMock(side_effect=_new_generation_then_record)

        self._run_sequence(c)

        self.assertEqual(c._async_sync_once.await_count, 2)
        self.assertEqual(c._processed_session_generation, 2)
        self.assertFalse(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 0)

    def test_verified_charger_hands_off_without_consuming_retry(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c.charger.address = "11:22:33:44:55:66"
        c._async_sync_once = AsyncMock(return_value=coordinator._SyncOutcome())

        self._run_sequence(c)

        c._async_sync_once.assert_not_awaited()
        self.assertEqual(c._processed_session_generation, 0)
        self.assertTrue(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 0)

    def test_confirmed_generation_resets_deferred_retry(self) -> None:
        c = self._coordinator()
        c._tracked_state_raw = 2
        c._session_sync_retry_count = 3
        c._session_sync_retry_not_before = 999.0

        c._apply_state(const.RUNNING_STATE)

        self.assertEqual(c._session_generation, 1)
        self.assertTrue(c._session_pending_sync)
        self.assertEqual(c._session_sync_retry_count, 0)
        self.assertEqual(c._session_sync_retry_not_before, 0.0)

    def test_startup_seed_still_performs_one_probe(self) -> None:
        c = self._coordinator()
        c._session_generation = 0
        c._processed_session_generation = 0
        c._session_pending_sync = True
        c._maintenance_pending = True
        c._last_sync_ok = 0.0
        c._async_sync_once = AsyncMock(
            return_value=coordinator._SyncOutcome("duplicate", True, True)
        )

        self._run_sequence(c)

        c._async_sync_once.assert_awaited_once()
        self.assertFalse(c._session_pending_sync)

    def test_scheduler_honours_deferred_retry_time(self) -> None:
        c = self._coordinator()
        c._session_generation = 1
        c._session_pending_sync = True
        c._last_sync_attempt = 0.0
        c._session_sync_retry_not_before = 200.0

        with patch.object(coordinator.time, "monotonic", return_value=100.0):
            c._maybe_schedule_sync()

        c.hass.async_create_background_task.assert_not_called()


class GattServiceRecoveryTests(unittest.IsolatedAsyncioTestCase):
    """A stale all-missing GATT table gets one bounded rediscovery."""

    class _Services:
        def __init__(self, core_present: bool) -> None:
            self.core_present = core_present

        def get_characteristic(self, uuid: str):
            if uuid == const.CHAR_STATE and self.core_present:
                return object()
            return None

    class _Client:
        def __init__(self, core_present: bool) -> None:
            self.services = GattServiceRecoveryTests._Services(core_present)
            self.clear_cache = AsyncMock(return_value=True)
            self.disconnect = AsyncMock()

    def _coordinator(self):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        return coordinator.OralBLiveCoordinator(
            MagicMock(),
            "AA:BB:CC:DD:EE:FF",
            "test",
            const.CONNECTION_MODE_CHARGER,
        )

    async def test_missing_core_characteristic_forces_one_uncached_discovery(
        self,
    ) -> None:
        c = self._coordinator()
        stale = self._Client(False)
        fresh = self._Client(True)
        establish = AsyncMock(side_effect=(stale, fresh))

        with patch.object(coordinator, "establish_connection", establish):
            result = await c._async_establish_brush_connection(
                object(), max_attempts=2
            )

        self.assertIs(result, fresh)
        self.assertEqual(establish.await_count, 2)
        stale.clear_cache.assert_awaited_once()
        stale.disconnect.assert_awaited_once()
        self.assertFalse(
            establish.await_args_list[1].kwargs["use_services_cache"]
        )

    async def test_present_core_does_not_refresh_for_missing_optional_values(
        self,
    ) -> None:
        c = self._coordinator()
        client = self._Client(True)
        establish = AsyncMock(return_value=client)

        with patch.object(coordinator, "establish_connection", establish):
            result = await c._async_establish_brush_connection(
                object(), max_attempts=2
            )

        self.assertIs(result, client)
        establish.assert_awaited_once()
        client.clear_cache.assert_not_awaited()

    async def test_persistently_missing_core_stops_after_one_refresh(self) -> None:
        c = self._coordinator()
        stale = self._Client(False)
        still_stale = self._Client(False)
        establish = AsyncMock(side_effect=(stale, still_stale))

        with (
            patch.object(coordinator, "establish_connection", establish),
            self.assertRaises(coordinator.BleakError),
        ):
            await c._async_establish_brush_connection(object(), max_attempts=2)

        self.assertEqual(establish.await_count, 2)
        still_stale.disconnect.assert_awaited_once()


class LiveSectorNumberingTests(unittest.TestCase):
    """FF09 counts its quadrants from zero, the advertisement from one."""

    def _coordinator(self):
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        c = coordinator.OralBLiveCoordinator(
            MagicMock(), "AA:BB:CC:DD:EE:FF", "test", const.CONNECTION_MODE_LIVE
        )
        c._maybe_schedule_sync = lambda *args, **kwargs: None
        c._schedule_connect = lambda *args, **kwargs: None
        c.data["state_raw"] = const.RUNNING_STATE
        return c

    def _notify(self, c, quadrant: int, total: int = 4) -> None:
        """Hand the coordinator one FF09 notification."""
        char = types.SimpleNamespace(uuid=const.CHAR_SECTOR)
        c._on_notify(char, bytearray([quadrant, 0, total]))

    def test_the_first_quadrant_is_reported_as_a_sector(self) -> None:
        """Zero means the first zone, not the absence of one.

        Read as an advertisement value it means "no sector defined", which
        is why the opening half minute of every session showed no zone at
        all.
        """
        c = self._coordinator()
        self._notify(c, 0)

        self.assertEqual(c.data["sector"], "sector_1")

    def test_each_quadrant_keeps_its_own_number(self) -> None:
        """A whole four-zone session, one notification per zone."""
        c = self._coordinator()
        for quadrant, expected in enumerate(
            ("sector_1", "sector_2", "sector_3", "sector_4")
        ):
            self._notify(c, quadrant)
            self.assertEqual(c.data["sector"], expected)

    def test_empty_ff26_rejects_slot_count_hint_and_maps_final_sentinel(self) -> None:
        """An empty schedule cannot turn FF09's slot count into eight zones."""
        c = self._coordinator()
        c._apply_pacer(bytes(8))

        for raw, expected in (
            (0, "sector_1"),
            (1, "sector_2"),
            (2, "sector_3"),
            (3, "sector_4"),
            (0xFF, "sector_4"),
        ):
            c._apply_ff09_sector(raw, 8)
            self.assertEqual(c.data["sector"], expected)
            self.assertIsNone(c.data["number_of_sectors"])

        self.assertIsNone(c.data["sector_times"])
        self.assertIsNone(c.data["target_duration"])

    def test_valid_ff26_schedule_remains_authoritative(self) -> None:
        c = self._coordinator()
        c._apply_pacer(bytes((15,) * 8))
        c._apply_ff09_sector(0, 4)
        self.assertEqual(c.data["number_of_sectors"], 8)
        c._apply_ff09_sector(0xFF, 4)
        self.assertEqual(c.data["sector"], "sector_8")

    def test_failed_ff26_read_keeps_ff09_fallback(self) -> None:
        c = self._coordinator()
        c._apply_pacer(None)
        c._apply_ff09_sector(0, 6)
        self.assertEqual(c.data["number_of_sectors"], 6)

    def test_ff09_count_requires_consistent_sector_evidence(self) -> None:
        c = self._coordinator()
        self._notify(c, 4, 2)
        self.assertIsNone(c.data["number_of_sectors"])
        self._notify(c, 0, 4)
        for raw in (0, 3, 0xF0, 0xFF):
            self._notify(c, raw, 8)
            self.assertEqual(c.data["number_of_sectors"], 4)
        self._notify(c, 7, 8)
        self.assertEqual(c.data["sector"], "sector_8")
        self.assertEqual(c.data["number_of_sectors"], 8)

    def test_the_advertisement_still_counts_from_one(self) -> None:
        """The other wire format is untouched: its 1 is the first zone."""
        c = self._coordinator()
        c.data["live"] = False
        c._parse_advertisement(_advertisement(_payload(3, 10, sector=1)))

        self.assertEqual(c.data["sector"], "sector_1")


class ChargerDeviceLinkTests(unittest.IsolatedAsyncioTestCase):
    """The charger uses a registry id link without deprecated DeviceInfo."""

    async def test_setup_links_existing_device_ids_without_via_device(self) -> None:
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        hass = MagicMock()
        entry = MagicMock()
        entry.entry_id = "entry-id"
        c = coordinator.OralBLiveCoordinator(
            hass,
            "AA:BB:CC:DD:EE:FF",
            "test",
            const.CONNECTION_MODE_CHARGER,
        )
        assert c.charger is not None
        c.charger.address = "11:22:33:44:55:66"
        c.charger.data["firmware"] = "0.3.4"
        hass.data = {const.DOMAIN: {entry.entry_id: c}}

        entity_registry = MagicMock()
        entity_registry.async_get_entity_id.return_value = None
        device_registry = MagicMock()
        brush_device = types.SimpleNamespace(id="brush-device-id")
        charger_device = types.SimpleNamespace(id="charger-device-id")
        device_registry.async_get_or_create.side_effect = (
            brush_device,
            charger_device,
        )
        async_add_entities = MagicMock()

        with (
            patch.object(sensor.er, "async_get", return_value=entity_registry),
            patch.object(sensor.dr, "async_get", return_value=device_registry),
            patch.object(
                sensor,
                "async_dispatcher_connect",
                return_value=lambda: None,
            ),
        ):
            await sensor.async_setup_entry(hass, entry, async_add_entities)

        device_registry.async_update_device.assert_called_once_with(
            "charger-device-id",
            via_device_id="brush-device-id",
        )
        charger_entities = list(async_add_entities.call_args_list[1].args[0])
        self.assertGreater(len(charger_entities), 0)
        self.assertNotIn("via_device", charger_entities[0].device_info)


class SessionsTodaySensorTests(unittest.IsolatedAsyncioTestCase):
    """The restored entity persists and publishes its represented date."""

    async def test_stale_dated_state_restores_as_zero_for_today(self) -> None:
        coordinator.async_dispatcher_send = lambda *args, **kwargs: None
        c = coordinator.OralBLiveCoordinator(
            MagicMock(),
            "AA:BB:CC:DD:EE:FF",
            "test",
            const.CONNECTION_MODE_CHARGER,
        )
        description = next(
            item for item in sensor.SENSORS if item.key == "sessions_today"
        )
        entity = sensor.OralBLiveSensor(c, description)
        entity.hass = MagicMock()
        entity.async_get_last_state = AsyncMock(
            return_value=types.SimpleNamespace(
                state="3",
                attributes={"count_date": "2026-09-17"},
            )
        )
        now = datetime(2026, 9, 18, 8, tzinfo=timezone.utc)

        with (
            patch.object(coordinator.dt_util, "now", return_value=now),
            patch.object(sensor, "async_dispatcher_connect", return_value=lambda: None),
            patch.object(entity, "async_write_ha_state"),
        ):
            await entity.async_added_to_hass()

        self.assertEqual(c.data["sessions_today"], 0)
        self.assertEqual(entity.native_value, 0)
        self.assertEqual(entity.extra_state_attributes["count_date"], "2026-09-18")


class LastSessionDisplayFaceSensorTests(unittest.IsolatedAsyncioTestCase):
    """The session face is exposed and restored with Last session."""

    def _entity(self):
        coordinator_instance = MagicMock()
        coordinator_instance.address = "AA:BB:CC:DD:EE:FF"
        coordinator_instance.available = True
        coordinator_instance.data = {
            "last_session_start": coordinator.dt_util.utcnow(),
            "last_session_display_face": "special_5",
            "last_session_display_face_source": const.DATA_SOURCE_DIRECT,
        }
        description = next(
            item for item in sensor.SENSORS if item.key == "last_session"
        )
        return (
            coordinator_instance,
            sensor.OralBLiveSensor(coordinator_instance, description),
        )

    def test_last_session_exposes_display_face_attribute(self) -> None:
        coordinator_instance, entity = self._entity()

        with patch.object(entity, "async_write_ha_state"):
            entity._handle_update(coordinator_instance.data)

        self.assertEqual(entity.extra_state_attributes["display_face"], "special_5")
        self.assertEqual(
            entity.extra_state_attributes["display_face_source"],
            const.DATA_SOURCE_DIRECT,
        )

    def test_smiley_exposes_raw_value_and_transport_source(self) -> None:
        coordinator_instance, _ = self._entity()
        coordinator_instance.data.update(
            {
                "smiley": "special_7",
                "smiley_raw": 7,
                "smiley_source": const.DATA_SOURCE_ADVERTISEMENT,
            }
        )
        description = next(item for item in sensor.SENSORS if item.key == "smiley")
        entity = sensor.OralBLiveSensor(coordinator_instance, description)

        with patch.object(entity, "async_write_ha_state"):
            entity._handle_update(coordinator_instance.data)

        self.assertEqual(
            entity.extra_state_attributes,
            {"smiley_raw": 7, "source": const.DATA_SOURCE_ADVERTISEMENT},
        )

    async def test_last_session_restores_display_face_after_restart(self) -> None:
        coordinator_instance, entity = self._entity()
        coordinator_instance.data["last_session_display_face"] = None
        coordinator_instance.data["last_session_display_face_source"] = None
        restored = types.SimpleNamespace(
            state=coordinator_instance.data["last_session_start"].isoformat(),
            attributes={
                "display_face": "special_6",
                "display_face_source": const.DATA_SOURCE_CHARGER,
            },
        )
        entity.hass = MagicMock()
        entity.async_get_last_state = AsyncMock(return_value=restored)

        with (
            patch.object(sensor, "async_dispatcher_connect", return_value=lambda: None),
            patch.object(entity, "async_write_ha_state"),
        ):
            await entity.async_added_to_hass()

        self.assertEqual(
            coordinator_instance.data["last_session_display_face"], "special_6"
        )
        self.assertEqual(
            coordinator_instance.data["last_session_display_face_source"],
            const.DATA_SOURCE_CHARGER,
        )
        self.assertEqual(entity.extra_state_attributes["display_face"], "special_6")
        self.assertEqual(
            entity.extra_state_attributes["display_face_source"],
            const.DATA_SOURCE_CHARGER,
        )

    async def test_older_restored_face_cannot_fill_newer_session_null(self) -> None:
        """Restore attributes only when their session timestamp also matches."""
        coordinator_instance, entity = self._entity()
        current_start = coordinator_instance.data["last_session_start"]
        coordinator_instance.data["last_session_display_face"] = None
        restored = types.SimpleNamespace(
            state=(current_start - timedelta(hours=1)).isoformat(),
            attributes={"display_face": "special_6"},
        )
        entity.hass = MagicMock()
        entity.async_get_last_state = AsyncMock(return_value=restored)

        with (
            patch.object(sensor, "async_dispatcher_connect", return_value=lambda: None),
            patch.object(entity, "async_write_ha_state"),
        ):
            await entity.async_added_to_hass()

        self.assertEqual(
            coordinator_instance.data["last_session_start"], current_start
        )
        self.assertIsNone(coordinator_instance.data["last_session_display_face"])
        self.assertIsNone(entity.extra_state_attributes["display_face"])


if __name__ == "__main__":
    unittest.main()
