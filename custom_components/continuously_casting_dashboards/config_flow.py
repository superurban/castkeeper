"""Setup in the UI.

- Setup and options: the global settings. One config entry.
- "Add display" (a subentry per display): pick a display found on the network or
  enter its IP address, then its first dashboard.
- Reconfigure a display: its settings, or add, edit and remove dashboards.
"""

from __future__ import annotations

from collections.abc import Mapping
import ipaddress
import re
from typing import Any
from urllib.parse import urlparse

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowResult,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector
from homeassistant.helpers.network import NoURLAvailableError, get_url
import probatio as vol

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
    CONFIG_VERSION,
    DEFAULT_END_TIME,
    DEFAULT_IDLE_GRACE,
    DEFAULT_PAUSED_APP_TIMEOUT,
    DEFAULT_START_TIME,
    DOMAIN,
    SUBENTRY_DISPLAY,
)
from .discovery import FoundDisplay, async_probe, async_scan
from .schedule import format_time, parse_time

TITLE = "Castkeeper"
CONF_DISPLAY = "display"
CONF_NAME = "name"
CONF_ACTION = "action"
MANUAL = "manual"

_HOSTNAME = re.compile(
    r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)(\.[a-z0-9-]{1,63})*$", re.I
)

TIME = selector.TimeSelector()
TEXT = selector.TextSelector()
URL = selector.TextSelector(selector.TextSelectorConfig(type=selector.TextSelectorType.URL))


def _seconds(maximum: int, step: int) -> selector.NumberSelector:
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=0,
            max=maximum,
            step=step,
            unit_of_measurement="s",
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _list(options: list[selector.SelectOptionDict], key: str) -> selector.SelectSelector:
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options, mode=selector.SelectSelectorMode.LIST, translation_key=key
        )
    )


# --- global settings --------------------------------------------------------------


def _settings_schema(current: Mapping[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_START_TIME, default=current.get(CONF_START_TIME, DEFAULT_START_TIME)
            ): TIME,
            vol.Required(CONF_END_TIME, default=current.get(CONF_END_TIME, DEFAULT_END_TIME)): TIME,
            vol.Optional(
                CONF_SWITCH_ENTITY, description={"suggested_value": current.get(CONF_SWITCH_ENTITY)}
            ): selector.EntitySelector(),
            vol.Required(
                CONF_IDLE_GRACE, default=current.get(CONF_IDLE_GRACE, DEFAULT_IDLE_GRACE)
            ): _seconds(600, 5),
            vol.Required(
                CONF_PAUSED_APP_TIMEOUT,
                default=current.get(CONF_PAUSED_APP_TIMEOUT, DEFAULT_PAUSED_APP_TIMEOUT),
            ): _seconds(7200, 30),
        }
    )


