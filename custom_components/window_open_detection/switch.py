"""Switch to enable heating control."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WindowOpenDetectionConfigEntry
from .entity import WindowOpenDetectionEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WindowOpenDetectionConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the switch."""
    async_add_entities([ControlSwitch(entry.runtime_data, "control")])


class ControlSwitch(WindowOpenDetectionEntity, SwitchEntity):
    """When off, detections are only reported and heating is left alone."""

    _attr_entity_category = EntityCategory.CONFIG

    @property
    def is_on(self) -> bool:
        """Return whether heating control is enabled."""
        return self.controller.logic.control_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable heating control."""
        self.controller.async_set_control(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable heating control, restoring heating if it was lowered."""
        self.controller.async_set_control(False)
