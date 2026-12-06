"""CastConnection against a mocked pychromecast.Chromecast, plus discovery and diagnostics."""

from __future__ import annotations

from dataclasses import replace
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock, PropertyMock, patch
from uuid import UUID

from homeassistant.core import HomeAssistant
from pychromecast.socket_client import CONNECTION_STATUS_CONNECTED, CONNECTION_STATUS_LOST
import pytest

from custom_components.continuously_casting_dashboards.chromecast import (
    DASHCAST_APP_ID,
    CastCommandError,
    CastConnection,
    CastSnapshot,
)
from custom_components.continuously_casting_dashboards.discovery import Browser, async_probe

from .conftest import UUID_KITCHEN, UUID_OFFICE, cast_info

CAST = "custom_components.continuously_casting_dashboards.chromecast"


def receiver_status(app_id: str | None, **kw: object) -> SimpleNamespace:
    return SimpleNamespace(
        app_id=app_id,
        display_name=kw.get("name"),
        status_text=kw.get("text", ""),
        volume_level=kw.get("volume", 0.5),
        is_stand_by=False,
    )


@pytest.fixture
def chromecast() -> MagicMock:
    return MagicMock()


async def started(hass: HomeAssistant, chromecast: MagicMock) -> tuple[CastConnection, list]:
    seen: list[CastSnapshot] = []
    conn = CastConnection(hass, cast_info(UUID_KITCHEN, "Kitchen", "1.2.3.4"), None, seen.append)
    with patch(f"{CAST}.pychromecast.get_chromecast_from_cast_info", return_value=chromecast):
        await conn.async_start()
    chromecast.start.assert_called_once()
    return conn, seen


def from_thread(func, *args) -> None:  # type: ignore[no-untyped-def]
    """pychromecast calls listeners from its own thread."""
    thread = threading.Thread(target=func, args=args)
    thread.start()
    thread.join()


async def test_status_flows_from_thread_to_snapshot(
    hass: HomeAssistant, chromecast: MagicMock
) -> None:
    conn, seen = await started(hass, chromecast)
    from_thread(conn.new_connection_status, SimpleNamespace(status=CONNECTION_STATUS_CONNECTED))
    from_thread(conn.new_cast_status, receiver_status(DASHCAST_APP_ID, name="DashCast"))
    from_thread(conn.new_media_status, SimpleNamespace(player_state="PLAYING"))
    await hass.async_block_till_done()
    assert conn.snapshot.ready
    assert conn.snapshot.is_dashcast
    assert conn.snapshot.media_player_state == "PLAYING"
    assert len(seen) == 3

    # App change clears the old media status; same status twice is not re-published.
    from_thread(conn.new_cast_status, receiver_status(None))
    from_thread(conn.new_cast_status, receiver_status(None))
    await hass.async_block_till_done()
    assert conn.snapshot.is_idle and conn.snapshot.media_player_state is None
    assert len(seen) == 4

    from_thread(conn.new_connection_status, SimpleNamespace(status=CONNECTION_STATUS_LOST))
    await hass.async_block_till_done()
    assert conn.snapshot == CastSnapshot(connected=False)

    await conn.async_stop()
    chromecast.disconnect.assert_called_once()
    from_thread(conn.new_connection_status, SimpleNamespace(status=CONNECTION_STATUS_CONNECTED))
    await hass.async_block_till_done()
    assert not conn.snapshot.connected  # ignored after stop


async def test_load_url(hass: HomeAssistant, chromecast: MagicMock) -> None:
    conn, _ = await started(hass, chromecast)
    with pytest.raises(CastCommandError, match="not connected"):
        await conn.async_load_url("http://x")
    conn.snapshot = CastSnapshot(connected=True, status_known=True)

    accept = {"ok": True}
    sent: list[dict] = []

    def launch(*, callback_function, force_launch: bool) -> None:  # type: ignore[no-untyped-def]
        # A running DashCast can't take a second load, so it is always relaunched.
        assert force_launch is True
        from_thread(callback_function, accept["ok"], None)

    def send_message(msg: dict, *, inc_session_id: bool, callback_function) -> None:  # type: ignore[no-untyped-def]
        sent.append(msg)

    with (
        patch.object(conn._dashcast, "launch", side_effect=launch),
        patch.object(conn._dashcast, "send_message_nocheck", side_effect=send_message),
        patch.object(type(conn._dashcast), "is_active", new=PropertyMock(return_value=True)),
    ):
        await conn.async_load_url("http://ok")
        await hass.async_block_till_done()
        assert not conn.launch_failed()
        assert sent == [{"url": "http://ok", "force": True, "reload": False, "reload_time": 0}]

        accept["ok"] = False
        await conn.async_load_url("http://refused")
        await hass.async_block_till_done()
        assert conn.launch_failed()
        assert len(sent) == 1  # nothing sent when the launch was refused


