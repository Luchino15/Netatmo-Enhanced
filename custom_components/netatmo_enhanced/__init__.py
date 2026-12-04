"""Netatmo Enhanced, standalone Smarther integration."""
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import Platform
from homeassistant.helpers.config_entry_oauth2_flow import (
    OAuth2Session, async_get_config_entry_implementation,
)
from homeassistant.exceptions import ConfigEntryAuthFailed
from .command_history import PERSIST_COMMAND_HISTORY, async_remove_store, create_store
from .const import SCOPES, token_scopes
from .coordinator import EnhancedCoordinator
from .services import async_setup_services
from .webhook_core import MODE_KEY, MODE_OFF
from .webhook_v1 import WebhookV1

PLATFORMS = [Platform.SENSOR, Platform.CLIMATE, Platform.SELECT]


async def async_setup(hass, _config):
    """Register actions for Netatmo Enhanced climate entities."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass, entry):
    if not SCOPES.issubset(token_scopes(entry.data.get("token", {}))):
        raise ConfigEntryAuthFailed("Netatmo Enhanced requires read and write permissions")
    implementation = await async_get_config_entry_implementation(hass, entry)
    oauth = OAuth2Session(hass, entry, implementation)
    coordinator = EnhancedCoordinator(hass, entry, oauth)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await _async_update_command_history(hass, entry, starting=True)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    coordinator.webhook_v1 = WebhookV1(hass, entry, coordinator)
    entry.async_on_unload(coordinator.webhook_v1.stop)
    entry.async_on_unload(entry.add_update_listener(_async_update_options))
    coordinator.webhook_v1.start()
    return True


async def _async_update_options(hass, entry):
    if entry.state is ConfigEntryState.LOADED:
        await entry.runtime_data.webhook_v1.async_set_mode(entry.options.get(MODE_KEY, MODE_OFF))
        await _async_update_command_history(hass, entry)


async def _async_update_command_history(hass, entry, *, starting=False):
    history = entry.runtime_data.command_history
    enabled = entry.options.get(PERSIST_COMMAND_HISTORY)
    if starting and enabled is False:
        # A previous shutdown can interrupt the option listener after saving False.
        await history.async_clear(create_store(hass, entry.entry_id))
    else:
        await history.async_set_store(create_store(hass, entry.entry_id) if enabled is True else None)


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.command_history.async_close()
    return True


async def async_remove_entry(hass, entry):
    """Permanently remove only this config entry's private archive."""
    if (coordinator := getattr(entry, "runtime_data", None)) is not None:
        await coordinator.command_history.async_close()
    await async_remove_store(hass, entry.entry_id)
