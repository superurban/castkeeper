"""Thin async wrapper around one pychromecast connection.

pychromecast runs its socket in a worker thread and reconnects on its own
(``tries=None``). Status callbacks arrive on that thread; this module copies
them into an immutable :class:`CastSnapshot` on the event loop and notifies the
owner. Every blocking call runs in the executor with a hard timeout, so a hung
device can never stall Home Assistant.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
import logging
import re
import threading
from typing import TYPE_CHECKING, Any

import pychromecast
from pychromecast.config import APP_DASHCAST
from pychromecast.const import CAST_TYPE_CHROMECAST
from pychromecast.controllers.dashcast import DashCastController
from pychromecast.controllers.media import MediaStatus, MediaStatusListener
from pychromecast.controllers.receiver import CastStatus, CastStatusListener
from pychromecast.models import CastInfo
from pychromecast.socket_client import (
    CONNECTION_STATUS_CONNECTED,
    ConnectionStatus,
    ConnectionStatusListener,
)

from .const import CAST_COMMAND_TIMEOUT, CAST_CONNECT_TIMEOUT

if TYPE_CHECKING:
    from homeassistant.core import HomeAssistant
    from zeroconf import Zeroconf

_LOGGER = logging.getLogger(__name__)

IDLE_APP_ID = pychromecast.IDLE_APP_ID  # Backdrop / ambient mode
DASHCAST_APP_ID = APP_DASHCAST
# Media states of an app that is open but not playing anything. BUFFERING counts too:
# YouTube Music stays in BUFFERING after its queue ends, so a stalled player would
# otherwise block the dashboard forever. Real buffering ends long before the paused
# app timeout runs out, and the clock starts over once the app plays again.
PAUSED_MEDIA_STATES = frozenset({"PAUSED", "IDLE", "BUFFERING"})

_ASSISTANT_RE = re.compile(
    r"\b(?:google assistant|assistant|timer|alarm|reminder|stopwatch|countdown)\b"
)


def mentions_assistant(*texts: str | None) -> bool:
    """True if receiver texts indicate Google Assistant, a timer or an alarm.

    "Home Assistant" is removed first, it is what our own page is called.
    """
    text = " ".join(t for t in texts if t).casefold()
    text = text.replace("home assistant", " ").replace("homeassistant", " ")
    return bool(_ASSISTANT_RE.search(text))


class CastCommandError(Exception):
    """A command to the device failed or timed out."""


@dataclass(frozen=True, slots=True)
class CastSnapshot:
    """What we currently know about the device. Built on the event loop."""

    connected: bool = False
    # False until the first receiver status after (re)connecting arrives. Until
    # then we do not know which app runs, so nothing may be cast or stopped.
    status_known: bool = False
    app_id: str | None = None
    app_name: str | None = None
    status_text: str | None = None
    volume: float | None = None
    media_player_state: str | None = None

    @property
    def ready(self) -> bool:
        """Connected and the running app is known."""
        return self.connected and self.status_known

    @property
    def is_idle(self) -> bool:
        """No app is running (or only the backdrop)."""
        return self.ready and self.app_id in (None, IDLE_APP_ID)

    @property
    def other_app(self) -> bool:
        """An app other than DashCast and the backdrop is running."""
        return self.ready and not self.is_idle and not self.is_dashcast

    @property
    def other_app_paused(self) -> bool:
        """Another app is open, but its media is paused, has ended or is stuck buffering."""
        return self.other_app and (self.media_player_state or "").upper() in PAUSED_MEDIA_STATES

    @property
    def assistant_active(self) -> bool:
        """Google Assistant, a timer or an alarm is on screen."""
        return self.ready and mentions_assistant(self.app_name, self.status_text)

    @property
    def is_dashcast(self) -> bool:
        """DashCast, the receiver app used to show web pages, is running."""
        return self.ready and self.app_id == DASHCAST_APP_ID


class CastConnection(CastStatusListener, MediaStatusListener, ConnectionStatusListener):
    """Owns one pychromecast.Chromecast and exposes async commands."""

    def __init__(
        self,
        hass: HomeAssistant,
        cast_info: CastInfo,
        zeroconf: Zeroconf | None,
        on_change: Callable[[CastSnapshot], None],
    ) -> None:
        self._hass = hass
        if cast_info.cast_type is None:
            # Without a cast type the constructor asks the device over HTTP (up to
            # 30 s). Displays are always plain cast devices. replace() keeps the
            # same `services` set, which the browser updates when the IP changes.
            cast_info = replace(cast_info, cast_type=CAST_TYPE_CHROMECAST)
        self._cast_info = cast_info
        self._zeroconf = zeroconf
        self._on_change = on_change
        self._chromecast: pychromecast.Chromecast | None = None
        self._dashcast = DashCastController()
        self.snapshot = CastSnapshot()
        self._closed = False
        self._launch_failed: asyncio.Future[None] | None = None
        # Load message waiting for DashCast's channel. Touched on the worker thread
        # (launch callback, receiver status) and the executor, hence the lock.
        self._pending_load: tuple[dict[str, Any], Callable[[bool, Any], None]] | None = None
        self._pending_lock = threading.Lock()
        # True once the last load message actually went out to DashCast.
        self._load_sent = False

    # --- lifecycle -------------------------------------------------------

    async def async_start(self) -> None:
        """Create the Chromecast object and start its worker thread.

        `cast_info.cast_type` is always set by the caller, so the constructor does
        no network I/O and returns quickly. It still runs in the executor, and it
        is never abandoned: if we were stopped meanwhile, the new object is
        disconnected instead of started, so no worker thread can leak.
        """

        def _create() -> pychromecast.Chromecast | None:
            chromecast = pychromecast.get_chromecast_from_cast_info(
                self._cast_info,
                self._zeroconf,
                tries=None,  # reconnect forever, pychromecast backs off internally
                retry_wait=5,
                timeout=CAST_CONNECT_TIMEOUT,
            )
            if self._closed:
                return None
            chromecast.register_status_listener(self)
            chromecast.media_controller.register_status_listener(self)
            chromecast.register_connection_listener(self)
            chromecast.register_handler(self._dashcast)
            chromecast.start()
            return chromecast

        chromecast = await self._hass.async_add_executor_job(_create)
        if self._closed and chromecast is not None:
            await self._hass.async_add_executor_job(chromecast.disconnect, 5)
            return
        self._chromecast = chromecast

    async def async_stop(self) -> None:
        """Disconnect and stop the worker thread. Never raises."""
        self._closed = True
        chromecast, self._chromecast = self._chromecast, None
        if chromecast is None:
            return
        try:
            await asyncio.wait_for(self._hass.async_add_executor_job(chromecast.disconnect, 5), 10)
        except Exception:
            _LOGGER.debug("Error while disconnecting %s", self._cast_info.host, exc_info=True)

    # --- commands --------------------------------------------------------

    def _require(self) -> pychromecast.Chromecast:
        if self._chromecast is None or not self.snapshot.connected:
            raise CastCommandError("Device is not connected")
        return self._chromecast

    async def async_load_url(self, url: str) -> None:
        """Launch DashCast and send it `url`.

        DashCast does not answer the load message (with force=True it navigates
        away from its own page), so success is judged by the caller: DashCast
        must be the running app and :meth:`load_sent` must be true.
        """
        chromecast = self._require()
        failed: asyncio.Future[None] = self._hass.loop.create_future()

        def _launched(success: bool, _response: dict[str, Any] | None) -> None:
            if not success:
                self._hass.loop.call_soon_threadsafe(
                    lambda: None if failed.done() else failed.set_result(None)
                )

        # force=True: navigate to the page instead of embedding it in an iframe.
        # Pages served by Home Assistant refuse iframe embedding.
        message = {"url": url, "force": True, "reload": False, "reload_time": 0}

        def _after_launch(success: bool, response: dict[str, Any] | None) -> None:
            if not success:
                _launched(False, response)
                return
            # The launch answer can still describe the previous session, whose
            # page no longer offers DashCast's namespace. Sending then fails
            # ("namespace not supported by current app") and pychromecast drops
            # the connection. So the message waits for a receiver status in
            # which DashCast's channel is up.
            with self._pending_lock:
                self._pending_load = (message, _launched)
            self._send_pending_load()

        def _send() -> None:
            with self._pending_lock:
                self._pending_load = None
                self._load_sent = False
            # After a forced load DashCast has navigated away from its own
            # receiver page, so a running DashCast no longer accepts load
            # messages ("namespace not supported by current app"). Launching it
            # again keeps that same session, so its channel never comes back:
            # quit it first, then start a fresh one.
            if chromecast.app_id == DASHCAST_APP_ID and not self._dashcast.is_active:
                chromecast.quit_app(CAST_COMMAND_TIMEOUT)
            self._dashcast.launch(callback_function=_after_launch, force_launch=True)

        await self._executor(_send)
        self._launch_failed = failed

    def _send_pending_load(self) -> None:
        """Send the waiting load message once DashCast's channel is up. Worker thread."""
        with self._pending_lock:
            if self._pending_load is None or not self._dashcast.is_active:
                return
            (message, callback), self._pending_load = self._pending_load, None
        try:
            self._dashcast.send_message_nocheck(
                message, inc_session_id=True, callback_function=callback
            )
            self._load_sent = True
        except pychromecast.PyChromecastError as err:
            # Never let this escape into the worker thread: it would reconnect.
            _LOGGER.debug("Could not send the page to DashCast: %s", err)
            callback(False, None)

    def load_sent(self) -> bool:
        """True once the page of the last load was handed to DashCast."""
        return self._load_sent

    def launch_failed(self) -> bool:
        """True if the receiver refused to launch DashCast for the last load."""
        return self._launch_failed is not None and self._launch_failed.done()

    async def async_quit_dashcast(self) -> None:
        """Quit DashCast. Does nothing if another app took over in the meantime."""
        chromecast = self._require()

        def _quit() -> None:
            # Checked on the worker side, right before sending: quit_app stops the
            # *current* session, which must never be someone else's app.
            if chromecast.app_id == DASHCAST_APP_ID:
                chromecast.quit_app(CAST_COMMAND_TIMEOUT)

        await self._executor(_quit)

    async def async_set_volume(self, level: float) -> None:
        """Set the volume, 0.0-1.0."""
        chromecast = self._require()
        await self._executor(chromecast.set_volume, max(0.0, min(1.0, level)), CAST_COMMAND_TIMEOUT)

    async def _executor(self, func: Callable[..., Any], *args: Any) -> Any:
        try:
            return await asyncio.wait_for(
                self._hass.async_add_executor_job(func, *args), CAST_COMMAND_TIMEOUT + 2
            )
        except TimeoutError as err:
            raise CastCommandError(f"{getattr(func, '__name__', func)} timed out") from err
        except pychromecast.PyChromecastError as err:
            raise CastCommandError(str(err)) from err

    # --- listeners (called on the pychromecast thread) --------------------

    def _publish(self, update: Callable[[CastSnapshot], CastSnapshot]) -> None:
        """Apply `update` to the snapshot on the event loop and notify the owner."""

        def _apply() -> None:
            if self._closed:
                return
            new = update(self.snapshot)
            if new != self.snapshot:
                self.snapshot = new
                self._on_change(new)

        self._hass.loop.call_soon_threadsafe(_apply)

    def new_cast_status(self, status: CastStatus) -> None:
        """Receiver status: running app, volume, standby."""
        self._send_pending_load()

        def _update(old: CastSnapshot) -> CastSnapshot:
            new = replace(
                old,
                app_id=status.app_id,
                app_name=status.display_name,
                status_text=status.status_text or None,
                volume=status.volume_level,
                status_known=True,
            )
            if status.app_id != old.app_id:
                # A new app means the old media status no longer applies.
                new = replace(new, media_player_state=None)
            return new

        self._publish(_update)

    def new_media_status(self, status: MediaStatus) -> None:
        """Media status of the running app: is it playing or paused?"""
        state = status.player_state
        self._publish(lambda old: replace(old, media_player_state=state))

    def load_media_failed(self, queue_item_id: int, error_code: int) -> None:
        """Required by MediaStatusListener; not used."""

    def new_connection_status(self, status: ConnectionStatus) -> None:
        """Socket connected / lost / reconnecting."""
        connected = status.status == CONNECTION_STATUS_CONNECTED
        _LOGGER.debug("%s connection status: %s", self._cast_info.friendly_name, status.status)
        if connected:
            # Fresh connection: the receiver status follows right away.
            self._publish(lambda _old: CastSnapshot(connected=True))
        else:
            # Everything we knew about the receiver is stale until it reconnects.
            self._publish(lambda _old: CastSnapshot(connected=False))