async def test_load_waits_for_dashcast_channel(hass: HomeAssistant, chromecast: MagicMock) -> None:
    """The launch answer may still describe the old page: wait for DashCast's channel."""
    import pychromecast

    conn, _ = await started(hass, chromecast)
    conn.snapshot = CastSnapshot(connected=True, status_known=True)
    active = {"ok": False}
    sent: list[dict] = []

    def launch(*, callback_function, force_launch: bool) -> None:  # type: ignore[no-untyped-def]
        from_thread(callback_function, True, None)

    def send_message(msg: dict, *, inc_session_id: bool, callback_function) -> None:  # type: ignore[no-untyped-def]
        sent.append(msg)

    is_active = PropertyMock(side_effect=lambda: active["ok"])
    with (
        patch.object(conn._dashcast, "launch", side_effect=launch),
        patch.object(conn._dashcast, "send_message_nocheck", side_effect=send_message) as nocheck,
        patch.object(type(conn._dashcast), "is_active", new=is_active),
    ):
        await conn.async_load_url("http://ok")
        assert sent == []  # channel not up yet, nothing sent
        assert not conn.load_sent()
        from_thread(conn.new_cast_status, receiver_status(DASHCAST_APP_ID))
        assert sent == []
        active["ok"] = True
        from_thread(conn.new_cast_status, receiver_status(DASHCAST_APP_ID))
        from_thread(conn.new_cast_status, receiver_status(DASHCAST_APP_ID))
        assert [m["url"] for m in sent] == ["http://ok"]  # sent exactly once
        assert conn.load_sent()

        # A send error stays out of the worker thread and counts as a failed launch.
        nocheck.side_effect = pychromecast.UnsupportedNamespace("gone")
        await conn.async_load_url("http://again")
        await hass.async_block_till_done()
        assert conn.launch_failed()
        assert not conn.load_sent()


async def test_stale_dashcast_is_quit_before_relaunch(
    hass: HomeAssistant, chromecast: MagicMock
) -> None:
    """A DashCast that navigated away keeps its session on relaunch: quit it first."""
    conn, _ = await started(hass, chromecast)
    conn.snapshot = CastSnapshot(connected=True, status_known=True)
    order: list[str] = []
    chromecast.quit_app.side_effect = lambda _timeout: order.append("quit")
    active = {"ok": False}

    def launch(*, callback_function, force_launch: bool) -> None:  # type: ignore[no-untyped-def]
        order.append("launch")

    with (
        patch.object(conn._dashcast, "launch", side_effect=launch),
        patch.object(
            type(conn._dashcast), "is_active", new=PropertyMock(side_effect=lambda: active["ok"])
        ),
    ):
        chromecast.app_id = DASHCAST_APP_ID  # running, but its channel is gone
        await conn.async_load_url("http://a")
        assert order == ["quit", "launch"]

        order.clear()
        active["ok"] = True  # DashCast still on its own page: no need to quit
        await conn.async_load_url("http://b")
        chromecast.app_id = None  # nothing running
        active["ok"] = False
        await conn.async_load_url("http://c")
        assert order == ["launch", "launch"]


async def test_quit_only_stops_dashcast(hass: HomeAssistant, chromecast: MagicMock) -> None:
    conn, _ = await started(hass, chromecast)
    conn.snapshot = CastSnapshot(connected=True, status_known=True)
    chromecast.app_id = "SPOTIFY"
    await conn.async_quit_dashcast()
    chromecast.quit_app.assert_not_called()  # someone else took over meanwhile
    chromecast.app_id = DASHCAST_APP_ID
    await conn.async_quit_dashcast()
    chromecast.quit_app.assert_called_once()

    await conn.async_set_volume(1.7)
    chromecast.set_volume.assert_called_once_with(1.0, 10.0)

    import pychromecast

    chromecast.quit_app.side_effect = pychromecast.RequestTimeout("slow", 10.0)
    with pytest.raises(CastCommandError, match="slow"):
        await conn.async_quit_dashcast()


