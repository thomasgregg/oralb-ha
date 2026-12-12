"""Independent, per-stream checks for brush observations via iO Sense."""

from __future__ import annotations

from dataclasses import dataclass

from .const import SESSION_TIMER_RESET_MAX_SECONDS


@dataclass
class TimerValidator:
    """Compare native samples against monotonic time, never display ticks."""

    accepted: tuple[int, float] | None = None
    candidate: tuple[int, float] | None = None

    def accept(self, seconds: int, now: float) -> bool:
        """Hold an isolated rollback or spike until the next coherent reading."""
        if self.accepted is not None:
            previous, observed = self.accepted
            limit = now - observed + SESSION_TIMER_RESET_MAX_SECONDS
            if seconds < previous or seconds - previous > limit:
                candidate = self.candidate
                self.candidate = (seconds, now)
                # Progress on the new timeline confirms a correction. Allow
                # integer rounding and differing request latency on the proxy.
                if candidate is None:
                    return False
                delta = seconds - candidate[0]
                repeated_high = seconds > previous and delta == 0
                if not repeated_high and (
                    delta <= 0 or abs(delta - (now - candidate[1])) > 2
                ):
                    return False
        self.accepted = (seconds, now)
        self.candidate = None
        return True


@dataclass
class SectorValidator:
    """Validate FF09 on its own timeline, independent of FF08 and history."""

    previous: int | None = None
    candidate: tuple[int, int] | None = None

    def accept(self, raw: int, total: int, known_count: int | None) -> bool:
        """A single backwards sector or empty placeholder cannot rewind a run."""
        if raw == 0xFF:
            # FF09 uses FF for the final sector, including a one-sector plan.
            self.previous = known_count or total or 4
            self.candidate = None
            return True
        if raw == 0xF0:
            self.candidate = None
            return self.previous is None and known_count in (None, total)
        quadrant = (raw & 7) + 1
        if self.previous is not None and quadrant < self.previous:
            held = self.candidate
            self.candidate = (quadrant, total)
            if held is None or held[1] != total or quadrant < held[0]:
                return False
        self.candidate = None
        self.previous = quadrant
        return True
