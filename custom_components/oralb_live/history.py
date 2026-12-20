"""Small, per-handle summaries shared by live and recovered sessions."""

from __future__ import annotations

from collections.abc import Callable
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
        self.updated_at: datetime | None = None
        self._listeners: set[Callable[[], None]] = set()

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Watch the public list, independently of live Bluetooth updates."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def _changed(self, now: datetime) -> None:
        # Distinguish corrections even within a single clock tick.
        if self.updated_at is not None and now <= self.updated_at:
            now = self.updated_at + timedelta(microseconds=1)
        self.updated_at = now.astimezone(UTC)
        for listener in tuple(self._listeners):
            listener()

    def prune(self, now: datetime) -> bool:
        size = len(self.rows)
        self.rows = [row for row in self.rows if now - RETENTION <= row.start <= now]
        if len(self.rows) == size:
            return False
        self._changed(now)
        return True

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
        if key is None:
            observation = start
        # Apply expiry and replacement atomically. Binding a private FF29
        # identity alone must not trigger another read of the same week.
        kept = []
        removed = []
        cutoff = now - RETENTION
        for row in self.rows:
            if (
                not cutoff <= row.start <= now
                or (row.key is None and row.start == observation)
                or (key is not None and row.key == key)
            ):
                removed.append(row)
            else:
                kept.append(row)
        self.rows = kept
        if start >= cutoff:
            summary = Summary(start.astimezone(UTC), duration, routine, pressure, key)
            self.rows.append(summary)
            if len(removed) == 1 and removed[0].public() == summary.public():
                return
        elif not removed:
            return
        self._changed(now)

    def restore(self, raw: Any, now: datetime, updated_at: Any = None) -> None:
        """Restore before entities subscribe, accepting stores without a stamp."""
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

        self.updated_at = now if raw else None
        if isinstance(updated_at, str) and len(raw) == len(self.rows):
            try:
                stamp = datetime.fromisoformat(updated_at)
                if stamp.tzinfo is not None and stamp <= now + timedelta(seconds=1):
                    self.updated_at = stamp.astimezone(UTC)
            except (ValueError, OverflowError):
                pass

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
