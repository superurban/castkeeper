"""Keeps one display showing its dashboard.

Every change (receiver status, switch entity, speaker group, discovery, a timer)
wakes the controller. It then runs steps in one task until nothing new happened:
each step decides with :func:`policy.decide` and acts, so decisions and casts can
never overlap. Timers only wake it: a 30 s safety check and a minute-aligned tick
for time windows.
"""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable
import contextlib
from datetime import datetime, timedelta
import logging
import time

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import (
    async_call_later,
    async_track_state_change_event,
    async_track_time_change,
    async_track_time_interval,
)
from homeassistant.util import dt as dt_util

from .chromecast import CastCommandError, CastConnection, CastSnapshot
from .config import Dashboard, DisplayConfig, Settings
from .const import (
    BACKOFF_INITIAL,
    BACKOFF_MAX,
    CAST_VERIFY_TIMEOUT,
    CHECK_INTERVAL,
    DEBOUNCE,
    DOMAIN,
    PLAYING_STATES,
    SWITCH_ON_STATES,
    DisplayState,
)
from .discovery import Browser
from .policy import Action, Situation, decide
from .schedule import active_window

_LOGGER = logging.getLogger(__name__)


def _monotonic() -> float:
    """Seconds on a clock that never jumps. A separate function so tests can move it."""
    return time.monotonic()


