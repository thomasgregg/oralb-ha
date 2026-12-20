"""Read-only session history for Home Assistant dashboards."""

from __future__ import annotations

from datetime import UTC, datetime

import voluptuous as vol

from homeassistant.auth.permissions.const import POLICY_READ
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN


def _instant(value: str) -> datetime:
    """Require an explicit offset so repeated DST hours remain distinguishable."""
    try:
        instant = datetime.fromisoformat(value)
        if instant.tzinfo is not None:
            return instant.astimezone(UTC)
    except (ValueError, TypeError, OverflowError):
        pass
    raise vol.Invalid("Use an ISO 8601 timestamp with a UTC offset or Z")


_SCHEMA = vol.Schema({
    vol.Required("entity_id"): cv.entity_id,
    vol.Optional("start"): _instant,
    vol.Optional("end"): _instant,
})


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register a response-only action for one loaded handle at a time."""

    async def get_sessions(call: ServiceCall) -> ServiceResponse:
        entity_id = call.data["entity_id"]
        start, end = call.data.get("start"), call.data.get("end")
        if start is not None and end is not None and start >= end:
            raise ServiceValidationError("Start must be before end")
        registry = er.async_get(hass)
        entity = registry.async_get(entity_id)
        if (
            entity is None or entity.platform != DOMAIN or entity.disabled
            or entity.domain != "sensor" or not entity.config_entry_id
        ):
            raise ServiceValidationError("Select an enabled Oral-B Live brush sensor")
        brush = hass.data.get(DOMAIN, {}).get(entity.config_entry_id)
        if (
            brush is None
            or not entity.unique_id.startswith(f"{brush.address}-")
            or entity.unique_id.startswith(f"{brush.address}-iosense-")
        ):
            raise ServiceValidationError("Select a sensor of a loaded Oral-B Live brush")
        if user_id := call.context.user_id:
            user = await hass.auth.async_get_user(user_id)
            last_session = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{brush.address}-last_session"
            )
            for target in {entity_id, last_session} - {None}:
                if user is None or not user.permissions.check_entity(target, POLICY_READ):
                    raise Unauthorized(context=call.context, entity_id=target, permission=POLICY_READ)
        return {
            "status": "ok",
            "sessions": brush.history.sessions(dt_util.utcnow(), start, end),
        }

    hass.services.async_register(
        DOMAIN, "get_sessions", get_sessions, schema=_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
