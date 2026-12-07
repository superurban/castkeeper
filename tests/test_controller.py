"""The display controller, driven through a fake browser and a fake cast connection."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    mock_restore_cache,
)

from custom_components.continuously_casting_dashboards.chromecast import (
    DASHCAST_APP_ID,
    CastCommandError,
)
from custom_components.continuously_casting_dashboards.const import DOMAIN, DisplayState
from custom_components.continuously_casting_dashboards.controller import DisplayController
from custom_components.continuously_casting_dashboards.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import (
    URL_DAY,
    URL_NIGHT,
    UUID_KITCHEN,
    UUID_OFFICE,
    FakeBrowser,
    FakeConnection,
    cast_info,
    display_subentry,
    make_entry,
)

YOUTUBE = "233637DE"
MONOTONIC = "custom_components.continuously_casting_dashboards.controller._monotonic"


async def settle(hass: HomeAssistant, seconds: float = 1) -> None:
    """Let debounced steps and casts run."""
    for _ in range(3):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done()


async def setup(
    hass: HomeAssistant, entry: MockConfigEntry | None = None
) -> tuple[MockConfigEntry, DisplayController]:
    entry = entry or make_entry()
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry, entry.runtime_data.controllers[0]


def status(hass: HomeAssistant) -> str:
    return hass.states.get("sensor.kitchen_status").state


@pytest.fixture
def kitchen(browser: type[FakeBrowser]) -> type[FakeBrowser]:
    """The kitchen display is on the network."""
    browser.found.append(cast_info(UUID_KITCHEN, "Kitchen", "192.168.1.50"))
    return browser


async def connected(
    hass: HomeAssistant, connections: type[FakeConnection], **state: object
) -> FakeConnection:
    await settle(hass)
    conn = connections.instances[0]
    conn.push(connected=True, **state)
    await settle(hass)
    return conn


async def press(hass: HomeAssistant, domain: str, service: str, entity_id: str) -> None:
    await hass.services.async_call(domain, service, {"entity_id": entity_id}, blocking=True)
    await settle(hass)


async def test_casts_when_idle(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    entry, _ = await setup(hass)
    assert kitchen.instances[0].hosts == ["192.168.1.50"]  # configured IPs are polled
    await settle(hass)
    assert status(hass) == DisplayState.DISCONNECTED

    conn = await connected(hass, connections, volume=0.3)
    assert ("load_url", URL_DAY) in conn.calls
    # Muted while DashCast starts, previous volume restored afterwards.
    assert conn.calls[conn.names().index("load_url") - 1] == ("volume", 0.0)
    assert conn.calls[-1] == ("volume", 0.3)
    assert status(hass) == DisplayState.ACTIVE
    attrs = hass.states.get("sensor.kitchen_status").attributes
    assert attrs["dashboard_url"] == URL_DAY
    assert attrs["window"] == "00:00-00:00"
    assert attrs["last_cast"] is not None
    assert hass.states.get("binary_sensor.kitchen_connectivity").state == STATE_ON

    # Showing: later checks do nothing.
    calls = len(conn.calls)
    await settle(hass, 60)
    assert len(conn.calls) == calls

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert ("stop", None) in conn.calls
    assert kitchen.instances[0].stopped


async def test_dashboard_volume_is_applied(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(
        hass,
        make_entry(
            [
                display_subentry(
                    dashboards=[
                        {"url": URL_DAY, "volume": 40, "start_time": "00:00", "end_time": "00:00"}
                    ]
                )
            ]
        ),
    )
    conn = await connected(hass, connections, volume=0.3)
    assert conn.calls[-1] == ("volume", 0.4)


async def test_never_interrupts_other_apps_and_resumes_after(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    conn = await connected(hass, connections, app_id=YOUTUBE, app_name="YouTube")
    await settle(hass, 60)
    assert "load_url" not in conn.names()
    assert status(hass) == DisplayState.OTHER_APP

    # "Cast now" does not interrupt it either.
    await press(hass, "button", "press", "button.kitchen_cast_now")
    assert "load_url" not in conn.names()

    conn.push(app_id=None, app_name=None)
    await settle(hass)
    assert "load_url" in conn.names()
    assert status(hass) == DisplayState.ACTIVE


async def test_replaces_app_paused_longer_than_timeout(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass, make_entry(paused_app_timeout=300))
    with patch(MONOTONIC, return_value=1000.0) as mono:
        conn = await connected(
            hass, connections, app_id=YOUTUBE, app_name="YouTube", media_player_state="PLAYING"
        )
        conn.push(media_player_state="PAUSED")
        mono.return_value = 1200.0
        await settle(hass, 30)
        assert status(hass) == DisplayState.OTHER_APP  # paused, but not long enough

        conn.push(media_player_state="PLAYING")  # resumed: the clock starts over
        conn.push(media_player_state="PAUSED")
        mono.return_value = 1450.0
        await settle(hass, 30)
        assert "load_url" not in conn.names()

        mono.return_value = 1501.0
        await settle(hass, 30)
    assert "load_url" in conn.names()


async def test_replaces_app_stuck_buffering(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    # YouTube Music stays in BUFFERING after its queue ends.
    await setup(hass, make_entry(paused_app_timeout=30))
    with patch(MONOTONIC, return_value=1000.0) as mono:
        conn = await connected(hass, connections, app_id=YOUTUBE, media_player_state="PLAYING")
        conn.push(media_player_state="BUFFERING")
        mono.return_value = 1020.0
        await settle(hass, 10)
        assert "load_url" not in conn.names()  # short buffering is left alone

        mono.return_value = 1031.0
        await settle(hass, 30)
    assert "load_url" in conn.names()


async def test_paused_app_is_kept_when_timeout_is_zero(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass, make_entry(paused_app_timeout=0))
    with patch(MONOTONIC, return_value=1000.0) as mono:
        conn = await connected(hass, connections, app_id=YOUTUBE, media_player_state="PAUSED")
        mono.return_value = 100_000.0
        await settle(hass, 30)
    assert "load_url" not in conn.names()
    assert status(hass) == DisplayState.OTHER_APP


async def test_waits_for_idle_grace(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass, make_entry(idle_grace=30))
    with patch(MONOTONIC, return_value=1000.0) as mono:
        conn = await connected(hass, connections)
        assert status(hass) == DisplayState.WAITING_FOR_IDLE
        mono.return_value = 1031.0
        await settle(hass, 30)
    assert "load_url" in conn.names()


async def fire_once(hass: HomeAssistant, seconds: float) -> None:
    """Move the clock once, by less than the 30 s safety check."""
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
    await hass.async_block_till_done()


async def test_casts_as_soon_as_idle_grace_ends(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    """Not only at the next 30 s check: a timer wakes the controller when the grace ends."""
    await setup(hass, make_entry(idle_grace=10))
    with patch(MONOTONIC, return_value=1000.0) as mono:
        await settle(hass)
        conn = connections.instances[0]
        conn.push(connected=True)
        await fire_once(hass, 1)
        assert status(hass) == DisplayState.WAITING_FOR_IDLE
        mono.return_value = 1011.0
        await fire_once(hass, 11)
        await fire_once(hass, 12)
    assert "load_url" in conn.names()


async def test_retries_as_soon_as_backoff_ends(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    with patch(MONOTONIC, return_value=1000.0) as mono:
        await settle(hass)
        conn = connections.instances[0]
        conn.fail_load = True
        conn.push(connected=True)
        await fire_once(hass, 1)
        assert status(hass) == DisplayState.BACKOFF
        conn.fail_load = False
        mono.return_value = 1016.0
        await fire_once(hass, 16)
        await fire_once(hass, 17)
    assert conn.names().count("load_url") == 2
    assert status(hass) == DisplayState.ACTIVE


async def test_dashcast_without_page_is_not_success(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    """DashCast runs, but the page never went out: that is a failed cast, not ACTIVE."""
    await setup(hass)
    await settle(hass)
    conn = connections.instances[0]
    conn.load_sent = lambda: False  # type: ignore[method-assign]
    with patch(
        "custom_components.continuously_casting_dashboards.controller.CAST_VERIFY_TIMEOUT", 0.2
    ):
        conn.push(connected=True)
        await settle(hass)
    assert status(hass) == DisplayState.BACKOFF
    assert (
        "did not accept the page"
        in hass.states.get("sensor.kitchen_status").attributes["last_error"]
    )


async def test_switch_off_closes_dashboard_and_on_resumes_immediately(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass, make_entry(idle_grace=300))
    conn = await connected(hass, connections, app_id=DASHCAST_APP_ID)
    assert status(hass) == DisplayState.ACTIVE

    await press(hass, "switch", "turn_off", "switch.kitchen_casting")
    assert "quit" in conn.names()
    assert status(hass) == DisplayState.DISABLED

    await press(hass, "switch", "turn_on", "switch.kitchen_casting")
    # Despite a 300 s grace period: we closed it ourselves, so it comes back at once.
    assert conn.names().count("load_url") == 2
    assert status(hass) == DisplayState.ACTIVE


async def test_switch_entity(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    hass.states.async_set("person.anna", "not_home")
    await setup(hass, make_entry(switch_entity_id="person.anna"))
    conn = await connected(hass, connections)
    assert status(hass) == DisplayState.DISABLED

    hass.states.async_set("person.anna", "home")
    await settle(hass)
    assert "load_url" in conn.names()

    # Unavailable keeps the last answer instead of flapping.
    hass.states.async_set("person.anna", "unavailable")
    await settle(hass)
    assert "quit" not in conn.names()
    assert status(hass) == DisplayState.ACTIVE


async def test_unknown_page_is_cast_again(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    """DashCast already running at start (restart, reload): show the configured page."""
    await setup(hass)
    conn = await connected(hass, connections, app_id=DASHCAST_APP_ID)
    assert conn.names().count("load_url") == 1
    await settle(hass, 60)
    assert conn.names().count("load_url") == 1  # once, not again and again


async def test_cast_now_reloads_the_showing_dashboard(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    conn = await connected(hass, connections)
    await press(hass, "button", "press", "button.kitchen_cast_now")
    assert conn.names().count("load_url") == 2


async def test_assistant_closes_dashboard(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    conn = await connected(hass, connections)
    conn.push(status_text="Timer")
    await settle(hass)
    assert "quit" in conn.names()
    assert status(hass) == DisplayState.ASSISTANT_ACTIVE


async def test_speaker_group_playing_blocks(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    hass.states.async_set("media_player.house", "playing")
    await setup(hass, make_entry([display_subentry(speaker_groups=["media_player.house"])]))
    conn = await connected(hass, connections)
    assert status(hass) == DisplayState.SPEAKER_GROUP_ACTIVE
    assert "load_url" not in conn.names()

    hass.states.async_set("media_player.house", "idle")
    await settle(hass)
    assert "load_url" in conn.names()


async def test_time_windows_switch_dashboards_and_stop(
    hass: HomeAssistant,
    kitchen: type[FakeBrowser],
    connections: type[FakeConnection],
    freezer: FrozenDateTimeFactory,
) -> None:
    await hass.config.async_set_time_zone("UTC")
    freezer.move_to("2026-12-06 17:59:30+00:00")
    dashboards = [
        {"url": URL_DAY, "start_time": "07:00", "end_time": "18:00"},
        {"url": URL_NIGHT, "start_time": "18:00", "end_time": "22:00"},
    ]
    await setup(hass, make_entry([display_subentry(dashboards=dashboards)]))
    conn = await connected(hass, connections)
    assert conn.calls.count(("load_url", URL_DAY)) == 1

    freezer.move_to("2026-12-06 18:00:01+00:00")
    await settle(hass)
    assert ("load_url", URL_NIGHT) in conn.calls

    freezer.move_to("2026-12-06 22:01:01+00:00")
    await settle(hass)
    assert "quit" in conn.names()
    assert status(hass) == DisplayState.OUTSIDE_WINDOW


async def test_failed_cast_backs_off(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    await settle(hass)
    conn = connections.instances[0]
    conn.fail_load = True
    conn.push(connected=True)
    await settle(hass)
    assert conn.names().count("load_url") == 1
    assert status(hass) == DisplayState.BACKOFF
    assert hass.states.get("sensor.kitchen_status").attributes["last_error"] == "cast: boom"

    await settle(hass, 5)  # still backing off
    assert conn.names().count("load_url") == 1

    conn.fail_load = False
    await press(hass, "button", "press", "button.kitchen_cast_now")
    assert status(hass) == DisplayState.ACTIVE


async def test_cast_that_never_starts_dashcast_fails(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    await settle(hass)
    conn = connections.instances[0]
    conn.load_starts_dashcast = False
    with patch(
        "custom_components.continuously_casting_dashboards.controller.CAST_VERIFY_TIMEOUT", 0.2
    ):
        conn.push(connected=True)
        await settle(hass)
    assert status(hass) == DisplayState.BACKOFF


async def test_searches_until_the_display_is_found(
    hass: HomeAssistant, browser: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    await settle(hass)
    assert status(hass) == DisplayState.SEARCHING
    assert not connections.instances

    browser.instances[0].add(cast_info(UUID_KITCHEN, "Kitchen", "192.168.1.77"))
    await settle(hass)
    assert connections.instances[0].info.host == "192.168.1.77"
    assert status(hass) == DisplayState.DISCONNECTED  # until the connection is up


async def test_failed_connection_start_is_retried(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    with patch.object(FakeConnection, "async_start", side_effect=OSError("no thread")):
        await setup(hass)
        await settle(hass)
    assert status(hass) == DisplayState.SEARCHING
    await settle(hass, 31)
    assert connections.instances[-1].names() == ["start"]


async def test_no_action_before_receiver_status(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    """Right after a reconnect the running app is unknown: never cast blindly."""
    await setup(hass)
    await settle(hass)
    conn = connections.instances[0]
    conn.push(connected=True, status_known=False)
    await settle(hass, 60)
    assert "load_url" not in conn.names()
    conn.push(status_known=True, app_id=YOUTUBE)
    await settle(hass)
    assert "load_url" not in conn.names()


async def test_mute_is_undone_after_interrupted_launch(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    await setup(hass)
    await settle(hass)
    conn = connections.instances[0]

    async def drop(url: str) -> None:
        conn.calls.append(("load_url", url))
        conn.push(connected=False)
        raise CastCommandError("lost")

    conn.async_load_url = drop  # type: ignore[method-assign]
    conn.push(connected=True, volume=0.6)
    await settle(hass)
    assert conn.snapshot.volume == 0.0  # muted, then the connection dropped

    conn.push(connected=True)  # back: the old volume is restored first
    await settle(hass)
    assert ("volume", 0.6) in conn.calls


async def test_switch_state_survives_restart(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    mock_restore_cache(hass, [State("switch.kitchen_casting", STATE_OFF)])
    await setup(hass)
    conn = await connected(hass, connections)
    assert status(hass) == DisplayState.DISABLED
    assert "load_url" not in conn.names()


async def test_reload_on_change_and_removed_display(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    entry, controller = await setup(hass)
    await settle(hass)
    hass.config_entries.async_update_entry(entry, options={**entry.options, "end_time": "02:00"})
    await hass.async_block_till_done()
    assert len(kitchen.instances) == 2  # reloaded
    assert ("stop", None) in connections.instances[0].calls

    registry = dr.async_get(hass)
    assert len(dr.async_entries_for_config_entry(registry, entry.entry_id)) == 1
    hass.config_entries.async_remove_subentry(entry, controller.config.subentry_id)
    await hass.async_block_till_done()
    assert not dr.async_entries_for_config_entry(registry, entry.entry_id)
    assert not entry.runtime_data.controllers


async def test_invalid_display_is_skipped(
    hass: HomeAssistant, browser: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    bad = {"url": URL_DAY, "start_time": "25:00", "end_time": "26:00"}
    entry, _ = await setup(
        hass, make_entry([display_subentry(dashboards=[bad]), display_subentry(uuid=UUID_OFFICE)])
    )
    assert [c.config.uuid for c in entry.runtime_data.controllers] == [UUID_OFFICE]


async def test_old_entries_are_not_loaded(hass: HomeAssistant, browser: type[FakeBrowser]) -> None:
    entry = MockConfigEntry(domain=DOMAIN, version=4, data={}, options={})
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.MIGRATION_ERROR


async def test_diagnostics_redacts_query(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    entry = make_entry(
        [
            display_subentry(
                dashboards=[
                    {"url": URL_DAY + "?token=secret", "start_time": "00:00", "end_time": "00:00"}
                ]
            )
        ]
    )
    entry, _ = await setup(hass, entry)
    await connected(hass, connections)
    diag = await async_get_config_entry_diagnostics(hass, entry)
    (display,) = diag["displays"]
    assert display["dashboards"][0]["url"] == URL_DAY + "?**REDACTED**"
    assert display["uuid"] == UUID_KITCHEN
    assert display["history"]
    assert "secret" not in str({k: v for k, v in display.items() if k != "history"})


async def test_stopping_mid_cast_cleans_up(
    hass: HomeAssistant, kitchen: type[FakeBrowser], connections: type[FakeConnection]
) -> None:
    entry, controller = await setup(hass)
    await settle(hass)
    conn = connections.instances[0]
    never = asyncio.Event()

    async def hang(url: str) -> None:
        conn.calls.append(("load_url", url))
        await never.wait()

    conn.async_load_url = hang  # type: ignore[method-assign]
    conn.push(connected=True, volume=0.5)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
    for _ in range(10):
        await asyncio.sleep(0)
    assert "load_url" in conn.names()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert controller._task is None
    assert conn.calls[-2:] == [("volume", 0.5), ("stop", None)]  # unmuted, then disconnected
