"""Pure Oral-B protocol decoders.

Keep byte parsing here independent of Home Assistant so captures can be
regression-tested without installing Home Assistant.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Callable, Literal, NamedTuple


SessionRecord = dict[str, int | float]
SessionRecordDecoder = Callable[[bytes | bytearray], SessionRecord]
SessionRecordDecodeStatus = Literal[
    "decoded", "invalid", "unresolved", "unsupported"
]


@dataclass(frozen=True)
class SessionRecordDecodeResult:
    """One protocol-aware FF29 decode attempt."""

    status: SessionRecordDecodeStatus
    value: SessionRecord | None = None
    reason: str | None = None


@dataclass(frozen=True)
class DashboardRecord:
    """One timestamped brush motion/gyroscope sample."""

    timestamp: int
    gyro_x: int
    gyro_y: int
    gyro_z: int
    motion_x: int
    motion_y: int
    motion_z: int


def parse_comino_sensor_snapshot(
    payload: bytes | bytearray,
) -> tuple[DashboardRecord, ...]:
    """Decode the two Comino IMU samples returned by a brush FF0D read.

    FF0D stores the newest record first. Bytes 18-19 identify the payload as
    Comino motion data; the two records themselves use the same axis order and
    scale as the FF0E dashboard stream.
    """
    raw = bytes(payload)
    if len(raw) != 20:
        raise ValueError("Comino sensor snapshot must contain 20 bytes")
    if raw[18:20] != b"\x10\x80":
        raise ValueError(f"sensor snapshot is not Comino data: 0x{raw[18:20].hex()}")

    records = []
    for offset in (0, 8):
        record = raw[offset : offset + 8]
        records.append(
            DashboardRecord(
                timestamp=int.from_bytes(record[0:2], "little"),
                gyro_x=int.from_bytes(record[2:3], "little", signed=True),
                gyro_y=int.from_bytes(record[3:4], "little", signed=True),
                gyro_z=int.from_bytes(record[4:5], "little", signed=True),
                motion_x=int.from_bytes(record[5:6], "little", signed=True),
                motion_y=int.from_bytes(record[6:7], "little", signed=True),
                motion_z=int.from_bytes(record[7:8], "little", signed=True),
            )
        )
    return tuple(records)


def parse_battery_status(
    payload: bytes | bytearray,
    *,
    protocol_version: int | None = None,
) -> dict[str, int | float | None]:
    """Decode the fields available in ff05.

    Protocol 6 added remaining seconds. Protocol 8 extended the payload with
    voltage, current and battery temperature. Length checks keep this safe for
    older brushes.
    """
    result: dict[str, int | float | None] = {}
    if not payload:
        return result

    if 0 <= payload[0] <= 100:
        result["battery"] = payload[0]

    if len(payload) >= 3:
        seconds = int.from_bytes(payload[1:3], "little")
        if seconds == 0xFFFF or (seconds == 0 and zero_runtime_unavailable(protocol_version)):
            # Captured protocol-6 brushes return 00 00 while reporting a
            # non-empty battery. It is an unavailable sentinel, not a claim
            # that no brushing time remains. An explicit sentinel must also
            # clear an older estimate instead of leaving it stale.
            result["battery_time_remaining"] = None
        else:
            result["battery_time_remaining"] = seconds

    if len(payload) >= 5:
        millivolts = int.from_bytes(payload[3:5], "little")
        if 0 < millivolts < 10000:
            result["battery_voltage"] = millivolts / 1000

    if len(payload) >= 7:
        milliamperes = int.from_bytes(payload[5:7], "little", signed=True)
        result["battery_current"] = None if milliamperes == -1 else milliamperes

    if len(payload) >= 8:
        temperature = int.from_bytes(payload[7:8], "little", signed=True)
        if -40 <= temperature <= 125:
            result["battery_temperature"] = temperature

    return result


def parse_pressure_sample(
    payload: bytes | bytearray,
) -> dict[str, int | None]:
    """Decode the length-gated fields in an FF0B pressure/drive sample.

    The historical keys follow the vendor model's motor-field names. The first
    word behaves as brush-head oscillation angle in hundredths of a degree;
    the second drive-target word's encoding remains unknown. The wire values
    stay available under their historical raw keys. The force word is signed
    and can briefly dip below zero while the motor settles at startup.
    """
    if not payload:
        return {}

    return {
        "pressure_state_raw": payload[0],
        "pressure_force": (
            int.from_bytes(payload[3:5], "little", signed=True)
            if len(payload) >= 5
            else None
        ),
        "motor_angle_raw": (
            int.from_bytes(payload[5:7], "little") if len(payload) >= 7 else None
        ),
        "motor_target_raw": (
            int.from_bytes(payload[7:9], "little") if len(payload) >= 9 else None
        ),
    }


def decode_advertisement_pressure(status: int) -> str:
    """Decode pressure from advertisement byte 4 during active brushing.

    The byte is a status bit field rather than an enum. Bit 7 is the
    high-pressure flag; bits 2 and 3 are button flags and do not change the
    pressure reading. Advertisements do not carry FF0B's distinct low-pressure
    state, so a clear high-pressure flag means normal only while brushing.
    """
    if not 0 <= status <= 0xFF:
        raise ValueError("advertisement pressure/status must contain one byte")
    return "high" if status & 0x80 else "normal"


def oscillation_angle_degrees(raw_value: int | None) -> float | None:
    """Convert the captured centidegree oscillation-angle word to degrees."""
    return raw_value / 100 if raw_value is not None else None


def parse_device_info(payload: bytes | bytearray) -> dict[str, int]:
    """Decode ff02, ordered as model, protocol and firmware revision."""
    if len(payload) < 3:
        return {}
    return {
        "model_id": payload[0],
        "protocol_version": payload[1],
        "firmware_revision": payload[2],
    }


def parse_pacer(payload: bytes | bytearray) -> dict[str, Any]:
    """Decode ff26 per-sector target times."""
    sector_times = [value for value in payload if 0 < value < 0xFF]
    if not sector_times:
        return {}
    return {
        "number_of_sectors": len(sector_times),
        "sector_times": sector_times,
        "target_duration": sum(sector_times),
    }


def derive_pacer_progress(
    elapsed_seconds: int, sector_times: list[int]
) -> tuple[int | None, int | None]:
    """Return the pacer sector and elapsed seconds within that sector."""
    if elapsed_seconds < 0 or not sector_times:
        return None, None

    elapsed = elapsed_seconds
    for sector, duration in enumerate(sector_times, start=1):
        if elapsed < duration:
            return sector, elapsed
        if sector < len(sector_times):
            elapsed -= duration

    # The final sector remains active when brushing continues past the target.
    return len(sector_times), elapsed


def advance_pacer_progress(
    sector: int,
    sector_timer: int,
    elapsed_delta: int,
    sector_times: list[int],
) -> tuple[int | None, int | None]:
    """Advance an authoritative pacer sample without another BLE read."""
    if (
        sector < 1
        or sector > len(sector_times)
        or sector_timer < 0
        or elapsed_delta < 0
        or not sector_times
    ):
        return None, None

    timer = sector_timer + elapsed_delta
    while sector < len(sector_times) and timer >= sector_times[sector - 1]:
        timer -= sector_times[sector - 1]
        sector += 1
    return sector, timer


def parse_refill_remainder(payload: bytes | bytearray) -> dict[str, int | None]:
    """Decode ff2d brush-head refill remainder."""
    if len(payload) < 5:
        return {}

    days = int.from_bytes(payload[1:3], "little")
    brushing_seconds = int.from_bytes(payload[3:5], "little")
    return {
        "refill_state_raw": payload[0],
        "refill_days": None if days == 0xFFFF else days,
        "refill_brushing_time": None if brushing_seconds == 0xFFFF else brushing_seconds,
    }


def parse_ring_color(payload: bytes | bytearray) -> dict[str, int | str]:
    """Decode the handle SmartRing colour returned by ff2b."""
    if len(payload) < 4:
        return {}
    return {
        "ring_color": f"#{payload[0]:02X}{payload[1]:02X}{payload[2]:02X}",
        "ring_color_fourth_byte": payload[3],
    }


def parse_available_modes(payload: bytes | bytearray) -> list[int]:
    """Return unique mode identifiers from ff25, preserving brush order."""
    modes: list[int] = []
    for value in payload:
        if value != 0xFF and value not in modes:
            modes.append(value)
    return modes


def advance_session_timer_evidence(
    baseline: int | None, seconds: int
) -> tuple[int, bool]:
    """Track an authoritative timer and report genuine forward progress.

    A first sample can be the previous retained timer. A lower sample means the
    timer reset for a new session; only a later higher value confirms brushing.
    """
    if baseline is None or seconds < baseline:
        return seconds, False
    return baseline, seconds > baseline


def parse_session_record(payload: bytes | bytearray) -> SessionRecord:
    """Decode the protocol 7/8 FF29 retained-session summary.

    The two 16-bit words at offsets 4 and 6 contain packed identifiers and
    configuration. Pressure times use 100 ms units; pressure magnitudes use
    100 mN units. The layout is verified against the vendor parser and a real
    offline session recovered through an iO Sense charger.
    """
    if len(payload) < 20:
        return {}
    packed_identity = int.from_bytes(payload[4:6], "little")
    packed_configuration = int.from_bytes(payload[6:8], "little")
    high_pressure_time = int.from_bytes(payload[10:12], "little")
    low_pressure_time = int.from_bytes(payload[12:14], "little")
    result: dict[str, int | float] = {
        "session_timestamp": int.from_bytes(payload[0:4], "little"),
        "session_id": packed_identity & 0x1FFF,
        "user_id": (packed_identity & 0xE000) >> 13,
        "target_duration": packed_configuration & 0x1FFF,
        "number_of_sectors": (packed_configuration & 0xE000) >> 13,
        "duration": int.from_bytes(payload[8:10], "little"),
        "high_pressure_time": high_pressure_time / 10,
        "low_pressure_time": low_pressure_time / 10,
        "average_pressure": payload[14] * 100,
        "maximum_pressure": payload[15] * 100,
        "high_pressure_events": payload[16],
        "low_pressure_events": payload[17],
        "on_events": payload[18],
        "mode_raw": payload[19],
    }
    if len(payload) >= 21 and payload[20] <= 100:
        result["battery_end"] = payload[20]
    return result


class BrushIdentity(NamedTuple):
    """Model, protocol and firmware in FF02 order."""

    model: int | None
    protocol: int | None
    firmware: int | None

    @property
    def features(self) -> BrushCapabilities:
        return _BY_IDENTITY.get(self, _BY_PROTOCOL.get(self.protocol, _DEFAULT))


@dataclass(frozen=True)
class BrushCapabilities:
    """Static evidence only. Live services and connection ownership still apply."""

    decoder: SessionRecordDecoder | None = None
    zero_runtime_unavailable: bool = False
    capture: Literal["off", "retry", "once"] = "off"
    manual_selection: bool = False
    head_reset: bool = False
    verify_silent_battery: bool = False
    slow_connect: bool = False
    sample_stop_timer: bool = False


_DEFAULT = BrushCapabilities()
_STANDARD = BrushCapabilities(decoder=parse_session_record)
_CAPTURE = BrushCapabilities(zero_runtime_unavailable=True, capture="retry")
# Preserve protocol 9 compatibility. Never assume a future protocol uses this layout.
_BY_PROTOCOL = {6: _CAPTURE, 7: _STANDARD, 8: _STANDARD, 9: _STANDARD}
_BY_IDENTITY = {
    # Issue 100. Head reset and session selection are independent capabilities.
    BrushIdentity(49, 6, 50): replace(_CAPTURE, head_reset=True),
    # Issue 38. An unselected slot can stay stale even across connections.
    BrushIdentity(50, 6, 107): replace(
        _CAPTURE, capture="once", manual_selection=True, verify_silent_battery=True,
        slow_connect=True, sample_stop_timer=True, head_reset=True,
    ),
}


def zero_runtime_unavailable(protocol: int | None) -> bool:
    """FF05 semantics also apply to delayed identity and restored runtime values."""
    return _BY_PROTOCOL.get(protocol, _DEFAULT).zero_runtime_unavailable


def pressure_exceeds_duration(record: SessionRecord) -> bool:
    """Both pressure times share the same duration budget, in tenths of a second."""
    return round(record["high_pressure_time"] + record["low_pressure_time"], 1) > record["duration"]


def decode_session_record(
    payload: bytes | bytearray,
    *,
    protocol_version: int | None,
    model_id: int | None = None,
    firmware_revision: int | None = None,
) -> SessionRecordDecodeResult:
    """Decode FF29 with the layout registered for one brush identity.

    Model and firmware are accepted now so a future hardware-specific layout
    can be selected without changing coordinator call sites. Unknown identity
    stays retriable; a known but unregistered protocol is safely unsupported.
    """
    if protocol_version is None:
        return SessionRecordDecodeResult(
            "unresolved", reason="brush protocol version is not available yet"
        )

    decoder = BrushIdentity(model_id, protocol_version, firmware_revision).features.decoder
    if decoder is None:
        details = [f"protocol {protocol_version}"]
        if model_id is not None:
            details.append(f"model 0x{model_id:02x}")
        if firmware_revision is not None:
            details.append(f"firmware {firmware_revision}")
        return SessionRecordDecodeResult(
            "unsupported",
            reason="no FF29 decoder is registered for " + ", ".join(details),
        )

    try:
        value = decoder(payload)
    except (IndexError, ValueError) as error:
        return SessionRecordDecodeResult("invalid", reason=str(error))
    if not value:
        return SessionRecordDecodeResult(
            "invalid",
            reason=f"payload does not match protocol {protocol_version} FF29",
        )
    return SessionRecordDecodeResult("decoded", value=value)


def decode_sector(
    raw: int, total: int | None, configured_total: int | None
) -> tuple[str, int | None, int | None]:
    """Decode the low three quadrant bits and the total-sector hint."""
    decoded_total = (total or 0) & 0x07
    if not decoded_total:
        decoded_total = configured_total

    quadrant = raw & 0x07
    if quadrant == 0:
        return "no_sector", None, decoded_total
    if quadrant == 7:
        quadrant = decoded_total or 4
    return f"sector_{quadrant}", quadrant, decoded_total


def decode_display_face(raw: int) -> int:
    """Decode the three-bit display face carried beside the sector value."""
    return (raw & 0x38) >> 3


def decode_ff09_sector(
    raw: int, total: int | None, configured_total: int | None
) -> tuple[str, int | None, int | None]:
    """Decode the zero-based FF09 pacer sector."""
    # FF26 is the handle's actual pacer schedule.  FF09 byte 2 is only a
    # firmware-dependent hint and can expose the number of available schedule
    # slots (8) when the stored schedule is empty.  Never let that hint replace
    # a schedule-derived count.
    decoded_total = configured_total
    if decoded_total is None and total and 1 <= total <= 8:
        decoded_total = total
    if raw == 0xF0:
        return "no_sector", None, decoded_total
    if raw == 0xFF:
        quadrant = decoded_total or 4
    else:
        quadrant = (raw & 0x07) + 1
    return f"sector_{quadrant}", quadrant, decoded_total
