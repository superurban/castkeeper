"""Connectivity sensor per display."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.components.binary_sensor.const import BinarySensorDeviceClass
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import CcdConfigEntry
from .entity import DisplayEntity

CONNECTED = BinarySensorEntityDescription(
    key="connected",
    device_class=BinarySensorDeviceClass.CONNECTIVITY,
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: CcdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one connectivity sensor per display."""
    for controller in entry.runtime_data.controllers:
        async_add_entities(
            [ConnectedSensor(controller, CONNECTED)],
            config_subentry_id=controller.config.subentry_id,
        )


class ConnectedSensor(DisplayEntity, BinarySensorEntity):
    """Whether the cast connection is up."""

    @property
    def is_on(self) -> bool:
        """Connected?"""
        return self.controller.snapshot.connected
