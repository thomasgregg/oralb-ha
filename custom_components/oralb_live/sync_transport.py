"""Transport and timer diagnostics shared by brief sync and the manual test."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache, BleakError

from .const import MAX_SESSION_SECONDS

SLOW_CONNECT_SECONDS = 45


class SlowConnectClient(BleakClientWithServiceCache):
    """Align the connector's per-attempt limit with the outer deadline."""

    async def connect(self, **kwargs: Any) -> None:
        kwargs["timeout"] = SLOW_CONNECT_SECONDS
        await super().connect(**kwargs)


class ManualError(Exception):
    """Stop a manual operation without retrying."""


@asynccontextmanager
async def manual_step(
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
        raise ManualError(f"Timed out while {stage}.") from err


def timer_diagnostic(raw: bytes | bytearray | None) -> dict[str, Any]:
    """Describe FF08 without passing it to session tracking."""
    if raw is None:
        return {"timer_status": "read_failed"}
    if len(raw) == 2 and raw[1] < 60:
        seconds = raw[0] * 60 + raw[1]
        if seconds <= MAX_SESSION_SECONDS:
            return {"timer_status": "present" if seconds else "zero", "timer_seconds": seconds}
    return {"timer_status": "invalid"}
