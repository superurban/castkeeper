"""Setup, options and display flows."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.continuously_casting_dashboards.const import DOMAIN
from custom_components.continuously_casting_dashboards.discovery import FoundDisplay

from .conftest import URL_DAY, URL_NIGHT, UUID_KITCHEN, UUID_OFFICE, display_subentry, make_entry

KITCHEN = FoundDisplay(UUID_KITCHEN, "Kitchen", "192.168.1.50", "Google Nest Hub")
OFFICE = FoundDisplay(UUID_OFFICE, "Office", "192.168.1.51", None)
FLOW = "custom_components.continuously_casting_dashboards.config_flow"


@pytest.fixture(autouse=True)
def _no_setup() -> Generator[None]:
    """Flows only; setting up the entry is tested elsewhere."""
    with patch(
        "custom_components.continuously_casting_dashboards.async_setup_entry", return_value=True
    ):
        yield


@pytest.fixture
def scan() -> Generator[AsyncMock]:
    with patch(f"{FLOW}.async_scan", AsyncMock(return_value=[KITCHEN, OFFICE])) as mock:
        yield mock


async def test_setup_creates_entry_with_settings(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            "start_time": "06:30:00",
            "end_time": "23:00:00",
            "switch_entity_id": "input_boolean.dashboards",
            "idle_grace": 20,
            "paused_app_timeout": 600,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.options == {
        "start_time": "06:30",
        "end_time": "23:00",
        "switch_entity_id": "input_boolean.dashboards",
        "idle_grace": 20,
        "paused_app_timeout": 600,
    }
    assert not entry.subentries  # displays are added afterwards

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["reason"] == "single_instance_allowed"


async def test_options_can_remove_switch_entity(hass: HomeAssistant) -> None:
    entry = make_entry(switch_entity_id="input_boolean.dashboards")
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"start_time": "07:00", "end_time": "01:00", "idle_grace": 0, "paused_app_timeout": 0},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "switch_entity_id" not in entry.options


async def _add(hass: HomeAssistant, entry: MockConfigEntry) -> dict[str, Any]:
    return await hass.config_entries.subentries.async_init(
        (entry.entry_id, "display"), context={"source": SOURCE_USER}
    )


async def test_add_discovered_display(hass: HomeAssistant, scan: AsyncMock) -> None:
    entry = make_entry()  # the kitchen is already set up
    entry.add_to_hass(hass)
    result = await _add(hass, entry)
    options = result["data_schema"].schema["display"].config["options"]
    assert [o["value"] for o in options] == [UUID_OFFICE, "manual"]

    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"display": UUID_OFFICE}
    )
    assert result["step_id"] == "dashboard"
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"url": "homeassistant.local", "start_time": "18:00:00"}
    )
    assert result["errors"] == {"url": "invalid_url", "base": "incomplete_window"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"url": URL_NIGHT, "volume": 30}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    office = next(s for s in entry.subentries.values() if s.title == "Office")
    assert office.unique_id == UUID_OFFICE
    assert office.data == {
        "uuid": UUID_OFFICE,
        "host": "192.168.1.51",
        "model": None,
        "dashboards": [{"url": URL_NIGHT, "volume": 30}],
    }


async def test_add_display_by_ip(hass: HomeAssistant) -> None:
    entry = make_entry([])
    entry.add_to_hass(hass)
    with patch(f"{FLOW}.async_scan", AsyncMock(return_value=[])):
        result = await _add(hass, entry)
    assert result["step_id"] == "manual"  # nothing found: straight to the IP address

    with patch(f"{FLOW}.async_probe", AsyncMock(return_value=None)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"host": "192.168.1.99"}
        )
    assert result["errors"] == {"host": "cannot_connect"}

    with patch(f"{FLOW}.async_probe", AsyncMock(return_value=KITCHEN)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"host": "192.168.1.50"}
        )
    assert result["step_id"] == "dashboard"


async def test_add_display_manual_choice_and_already_configured(
    hass: HomeAssistant, scan: AsyncMock
) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await _add(hass, entry)
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"display": "manual"}
    )
    assert result["step_id"] == "manual"
    with patch(f"{FLOW}.async_probe", AsyncMock(return_value=KITCHEN)):
        result = await hass.config_entries.subentries.async_configure(
            result["flow_id"], {"host": "192.168.1.50"}
        )
    assert result["errors"] == {"host": "already_configured"}


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry, action: str) -> Any:
    result = await entry.start_subentry_reconfigure_flow(hass, next(iter(entry.subentries)))
    assert result["step_id"] == "reconfigure"
    return await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"action": action}
    )


async def test_reconfigure_dashboards(hass: HomeAssistant) -> None:
    entry = make_entry([display_subentry(dashboards=[{"url": URL_DAY}])])
    entry.add_to_hass(hass)

    result = await entry.start_subentry_reconfigure_flow(hass, next(iter(entry.subentries)))
    options = result["data_schema"].schema["action"].config["options"]
    assert [o["value"] for o in options] == ["settings", "edit:0", "add"]  # the last one stays
    hass.config_entries.subentries.async_abort(result["flow_id"])

    result = await _reconfigure(hass, entry, "add")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"url": URL_NIGHT, "start_time": "18:00:00", "end_time": "23:00:00"}
    )
    assert result["reason"] == "reconfigure_successful"
    sub = next(iter(entry.subentries.values()))
    assert sub.data["dashboards"][1] == {
        "url": URL_NIGHT,
        "start_time": "18:00",
        "end_time": "23:00",
    }

    result = await _reconfigure(hass, entry, "edit:0")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"url": URL_DAY + "?kiosk", "volume": 10}
    )
    sub = next(iter(entry.subentries.values()))
    assert sub.data["dashboards"][0] == {"url": URL_DAY + "?kiosk", "volume": 10}

    result = await _reconfigure(hass, entry, "delete:0")
    sub = next(iter(entry.subentries.values()))
    assert [d["url"] for d in sub.data["dashboards"]] == [URL_NIGHT]


async def test_reconfigure_settings(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    result = await _reconfigure(hass, entry, "settings")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Küche", "host": "not a host!"}
    )
    assert result["errors"] == {"host": "invalid_host"}
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"],
        {"name": "Küche", "host": "nesthub.lan", "speaker_groups": ["media_player.house"]},
    )
    assert result["reason"] == "reconfigure_successful"
    sub = next(iter(entry.subentries.values()))
    assert sub.title == "Küche"
    assert sub.data["host"] == "nesthub.lan"
    assert sub.data["speaker_groups"] == ["media_player.house"]

    result = await _reconfigure(hass, entry, "settings")
    result = await hass.config_entries.subentries.async_configure(
        result["flow_id"], {"name": "Küche"}
    )
    assert "host" not in next(iter(entry.subentries.values())).data  # cleared
