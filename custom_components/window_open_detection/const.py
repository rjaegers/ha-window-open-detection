"""Constants for Window Open Detection."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "window_open_detection"

PLATFORMS: Final = ["binary_sensor", "button", "sensor", "switch"]

# Entity configuration
CONF_CLIMATE_ENTITY: Final = "climate_entity"
CONF_TEMPERATURE_ENTITY: Final = "temperature_entity"
CONF_VALVE_ENTITIES: Final = "valve_entities"
CONF_OUTDOOR_ENTITY: Final = "outdoor_entity"
CONF_SOLAR_ENTITY: Final = "solar_entity"
CONF_NOTIFY_SERVICE: Final = "notify_service"

# Fast detector
CONF_SLOPE_WINDOW: Final = "slope_window"
CONF_FAST_MIN_RATE: Final = "fast_min_rate"
CONF_FAST_DT_FACTOR: Final = "fast_dt_factor"
CONF_MIN_DELTA_T: Final = "min_delta_t"
CONF_CONFIRM: Final = "confirm"
CONF_BLANKING: Final = "blanking"
CONF_VALVE_DROP: Final = "valve_drop"
CONF_SOLAR_MIN: Final = "solar_min"
CONF_SOLAR_DROP_RATIO: Final = "solar_drop_ratio"
CONF_STALE_AFTER: Final = "stale_after"

# Slow detector
CONF_SLOW_ENABLED: Final = "slow_enabled"
CONF_SLOW_VALVE_THRESHOLD: Final = "slow_valve_threshold"
CONF_SLOW_DURATION: Final = "slow_duration"
CONF_SLOW_SETPOINT_GAP: Final = "slow_setpoint_gap"
CONF_SLOW_MIN_RISE: Final = "slow_min_rise"
CONF_SLOW_CONTROLS: Final = "slow_controls"

# Override and restore
CONF_OVERRIDE_METHOD: Final = "override_method"
CONF_OVERRIDE_TEMPERATURE: Final = "override_temperature"
CONF_OVERRIDE_PRESET: Final = "override_preset"
CONF_RESTORE_SCHEDULE: Final = "restore_schedule"
CONF_EXTERNAL_CHANGE_GRACE: Final = "external_change_grace"

# Ending
CONF_REBOUND_RATE: Final = "rebound_rate"
CONF_REBOUND_DURATION: Final = "rebound_duration"
CONF_MAX_DURATION: Final = "max_duration"
CONF_MAX_CYCLES: Final = "max_cycles"
CONF_COOLDOWN: Final = "cooldown"
CONF_FALSE_POSITIVE_COOLDOWN: Final = "false_positive_cooldown"
CONF_LOCKOUT: Final = "lockout"

OVERRIDE_TEMPERATURE: Final = "temperature"
OVERRIDE_PRESET: Final = "preset"

SECTION_DETECTION: Final = "detection"
SECTION_SLOW: Final = "slow_detection"
SECTION_OVERRIDE: Final = "override"
SECTION_ENDING: Final = "ending"

EVENT_WINDOW_OPEN_DETECTION: Final = f"{DOMAIN}_event"

NOTIFICATION_ACTION_CLOSED: Final = "WOD_CLOSED"
NOTIFICATION_ACTION_FALSE: Final = "WOD_FALSE"

STORAGE_VERSION: Final = 1
TICK_SECONDS: Final = 60
