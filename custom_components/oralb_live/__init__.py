"""Oral-B Live: hybrid passive/active integration for Oral-B toothbrushes."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.typing import ConfigType

from .card import async_register_card
from .const import CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE, DOMAIN
from .coordinator import OralBLiveCoordinator, session_store
from .services import async_register_services
from .shared_handle import CONF_SHARED_CAPTURE, SharedHandleCapture

PLATFORMS: list[Platform] = [Platform.SENSOR]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions and the card once, independently of the number of handles."""
    async_register_services(hass)
    await async_register_card(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Oral-B Live from a config entry."""
    address: str = entry.data[CONF_ADDRESS]
    mode: str = entry.options.get(CONF_CONNECTION_MODE, DEFAULT_CONNECTION_MODE)
    coordinator = OralBLiveCoordinator(hass, address, entry.title, mode)
    if entry.options.get(CONF_SHARED_CAPTURE) is True:
        coordinator.shared_capture = SharedHandleCapture()
    await coordinator.async_load_session_records()
    coordinator.async_start()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when the connection mode changes."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    coordinator: OralBLiveCoordinator = hass.data[DOMAIN][entry.entry_id]
    coordinator.publish_stopped_session()
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
        await coordinator.async_stop()
    return unload_ok


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Forget local session summaries when the user removes the brush."""
    await session_store(hass, entry.data[CONF_ADDRESS]).async_remove()
