"""One-shot protocol 6 record selection. No access to history or sensor state."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

from bleak import BleakClient
from bleak_retry_connector import BleakClientWithServiceCache, BleakError

from .const import (
    CHAR_BRUSH_TIME,
    CHAR_MODEL_ID,
    CHAR_RTC,
    CHAR_SESSION_DATA,
    CHAR_STATE,
    CHAR_STATUS_BLOB,
    MAX_SESSION_SECONDS,
    SYNC_READ_TIMEOUT_SECONDS,
    SYNC_STATES,
)
from .protocol import (
    BrushIdentity, parse_battery_status, parse_session_record, pressure_exceeds_duration,
)

_SELECTOR = "a0f0ff21-5047-4d53-8208-4f72616c2d42"
PROBE_CONNECT_SECONDS = 45
PROBE_SCAN_SECONDS = 30
_UNSET = 0xFFFFFFFF


class ProbeClient(BleakClientWithServiceCache):
    """Override the connector's 20s connect argument only for the manual test."""

    async def connect(self, **kwargs: Any) -> None:
        kwargs["timeout"] = PROBE_CONNECT_SECONDS
        await super().connect(**kwargs)


class ProbeError(Exception):
    """Stop the diagnostic without falling back to an unselected record."""


@asynccontextmanager
async def probe_step(
    stage: str, seconds: float, *, deadline: float | None = None
) -> AsyncIterator[None]:
    """Bound each operation by both its own limit and the remaining scan time."""
    loop = asyncio.get_running_loop()
    end = loop.time() + seconds
    if deadline is not None:
        end = min(end, deadline)
    try:
        # timeout_at schedules cancellation on the next loop iteration. Do
        # not start a write if the previous operation already used the budget.
        if loop.time() >= end:
            raise TimeoutError
        async with asyncio.timeout_at(end):
            yield
        if loop.time() >= end:
            raise TimeoutError
    except (TimeoutError, BleakError) as err:
        # bleak-retry-connector can wrap an adapter timeout in BleakNotFoundError.
        if not isinstance(err, TimeoutError) and not isinstance(err.__cause__, TimeoutError):
            raise
        raise ProbeError(f"Timed out while {stage}. No records were imported.") from err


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
        "high_pressure_seconds": parsed["high_pressure_time"],
        "low_pressure_seconds": parsed["low_pressure_time"],
        "pressure_exceeds_duration": pressure_exceeds_duration(parsed),
    }


async def inspect_records(
    client: BleakClient, guard: Callable[[], None], *, include_older: bool,
    expected: BrushIdentity | None = None,
) -> dict[str, Any]:
    """Compare the default read with a bounded set of acknowledged selections."""
    deadline = asyncio.get_running_loop().time() + PROBE_SCAN_SECONDS

    def check() -> None:
        guard()
        if not client.is_connected:
            raise ProbeError("Brush disconnected. Run a new test after it wakes.")

    async def read(uuid: str, index: int | None = None) -> bytes:
        check()
        stage = f"reading {uuid[4:8].upper()}"
        if index is not None:
            stage += f" for slot {index}"
        async with probe_step(stage, SYNC_READ_TIMEOUT_SECONDS, deadline=deadline):
            value = bytes(await client.read_gatt_char(uuid))
        check()
        return value

    async def select(index: int) -> bytes:
        # Fixed commands only. Reconfirm quiet state immediately before each write.
        state = await read(CHAR_STATE, index)
        if state and state[0] == 8:
            raise ProbeError("The mode menu is open. Put the handle on its regular charger.")
        if not state or state[0] not in SYNC_STATES:
            raise ProbeError("The handle is no longer idle.")
        check()
        async with probe_step(
            f"selecting slot {index} on FF21", SYNC_READ_TIMEOUT_SECONDS, deadline=deadline
        ):
            await client.write_gatt_char(_SELECTOR, bytes((2, index)), response=True)
        return await read(CHAR_SESSION_DATA, index)

    check()
    for uuid, prop in (
        (_SELECTOR, "write"), (CHAR_MODEL_ID, "read"), (CHAR_STATE, "read"),
        (CHAR_STATUS_BLOB, "read"), (CHAR_SESSION_DATA, "read"), (CHAR_RTC, "read"),
    ):
        characteristic = client.services.get_characteristic(uuid)
        if characteristic is None or prop not in characteristic.properties:
            raise ProbeError(f"Required {uuid[4:8].upper()} {prop} capability is missing.")
    raw_identity = await read(CHAR_MODEL_ID)
    identity = BrushIdentity(*raw_identity) if len(raw_identity) == 3 else None
    if (
        identity is None or not identity.features.manual_selection
        or (expected is not None and expected != identity)
    ):
        raise ProbeError("The connected handle did not confirm the expected model and firmware.")

    battery = await read(CHAR_STATUS_BLOB)
    baseline = await read(CHAR_SESSION_DATA)
    rtc = await read(CHAR_RTC)
    clock = int.from_bytes(rtc, "little") if len(rtc) == 4 else None
    latest = await select(0)
    first = describe(latest, clock)
    default = describe(baseline, clock)
    report: dict[str, Any] = {
        "clock": "missing" if clock is None else "unset" if clock in (0, _UNSET) else "present",
        "battery_now": parse_battery_status(
            battery, protocol_version=identity.protocol
        ).get("battery"),
        "baseline": default["status"],
        "baseline_session_id": default.get("session_id"),
        "selection_changed_bytes": latest != baseline,
        "records": [{"index": 0, **first}],
    }

    # An optional timer read must never prevent restoring slot zero.
    async def finish() -> dict[str, Any]:
        check()
        timer = client.services.get_characteristic(CHAR_BRUSH_TIME)
        if timer is None or "read" not in timer.properties:
            report["timer_status"] = "unavailable"
            return report
        try:
            raw = await read(CHAR_BRUSH_TIME)
        except (BleakError, OSError, ProbeError) as err:
            check()
            if isinstance(err, ProbeError) and not isinstance(
                err.__cause__, (TimeoutError, BleakError)
            ):
                raise
            report["timer_status"] = "read_failed"
            return report
        report["timer_status"] = "invalid"
        if len(raw) == 2 and raw[1] < 60:
            seconds = raw[0] * 60 + raw[1]
            if seconds <= MAX_SESSION_SECONDS:
                report["timer_status"] = "zero" if not seconds else "present"
                report["timer_seconds"] = seconds
        return report

    if not include_older or first["status"] != "candidate":
        return await finish()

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
    return await finish()
