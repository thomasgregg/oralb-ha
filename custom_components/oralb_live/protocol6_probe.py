"""One-shot protocol 6 record selection. No access to history or sensor state."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from bleak import BleakClient

from .const import (
    CHAR_MODEL_ID,
    CHAR_RTC,
    CHAR_SESSION_DATA,
    CHAR_STATE,
    CHAR_STATUS_BLOB,
    MAX_SESSION_SECONDS,
    SYNC_READ_TIMEOUT_SECONDS,
    SYNC_STATES,
)
from .protocol import parse_session_record

_SELECTOR = "a0f0ff21-5047-4d53-8208-4f72616c2d42"
PROBE_IDENTITY = (50, 6, 107)  # FF02 order: model, protocol, firmware
_UNSET = 0xFFFFFFFF


class ProbeError(Exception):
    """Stop the diagnostic without falling back to an unselected record."""


def describe(raw: bytes, clock: int | None) -> dict[str, Any]:
    """Decode only the selected layout seen on this handle. Never infer a date."""
    if len(raw) != 21:
        return {"status": "unexpected_length", "length": len(raw)}
    if not any(raw) or raw in (b"\xff" * 21, b"\x44" * 21):
        return {"status": "empty"}
    parsed = parse_session_record(raw)
    duration = parsed["duration"]
    timestamp = parsed["session_timestamp"]
    if parsed["session_id"] == 0:
        # The vendor history traversal stops here. Do not infer a counter wrap.
        return {"status": "zero_id"}
    if not 0 < duration <= MAX_SESSION_SECONDS or "battery_end" not in parsed:
        return {"status": "invalid"}
    # Even a plausible clock can have been reset between stored sessions.
    clock_possible = (
        clock is not None and 0 < timestamp < _UNSET
        and timestamp + duration <= clock < _UNSET
    )
    return {
        "status": "candidate",
        "session_id": parsed["session_id"],
        "duration": duration,
        "mode": parsed["mode_raw"],
        "target": parsed["target_duration"],
        "sectors": parsed["number_of_sectors"],
        "battery_end": parsed["battery_end"],
        "on_events": parsed["on_events"],
        "clock_consistent": clock_possible,
        "pressure_exceeds_duration": any(
            parsed[key] > duration for key in ("high_pressure_time", "low_pressure_time")
        ),
    }


async def inspect_records(
    client: BleakClient, guard: Callable[[], None], *, include_older: bool,
) -> dict[str, Any]:
    """Compare the default read with a bounded set of acknowledged selections."""
    def check() -> None:
        guard()
        if not client.is_connected:
            raise ProbeError("Brush disconnected. Run a new test after it wakes.")

    async def read(uuid: str) -> bytes:
        check()
        async with asyncio.timeout(SYNC_READ_TIMEOUT_SECONDS):
            value = bytes(await client.read_gatt_char(uuid))
        check()
        return value

    async def select(index: int) -> bytes:
        # Fixed commands only. Reconfirm quiet state immediately before each write.
        state = await read(CHAR_STATE)
        if not state or state[0] not in SYNC_STATES:
            raise ProbeError("The handle is no longer idle.")
        check()
        async with asyncio.timeout(SYNC_READ_TIMEOUT_SECONDS):
            await client.write_gatt_char(_SELECTOR, bytes((2, index)), response=True)
        return await read(CHAR_SESSION_DATA)

    check()
    for uuid, prop in (
        (_SELECTOR, "write"), (CHAR_MODEL_ID, "read"), (CHAR_STATE, "read"),
        (CHAR_STATUS_BLOB, "read"), (CHAR_SESSION_DATA, "read"), (CHAR_RTC, "read"),
    ):
        characteristic = client.services.get_characteristic(uuid)
        if characteristic is None or prop not in characteristic.properties:
            raise ProbeError(f"Required {uuid[4:8].upper()} {prop} capability is missing.")
    if await read(CHAR_MODEL_ID) != bytes(PROBE_IDENTITY):
        raise ProbeError("The connected handle did not confirm model 50, protocol 6, firmware 107.")

    battery = await read(CHAR_STATUS_BLOB)
    baseline = await read(CHAR_SESSION_DATA)
    rtc = await read(CHAR_RTC)
    clock = int.from_bytes(rtc, "little") if len(rtc) == 4 else None
    latest = await select(0)
    first = describe(latest, clock)
    report: dict[str, Any] = {
        "clock": "missing" if clock is None else "unset" if clock in (0, _UNSET) else "present",
        "battery_now": battery[0] if battery and battery[0] <= 100 else None,
        "baseline": describe(baseline, clock)["status"],
        "selection_changed_bytes": latest != baseline,
        "records": [{"index": 0, **first}],
    }
    if not include_older or first["status"] != "candidate":
        return report

    # Compare identities only within this capture. Never deduplicate by index.
    seen = {latest[:6]}
    previous = latest
    for index in range(1, 6):
        raw = await select(index)
        row = {"index": index, **describe(raw, clock)}
        report["records"].append(row)
        if row["status"] != "candidate":
            break
        if raw[:6] in seen:
            row["status"] = "repeated_identity"
            break
        seen.add(raw[:6])
        row["older_start_precedes_newer"] = (
            int.from_bytes(raw[:4], "little") < int.from_bytes(previous[:4], "little")
        )
        previous = raw

    # On a normal scan finish with the latest slot selected. Never write during
    # cleanup after errors, loss of ownership, cancellation or a motor start.
    final = await select(0)
    report["latest_recheck"] = (
        "unchanged" if final == latest
        else "invalid" if describe(final, clock)["status"] != "candidate"
        else "revised" if final[:6] == latest[:6]
        else "different_identity"
    )
    return report
