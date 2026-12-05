"""Feedback buttons for Window Open Detection."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import WindowOpenDetectionConfigEntry
from .controller import ZoneController
from .entity import WindowOpenDetectionEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: WindowOpenDetectionConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the buttons."""
    controller = entry.runtime_data
    async_add_entities(
        [
            FeedbackButton(controller, "window_closed", closed=True),
            FeedbackButton(controller, "not_a_window", closed=False),
        ]
    )


class FeedbackButton(WindowOpenDetectionEntity, ButtonEntity):
    """Tell the integration that the window is closed, or was never open."""

    def __init__(self, controller: ZoneController, key: str, closed: bool) -> None:
        """Initialize the button."""
        super().__init__(controller, key)
        self._closed = closed

    async def async_press(self) -> None:
        """Handle the button press."""
        self.controller.async_feedback(self._closed)
