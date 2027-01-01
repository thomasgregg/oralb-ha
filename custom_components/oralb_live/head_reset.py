"""One fixed brush-head reset on a reserved, verified connection (#100)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from bleak import BleakClient
from bleak_retry_connector import BleakError

from .const import (
    CHAR_CONTROL,
    CHAR_MODEL_ID,
    CHAR_REFILL_REMAINDER,
    CHAR_STATE,
    SYNC_READ_TIMEOUT_SECONDS,
)
from .protocol import BrushIdentity, parse_refill_remainder
from .sync_transport import ManualError, manual_step

_SELECT_HEAD = bytes.fromhex("37 31")
_FULL = bytes.fromhex("00 5a 00 60 54")
_SETTLE_SECONDS = 2
_UNVERIFIED = (
    "Reset unverified. The handle may have changed. Check its counters before "
    "trying again. No retry or rollback was sent."
)


async def reset_head(
    client: BleakClient, guard: Callable[[], None], expected: BrushIdentity
) -> tuple[dict[str, Any], bytes]:
    """Return only a fresh, exact FF2D reading. Never write during cleanup."""
    deadline = asyncio.get_running_loop().time() + 30

    def check() -> None:
        guard()
        if not client.is_connected:
            raise ManualError("The handle disconnected.")

    async def read(uuid: str) -> bytes:
        check()
        async with manual_step(
            f"reading {uuid[4:8].upper()}", SYNC_READ_TIMEOUT_SECONDS, deadline=deadline
        ):
            value = bytes(await client.read_gatt_char(uuid))
        check()
        return value

    async def require_charging() -> None:
        if await read(CHAR_STATE) != b"\x04\x00":
            raise ManualError("Wait for the handle to report charging on its regular base.")

    check()
    for uuid, required in (
        (CHAR_MODEL_ID, {"read"}), (CHAR_STATE, {"read"}),
        (CHAR_CONTROL, {"write"}), (CHAR_REFILL_REMAINDER, {"read", "write"}),
    ):
        char = client.services.get_characteristic(uuid)
        if char is None or not required.issubset(char.properties):
            raise ManualError(f"Missing required {uuid[4:8].upper()} capability.")

    if not expected.features.head_reset or await read(CHAR_MODEL_ID) != bytes(expected):
        raise ManualError("Connected handle did not confirm the expected model and firmware.")
    before = await read(CHAR_REFILL_REMAINDER)
    if len(before) != 5 or before[0] != 0:
        raise ManualError("Expected five brush head bytes with reminders on.")
    values = parse_refill_remainder(before)
    days = values["refill_days"]
    seconds = values["refill_brushing_time"]
    if days is None or days > 90 or seconds is None or seconds > 21600:
        raise ManualError("The brush head counters are missing or outside the tested range.")

    await require_charging()
    observed = before
    if before != _FULL:
        # A failed acknowledgement may still mean the handle accepted a write.
        # Check live state again between commands, even when advertisements stop.
        try:
            async with manual_step(
                "selecting the brush head", SYNC_READ_TIMEOUT_SECONDS, deadline=deadline
            ):
                await client.write_gatt_char(CHAR_CONTROL, _SELECT_HEAD, response=True)
            await require_charging()
            async with manual_step(
                "resetting the counters", SYNC_READ_TIMEOUT_SECONDS, deadline=deadline
            ):
                await client.write_gatt_char(CHAR_REFILL_REMAINDER, _FULL, response=True)
            check()
            await asyncio.sleep(_SETTLE_SECONDS)
            observed = await read(CHAR_REFILL_REMAINDER)
            if observed != _FULL:
                raise ManualError("Unexpected counter readback.")
        except (ManualError, BleakError, OSError, RuntimeError) as err:
            raise ManualError(_UNVERIFIED) from err

    return {
        "status": "already_full" if before == _FULL else "verified",
        "previous_days": days,
        "previous_brushing_seconds": seconds,
        "days": 90,
        "brushing_seconds": 21600,
    }, observed
