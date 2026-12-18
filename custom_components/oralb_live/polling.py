"""Read-only iO Sense polling policy. At most one auxiliary read per cycle."""

from __future__ import annotations

_STATUS = "BRUSH_STATUS"
# Prioritize changing values. Recheck mode even after a valid first reply,
# since the handle can briefly report the previous session's mode.
# Issue #70 diagnostic beta. Leave the live FF26 slot empty, including
# when the first sector retry moves it to tick 12. Post-session sync
# still reads the schedule. Keep the other request positions unchanged.
_STARTUP = (
    "FF08", "FF07", "FF09", _STATUS, "FF05",
    "FF08", None, "FF09", _STATUS, "FF08",
    "FF09", "FF07", "FF09", _STATUS, "FF08",
    "FF09", "FF2D", "FF08", _STATUS,
)
_STEADY = (
    "FF09", "FF08", "FF08", "FF09", _STATUS,
    "FF08", "FF09", "FF08", "FF09", _STATUS,
    "FF08", "FF09", "FF08", "FF09", _STATUS,
    "FF05", "FF08", "FF09", "FF08", _STATUS,
    "FF08", "FF07", "FF09", "FF08", _STATUS,
    "FF08", "FF09", "FF08", "FF09", _STATUS,
)


def charger_live_auxiliary(
    tick: int, *, mode_observed: bool, resumed: bool = False,
    first_sector_missing: bool = False,
) -> str | None:
    """Choose the auxiliary request, or None for pressure only."""
    if tick < len(_STARTUP):
        # A reconnect already spent its first slots checking the timer.
        if resumed and tick in (0, 4):
            return _STARTUP[4 - tick]
        # A lost first sector can otherwise mean missing the entire interval
        # on a slow proxy. Borrow one slot, keeping the timer and status fixed.
        if first_sector_missing and not resumed:
            if tick == 4:
                return "FF09"
            if tick == 6:
                return "FF05"
            if tick == 12:
                return None
        return _STARTUP[tick]
    slot = (tick - len(_STARTUP)) % len(_STEADY)
    if not mode_observed and slot in (1, 11):
        return "FF07"
    return _STEADY[slot]
