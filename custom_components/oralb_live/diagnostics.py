"""Download read-only, cached shared-handle diagnostics for one entry."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONNECTION_MODE_LIVE, DOMAIN


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Never start a Bluetooth connection or export the raw FF03 value."""
    brush = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if brush is None:
        return {"status": "not_loaded"}
    capture = brush.shared_capture
    if capture is None:
        return {"status": "disabled"}
    if brush.mode == CONNECTION_MODE_LIVE:
        status = "requires_charger_app_compatible"
    elif brush.charger and brush.charger.address:
        status = "iosense_owns_connection"
    elif capture.samples:
        status = "captured"
    else:
        status = "waiting_for_quiet_sync"
    return {"status": status, "shared_handle_samples": list(capture.samples)}
