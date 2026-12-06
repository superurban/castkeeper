"""Typed configuration, parsed once from the config entry."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import time
from typing import Any

from .const import (
    CONF_DASHBOARDS,
    CONF_END_TIME,
    CONF_HOST,
    CONF_IDLE_GRACE,
    CONF_MODEL,
    CONF_PAUSED_APP_TIMEOUT,
    CONF_SPEAKER_GROUPS,
    CONF_START_TIME,
    CONF_SWITCH_ENTITY,
    CONF_URL,
    CONF_UUID,
    CONF_VOLUME,
    DEFAULT_END_TIME,
    DEFAULT_IDLE_GRACE,
    DEFAULT_PAUSED_APP_TIMEOUT,
    DEFAULT_START_TIME,
)
from .schedule import parse_time


@dataclass(frozen=True, slots=True)
class Settings:
    """Settings shared by all displays (entry options)."""

    start: time
    end: time
    switch_entity: str | None
    idle_grace: float
    paused_app_timeout: float  # 0: never replace another app

    @classmethod
    def parse(cls, options: Mapping[str, Any]) -> Settings:
        """Parse entry options, filling in defaults."""
        return cls(
            start=parse_time(options.get(CONF_START_TIME) or DEFAULT_START_TIME),
            end=parse_time(options.get(CONF_END_TIME) or DEFAULT_END_TIME),
            switch_entity=options.get(CONF_SWITCH_ENTITY) or None,
            idle_grace=float(options.get(CONF_IDLE_GRACE, DEFAULT_IDLE_GRACE)),
            paused_app_timeout=float(
                options.get(CONF_PAUSED_APP_TIMEOUT, DEFAULT_PAUSED_APP_TIMEOUT)
            ),
        )


@dataclass(frozen=True, slots=True)
class Dashboard:
    """One dashboard and the time window in which it is shown."""

    url: str
    start: time
    end: time
    volume: int | None = None  # 0-100; None: leave the volume alone

    @classmethod
    def parse(cls, data: Mapping[str, Any], settings: Settings) -> Dashboard:
        """Parse one dashboard; without its own window it uses the global one."""
        start, end, volume = (
            data.get(CONF_START_TIME),
            data.get(CONF_END_TIME),
            data.get(CONF_VOLUME),
        )
        return cls(
            url=str(data[CONF_URL]).strip(),
            start=parse_time(start) if start else settings.start,
            end=parse_time(end) if end else settings.end,
            volume=None if volume is None else max(0, min(100, int(volume))),
        )


@dataclass(frozen=True, slots=True)
class DisplayConfig:
    """One display (a config subentry)."""

    subentry_id: str
    name: str
    uuid: str
    host: str | None  # polled directly, for networks where mDNS is unreliable
    model: str | None
    dashboards: tuple[Dashboard, ...]
    speaker_groups: tuple[str, ...]  # media_player entity ids

    @classmethod
    def parse(
        cls, subentry_id: str, title: str, data: Mapping[str, Any], settings: Settings
    ) -> DisplayConfig:
        """Parse a display subentry. Raises KeyError or ValueError on bad data."""
        return cls(
            subentry_id=subentry_id,
            name=title,
            uuid=str(data[CONF_UUID]),
            host=data.get(CONF_HOST) or None,
            model=data.get(CONF_MODEL) or None,
            dashboards=tuple(Dashboard.parse(d, settings) for d in data.get(CONF_DASHBOARDS, [])),
            speaker_groups=tuple(data.get(CONF_SPEAKER_GROUPS) or ()),
        )
