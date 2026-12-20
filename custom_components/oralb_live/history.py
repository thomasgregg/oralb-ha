"""Small, per-handle summaries shared by live and recovered sessions."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .const import MAX_SESSION_SECONDS

RETENTION = timedelta(days=30)
type RecordKey = tuple[int, int, int]


def record_key(value: Any) -> RecordKey | None:
    """Validate an optional identity from the version-1 storage extension."""
    if (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(type(part) is int for part in value)
        and 0 < value[0] <= 0xFFFFFFFF
        and 0 <= value[1] <= 0x1FFF
        and 0 <= value[2] <= 7
    ):
        return (value[0], value[1], value[2])
    return None


@dataclass(frozen=True, slots=True)
class Summary:
    """Only the public fields and the private reconciliation identity."""

    start: datetime
    duration: int
    routine_length: int | None
    pressure_seconds: float | None
    key: RecordKey | None

    def public(self) -> dict[str, Any]:
        return {
            "started_at": self.start.isoformat(),
            "duration": self.duration,
            "routine_length": self.routine_length,
            "pressure_seconds": self.pressure_seconds,
        }


class SessionHistory:
    """Identify observations by start, retained sessions by the brush's key."""

    def __init__(self) -> None:
        self.rows: list[Summary] = []

    def prune(self, now: datetime) -> bool:
        size = len(self.rows)
        self.rows = [row for row in self.rows if now - RETENTION <= row.start <= now]
        return len(self.rows) != size

    def by_key(self, key: RecordKey) -> Summary | None:
        return next((row for row in self.rows if row.key == key), None)

    def put(
        self, now: datetime, start: datetime, duration: int,
        routine: int | None, pressure: float | None, *,
        key: RecordKey | None = None, observation: datetime | None = None,
    ) -> None:
        """Replace only the reconciler's chosen observation or an exact identity."""
        if type(duration) is not int or not 0 < duration <= MAX_SESSION_SECONDS:
            return
        if not isinstance(start, datetime) or start.tzinfo is None or start > now:
            return
        if type(routine) is not int or not 0 < routine <= MAX_SESSION_SECONDS:
            routine = None
        if type(pressure) not in (int, float) or not 0 <= pressure <= duration:
            pressure = None
        self.prune(now)
        if key is None:
            observation = start
        self.rows = [
            row for row in self.rows
            if not (row.key is None and row.start == observation)
            and not (key is not None and row.key == key)
        ]
        if start >= now - RETENTION:
            self.rows.append(Summary(start.astimezone(UTC), duration, routine, pressure, key))

    def restore(self, raw: Any, now: datetime) -> None:
        if not isinstance(raw, list):
            return
        for item in raw:
            if not isinstance(item, dict):
                continue
            key = record_key(item.get("key"))
            if item.get("key") is not None and key is None:
                continue
            try:
                start = datetime.fromisoformat(item["started_at"])
                if start.tzinfo is None:
                    continue
                start = start.astimezone(UTC)
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            self.put(now, start, item.get("duration"), item.get("routine_length"),
                     item.get("pressure_seconds"), key=key)

    def dump(self) -> list[dict[str, Any]]:
        return [dict(row.public(), key=list(row.key) if row.key else None) for row in self.rows]

    def sessions(self, now: datetime, start: datetime | None, end: datetime | None) -> list[dict[str, Any]]:
        """Filter by the actual start instant, including the lower bound only."""
        return [
            row.public() for row in sorted(self.rows, key=lambda row: row.start)
            if now - RETENTION <= row.start <= now
            and (start is None or start <= row.start)
            and (end is None or row.start < end)
        ]
