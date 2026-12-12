"""Independent, per-stream checks for brush observations via iO Sense."""

from __future__ import annotations

from dataclasses import dataclass

from .const import SESSION_TIMER_RESET_MAX_SECONDS


@dataclass
class TimerValidator:
    """Compare native samples against monotonic time, never display ticks."""

    accepted: tuple[int, float] | None = None
    candidate: tuple[int, float] | None = None

    # Keep one sample of context after a forward correction. Two delayed
    # packets can themselves advance at the expected rate.
    _prior_anchor: tuple[int, float] | None = None

    def accept(self, seconds: int, now: float) -> bool:
        """Require progress to confirm an implausible change of timeline."""
        prior, self._prior_anchor = self._prior_anchor, None
        if self.accepted is not None:
            previous, observed = self.accepted
            jumped = seconds - previous > now - observed + SESSION_TIMER_RESET_MAX_SECONDS
            # Immediately after a jump, trust a return to the original clock
            # only if it matches elapsed time within proxy and rounding jitter.
            recovered = (
                prior is not None and prior[0] < seconds < previous
                and abs(seconds - prior[0] - (now - prior[1])) <= 2
            )
            if jumped or (seconds < previous and not recovered):
                candidate = self.candidate
                self.candidate = (seconds, now)
                if candidate is None:
                    return False
                delta = seconds - candidate[0]
                # Duplicate replies are not independent evidence of progress.
                if delta <= 0 or abs(delta - (now - candidate[1])) > 2:
                    return False
                if jumped:
                    self._prior_anchor = self.accepted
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
