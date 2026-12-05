"""Window open detection for heating zones."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.start import async_at_started

from .const import PLATFORMS
from .controller import ZoneController

type WindowOpenDetectionConfigEntry = ConfigEntry[ZoneController]


async def async_setup_entry(
    hass: HomeAssistant, entry: WindowOpenDetectionConfigEntry
) -> bool:
    """Set up a heating zone from a config entry."""
    controller = ZoneController(hass, entry)
    entry.runtime_data = controller
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Start once the climate and sensor integrations are ready.
    async def _start(_hass: HomeAssistant) -> None:
        await controller.async_setup()

    entry.async_on_unload(async_at_started(hass, _start))
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: WindowOpenDetectionConfigEntry
) -> bool:
    """Unload a config entry."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_unload()
    return unloaded


async def async_remove_entry(
    hass: HomeAssistant, entry: WindowOpenDetectionConfigEntry
) -> None:
    """Remove persisted state of a config entry."""
    await ZoneController(hass, entry).async_remove()


async def _async_update_listener(
    hass: HomeAssistant, entry: WindowOpenDetectionConfigEntry
) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
