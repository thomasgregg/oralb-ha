"""Session history for Home Assistant dashboards."""

from __future__ import annotations

from datetime import UTC, datetime

import voluptuous as vol

from homeassistant.auth.models import User
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.core import Event, HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import OralBLiveCoordinator
from .history import IDENTIFIER
from .sync_transport import ManualError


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


_ASSIGN_SCHEMA = vol.Schema({
    vol.Required("entity_id"): cv.entity_id,
    vol.Required("session_uid"): vol.All(str, vol.Match(IDENTIFIER)),
    vol.Optional("person", default=None): vol.Any(
        None, "", vol.All(cv.entity_id, cv.entity_domain("person")),
    ),
})


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register history actions once for all loaded handles."""

    async def resolve(
        call: ServiceCall, *, control: bool = False,
    ) -> tuple[OralBLiveCoordinator, User | None]:
        # A handle can unload while authentication is in progress.
        user_id = call.context.user_id
        user = await hass.auth.async_get_user(user_id) if user_id is not None else None
        entity_id = call.data["entity_id"]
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
        if user_id is not None:
            last_session = registry.async_get_entity_id(
                "sensor", DOMAIN, f"{brush.address}-last_session"
            )
            for target in {entity_id, last_session} - {None}:
                if user is None or not user.permissions.check_entity(target, POLICY_READ):
                    raise Unauthorized(context=call.context, entity_id=target, permission=POLICY_READ)
                if control and not user.permissions.check_entity(target, POLICY_CONTROL):
                    raise Unauthorized(context=call.context, entity_id=target, permission=POLICY_CONTROL)
        return brush, user

    def visible_person(ref: str, user: User | None) -> er.RegistryEntry | None:
        """Resolve either a submitted entity ID or a stored registry entry ID."""
        entry = er.async_get(hass).async_get(ref)
        if entry is None or entry.domain != "person" or entry.disabled:
            return None
        if user is not None and not user.permissions.check_entity(entry.entity_id, POLICY_READ):
            return None
        return entry

    async def get_sessions(call: ServiceCall) -> ServiceResponse:
        start, end = call.data.get("start"), call.data.get("end")
        if start is not None and end is not None and start >= end:
            raise ServiceValidationError("Start must be before end")
        brush, user = await resolve(call)

        def person_id(ref: str) -> str | None:
            entry = visible_person(ref, user)
            return entry.entity_id if entry else None

        return {
            "status": "ok",
            "sessions": brush.history.sessions(dt_util.utcnow(), start, end, person_id),
        }

    async def manual_action(call: ServiceCall) -> ServiceResponse:
        """Require a named, active administrator and control of the selected brush."""
        if call.context.user_id is None:
            raise Unauthorized(context=call.context)
        brush, user = await resolve(call, control=True)
        if user is None or not user.is_admin or not user.is_active:
            raise Unauthorized(context=call.context)
        try:
            if call.service == "reset_brush_head":
                return await brush.async_reset_brush_head()
            return await brush.async_probe_protocol6(include_older=call.data["include_older"])
        except ManualError as exc:
            raise ServiceValidationError(str(exc)) from exc

    async def assign_session(call: ServiceCall) -> None:
        brush, user = await resolve(call, control=True)
        person = call.data["person"] or None
        entry = visible_person(person, user) if person else None
        if person and entry is None:
            raise ServiceValidationError("Choose an accessible person")
        try:
            brush.assign_session(call.data["session_uid"], entry.id if entry else None)
        except LookupError as exc:
            raise ServiceValidationError("Unknown or expired session for this brush") from exc

    @callback
    def person_changed(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        """Refresh only affected handles, ignoring presence and unrelated edits."""
        data = event.data
        if not data["entity_id"].startswith("person.") or data["action"] == "create":
            return
        registry = er.async_get(hass)
        changed = None
        if data["action"] == "update":
            if "old_entity_id" not in data and "disabled_by" not in data["changes"]:
                return
            if entry := registry.async_get(data["entity_id"]):
                changed = entry.id
        for brush in hass.data.get(DOMAIN, {}).values():
            removed: set[str] = set()
            if data["action"] == "remove":
                # Removal events carry only the former entity name. Never use
                # that name to look up a replacement person.
                refs = {row.person_ref for row in brush.history.rows if row.person_ref}
                removed = {ref for ref in refs if registry.async_get(ref) is None}
            brush.people_changed(changed, removed)

    hass.services.async_register(
        DOMAIN, "reset_brush_head", manual_action,
        schema=vol.Schema({
            vol.Required("entity_id"): cv.entity_id,
            vol.Required("confirm_reset"): vol.All(bool, True),
        }),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, "probe_protocol6", manual_action,
        schema=vol.Schema({
            vol.Required("entity_id"): cv.entity_id,
            vol.Required("confirm_selection"): vol.All(bool, True),
            vol.Optional("include_older", default=False): bool,
        }),
        supports_response=SupportsResponse.ONLY,
    )
    hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, person_changed)
    hass.services.async_register(DOMAIN, "assign_session", assign_session, schema=_ASSIGN_SCHEMA)
    hass.services.async_register(
        DOMAIN, "get_sessions", get_sessions, schema=_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
