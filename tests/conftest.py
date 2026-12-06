"""Shared fixtures: fake network discovery and fake cast connections."""

from __future__ import annotations

from collections.abc import Callable, Generator
from dataclasses import replace
from typing import Any, ClassVar
from unittest.mock import patch
from uuid import UUID

from homeassistant.config_entries import ConfigSubentryData
from pychromecast.models import CastInfo, HostServiceInfo
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.continuously_casting_dashboards.chromecast import (
    DASHCAST_APP_ID,
    CastCommandError,
    CastSnapshot,
)
from custom_components.continuously_casting_dashboards.const import (
    CONF_DASHBOARDS,
    CONF_END_TIME,
    CONF_HOST,
    CONF_IDLE_GRACE,
    CONF_START_TIME,
    CONF_URL,
    CONF_UUID,
    CONF_VOLUME,
    CONFIG_VERSION,
    DOMAIN,
    SUBENTRY_DISPLAY,
)

UUID_KITCHEN = "11111111-1111-1111-1111-111111111111"
UUID_OFFICE = "22222222-2222-2222-2222-222222222222"
URL_DAY = "http://192.168.1.10:8123/lovelace/day"
URL_NIGHT = "http://192.168.1.10:8123/lovelace/night"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load the integration from custom_components."""


@pytest.fixture(autouse=True)
def _zeroconf(mock_async_zeroconf: Any) -> None:
    """Never touch the real network."""


def cast_info(uuid: str, name: str, host: str) -> CastInfo:
    """A discovered device."""
    return CastInfo(
        {HostServiceInfo(host, 8009)},
        UUID(uuid),
        "Google Nest Hub",
        name,
        host,
        8009,
        "cast",
        "Google",
    )


class FakeBrowser:
    """Stands in for discovery.Browser."""

    instances: ClassVar[list[FakeBrowser]] = []

    def __init__(self, _hass: Any = None) -> None:
        self.zeroconf = None
        self.infos: list[CastInfo] = []
        self.subscribers: list[Callable[[], None]] = []
        self.hosts: list[str] | None = None
        self.stopped = False
        FakeBrowser.instances.append(self)

    async def async_start(self, hosts: list[str]) -> None:
        self.hosts = hosts
        self.infos += FakeBrowser.found  # displays already on the network

    async def async_stop(self) -> None:
        self.stopped = True

    def async_subscribe(self, cb: Callable[[], None]) -> Callable[[], None]:
        self.subscribers.append(cb)
        return lambda: self.subscribers.remove(cb)

    def get(self, uuid: str) -> CastInfo | None:
        return next((i for i in self.infos if str(i.uuid) == uuid), None)

    def add(self, info: CastInfo) -> None:
        self.infos.append(info)
        for cb in list(self.subscribers):
            cb()

    found: ClassVar[list[CastInfo]] = []


class FakeConnection:
    """Stands in for CastConnection. Tests drive the receiver state with push()."""

    instances: ClassVar[list[FakeConnection]] = []

    def __init__(self, hass: Any, info: CastInfo, zconf: Any, on_change: Any) -> None:
        self.info = info
        self.on_change = on_change
        self.snapshot = CastSnapshot()
        self.calls: list[tuple[str, Any]] = []
        self.fail_load = False
        self.load_starts_dashcast = True
        FakeConnection.instances.append(self)

    async def async_start(self) -> None:
        self.calls.append(("start", None))

    async def async_stop(self) -> None:
        self.calls.append(("stop", None))

    async def async_load_url(self, url: str) -> None:
        self.calls.append(("load_url", url))
        if self.fail_load:
            raise CastCommandError("boom")
        if self.load_starts_dashcast:
            self.push(app_id=DASHCAST_APP_ID, app_name="DashCast")

    async def async_quit_dashcast(self) -> None:
        self.calls.append(("quit", None))
        if self.snapshot.app_id == DASHCAST_APP_ID:
            self.push(app_id=None, app_name=None)

    def launch_failed(self) -> bool:
        return False

    def load_sent(self) -> bool:
        return self.load_starts_dashcast

    async def async_set_volume(self, level: float) -> None:
        self.calls.append(("volume", round(level, 2)))
        self.push(volume=level)

    def push(self, **changes: Any) -> None:
        # Like the real connection: once connected, the receiver status follows.
        if changes.get("connected") and "status_known" not in changes:
            changes["status_known"] = True
        if changes.get("connected") is False:
            changes.setdefault("status_known", False)
        self.snapshot = replace(self.snapshot, **changes)
        self.on_change(self.snapshot)

    def names(self) -> list[str]:
        return [name for name, _ in self.calls]


@pytest.fixture
def browser() -> Generator[type[FakeBrowser]]:
    """Patch discovery: nothing is found unless a test adds it to FakeBrowser.found."""
    FakeBrowser.instances, FakeBrowser.found = [], []
    with patch("custom_components.continuously_casting_dashboards.Browser", FakeBrowser):
        yield FakeBrowser


@pytest.fixture
def connections() -> Generator[type[FakeConnection]]:
    """Patch the cast connection class."""
    FakeConnection.instances = []
    with patch(
        "custom_components.continuously_casting_dashboards.controller.CastConnection",
        FakeConnection,
    ):
        yield FakeConnection


def display_subentry(
    uuid: str = UUID_KITCHEN,
    name: str = "Kitchen",
    host: str | None = "192.168.1.50",
    dashboards: list[dict[str, Any]] | None = None,
    **extra: Any,
) -> ConfigSubentryData:
    """A display subentry."""
    return ConfigSubentryData(
        data={
            CONF_UUID: uuid,
            CONF_HOST: host,
            CONF_DASHBOARDS: dashboards
            if dashboards is not None
            else [{CONF_URL: URL_DAY, CONF_START_TIME: "00:00", CONF_END_TIME: "00:00"}],
            **extra,
        },
        subentry_type=SUBENTRY_DISPLAY,
        title=name,
        unique_id=uuid,
    )


def make_entry(
    subentries: list[ConfigSubentryData] | None = None, **options: Any
) -> MockConfigEntry:
    """A config entry; casts without the idle grace by default."""
    return MockConfigEntry(
        domain=DOMAIN,
        title="Castkeeper",
        version=CONFIG_VERSION,
        data={},
        options={CONF_IDLE_GRACE: 0, **options},
        subentries_data=subentries if subentries is not None else [display_subentry()],
    )


__all__ = ["CONF_VOLUME", "URL_NIGHT", "UUID_OFFICE"]
