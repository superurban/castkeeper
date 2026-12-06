"""Casting on/off switch per display. Remembers its state across restarts."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.const import STATE_OFF
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import CcdConfigEntry
from .entity import DisplayEntity

CASTING = SwitchEntityDescription(key="casting", translation_key="casting")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CcdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one switch per display."""
    for controller in entry.runtime_data.controllers:
        async_add_entities(
            [CastingSwitch(controller, CASTING)],
            config_subentry_id=controller.config.subentry_id,
        )


class CastingSwitch(DisplayEntity, SwitchEntity, RestoreEntity):
    """Off: the display is left alone and our dashboard is closed."""

    async def async_added_to_hass(self) -> None:
        """Restore the last state before the controller makes its first decision."""
        await super().async_added_to_hass()
        if (last := await self.async_get_last_state()) is not None and last.state == STATE_OFF:
            self.controller.set_enabled(False)

    @property
    def is_on(self) -> bool:
        """Casting enabled?"""
        return self.controller.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Enable casting."""
        self.controller.set_enabled(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disable casting and close the dashboard."""
        self.controller.set_enabled(False)
