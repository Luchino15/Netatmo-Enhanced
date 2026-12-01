"""Home Assistant actions targeting Netatmo Enhanced climate entities."""

import probatio

from homeassistant.components.climate import DOMAIN as CLIMATE_DOMAIN
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.service import async_register_admin_service, async_register_platform_entity_service

from .command_history import create_store
from .commands import BOOST_DURATIONS, MANUAL_MAX_MINUTES
from .const import DOMAIN


def _boost_duration(value):
    if type(value) not in (int, float) or value not in BOOST_DURATIONS:
        raise probatio.Invalid("Boost duration must be 30, 60, or 90 minutes")
    return int(value)


def _manual_duration(value):
    if type(value) not in (int, float) or not 1 <= value <= MANUAL_MAX_MINUTES or value % 1 != 0:
        raise probatio.Invalid(
            f"Manual duration must be a whole number of minutes from 1 to {MANUAL_MAX_MINUTES}"
        )
    return int(value)


def _temperature(value):
    if type(value) not in (int, float) or not 7 <= value <= 30 or value * 2 % 1 != 0:
        raise probatio.Invalid("Temperature must be 7–30 °C in half-degree increments")
    return value


@callback
def async_setup_services(hass):
    actions = {
        "set_boost": {probatio.Required("duration"): _boost_duration},
        "stop_boost": None,
        "cycle_boost": None,
        "set_manual_temperature": {
            probatio.Required(ATTR_TEMPERATURE): _temperature,
            probatio.Required("duration"): _manual_duration,
        },
    }
    for action, schema in actions.items():
        async_register_platform_entity_service(
            hass, DOMAIN, action, entity_domain=CLIMATE_DOMAIN,
            func=f"async_{action}", schema=schema,
        )

    async def clear_command_history(_call):
        success = True
        for entry in hass.config_entries.async_entries(DOMAIN):
            if entry.state is ConfigEntryState.LOADED:
                success = await entry.runtime_data.command_history.async_clear(create_store(hass, entry.entry_id)) and success
        if not success:
            raise HomeAssistantError(
                "Unable to clear the saved command history",
                translation_domain=DOMAIN, translation_key="clear_command_history_failed",
            )

    async_register_admin_service(hass, DOMAIN, "clear_command_history", clear_command_history)
