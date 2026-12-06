"""Diagnostics download: configuration, connection state and recent events per display."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any
from urllib.parse import urlparse

from homeassistant.core import HomeAssistant

from . import CcdConfigEntry


def _redact(url: str) -> str:
    """Keep scheme, host and path; drop the query string, it may hold a token."""
    parsed = urlparse(url)
    return parsed._replace(query="**REDACTED**" if parsed.query else "").geturl()


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: CcdConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the config entry."""
    return {
        "options": dict(entry.options),
        "displays": [
            {
                "name": c.config.name,
                "uuid": c.config.uuid,
                "host": c.config.host,
                "model": c.config.model,
                "dashboards": [
                    {
                        "url": _redact(d.url),
                        "start": d.start.isoformat(),
                        "end": d.end.isoformat(),
                        "volume": d.volume,
                    }
                    for d in c.config.dashboards
                ],
                "speaker_groups": list(c.config.speaker_groups),
                "state": c.state,
                "enabled": c.enabled,
                "snapshot": asdict(c.snapshot),
                "last_error": c.last_error,
                "history": list(c.history),
            }
            for c in entry.runtime_data.controllers
        ],
    }
