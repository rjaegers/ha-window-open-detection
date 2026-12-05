"""Glue between Home Assistant and the zone logic."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    DOMAIN as CLIMATE_DOMAIN,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_PRESET_MODE,
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import Event, HomeAssistant, State, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
import voluptuous as vol

from .const import (
    CONF_CLIMATE_ENTITY,
    CONF_NOTIFY_SERVICE,
    CONF_OUTDOOR_ENTITY,
    CONF_SOLAR_ENTITY,
    CONF_TEMPERATURE_ENTITY,
    CONF_VALVE_ENTITIES,
    DOMAIN,
    EVENT_WINDOW_OPEN_DETECTION,
    NOTIFICATION_ACTION_CLOSED,
    NOTIFICATION_ACTION_FALSE,
    STORAGE_VERSION,
    TICK_SECONDS,
)
from .logic import (
    Action,
    ApplyOverride,
    Notify,
    Observation,
    Restore,
    RestoreOutcome,
    Settings,
    ZoneLogic,
)

_LOGGER = logging.getLogger(__name__)

_INVALID_STATES = (STATE_UNKNOWN, STATE_UNAVAILABLE, None)


def signal_update(entry_id: str) -> str:
    """Dispatcher signal for entity updates."""
    return f"{DOMAIN}_{entry_id}_update"


def _to_float(value: Any) -> float | None:
    if value in _INVALID_STATES:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class ZoneController:
    """Runs the window open detection for one heating zone."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        """Initialize the controller."""
        self.hass = hass
        self.entry = entry
        config = {**entry.data, **entry.options}
        self.climate_entity: str = config[CONF_CLIMATE_ENTITY]
        self.temperature_entity: str | None = config.get(CONF_TEMPERATURE_ENTITY)
        self.valve_entities: list[str] = list(config.get(CONF_VALVE_ENTITIES) or [])
        self.outdoor_entity: str | None = config.get(CONF_OUTDOOR_ENTITY)
        self.solar_entity: str | None = config.get(CONF_SOLAR_ENTITY)
        self.notify_service: str | None = config.get(CONF_NOTIFY_SERVICE) or None
        self.logic = ZoneLogic(Settings.from_mapping(config))
        self.last_observation = Observation()

        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        self._saved: dict[str, Any] | None = None
        self._lock = asyncio.Lock()
        self._unsubs: list[Callable[[], None]] = []
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def name(self) -> str:
        """Name of the zone."""
        return self.entry.title

    async def async_setup(self) -> None:
        """Load persisted state and start listening."""
        if data := await self._store.async_load():
            self.logic.load(data)
            self._saved = data

        tracked = [self.climate_entity, *self.valve_entities]
        tracked += [
            e
            for e in (self.temperature_entity, self.outdoor_entity, self.solar_entity)
            if e
        ]
        self._unsubs += [
            async_track_state_change_event(self.hass, tracked, self._on_state_change),
            async_track_time_interval(
                self.hass, self._on_tick, timedelta(seconds=TICK_SECONDS)
            ),
            self.hass.bus.async_listen(
                "mobile_app_notification_action", self._on_notification_action
            ),
        ]
        self._run_step()

    async def async_unload(self) -> None:
        """Stop listening and flush state."""
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        for task in list(self._tasks):
            task.cancel()
        await self._async_save()

    async def async_remove(self) -> None:
        """Remove persisted state."""
        await self._store.async_remove()

    # Inputs

    @callback
    def _on_state_change(self, _event: Event) -> None:
        self._run_step()

    @callback
    def _on_tick(self, _now: datetime) -> None:
        self._run_step()

    @callback
    def _on_notification_action(self, event: Event) -> None:
        action = event.data.get("action")
        if action == f"{NOTIFICATION_ACTION_CLOSED}_{self.entry.entry_id}":
            self.async_feedback(closed=True)
        elif action == f"{NOTIFICATION_ACTION_FALSE}_{self.entry.entry_id}":
            self.async_feedback(closed=False)

    @callback
    def async_feedback(self, closed: bool) -> None:
        """Handle user feedback about the window."""
        self._execute(self.logic.feedback(dt_util.utcnow(), closed))

    @callback
    def async_set_control(self, enabled: bool) -> None:
        """Enable or disable heating control."""
        self._execute(self.logic.set_control(dt_util.utcnow(), enabled))

    def _fresh(self, state: State, now: datetime) -> bool:
        stale = self.logic.settings.minutes("stale_after")
        return now - state.last_reported <= stale

    def observe(self, now: datetime) -> Observation:
        """Build an observation from the current Home Assistant states."""
        obs = Observation()
        climate = self.hass.states.get(self.climate_entity)
        if climate is not None and climate.state not in _INVALID_STATES:
            obs.hvac_mode = climate.state
            obs.hvac_action = climate.attributes.get(ATTR_HVAC_ACTION)
            obs.target_temp = _to_float(climate.attributes.get(ATTR_TEMPERATURE))
            obs.preset = climate.attributes.get(ATTR_PRESET_MODE)
            if not self.temperature_entity and self._fresh(climate, now):
                obs.room_temp = _to_float(
                    climate.attributes.get(ATTR_CURRENT_TEMPERATURE)
                )

        if self.temperature_entity:
            state = self.hass.states.get(self.temperature_entity)
            if state is not None and self._fresh(state, now):
                obs.room_temp = _to_float(state.state)

        if self.outdoor_entity:
            state = self.hass.states.get(self.outdoor_entity)
            if state is not None:
                if state.domain == "weather":
                    obs.outdoor_temp = _to_float(state.attributes.get(ATTR_TEMPERATURE))
                else:
                    obs.outdoor_temp = _to_float(state.state)

        valves = [
            value
            for entity_id in self.valve_entities
            if (state := self.hass.states.get(entity_id)) is not None
            and (value := _to_float(state.state)) is not None
        ]
        obs.valve = max(valves) if valves else None

        if self.solar_entity and (state := self.hass.states.get(self.solar_entity)):
            obs.solar = _to_float(state.state)
        return obs

    @callback
    def _run_step(self) -> None:
        now = dt_util.utcnow()
        obs = self.observe(now)
        self.last_observation = obs
        self._execute(self.logic.step(now, obs))

    # Outputs

    @callback
    def _execute(self, actions: list[Action]) -> None:
        async_dispatcher_send(self.hass, signal_update(self.entry.entry_id))
        if actions or self._saved != self.logic.to_dict():
            self._track(self._async_execute(actions))

    def _track(self, coro: Any) -> None:
        task = self.hass.async_create_task(coro, eager_start=False)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _async_execute(self, actions: list[Action]) -> None:
        async with self._lock:
            for action in actions:
                try:
                    if isinstance(action, ApplyOverride):
                        await self._async_apply(action)
                    elif isinstance(action, Restore):
                        await self._async_restore(action)
                    elif isinstance(action, Notify):
                        await self._async_notify(action)
                except (HomeAssistantError, vol.Invalid) as err:
                    _LOGGER.error(
                        "%s: failed to execute %s: %s", self.name, action, err
                    )
                    if isinstance(action, ApplyOverride):
                        self.logic.override_failed()
                    await self._async_notify(
                        Notify(
                            "error",
                            {"action": type(action).__name__, "error": str(err)},
                        )
                    )
            await self._async_save()
        async_dispatcher_send(self.hass, signal_update(self.entry.entry_id))

    async def _async_save(self) -> None:
        data = self.logic.to_dict()
        if data != self._saved:
            await self._store.async_save(data)
            self._saved = data

    async def _async_call(self, service: str, data: dict[str, Any]) -> None:
        await self.hass.services.async_call(
            CLIMATE_DOMAIN,
            service,
            {ATTR_ENTITY_ID: self.climate_entity, **data},
            blocking=True,
        )

    async def _async_apply(self, action: ApplyOverride) -> None:
        _LOGGER.info("%s: lowering heating (%s)", self.name, action)
        if action.method == "preset":
            await self._async_call(
                SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: action.preset}
            )
        else:
            await self._async_call(
                SERVICE_SET_TEMPERATURE, {ATTR_TEMPERATURE: action.temperature}
            )

    def _shows_override(self, applied: ApplyOverride) -> bool | None:
        """Whether the climate still shows the override, None when unknown."""
        state = self.hass.states.get(self.climate_entity)
        if state is None or state.state in _INVALID_STATES:
            return None
        if state.state == "off":
            # Switched off by the user: leave it off.
            return False
        if applied.method == "preset":
            return state.attributes.get(ATTR_PRESET_MODE) == applied.preset
        target = _to_float(state.attributes.get(ATTR_TEMPERATURE))
        if target is None or applied.temperature is None:
            return None
        return abs(target - applied.temperature) <= 0.05

    async def _async_restore(self, action: Restore) -> None:
        try:
            outcome = await self._async_try_restore(action)
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning(
                "%s: failed to restore heating, will retry: %s", self.name, err
            )
            if action.failures == 0:
                await self._async_notify(
                    Notify("error", {"action": "Restore", "error": str(err)})
                )
            outcome = RestoreOutcome.FAILED
        self.logic.restore_outcome(dt_util.utcnow(), action, outcome)

    async def _async_try_restore(self, action: Restore) -> RestoreOutcome:
        if self.logic.pending_restore is not action:
            # A new episode took over, or an earlier attempt already finished.
            return RestoreOutcome.DONE
        shows_override = self._shows_override(action.applied)
        if shows_override is None:
            _LOGGER.debug("%s: climate unavailable, retrying restore", self.name)
            return RestoreOutcome.RETRY
        if not shows_override:
            _LOGGER.info(
                "%s: climate no longer shows the override, not restoring", self.name
            )
            return RestoreOutcome.DONE

        snapshot = action.snapshot
        state = self.hass.states.get(self.climate_entity)
        if (
            action.restore_schedule
            and snapshot.hvac_mode == "auto"
            and state is not None
            and state.state != "auto"
            and not action.schedule_requested
        ):
            _LOGGER.info("%s: resuming schedule", self.name)
            await self._async_call(SERVICE_SET_HVAC_MODE, {ATTR_HVAC_MODE: "auto"})
            return RestoreOutcome.SCHEDULE_REQUESTED

        _LOGGER.info("%s: restoring %s", self.name, snapshot)
        if action.applied.method == "preset" and snapshot.preset:
            await self._async_call(
                SERVICE_SET_PRESET_MODE, {ATTR_PRESET_MODE: snapshot.preset}
            )
        elif snapshot.target_temp is not None:
            await self._async_call(
                SERVICE_SET_TEMPERATURE, {ATTR_TEMPERATURE: snapshot.target_temp}
            )
        return RestoreOutcome.DONE

    async def _async_notify(self, action: Notify) -> None:
        self.hass.bus.async_fire(
            EVENT_WINDOW_OPEN_DETECTION,
            {
                "entry_id": self.entry.entry_id,
                "name": self.name,
                "climate_entity": self.climate_entity,
                "type": action.kind,
                **action.data,
            },
        )
        if not self.notify_service:
            return
        message = self._message(action)
        if message is None:
            return
        tag = f"window_open_detection_{self.entry.entry_id}"
        data: dict[str, Any] = {"tag": tag}
        if action.kind == "detected":
            data["actions"] = [
                {
                    "action": f"{NOTIFICATION_ACTION_CLOSED}_{self.entry.entry_id}",
                    "title": "Window closed",
                },
                {
                    "action": f"{NOTIFICATION_ACTION_FALSE}_{self.entry.entry_id}",
                    "title": "Not a window",
                },
            ]
        domain, _, service = self.notify_service.partition(".")
        if not service:
            domain, service = "notify", domain
        try:
            await self.hass.services.async_call(
                domain,
                service,
                {
                    "title": f"Window open detection: {self.name}",
                    "message": message,
                    "data": data,
                },
                blocking=False,
            )
        except (HomeAssistantError, vol.Invalid) as err:
            _LOGGER.warning("%s: notification failed: %s", self.name, err)

    def _message(self, action: Notify) -> str | None:
        d = action.data
        if action.kind == "detected":
            slope = d.get("slope")
            cause = (
                f"temperature falling {abs(slope):.1f} °C/h"
                if action.data.get("reason") == "fast" and slope is not None
                else "heating is not raising the temperature"
            )
            outcome = {
                "override": "Heating lowered until the window is closed.",
                "notify_only": "Heating unchanged (control disabled).",
                "locked_out": "Heating unchanged (control paused after repeated timeouts).",
            }.get(d.get("action", ""), "Heating unchanged.")
            return f"Possible open window: {cause}. {outcome}"
        if action.kind == "ended":
            if d.get("end_reason") == "timeout":
                return (
                    "No sign of the window closing after "
                    f"{d.get('minutes')} min. "
                    + ("Heating restored. " if d.get("restored") else "")
                    + "Please check the window."
                )
            if d.get("restored"):
                return "Window considered closed, heating restored."
            return None
        if action.kind == "heating_ineffective":
            return (
                f"Heating has not raised the temperature for {d.get('minutes')} min "
                "despite a high heat demand. Is a window open?"
            )
        if action.kind == "lockout":
            return "Repeated detections without the window closing. Automatic control paused."
        if action.kind == "error":
            return f"Failed to control heating: {d.get('error')}"
        return None
