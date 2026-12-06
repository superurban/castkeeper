"""Constants for Castkeeper."""

from __future__ import annotations

from enum import StrEnum
from typing import Final

DOMAIN: Final = "continuously_casting_dashboards"

# Entries of older versions (the 2.x integration used 1-3, ccd-next 3.x used 4) are
# not migrated: Home Assistant refuses to load them and the integration is set up anew.
CONFIG_VERSION: Final = 5

SUBENTRY_DISPLAY: Final = "display"

# Global settings (entry.options)
CONF_START_TIME: Final = "start_time"
CONF_END_TIME: Final = "end_time"
CONF_SWITCH_ENTITY: Final = "switch_entity_id"
CONF_IDLE_GRACE: Final = "idle_grace"
CONF_PAUSED_APP_TIMEOUT: Final = "paused_app_timeout"

# Display settings (subentry.data); the display's name is the subentry title.
CONF_UUID: Final = "uuid"
CONF_HOST: Final = "host"
CONF_MODEL: Final = "model"
CONF_DASHBOARDS: Final = "dashboards"
CONF_SPEAKER_GROUPS: Final = "speaker_groups"

# Dashboard settings (items of subentry.data[CONF_DASHBOARDS])
CONF_URL: Final = "url"
CONF_VOLUME: Final = "volume"

DEFAULT_START_TIME: Final = "07:00"
DEFAULT_END_TIME: Final = "01:00"
DEFAULT_IDLE_GRACE: Final = 30  # seconds a display must be idle before we cast
DEFAULT_PAUSED_APP_TIMEOUT: Final = 300  # seconds; 0: never replace another app

SWITCH_ON_STATES: Final = frozenset({"on", "true", "home", "open"})
PLAYING_STATES: Final = frozenset({"playing", "buffering"})

# Timing (seconds)
CHECK_INTERVAL: Final = 30.0  # safety net next to push updates
DEBOUNCE: Final = 0.5  # collect bursts of changes into one decision
CAST_CONNECT_TIMEOUT: Final = 15.0
CAST_COMMAND_TIMEOUT: Final = 10.0
CAST_VERIFY_TIMEOUT: Final = 20.0
PROBE_TIMEOUT: Final = 5.0
SCAN_TIME: Final = 5.0
BACKOFF_INITIAL: Final = 15.0
BACKOFF_MAX: Final = 300.0


class DisplayState(StrEnum):
    """State of one display, shown by the status sensor."""

    SEARCHING = "searching"
    DISCONNECTED = "disconnected"
    DISABLED = "disabled"
    OUTSIDE_WINDOW = "outside_window"
    SPEAKER_GROUP_ACTIVE = "speaker_group_active"
    ASSISTANT_ACTIVE = "assistant_active"
    OTHER_APP = "other_app"
    WAITING_FOR_IDLE = "waiting_for_idle"
    CASTING = "casting"
    ACTIVE = "active"
    BACKOFF = "backoff"
