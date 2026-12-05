"""Base entity for Window Open Detection."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN
from .controller import ZoneController, signal_update


class WindowOpenDetectionEntity(Entity):
    """Entity bound to a zone controller."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, controller: ZoneController, key: str) -> None:
        """Initialize the entity."""
        self.controller = controller
        entry_id = controller.entry.entry_id
        self._attr_translation_key = key
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry_id)},
            name=controller.name,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to controller updates."""
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass,
                signal_update(self.controller.entry.entry_id),
                self.async_write_ha_state,
            )
        )
