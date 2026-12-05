"""Integration tests for Window Open Detection."""

from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant import config_entries
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import area_registry as ar, entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.window_open_detection.config_flow import (
    SETTINGS_SCHEMA,
    default_settings,
    suggest_entities,
)
from custom_components.window_open_detection.const import (
    CONF_CLIMATE_ENTITY,
    CONF_NOTIFY_SERVICE,
    CONF_OUTDOOR_ENTITY,
    CONF_VALVE_ENTITIES,
    DOMAIN,
    EVENT_WINDOW_OPEN_DETECTION,
)

CLIMATE = "climate.living_room"
OUTDOOR = "sensor.outdoor"
WINDOW = "binary_sensor.living_room_window_open"
CONTROL = "switch.living_room_control_heating"


class Room:
    """Simulated zone: a climate entity whose temperature we control."""

    def __init__(
        self,
        hass: HomeAssistant,
        freezer: FrozenDateTimeFactory,
        manual_mode: str = "auto",
    ) -> None:
        self.hass = hass
        self.freezer = freezer
        self.temperature = 20.0
        self.target = 20.5
        self.mode = "auto"
        self.available = True
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.publish()
        hass.states.async_set(OUTDOOR, "0.0")

        async def _handle(call: ServiceCall) -> None:
            self.calls.append((call.service, dict(call.data)))
            if call.service == "set_temperature":
                self.target = call.data["temperature"]
                # Plugwise stays in auto, other integrations switch to manual.
                self.mode = manual_mode
            else:
                self.mode = call.data["hvac_mode"]
            self.publish()

        for service in ("set_temperature", "set_hvac_mode"):
            hass.services.async_register("climate", service, _handle)

    def publish(self) -> None:
        if not self.available:
            self.hass.states.async_set(CLIMATE, "unavailable")
            return
        self.hass.states.async_set(
            CLIMATE,
            self.mode,
            {
                "current_temperature": round(self.temperature, 2),
                "temperature": self.target,
                "hvac_action": "heating",
                "preset_mode": "home",
            },
        )

    async def run(self, minutes: int, rate: float = 0.0) -> None:
        for _ in range(minutes):
            self.freezer.tick(60)
            self.temperature += rate
            self.publish()
            async_fire_time_changed(self.hass)
            await self.hass.async_block_till_done()


async def _setup(hass: HomeAssistant, **options: Any) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Living room",
        unique_id=CLIMATE,
        data={CONF_CLIMATE_ENTITY: CLIMATE},
        options={CONF_OUTDOOR_ENTITY: OUTDOOR, **default_settings(), **options},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_lowers_and_restores_setpoint(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    events = async_capture_events(hass, EVENT_WINDOW_OPEN_DETECTION)
    room = Room(hass, freezer)
    await _setup(hass)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": CONTROL}, blocking=True
    )

    await room.run(15)
    assert hass.states.get(WINDOW).state == "off"
    await room.run(15, rate=-0.1)

    assert hass.states.get(WINDOW).state == "on"
    assert room.calls == [
        ("set_temperature", {"entity_id": CLIMATE, "temperature": 12.0})
    ]
    assert events[0].data["type"] == "detected"
    assert events[0].data["action"] == "override"

    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.living_room_window_closed"},
        blocking=True,
    )
    await hass.async_block_till_done()

    # Plugwise stays in auto with a lowered setpoint: restore it directly.
    assert hass.states.get(WINDOW).state == "off"
    assert room.calls[1:] == [
        ("set_temperature", {"entity_id": CLIMATE, "temperature": 20.5})
    ]
    assert hass.states.get("sensor.living_room_status").state == "cooldown"


async def _detect_with_control(hass: HomeAssistant, room: Room) -> MockConfigEntry:
    entry = await _setup(hass)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": CONTROL}, blocking=True
    )
    await room.run(15)
    await room.run(15, rate=-0.1)
    assert room.calls == [
        ("set_temperature", {"entity_id": CLIMATE, "temperature": 12.0})
    ]
    return entry


