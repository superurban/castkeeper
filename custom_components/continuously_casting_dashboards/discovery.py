"""Finding Google Cast displays.

A :class:`Browser` watches mDNS on Home Assistant's shared zeroconf instance and
also polls configured IP addresses directly, which keeps displays working on
networks where mDNS is unreliable (VLANs, mesh Wi-Fi, IGMP snooping). Either way
the display ends up in ``devices`` under its UUID, and pychromecast keeps the
address up to date when it changes.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import TYPE_CHECKING
from uuid import UUID

from homeassistant.components import zeroconf as ha_zeroconf
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from pychromecast import dial
from pychromecast.const import CAST_TYPE_CHROMECAST
from pychromecast.discovery import AbstractCastListener, CastBrowser
from pychromecast.models import CastInfo

from .const import PROBE_TIMEOUT, SCAN_TIME

if TYPE_CHECKING:
    from zeroconf import Zeroconf

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class FoundDisplay:
    """A cast device found on the network or probed by IP."""

    uuid: str
    name: str
    host: str
    model: str | None


class _Listener(AbstractCastListener):
    """Forwards every change from the browser threads to one callback."""

    def __init__(self, on_change: Callable[[], None]) -> None:
        self._on_change = on_change

    def add_cast(self, uuid: UUID, service: str) -> None:
        self._on_change()

    def update_cast(self, uuid: UUID, service: str) -> None:
        self._on_change()

    def remove_cast(self, uuid: UUID, service: str, cast_info: CastInfo) -> None:
        self._on_change()


class Browser:
    """Cast discovery for one config entry. Notifies subscribers on the event loop."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._subscribers: list[Callable[[], None]] = []
        self._browser: CastBrowser | None = None

    @property
    def zeroconf(self) -> Zeroconf | None:
        """The zeroconf instance, needed to resolve mDNS services when connecting."""
        return self._browser.zc if self._browser else None

    async def async_start(self, hosts: list[str]) -> None:
        """Start browsing mDNS and polling `hosts`."""
        zconf = await ha_zeroconf.async_get_instance(self._hass)
        self._browser = CastBrowser(_Listener(self._changed), zconf, hosts)
        await self._hass.async_add_executor_job(self._browser.start_discovery)

    async def async_stop(self) -> None:
        """Stop the browser threads. Closing Home Assistant's zeroconf is a no-op."""
        browser, self._browser = self._browser, None
        if browser is not None:
            await self._hass.async_add_executor_job(browser.stop_discovery)

    def _changed(self) -> None:
        """Called on a browser thread."""
        self._hass.loop.call_soon_threadsafe(self._notify)

    @callback
    def _notify(self) -> None:
        for subscriber in list(self._subscribers):
            subscriber()

    @callback
    def async_subscribe(self, subscriber: Callable[[], None]) -> CALLBACK_TYPE:
        """Call `subscriber` whenever a device appears, changes or disappears."""
        self._subscribers.append(subscriber)
        return lambda: self._subscribers.remove(subscriber)

    def get(self, uuid: str) -> CastInfo | None:
        """The device with this UUID, if it has been found."""
        if self._browser is None:
            return None
        return self._browser.devices.get(UUID(uuid))

    def displays(self) -> list[FoundDisplay]:
        """Devices that can show a page. Speakers and speaker groups are left out."""
        if self._browser is None:
            return []
        return [
            FoundDisplay(
                str(info.uuid), info.friendly_name or info.host, info.host, info.model_name
            )
            for info in list(self._browser.devices.values())
            if info.cast_type in (None, CAST_TYPE_CHROMECAST)
        ]


async def async_scan(hass: HomeAssistant) -> list[FoundDisplay]:
    """Browse for a few seconds and return the displays found (for the config flow)."""
    browser = Browser(hass)
    await browser.async_start([])
    try:
        await asyncio.sleep(SCAN_TIME)
        found = browser.displays()
    finally:
        await browser.async_stop()
    return sorted(found, key=lambda d: d.name.casefold())


async def async_probe(hass: HomeAssistant, host: str) -> FoundDisplay | None:
    """Ask the device at `host` who it is. None if no cast display answers."""

    def _probe() -> FoundDisplay | None:
        info = dial.get_device_info(host, timeout=PROBE_TIMEOUT)
        if info is None or info.uuid is None:
            return None
        if info.cast_type not in (None, CAST_TYPE_CHROMECAST):
            return None  # a speaker or a speaker group
        return FoundDisplay(str(info.uuid), info.friendly_name or host, host, info.model_name)

    try:
        return await asyncio.wait_for(hass.async_add_executor_job(_probe), PROBE_TIMEOUT + 5)
    except Exception:  # any failure means "nothing answers"
        _LOGGER.debug("Probe of %s failed", host, exc_info=True)
        return None
