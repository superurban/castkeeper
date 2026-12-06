"""Status sensor per display."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CcdConfigEntry
from .const import DisplayState
from .entity import DisplayEntity
from .schedule import format_time

STATUS = SensorEntityDescription(
    key="status",
    translation_key="status",
    device_class=SensorDeviceClass.ENUM,
    options=[state.value for state in DisplayState],
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CcdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one status sensor per display, grouped under the display's subentry."""
    for controller in entry.runtime_data.controllers:
        async_add_entities(
            [StatusSensor(controller, STATUS)],
            config_subentry_id=controller.config.subentry_id,
        )


class StatusSensor(DisplayEntity, SensorEntity):
    """What the display is doing right now."""

    @property
    def native_value(self) -> str:
        """Current state."""
        return self.controller.state.value

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Details for dashboards and automations."""
        c = self.controller
        dashboard = c.dashboard
        return {
            "dashboard_url": dashboard.url if dashboard else None,
            "window": (
                f"{format_time(dashboard.start)}-{format_time(dashboard.end)}"
                if dashboard
                else None
            ),
            "app": c.snapshot.app_name,
            "last_cast": c.last_cast.isoformat() if c.last_cast else None,
            "last_error": c.last_error,
        }
