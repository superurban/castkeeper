"""Castkeeper: keep Home Assistant dashboards on Google Cast displays."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

from .config import DisplayConfig, Settings
from .const import DOMAIN, SUBENTRY_DISPLAY
from .controller import DisplayController
from .discovery import Browser

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.BUTTON, Platform.SENSOR, Platform.SWITCH]


@dataclass(slots=True)
class RuntimeData:
    """Everything the config entry owns while it is loaded."""

    browser: Browser
    controllers: list[DisplayController]


type CcdConfigEntry = ConfigEntry[RuntimeData]


async def async_setup_entry(hass: HomeAssistant, entry: CcdConfigEntry) -> bool:
    """Start one controller per display."""
    settings = Settings.parse(entry.options)
    displays: list[DisplayConfig] = []
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_DISPLAY:
            continue
        try:
            displays.append(
                DisplayConfig.parse(subentry.subentry_id, subentry.title, subentry.data, settings)
            )
        except (KeyError, ValueError) as err:
            _LOGGER.error("Display %s has an invalid configuration: %s", subentry.title, err)  # noqa: TRY400

    browser = Browser(hass)
    await browser.async_start([d.host for d in displays if d.host])
    controllers = [DisplayController(hass, d, settings, browser) for d in displays]
    entry.runtime_data = RuntimeData(browser, controllers)
    try:
        # The switches restore their state here, before the first decision.
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await browser.async_stop()
        raise
    for controller in controllers:
        controller.start()

    entry.async_on_unload(entry.add_update_listener(_async_reload))
    _remove_deleted_displays(hass, entry)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: CcdConfigEntry) -> bool:
    """Stop all displays. The dashboards stay on screen."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    runtime = entry.runtime_data
    await asyncio.gather(*(c.async_stop() for c in runtime.controllers))
    await runtime.browser.async_stop()
    return True


async def _async_reload(hass: HomeAssistant, entry: CcdConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


def _remove_deleted_displays(hass: HomeAssistant, entry: CcdConfigEntry) -> None:
    registry = dr.async_get(hass)
    known = {(DOMAIN, subentry_id) for subentry_id in entry.subentries}
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        if not device.identifiers & known:
            registry.async_remove_device(device.id)
