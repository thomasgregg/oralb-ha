"""Register and serve the bundled Lovelace dashboard card."""

from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from homeassistant.core import HomeAssistant

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

CARD_FILE = Path(__file__).parent / "frontend" / "oralb-live-card.js"
CARD_URL = f"/{DOMAIN}_static/oralb-live-card.js"
_REGISTERED = f"{DOMAIN}_card"


def _fingerprint() -> str:
    """Return a short SHA-256 content hash for static asset cache busting."""
    return hashlib.sha256(CARD_FILE.read_bytes()).hexdigest()[:12]


async def async_register_card(hass: HomeAssistant) -> None:
    """Register the card static asset and frontend module once.

    The card is optional; a missing bundle file, HTTP component, or frontend
    must never prevent the integration from loading.
    """
    if (
        hass.data.get(_REGISTERED)
        or getattr(hass, "http", None) is None
        or "frontend" not in hass.config.components
    ):
        return

    from homeassistant.components.frontend import add_extra_js_url

    try:
        fingerprint = await hass.async_add_executor_job(_fingerprint)
    except OSError as err:
        _LOGGER.warning("Dashboard card not available: %s", err)
        return

    try:
        from homeassistant.components.http import StaticPathConfig
    except ImportError:  # Home Assistant before 2024.7
        hass.http.register_static_path(CARD_URL, str(CARD_FILE), True)
    else:
        await hass.http.async_register_static_paths(
            [StaticPathConfig(CARD_URL, str(CARD_FILE), True)]
        )
    add_extra_js_url(hass, f"{CARD_URL}?v={fingerprint}")
    hass.data[_REGISTERED] = True
