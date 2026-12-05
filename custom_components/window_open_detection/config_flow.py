"""Config flow for Window Open Detection."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    selector,
)
import voluptuous as vol

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_NOTIFY_SERVICE,
    CONF_OUTDOOR_ENTITY,
    CONF_SOLAR_ENTITY,
    CONF_TEMPERATURE_ENTITY,
    CONF_VALVE_ENTITIES,
    DOMAIN,
    OVERRIDE_PRESET,
    OVERRIDE_TEMPERATURE,
    SECTION_DETECTION,
    SECTION_ENDING,
    SECTION_OVERRIDE,
    SECTION_SLOW,
)
from .logic import Settings

ENTITY_KEYS = (
    CONF_TEMPERATURE_ENTITY,
    CONF_VALVE_ENTITIES,
    CONF_OUTDOOR_ENTITY,
    CONF_SOLAR_ENTITY,
    CONF_NOTIFY_SERVICE,
)

PLUGWISE_OUTDOOR_KEYS = ("outdoor_temperature", "outdoor_air_temperature")


def _number(
    minimum: float, maximum: float, step: float, unit: str | None = None
) -> selector.NumberSelector:
    config = selector.NumberSelectorConfig(
        min=minimum, max=maximum, step=step, mode=selector.NumberSelectorMode.BOX
    )
    if unit:
        config["unit_of_measurement"] = unit
    return selector.NumberSelector(config)


MINUTES = "min"
RATE = "°C/h"
DEGREES = "°C"

# Section -> {option: selector}
SETTINGS_SCHEMA: dict[str, dict[str, Any]] = {
    SECTION_DETECTION: {
        "slope_window": _number(5, 60, 1, MINUTES),
        "fast_min_rate": _number(0.5, 20, 0.1, RATE),
        "fast_dt_factor": _number(0, 1, 0.01),
        "min_delta_t": _number(0, 30, 0.5, DEGREES),
        "confirm": _number(0, 30, 1, MINUTES),
        "blanking": _number(0, 120, 1, MINUTES),
        "valve_drop": _number(1, 100, 1, "%"),
        "solar_min": _number(0, 200000, 1),
        "solar_drop_ratio": _number(0, 1, 0.05),
        "stale_after": _number(5, 1440, 1, MINUTES),
    },
    SECTION_SLOW: {
        "slow_enabled": selector.BooleanSelector(),
        "slow_valve_threshold": _number(1, 100, 1, "%"),
        "slow_duration": _number(10, 480, 5, MINUTES),
        "slow_setpoint_gap": _number(0, 10, 0.1, DEGREES),
        "slow_min_rise": _number(0, 5, 0.05, DEGREES),
        "slow_controls": selector.BooleanSelector(),
    },
    SECTION_OVERRIDE: {
        "override_method": selector.SelectSelector(
            selector.SelectSelectorConfig(
                options=[OVERRIDE_TEMPERATURE, OVERRIDE_PRESET],
                translation_key="override_method",
            )
        ),
        "override_temperature": _number(5, 20, 0.5, DEGREES),
        "override_preset": selector.TextSelector(),
        "restore_schedule": selector.BooleanSelector(),
        "external_change_grace": _number(0, 30, 1, MINUTES),
    },
    SECTION_ENDING: {
        "rebound_rate": _number(0, 10, 0.1, RATE),
        "rebound_duration": _number(1, 60, 1, MINUTES),
        "max_duration": _number(10, 480, 5, MINUTES),
        "max_cycles": _number(1, 10, 1),
        "cooldown": _number(0, 240, 1, MINUTES),
        "false_positive_cooldown": _number(0, 1440, 5, MINUTES),
        "lockout": _number(0, 1440, 5, MINUTES),
    },
}


def default_settings() -> dict[str, Any]:
    """Return the default tunables as flattened options."""
    defaults = Settings()
    return {
        key: getattr(defaults, key)
        for options in SETTINGS_SCHEMA.values()
        for key in options
    }


def _area_of(entry: er.RegistryEntry, devices: dr.DeviceRegistry) -> str | None:
    if entry.area_id:
        return entry.area_id
    if entry.device_id and (device := devices.async_get(entry.device_id)):
        return device.area_id
    return None


def suggest_entities(hass: HomeAssistant, climate_entity: str) -> dict[str, Any]:
    """Suggest valve and outdoor sensors, primarily for Plugwise."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    suggestions: dict[str, Any] = {}
    climate = entities.async_get(climate_entity)
    if climate is None:
        return suggestions

    area = _area_of(climate, devices)
    valves = sorted(
        entry.entity_id
        for entry in entities.entities.values()
        if entry.domain == "sensor"
        and entry.platform == climate.platform
        and entry.translation_key == "valve_position"
        and area is not None
        and _area_of(entry, devices) == area
    )
    if valves:
        suggestions[CONF_VALVE_ENTITIES] = valves

    outdoor = sorted(
        entry.entity_id
        for entry in entities.entities.values()
        if entry.domain == "sensor"
        and entry.platform == climate.platform
        and entry.translation_key in PLUGWISE_OUTDOOR_KEYS
        and not entry.disabled
    )
    if outdoor:
        suggestions[CONF_OUTDOOR_ENTITY] = outdoor[0]
    elif weather := sorted(hass.states.async_entity_ids("weather")):
        suggestions[CONF_OUTDOOR_ENTITY] = weather[0]
    return suggestions


