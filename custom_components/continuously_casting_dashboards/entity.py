"""Base entity: one Home Assistant device per display."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity, EntityDescription

from .const import DOMAIN
from .controller import DisplayController


class DisplayEntity(Entity):
    """Entity bound to one DeviceController, updated by push."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, controller: DisplayController, description: EntityDescription) -> None:
        self.controller = controller
        self.entity_description = description
        cfg = controller.config
        self._attr_unique_id = f"{cfg.subentry_id}_{description.key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, cfg.subentry_id)},
            name=cfg.name,
            manufacturer="Google Cast",
            model=cfg.model,
        )

    async def async_added_to_hass(self) -> None:
        """Subscribe to controller updates."""
        self.async_on_remove(self.controller.async_add_listener(self.async_write_ha_state))