def _clean_settings(user_input: Mapping[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {
        CONF_START_TIME: format_time(parse_time(user_input[CONF_START_TIME])),
        CONF_END_TIME: format_time(parse_time(user_input[CONF_END_TIME])),
        CONF_IDLE_GRACE: int(user_input[CONF_IDLE_GRACE]),
        CONF_PAUSED_APP_TIMEOUT: int(user_input[CONF_PAUSED_APP_TIMEOUT]),
    }
    if entity_id := user_input.get(CONF_SWITCH_ENTITY):
        options[CONF_SWITCH_ENTITY] = entity_id
    return options


class ContinuouslyCastingDashboardsConfigFlow(ConfigFlow, domain=DOMAIN):
    """Initial setup: the global settings."""

    VERSION = CONFIG_VERSION

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Change the global settings."""
        return SettingsOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Each display is a subentry."""
        return {SUBENTRY_DISPLAY: DisplayFlow}

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Global settings; displays are added afterwards."""
        if user_input is not None:
            return self.async_create_entry(
                title=TITLE, data={}, options=_clean_settings(user_input)
            )
        return self.async_show_form(step_id="user", data_schema=_settings_schema({}))


class SettingsOptionsFlow(OptionsFlow):
    """Change the global settings."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Global settings."""
        if user_input is not None:
            return self.async_create_entry(data=_clean_settings(user_input))
        return self.async_show_form(
            step_id="init", data_schema=_settings_schema(self.config_entry.options)
        )


# --- displays and dashboards ------------------------------------------------------


def _suggested_url(hass: HomeAssistant) -> str:
    try:
        base = get_url(hass, allow_external=False, allow_cloud=False, prefer_external=False)
    except NoURLAvailableError:
        return ""
    return f"{base.rstrip('/')}/lovelace/0"


def _dashboard_schema(hass: HomeAssistant, current: Mapping[str, Any]) -> vol.Schema:
    def suggested(key: str) -> dict[str, Any]:
        return {"suggested_value": current.get(key)}

    return vol.Schema(
        {
            vol.Required(CONF_URL, default=current.get(CONF_URL) or _suggested_url(hass)): URL,
            vol.Optional(CONF_START_TIME, description=suggested(CONF_START_TIME)): TIME,
            vol.Optional(CONF_END_TIME, description=suggested(CONF_END_TIME)): TIME,
            vol.Optional(CONF_VOLUME, description=suggested(CONF_VOLUME)): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=100, step=1, mode=selector.NumberSelectorMode.SLIDER
                )
            ),
        }
    )


def _clean_dashboard(user_input: Mapping[str, Any], errors: dict[str, str]) -> dict[str, Any]:
    url = str(user_input.get(CONF_URL, "")).strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        errors[CONF_URL] = "invalid_url"
    dashboard: dict[str, Any] = {CONF_URL: url}
    start, end = user_input.get(CONF_START_TIME), user_input.get(CONF_END_TIME)
    if bool(start) != bool(end):
        errors["base"] = "incomplete_window"
    elif start and end:
        dashboard[CONF_START_TIME] = format_time(parse_time(start))
        dashboard[CONF_END_TIME] = format_time(parse_time(end))
    if user_input.get(CONF_VOLUME) is not None:
        dashboard[CONF_VOLUME] = int(user_input[CONF_VOLUME])
    return dashboard