def _entity_fields(values: dict[str, Any]) -> dict[vol.Marker, Any]:
    def opt(key: str) -> vol.Optional:
        if values.get(key) in (None, "", []):
            return vol.Optional(key)
        return vol.Optional(key, description={"suggested_value": values[key]})

    return {
        opt(CONF_TEMPERATURE_ENTITY): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="sensor", device_class="temperature")
        ),
        opt(CONF_VALVE_ENTITIES): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="sensor", multiple=True)
        ),
        opt(CONF_OUTDOOR_ENTITY): selector.EntitySelector(
            selector.EntitySelectorConfig(domain=["sensor", "weather"])
        ),
        opt(CONF_SOLAR_ENTITY): selector.EntitySelector(
            selector.EntitySelectorConfig(domain="sensor")
        ),
        opt(CONF_NOTIFY_SERVICE): selector.TextSelector(),
    }


def _clean_entities(user_input: dict[str, Any]) -> dict[str, Any]:
    return {
        key: user_input[key]
        for key in ENTITY_KEYS
        if user_input.get(key) not in (None, "", [])
    }


class WindowOpenDetectionConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._name: str = ""
        self._climate: str = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow."""
        return WindowOpenDetectionOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the zone climate entity."""
        if user_input is not None:
            self._climate = user_input[CONF_CLIMATE_ENTITY]
            await self.async_set_unique_id(self._climate)
            self._abort_if_unique_id_configured()
            self._name = user_input.get(CONF_NAME) or self._default_name()
            return await self.async_step_entities()

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CLIMATE_ENTITY): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="climate")
                    ),
                    vol.Optional(CONF_NAME): selector.TextSelector(),
                }
            ),
        )

    def _default_name(self) -> str:
        state = self.hass.states.get(self._climate)
        return state.name if state else self._climate

    async def async_step_entities(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the supporting sensors."""
        if user_input is not None:
            return self.async_create_entry(
                title=self._name,
                data={CONF_CLIMATE_ENTITY: self._climate},
                options={**_clean_entities(user_input), **default_settings()},
            )

        suggestions = suggest_entities(self.hass, self._climate)
        return self.async_show_form(
            step_id="entities",
            data_schema=vol.Schema(_entity_fields(suggestions)),
            description_placeholders={"climate": self._climate},
        )


class WindowOpenDetectionOptionsFlow(OptionsFlow):
    """Edit the sensors and tunables of a zone."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            options = _clean_entities(user_input)
            for section_key in SETTINGS_SCHEMA:
                options.update(user_input.get(section_key, {}))
            return self.async_create_entry(data=options)

        current = {**default_settings(), **self.config_entry.options}
        schema: dict[vol.Marker, Any] = _entity_fields(current)
        for section_key, fields in SETTINGS_SCHEMA.items():
            schema[vol.Required(section_key)] = section(
                vol.Schema(
                    {
                        vol.Required(key, default=current[key]): field
                        for key, field in fields.items()
                    }
                ),
                {"collapsed": True},
            )
        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))
