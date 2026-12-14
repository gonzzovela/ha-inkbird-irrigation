"""Home Assistant action to edit the controller's native irrigation schedule."""

from __future__ import annotations

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr

from .const import DOMAIN
from .models import WEEKDAYS


def register_schedule_service(hass: HomeAssistant) -> None:
    """Register the native schedule action once for the integration."""

    def resolve(call: ServiceCall):
        device = dr.async_get(hass).async_get(call.data["device_id"])
        coordinators = hass.data.get(DOMAIN, {})
        coordinator = next(
            (
                coordinator
                for entry_id, coordinator in coordinators.items()
                if device and entry_id in device.config_entries
            ),
            None,
        )
        if coordinator is None:
            raise HomeAssistantError("Select an Inkbird Irrigation device")

        return coordinator

    async def sync(call: ServiceCall) -> None:
        coordinator = resolve(call)
        try:
            await hass.async_add_executor_job(coordinator.api.sync_schedules)
        except RuntimeError as err:
            raise HomeAssistantError(str(err)) from err
        finally:
            coordinator.async_set_updated_data(coordinator.api.device)

    hass.services.async_register(
        DOMAIN, "sync_schedules", sync,
        schema=vol.Schema({vol.Required("device_id"): str}),
    )

    async def set_schedule(call: ServiceCall) -> None:
        coordinator = resolve(call)
        duration = call.data.get("duration_minutes")
        times = call.data.get("start_times")
        weekdays = call.data.get("weekdays")
        if duration is None and times is None and weekdays is None:
            raise HomeAssistantError("Provide a duration, start times or weekdays")
        start_times = (
            [(int(value[:2]), int(value[3:])) for value in times]
            if times is not None
            else None
        )
        try:
            await hass.async_add_executor_job(
                coordinator.api.set_zone_schedule, call.data["zone"], duration, start_times,
                weekdays, call.data.get("experimental_addressing", False),
                call.data.get("previous_record"),
            )
        except (ValueError, RuntimeError) as err:
            raise HomeAssistantError(str(err)) from err
        finally:
            coordinator.async_set_updated_data(coordinator.api.device)

    hass.services.async_register(
        DOMAIN,
        "set_zone_schedule",
        set_schedule,
        schema=vol.Schema(
            {
                vol.Required("device_id"): str,
                vol.Required("zone"): vol.All(vol.Coerce(int), vol.Range(min=1, max=8)),
                vol.Optional("experimental_addressing"): bool,  # legacy cards
                vol.Optional("previous_record"): vol.Match(r"^[0-9A-Fa-f]{40}\Z"),
                vol.Optional("duration_minutes"): vol.All(
                    vol.Coerce(int), vol.Range(min=0, max=180)
                ),
                vol.Optional("weekdays"): vol.All(
                    [vol.In(WEEKDAYS)], vol.Length(min=1, max=7)
                ),
                vol.Optional("start_times"): vol.All(
                    [vol.Match(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]\Z")],
                    vol.Length(max=6),
                ),
            }
        ),
    )