class DisplayController:
    """Connection, decisions and casting for one display."""

    def __init__(
        self, hass: HomeAssistant, config: DisplayConfig, settings: Settings, browser: Browser
    ) -> None:
        self.hass = hass
        self.config = config
        self.settings = settings
        self._browser = browser

        # Read by the entities.
        self.state = DisplayState.SEARCHING
        self.enabled = True  # the display's own casting switch
        self.snapshot = CastSnapshot()
        self.dashboard: Dashboard | None = None  # the one whose window applies now
        self.last_cast: datetime | None = None
        self.last_error: str | None = None
        self.history: deque[str] = deque(maxlen=20)  # for diagnostics

        self._listeners: list[Callable[[], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._debounce: CALLBACK_TYPE | None = None
        self._timer: CALLBACK_TYPE | None = None  # wakes when a wait (grace, back-off) ends
        self._task: asyncio.Task[None] | None = None  # running steps
        self._again = False  # woken while a step was running
        self._stopped = False
        self._connection: CastConnection | None = None

        self._shown_url: str | None = None  # the page DashCast shows, if we cast it
        self._reload = False  # "Cast now" was pressed
        self._skip_grace = False  # we closed the dashboard ourselves: no grace period
        self._idle_since: float | None = None
        self._paused_since: float | None = None
        self._retry_at = 0.0
        self._backoff = BACKOFF_INITIAL
        self._volume_to_restore: float | None = None  # set while muted for a launch
        self._switch_memory = True  # last known answer of the switch entity

    # --- used by entities ---------------------------------------------------

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Entities call this to be told about changes."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def set_enabled(self, enabled: bool) -> None:
        """Turn casting on or off for this display."""
        if enabled == self.enabled:
            return
        self.enabled = enabled
        self._log("casting switched on" if enabled else "casting switched off")
        if enabled:
            self._skip_grace = True
            self._reset_backoff()
        self._notify()
        self.wake()

    @callback
    def reload(self) -> None:
        """Cast the dashboard again, even if it is showing. Never interrupts another app."""
        self._reload = True
        self._reset_backoff()
        self.wake()

    # --- lifecycle ----------------------------------------------------------

    @callback
    def start(self) -> None:
        """Listen for changes and take the first look."""
        watched = [*self.config.speaker_groups]
        if self.settings.switch_entity:
            watched.append(self.settings.switch_entity)
        if watched:
            self._unsubs.append(async_track_state_change_event(self.hass, watched, self._on_event))
        self._unsubs += [
            self._browser.async_subscribe(self.wake),
            async_track_time_interval(self.hass, self._on_event, timedelta(seconds=CHECK_INTERVAL)),
            # Time windows switch on the minute.
            async_track_time_change(self.hass, self._on_event, second=1),
        ]
        self.wake()

    async def async_stop(self) -> None:
        """Stop everything and disconnect. Leaves the dashboard on screen."""
        self._stopped = True
        for unsub in self._unsubs:
            unsub()
        self._unsubs.clear()
        if self._debounce:
            self._debounce()
            self._debounce = None
        self._cancel_timer()
        if self._task:
            # A cast in progress still restores the volume in its finally block.
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        if self._connection:
            await self._connection.async_stop()
            self._connection = None

    @callback
    def _on_event(self, _event: object) -> None:
        self.wake()

    @callback
    def wake(self) -> None:
        """Look at the display again, shortly. Bursts of changes become one step."""
        if self._debounce or self._stopped:
            return

        @callback
        def _fire(_now: datetime) -> None:
            self._debounce = None
            if self._task is not None and not self._task.done():
                self._again = True  # the running task takes another step
            elif not self._stopped:
                self._task = self.hass.async_create_task(
                    self._async_run(), f"{DOMAIN} {self.config.name}", eager_start=True
                )

        self._debounce = async_call_later(self.hass, DEBOUNCE, _fire)

    async def _async_run(self) -> None:
        self._again = True
        while self._again and not self._stopped:
            self._again = False
            try:
                await self.async_step()
            except Exception:
                _LOGGER.exception("Unexpected error for %s", self.config.name)

    # --- one step -----------------------------------------------------------

    async def async_step(self) -> None:
        """Connect if needed, decide and act once."""
        if self._connection is None and not await self._async_connect():
            self._set_state(DisplayState.SEARCHING)
            return
        if self._volume_to_restore is not None:
            await self._async_restore_volume(None)  # a launch was interrupted while muted

        situation = self._situation()
        self._reload = False
        decision = decide(situation)
        self._set_state(decision.state)
        self._schedule_wake(situation, decision.state)
        if decision.action is Action.CAST and decision.url:
            if situation.other_app_running:
                self._log(f"replacing {self.snapshot.app_name}, paused for too long")
            await self._async_cast(decision.url)
        elif decision.action is Action.STOP:
            await self._async_close()
            # Come back right away once allowed again, but give a timer or the
            # Assistant the normal grace period.
            self._skip_grace = decision.state is not DisplayState.ASSISTANT_ACTIVE

    def _schedule_wake(self, s: Situation, state: DisplayState) -> None:
        """Look again exactly when a wait ends, not only at the next 30 s check."""
        delay: float | None = None
        if state is DisplayState.WAITING_FOR_IDLE:
            delay = s.idle_grace - s.idle_seconds
        elif state is DisplayState.BACKOFF:
            delay = s.backoff_remaining
        elif state is DisplayState.OTHER_APP and s.paused_app_timeout > 0 and self._paused_since:
            delay = s.paused_app_timeout - s.other_app_paused_seconds
        self._wake_in(delay)

    def _wake_in(self, delay: float | None) -> None:
        """Wake once after `delay` seconds, replacing an earlier timer. None: no timer."""
        self._cancel_timer()
        if delay is None or delay <= 0 or self._stopped:
            return

        @callback
        def _fire(_now: datetime) -> None:
            self._timer = None
            self.wake()

        self._timer = async_call_later(self.hass, delay + 0.1, _fire)

    def _cancel_timer(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None

    def _situation(self) -> Situation:
        snap, now = self.snapshot, _monotonic()
        match = active_window(self.config.dashboards, dt_util.now().time())
        self.dashboard = match.item if match else None
        return Situation(
            # Only act once we know which app runs.
            connected=snap.ready,
            enabled=self.enabled and self._switch_on(),
            desired_url=self.dashboard.url if self.dashboard else None,
            speaker_group_active=any(
                (state := self.hass.states.get(entity_id)) is not None
                and state.state in PLAYING_STATES
                for entity_id in self.config.speaker_groups
            ),
            assistant_active=snap.assistant_active,
            dashcast_running=snap.is_dashcast,
            other_app_running=snap.other_app,
            shown_url=self._shown_url,
            reload=self._reload,
            idle_seconds=0.0 if self._idle_since is None else now - self._idle_since,
            idle_grace=0.0 if self._skip_grace else self.settings.idle_grace,
            other_app_paused_seconds=0.0
            if self._paused_since is None
            else now - self._paused_since,
            paused_app_timeout=self.settings.paused_app_timeout,
            backoff_remaining=max(0.0, self._retry_at - now),
        )

    def _switch_on(self) -> bool:
        """The global switch entity allows casting. Keeps the last answer while unavailable."""
        entity_id = self.settings.switch_entity
        if entity_id is None:
            return True
        state = self.hass.states.get(entity_id)
        if state is not None and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
            self._switch_memory = state.state.lower() in SWITCH_ON_STATES
        return self._switch_memory

    # --- connection ---------------------------------------------------------

    async def _async_connect(self) -> bool:
        """Connect once the display has been found. pychromecast then reconnects by itself."""
        info = self._browser.get(self.config.uuid)
        if info is None:
            return False
        connection = CastConnection(self.hass, info, self._browser.zeroconf, self._on_snapshot)
        try:
            await connection.async_start()
        except Exception as err:  # tried again on the next step
            await connection.async_stop()
            self._error(f"connect: {err}")
            return False
        self._connection = connection
        return True

    @callback
    def _on_snapshot(self, snapshot: CastSnapshot) -> None:
        previous, self.snapshot = self.snapshot, snapshot
        if snapshot.connected != previous.connected:
            self._log("connected" if snapshot.connected else "connection lost")
            if snapshot.connected:
                self._reset_backoff()
        now = _monotonic()
        if not snapshot.is_idle:
            self._idle_since = None
        elif self._idle_since is None:
            self._idle_since = now
        if not snapshot.other_app_paused:
            self._paused_since = None
        elif self._paused_since is None or snapshot.app_id != previous.app_id:
            self._paused_since = now
        if snapshot.other_app:
            self._skip_grace = False  # someone else is using the display
        if snapshot.ready and not snapshot.is_dashcast:
            self._shown_url = None
        self._notify()
        self.wake()

    # --- actions ------------------------------------------------------------

    async def _async_cast(self, url: str) -> None:
        connection = self._connection
        assert connection is not None
        dashboard = self.dashboard
        try:
            volume = self.snapshot.volume
            if volume and self._volume_to_restore is None:
                # Some displays play a sound when DashCast starts.
                self._volume_to_restore = volume
                await connection.async_set_volume(0.0)
            _LOGGER.debug("Casting %s to %s", url, self.config.name)
            await connection.async_load_url(url)
            await self._async_wait_for_dashcast(connection)
        except (CastCommandError, TimeoutError) as err:
            self._cast_failed(str(err) or "timeout")
        else:
            self._shown_url = url
            self._skip_grace = False
            self.last_cast = dt_util.utcnow()
            self._reset_backoff()
            self._log(f"cast {url}")
            self._set_state(DisplayState.ACTIVE)
        finally:
            await self._async_restore_volume(dashboard)

    async def _async_wait_for_dashcast(self, connection: CastConnection) -> None:
        deadline = _monotonic() + CAST_VERIFY_TIMEOUT
        while _monotonic() < deadline:
            # DashCast alone is not enough: until the page went out it shows nothing.
            if self.snapshot.is_dashcast and connection.load_sent():
                return
            if connection.launch_failed():
                raise CastCommandError("the display refused to start DashCast")
            if not self.snapshot.connected:
                raise CastCommandError("connection lost while casting")
            await asyncio.sleep(0.25)
        if self.snapshot.is_dashcast:
            raise CastCommandError("DashCast started, but did not accept the page")
        raise CastCommandError("DashCast did not start")

    def _cast_failed(self, reason: str) -> None:
        self._retry_at = _monotonic() + self._backoff
        self._wake_in(self._backoff)
        _LOGGER.warning(
            "Casting to %s failed (%s), next try in %.0f s", self.config.name, reason, self._backoff
        )
        self._backoff = min(self._backoff * 2, BACKOFF_MAX)
        self._error(f"cast: {reason}")
        self._set_state(DisplayState.BACKOFF)

    async def _async_restore_volume(self, dashboard: Dashboard | None) -> None:
        """Set the dashboard's volume, or undo our mute. Retried on the next step if it fails."""
        target = self._volume_to_restore
        if dashboard is not None and dashboard.volume is not None:
            target = dashboard.volume / 100
        if target is None or self._connection is None or not self.snapshot.ready:
            return
        try:
            await self._connection.async_set_volume(target)
        except CastCommandError as err:
            _LOGGER.debug("Could not set the volume of %s: %s", self.config.name, err)
        else:
            self._volume_to_restore = None

    async def _async_close(self) -> None:
        assert self._connection is not None
        try:
            await self._connection.async_quit_dashcast()
        except CastCommandError as err:
            self._error(f"close: {err}")
        else:
            self._log("dashboard closed")
        self._shown_url = None

    # --- helpers ------------------------------------------------------------

    def _reset_backoff(self) -> None:
        self._backoff, self._retry_at = BACKOFF_INITIAL, 0.0

    def _log(self, message: str) -> None:
        self.history.append(f"{dt_util.now().isoformat(timespec='seconds')} {message}")

    def _error(self, message: str) -> None:
        self.last_error = message
        self._log(f"error: {message}")
        self._notify()

    def _set_state(self, state: DisplayState) -> None:
        if state != self.state:
            _LOGGER.debug("%s: %s -> %s", self.config.name, self.state, state)
            self.state = state
            self._notify()

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()
