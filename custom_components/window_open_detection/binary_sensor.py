"""Binary sensors for Window Open Detection."""

from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WindowOpenDetectionConfigEntry
from .entity import WindowOpenDetectionEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WindowOpenDetectionConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    controller = entry.runtime_data
    async_add_entities(
        [
            WindowOpenBinarySensor(controller, "window_open"),
            HeatingIneffectiveBinarySensor(controller, "heating_ineffective"),
        ]
    )


class WindowOpenBinarySensor(WindowOpenDetectionEntity, BinarySensorEntity):
    """On while a window is believed to be open."""

    _attr_device_class = BinarySensorDeviceClass.WINDOW

    @property
    def is_on(self) -> bool:
        """Return whether a window is believed to be open."""
        return self.controller.logic.window_open

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return details about the current episode."""
        logic = self.controller.logic
        return {
            "phase": logic.phase.value,
            "reason": logic.reason if logic.window_open else None,
            "started": logic.started if logic.window_open else None,
            "ends_at_latest": logic.phase_until if logic.window_open else None,
            "heating_lowered": logic.applied is not None,
        }


class HeatingIneffectiveBinarySensor(WindowOpenDetectionEntity, BinarySensorEntity):
    """On while the heating demand is high but the temperature does not rise."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    @property
    def is_on(self) -> bool:
        """Return whether heating seems ineffective."""
        return self.controller.logic.heating_ineffective
