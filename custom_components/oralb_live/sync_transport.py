"""Transport and timer diagnostics shared by brief sync and the manual test."""

from typing import Any

from bleak_retry_connector import BleakClientWithServiceCache

from .const import MAX_SESSION_SECONDS

SLOW_CONNECT_SECONDS = 45


class SlowConnectClient(BleakClientWithServiceCache):
    """Align the connector's per-attempt limit with the outer deadline."""

    async def connect(self, **kwargs: Any) -> None:
        kwargs["timeout"] = SLOW_CONNECT_SECONDS
        await super().connect(**kwargs)


def timer_diagnostic(raw: bytes | bytearray | None) -> dict[str, Any]:
    """Describe FF08 without passing it to session tracking."""
    if raw is None:
        return {"timer_status": "read_failed"}
    if len(raw) == 2 and raw[1] < 60:
        seconds = raw[0] * 60 + raw[1]
        if seconds <= MAX_SESSION_SECONDS:
            return {"timer_status": "present" if seconds else "zero", "timer_seconds": seconds}
    return {"timer_status": "invalid"}
