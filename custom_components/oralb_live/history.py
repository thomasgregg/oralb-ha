"""Small, per-handle summaries shared by live and recovered sessions."""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

from .const import MAX_SESSION_SECONDS

RETENTION = timedelta(days=30)
IDENTIFIER = re.compile(r"[a-f0-9]{32}\Z")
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
    """Session data and private identifiers for reconciliation and explicit assignment."""

    start: datetime
    duration: int
    routine_length: int | None
    pressure_seconds: float | None
    key: RecordKey | None
    uid: str
    person_ref: str | None = None

    def public(self) -> dict[str, Any]:
        return {
            "session_uid": self.uid,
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

    def assign(self, now: datetime, uid: str, person_ref: str | None) -> bool:
        """Only address one retained summary of this brush, including local observations."""
        hits = [
            (i, row) for i, row in enumerate(self.rows)
            if row.uid == uid and now - RETENTION <= row.start <= now
        ]
        if len(hits) != 1:
            raise LookupError("Unknown or expired session")
        index, row = hits[0]
        if row.person_ref == person_ref:
            return False
        self.rows[index] = replace(row, person_ref=person_ref)
        self._changed(now)
        return True

    def people_changed(
        self, now: datetime, changed: str | None, removed: set[str],
    ) -> bool:
        """Invalidate affected dashboards once, even for several assigned sessions."""
        if not any(
            row.person_ref and (row.person_ref == changed or row.person_ref in removed)
            for row in self.rows
        ):
            return False
        if removed:
            self.rows = [
                replace(row, person_ref=None) if row.person_ref in removed else row
                for row in self.rows
            ]
        self._changed(now)
        return True

    def put(
        self, now: datetime, start: datetime, duration: int,
        routine: int | None, pressure: float | None, *,
        key: RecordKey | None = None, observation: datetime | None = None,
        restored: tuple[str, str | None] | None = None,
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
        matches = []
        cutoff = now - RETENTION
        size = len(self.rows)
        for row in self.rows:
            if not cutoff <= row.start <= now:
                continue
            if (row.key is None and row.start == observation) or (
                key is not None and row.key == key
            ):
                matches.append(row)
            else:
                kept.append(row)
        self.rows = kept
        removed = size - len(kept)
        if start >= cutoff:
            # Never inherit an assignment from an expired or ambiguous match.
            if restored is not None:
                uid, person_ref = restored
            elif len(matches) == 1:
                uid, person_ref = matches[0].uid, matches[0].person_ref
            else:
                uid, person_ref = uuid4().hex, None
            summary = Summary(start.astimezone(UTC), duration, routine, pressure, key, uid, person_ref)
            self.rows.append(summary)
            if removed == 1 and matches and matches[0].public() == summary.public():
                return
        elif not removed:
            return
        self._changed(now)

    def restore(self, raw: Any, now: datetime, updated_at: Any = None) -> None:
        """Restore before entities subscribe, accepting stores without a stamp."""
        if not isinstance(raw, list):
            return
        uid_counts = Counter(
            item["session_uid"] for item in raw
            if isinstance(item, dict) and isinstance(item.get("session_uid"), str)
        )
        migrated = False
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
            uid = item.get("session_uid")
            person_ref = item.get("person_ref")
            if not isinstance(uid, str) or not IDENTIFIER.fullmatch(uid) or uid_counts[uid] != 1:
                uid, person_ref = uuid4().hex, None
                migrated = True
            elif person_ref is not None and (
                not isinstance(person_ref, str) or not IDENTIFIER.fullmatch(person_ref)
            ):
                person_ref = None
                migrated = True
            self.put(
                now, start, item.get("duration"), item.get("routine_length"),
                item.get("pressure_seconds"), key=key, restored=(uid, person_ref),
            )
        self.updated_at = now if raw else None
        if not migrated and isinstance(updated_at, str) and len(raw) == len(self.rows):
            try:
                stamp = datetime.fromisoformat(updated_at)
                if stamp.tzinfo is not None and stamp <= now + timedelta(seconds=1):
                    self.updated_at = stamp.astimezone(UTC)
            except (ValueError, OverflowError):
                pass

    def dump(self) -> list[dict[str, Any]]:
        return [
            dict(row.public(), person_ref=row.person_ref,
                 key=list(row.key) if row.key else None)
            for row in self.rows
        ]

    def sessions(
        self, now: datetime, start: datetime | None, end: datetime | None,
        resolve_person: Callable[[str], str | None] | None = None,
    ) -> list[dict[str, Any]]:
        """Filter by start instant and resolve assignments for this caller only."""
        results = []
        for row in sorted(self.rows, key=lambda row: row.start):
            if not now - RETENTION <= row.start <= now:
                continue
            if (start is not None and row.start < start) or (end is not None and row.start >= end):
                continue
            result = row.public()
            if row.person_ref and resolve_person and (person := resolve_person(row.person_ref)):
                result["person"] = person
            results.append(result)
        return results