async def test_stop_during_start_disconnects_instead_of_leaking(
    hass: HomeAssistant, chromecast: MagicMock
) -> None:
    conn = CastConnection(hass, cast_info(UUID_KITCHEN, "Kitchen", "1.2.3.4"), None, print)
    await conn.async_stop()  # e.g. unload while the executor job is queued
    with patch(f"{CAST}.pychromecast.get_chromecast_from_cast_info", return_value=chromecast):
        await conn.async_start()
    chromecast.start.assert_not_called()


async def test_unknown_cast_type_does_not_block(hass: HomeAssistant) -> None:
    info = replace(cast_info(UUID_KITCHEN, "Kitchen", "1.2.3.4"), cast_type=None)
    conn = CastConnection(hass, info, None, print)
    assert conn._cast_info.cast_type == "cast"
    assert conn._cast_info.services is info.services  # still the live set


async def test_browser(hass: HomeAssistant) -> None:
    from custom_components.continuously_casting_dashboards import discovery as disc

    browser = Browser(hass)
    assert browser.get(UUID_KITCHEN) is None and browser.displays() == []
    cast_browser = MagicMock()
    with (
        patch.object(disc, "CastBrowser", return_value=cast_browser) as make,
        patch.object(disc.ha_zeroconf, "async_get_instance", return_value="zc"),
    ):
        await browser.async_start(["10.0.0.1"])
    assert make.call_args.args[1:] == ("zc", ["10.0.0.1"])  # configured IPs are polled
    cast_browser.start_discovery.assert_called_once()

    kitchen = cast_info(UUID_KITCHEN, "Kitchen", "10.0.0.1")
    speaker = replace(cast_info(UUID_OFFICE, "Speaker", "10.0.0.2"), cast_type="audio")
    cast_browser.devices = {kitchen.uuid: kitchen, speaker.uuid: speaker}
    assert browser.get(UUID_KITCHEN) is kitchen
    assert [d.name for d in browser.displays()] == ["Kitchen"]  # speakers are left out

    seen: list[str] = []
    unsubscribe = browser.async_subscribe(lambda: seen.append("change"))
    listener = make.call_args.args[0]
    from_thread(listener.add_cast, kitchen.uuid, "svc")
    await hass.async_block_till_done()
    assert seen == ["change"]
    unsubscribe()

    await browser.async_stop()
    cast_browser.stop_discovery.assert_called_once()
    assert browser.get(UUID_KITCHEN) is None


async def test_scan(hass: HomeAssistant) -> None:
    from custom_components.continuously_casting_dashboards import discovery as disc

    cast_browser = MagicMock()
    cast_browser.devices = {
        UUID(u): cast_info(u, n, "10.0.0.1") for u, n in ((UUID_KITCHEN, "b"), (UUID_OFFICE, "A"))
    }
    with (
        patch.object(disc, "CastBrowser", return_value=cast_browser),
        patch.object(disc.ha_zeroconf, "async_get_instance", return_value="zc"),
        patch.object(disc, "SCAN_TIME", 0),
    ):
        found = await disc.async_scan(hass)
    assert [d.name for d in found] == ["A", "b"]
    cast_browser.stop_discovery.assert_called_once()


async def test_probe(hass: HomeAssistant) -> None:
    status = SimpleNamespace(
        uuid=UUID_KITCHEN, friendly_name="Kitchen", model_name="Hub", cast_type="cast"
    )
    target = "custom_components.continuously_casting_dashboards.discovery.dial.get_device_info"
    with patch(target, return_value=status):
        found = await async_probe(hass, "10.0.0.1")
    assert found is not None
    assert (found.uuid, found.name, found.host) == (UUID_KITCHEN, "Kitchen", "10.0.0.1")
    with patch(target, return_value=replace_ns(status, cast_type="group")):
        assert await async_probe(hass, "10.0.0.1") is None  # speaker groups cannot show pages
    with patch(target, side_effect=OSError):
        assert await async_probe(hass, "10.0.0.1") is None


def replace_ns(ns: SimpleNamespace, **changes: object) -> SimpleNamespace:
    return SimpleNamespace(**{**vars(ns), **changes})