async def _press_window_closed(hass: HomeAssistant) -> None:
    await hass.services.async_call(
        "button",
        "press",
        {"entity_id": "button.living_room_window_closed"},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_resumes_schedule_when_climate_left_auto(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    room = Room(hass, freezer, manual_mode="heat")
    await _detect_with_control(hass, room)

    await _press_window_closed(hass)
    assert room.calls[1:] == [
        ("set_hvac_mode", {"entity_id": CLIMATE, "hvac_mode": "auto"})
    ]

    # The schedule did not replace the lowered setpoint, so restore it.
    await room.run(2)
    assert room.calls[2:] == [
        ("set_temperature", {"entity_id": CLIMATE, "temperature": 20.5})
    ]


async def test_restore_is_retried_across_reload(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    room = Room(hass, freezer)
    entry = await _detect_with_control(hass, room)

    room.available = False
    room.publish()
    await _press_window_closed(hass)
    await room.run(3)
    assert len(room.calls) == 1

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    room.available = True
    await room.run(1)

    assert room.calls[1:] == [
        ("set_temperature", {"entity_id": CLIMATE, "temperature": 20.5})
    ]
    await room.run(5)
    assert len(room.calls) == 2


async def test_notify_only_with_mobile_feedback(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    notifications = async_mock_service(hass, "notify", "mobile_app_phone")
    events = async_capture_events(hass, EVENT_WINDOW_OPEN_DETECTION)
    room = Room(hass, freezer)
    entry = await _setup(hass, **{CONF_NOTIFY_SERVICE: "notify.mobile_app_phone"})

    await room.run(15)
    await room.run(15, rate=-0.1)

    assert hass.states.get(WINDOW).state == "on"
    assert room.calls == []
    actions = notifications[0].data["data"]["actions"]
    assert [a["action"] for a in actions] == [
        f"WOD_CLOSED_{entry.entry_id}",
        f"WOD_FALSE_{entry.entry_id}",
    ]

    hass.bus.async_fire(
        "mobile_app_notification_action", {"action": f"WOD_FALSE_{entry.entry_id}"}
    )
    await hass.async_block_till_done()

    assert hass.states.get(WINDOW).state == "off"
    feedback = [e.data for e in events if e.data["type"] == "feedback"]
    assert feedback[0]["label"] == "false_positive"


async def test_state_persists_across_reload(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    room = Room(hass, freezer)
    entry = await _setup(hass)
    await hass.services.async_call(
        "switch", "turn_on", {"entity_id": CONTROL}, blocking=True
    )
    await room.run(15)
    await room.run(15, rate=-0.1)
    assert hass.states.get(WINDOW).state == "on"

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get(WINDOW).state == "on"
    assert hass.states.get(CONTROL).state == "on"
    status = hass.states.get("sensor.living_room_status")
    assert status.state == "override"
    assert status.attributes["saved_temperature"] == 20.5


async def test_config_flow_suggests_plugwise_entities(hass: HomeAssistant) -> None:
    area = ar.async_get(hass).async_create("Living room")
    entities = er.async_get(hass)
    climate = entities.async_get_or_create(
        "climate", "plugwise", "zone", suggested_object_id="living_room"
    )
    valve = entities.async_get_or_create(
        "sensor", "plugwise", "tom", translation_key="valve_position"
    )
    other_valve = entities.async_get_or_create(
        "sensor", "plugwise", "tom2", translation_key="valve_position"
    )
    outdoor = entities.async_get_or_create(
        "sensor", "plugwise", "gw", translation_key="outdoor_temperature"
    )
    entities.async_update_entity(climate.entity_id, area_id=area.id)
    entities.async_update_entity(valve.entity_id, area_id=area.id)
    hass.states.async_set(climate.entity_id, "auto", {"friendly_name": "Living room"})

    suggestions = suggest_entities(hass, climate.entity_id)
    assert suggestions == {
        CONF_VALVE_ENTITIES: [valve.entity_id],
        CONF_OUTDOOR_ENTITY: outdoor.entity_id,
    }
    assert other_valve.entity_id not in suggestions[CONF_VALVE_ENTITIES]

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CLIMATE_ENTITY: climate.entity_id}
    )
    assert result["step_id"] == "entities"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_VALVE_ENTITIES: [valve.entity_id]}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Living room"
    assert result["options"][CONF_VALVE_ENTITIES] == [valve.entity_id]
    assert result["options"]["fast_min_rate"] == 2.0

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CLIMATE_ENTITY: climate.entity_id}
    )
    assert result["type"] is FlowResultType.ABORT


async def test_options_flow_flattens_sections(hass: HomeAssistant) -> None:
    hass.states.async_set(CLIMATE, "auto", {"current_temperature": 20})
    entry = await _setup(hass)

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["step_id"] == "init"
    settings = default_settings()
    sections = {
        name: {key: settings[key] for key in fields}
        for name, fields in SETTINGS_SCHEMA.items()
    }
    sections["override"]["override_temperature"] = 10.0
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_OUTDOOR_ENTITY: OUTDOOR, **sections}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["override_temperature"] == 10.0
    assert entry.options[CONF_OUTDOOR_ENTITY] == OUTDOOR
    assert "override" not in entry.options


async def test_restore_leaves_climate_switched_off(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    room = Room(hass, freezer, manual_mode="heat")
    await _detect_with_control(hass, room)

    room.mode = "off"
    room.publish()
    await _press_window_closed(hass)
    await room.run(5)
    assert len(room.calls) == 1
