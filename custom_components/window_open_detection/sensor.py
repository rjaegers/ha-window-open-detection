"""Sensors for Window Open Detection."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import WindowOpenDetectionConfigEntry
from .entity import WindowOpenDetectionEntity
from .logic import Phase


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WindowOpenDetectionConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    controller = entry.runtime_data
    async_add_entities(
        [
            SlopeSensor(controller, "temperature_slope"),
            StatusSensor(controller, "status"),
        ]
    )


class SlopeSensor(WindowOpenDetectionEntity, SensorEntity):
    """Smoothed room temperature slope."""

    _attr_native_unit_of_measurement = "°C/h"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_suggested_display_precision = 2

    @property
    def native_value(self) -> float | None:
        """Return the slope in °C per hour."""
        slope = self.controller.logic.slope
        return round(slope, 3) if slope is not None else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the detection inputs, useful for tuning."""
        logic = self.controller.logic
        obs = self.controller.last_observation
        return {
            "detection_threshold": (
                -round(logic.threshold, 2) if logic.threshold is not None else None
            ),
            "delta_t": round(obs.delta_t, 2) if obs.delta_t is not None else None,
            "room_temperature": obs.room_temp,
            "outdoor_temperature": obs.outdoor_temp,
            "valve": obs.valve,
            "blanked_until": logic.blanked_until,
        }


class StatusSensor(WindowOpenDetectionEntity, SensorEntity):
    """Phase of the window open detection."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [phase.value for phase in Phase]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> str:
        """Return the current phase."""
        return self.controller.logic.phase.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the state machine details."""
        logic = self.controller.logic
        snapshot = logic.snapshot
        return {
            "reason": logic.reason,
            "phase_until": logic.phase_until,
            "cycles": logic.cycles,
            "locked_out": logic.locked_out(dt_util.utcnow()),
            "lockout_until": logic.lockout_until,
            "last_end": logic.last_end,
            "last_end_reason": logic.last_end_reason,
            "saved_hvac_mode": snapshot.hvac_mode if snapshot else None,
            "saved_temperature": snapshot.target_temp if snapshot else None,
            "saved_preset": snapshot.preset if snapshot else None,
        }
