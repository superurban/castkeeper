""" "Cast now" button per display."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CcdConfigEntry
from .entity import DisplayEntity

RECAST = ButtonEntityDescription(key="recast", translation_key="recast")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CcdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one button per display."""
    for controller in entry.runtime_data.controllers:
        async_add_entities(
            [RecastButton(controller, RECAST)],
            config_subentry_id=controller.config.subentry_id,
        )


class RecastButton(DisplayEntity, ButtonEntity):
    """Reload the dashboard on the display (never interrupts other apps)."""

    async def async_press(self) -> None:
        """Cast the current dashboard again."""
        self.controller.reload()
