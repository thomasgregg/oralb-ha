"""Independent, per-stream checks for brush observations via iO Sense."""

from __future__ import annotations

from dataclasses import dataclass

from .const import (
    CHARGER_LIVE_RESPONSE_TIMEOUT_SECONDS,
    SESSION_TIMER_RESET_MAX_SECONDS,
    SYNC_ADVERTISEMENT_MAX_AGE_SECONDS,
)

# An iO 10 delivered a summary 35.64 s after bridge idle. Delivery jitter
# never adds time to the actual brushing interval.
BRIDGE_SUMMARY_WINDOW_SECONDS = 40
_BRIDGE_SUMMARY_MAX_GAIN_SECONDS = 5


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


@dataclass(frozen=True)
class SummaryWindow:
    """Evidence captured at a bridge stop, independent of publication time."""

    anchor: tuple[int, float]
    observed: float
    received: float
    lost: bool
    last_run: float | None
    association: int

    def accepts(self, seconds: int, sample: float, now: float) -> bool:
        """Bound total progress from the last native timer, even across repeats."""
        if not (
            self.received <= sample <= now <= self.received + BRIDGE_SUMMARY_WINDOW_SECONDS
            and now - sample <= SYNC_ADVERTISEMENT_MAX_AGE_SECONDS
        ):
            return False
        # A disconnect gives no physical stop time. A confirmed quiet read
        # bounds progress at request time, excluding Bluetooth latency.
        end = sample if self.lost else self.observed
        start, seen = self.anchor
        gain = seconds - start
        if not 0 <= gain <= end - seen + 1:
            return False
        return gain <= _BRIDGE_SUMMARY_MAX_GAIN_SECONDS or (
            self.last_run is not None
            and seen < self.last_run <= self.observed
            and end - self.last_run <= CHARGER_LIVE_RESPONSE_TIMEOUT_SECONDS
        )