def _is_host(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return bool(_HOSTNAME.match(value))
    return True


class DisplayFlow(ConfigSubentryFlow):
    """Add a display, or change one."""

    def __init__(self) -> None:
        """Start a new flow."""
        self._found: dict[str, FoundDisplay] = {}
        self._display: FoundDisplay | None = None
        self._index: int | None = None  # dashboard being edited; None: a new one

    def _configured(self) -> set[str]:
        return {str(s.data.get(CONF_UUID)) for s in self._get_entry().subentries.values()}

    # --- add ------------------------------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Pick a display found on the network."""
        if user_input is not None:
            if user_input[CONF_DISPLAY] == MANUAL:
                return await self.async_step_manual()
            self._display = self._found[user_input[CONF_DISPLAY]]
            return await self.async_step_dashboard()

        configured = self._configured()
        self._found = {d.uuid: d for d in await async_scan(self.hass) if d.uuid not in configured}
        if not self._found:
            return await self.async_step_manual()
        options = [
            selector.SelectOptionDict(
                value=d.uuid, label=f"{d.name} ({d.host}{', ' + d.model if d.model else ''})"
            )
            for d in self._found.values()
        ]
        options.append(selector.SelectOptionDict(value=MANUAL, label=MANUAL))
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_DISPLAY): _list(options, CONF_DISPLAY)}),
        )

    async def async_step_manual(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """A display by IP address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            found = await async_probe(self.hass, str(user_input[CONF_HOST]).strip())
            if found is None:
                errors[CONF_HOST] = "cannot_connect"
            elif found.uuid in self._configured():
                errors[CONF_HOST] = "already_configured"
            else:
                self._display = found
                return await self.async_step_dashboard()
        return self.async_show_form(
            step_id="manual", data_schema=vol.Schema({vol.Required(CONF_HOST): TEXT}), errors=errors
        )

    async def async_step_dashboard(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """The display's first dashboard."""
        display = self._display
        assert display is not None
        errors: dict[str, str] = {}
        if user_input is not None:
            dashboard = _clean_dashboard(user_input, errors)
            if not errors:
                return self.async_create_entry(
                    title=display.name,
                    unique_id=display.uuid,
                    data={
                        CONF_UUID: display.uuid,
                        CONF_HOST: display.host,
                        CONF_MODEL: display.model,
                        CONF_DASHBOARDS: [dashboard],
                    },
                )
        return self.async_show_form(
            step_id="dashboard",
            data_schema=_dashboard_schema(self.hass, user_input or {}),
            errors=errors,
            description_placeholders={"name": display.name},
        )

    # --- change ---------------------------------------------------------------------

    def _dashboards(self) -> list[dict[str, Any]]:
        return list(self._get_reconfigure_subentry().data.get(CONF_DASHBOARDS, []))

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Choose what to change."""
        dashboards = self._dashboards()
        if user_input is not None:
            kind, _, index = user_input[CONF_ACTION].partition(":")
            if kind == "settings":
                return await self.async_step_settings()
            self._index = int(index) if index else None
            if kind != "delete":
                return await self.async_step_edit_dashboard()
            del dashboards[int(index)]  # only offered while there is more than one
            return self._save(dashboards=dashboards)

        def label(d: Mapping[str, Any]) -> str:
            window = f" ({d[CONF_START_TIME]}-{d[CONF_END_TIME]})" if CONF_START_TIME in d else ""
            return f"{d[CONF_URL]}{window}"

        options = [selector.SelectOptionDict(value="settings", label="settings")]
        options += [
            selector.SelectOptionDict(value=f"edit:{i}", label=label(d))
            for i, d in enumerate(dashboards)
        ]
        options.append(selector.SelectOptionDict(value="add", label="add"))
        if len(dashboards) > 1:
            options += [
                selector.SelectOptionDict(value=f"delete:{i}", label=label(d))
                for i, d in enumerate(dashboards)
            ]
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {vol.Required(CONF_ACTION, default="settings"): _list(options, "action")}
            ),
            description_placeholders={"name": self._get_reconfigure_subentry().title},
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Name, IP address and speaker groups."""
        subentry = self._get_reconfigure_subentry()
        errors: dict[str, str] = {}
        if user_input is not None:
            host = str(user_input.get(CONF_HOST) or "").strip()
            if host and not _is_host(host):
                errors[CONF_HOST] = "invalid_host"
            else:
                return self._save(
                    title=str(user_input[CONF_NAME]).strip() or subentry.title,
                    host=host or None,
                    speaker_groups=list(user_input.get(CONF_SPEAKER_GROUPS) or []),
                )
        current = subentry.data
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_NAME, default=subentry.title): TEXT,
                    vol.Optional(
                        CONF_HOST, description={"suggested_value": current.get(CONF_HOST)}
                    ): TEXT,
                    vol.Optional(
                        CONF_SPEAKER_GROUPS,
                        description={"suggested_value": current.get(CONF_SPEAKER_GROUPS, [])},
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="media_player", multiple=True)
                    ),
                }
            ),
            errors=errors,
        )

    async def async_step_edit_dashboard(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Add or edit one dashboard."""
        dashboards = self._dashboards()
        errors: dict[str, str] = {}
        if user_input is not None:
            dashboard = _clean_dashboard(user_input, errors)
            if not errors:
                if self._index is None:
                    dashboards.append(dashboard)
                else:
                    dashboards[self._index] = dashboard
                return self._save(dashboards=dashboards)
        current = user_input or (dashboards[self._index] if self._index is not None else {})
        return self.async_show_form(
            step_id="edit_dashboard",
            data_schema=_dashboard_schema(self.hass, current),
            errors=errors,
        )

    def _save(self, title: str | None = None, **changes: Any) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        data = {k: v for k, v in {**subentry.data, **changes}.items() if v is not None}
        return self.async_update_and_abort(
            self._get_entry(), subentry, data=data, title=title or subentry.title
        )
