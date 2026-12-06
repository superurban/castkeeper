"""The casting decision: a pure function of the current situation, so it is easy to test.

Rules, in order:

1. Not connected                         -> wait
2. Casting switched off                  -> close our dashboard if it is showing
3. No time window applies                -> close our dashboard if it is showing
4. A watched speaker group is playing    -> leave the display alone
5. Assistant, timer or alarm on screen   -> close our dashboard, so it can be dismissed
6. Our dashboard is showing              -> nothing, unless another dashboard is due,
                                            the shown page is unknown, or a reload was asked
7. Another app is running                -> leave it alone, unless it has been paused or
                                            stopped for longer than the paused app timeout
8. Idle, but only briefly                -> wait for the grace period
9. Cast failed recently                  -> wait for the back-off
10. Otherwise                            -> cast
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from .const import DisplayState


class Action(StrEnum):
    """What the controller should do."""

    NOTHING = "nothing"
    CAST = "cast"
    STOP = "stop"


@dataclass(frozen=True, slots=True)
class Situation:
    """Everything the decision depends on."""

    connected: bool  # and the running app is known
    enabled: bool
    desired_url: str | None  # None: no time window applies right now
    speaker_group_active: bool = False
    assistant_active: bool = False
    dashcast_running: bool = False
    other_app_running: bool = False  # an app other than DashCast and the backdrop
    shown_url: str | None = None  # the page DashCast shows, if we cast it
    reload: bool = False  # cast again even if the dashboard is showing
    idle_seconds: float = 0.0  # how long the display has been idle
    idle_grace: float = 0.0
    other_app_paused_seconds: float = 0.0  # how long the other app has been paused
    paused_app_timeout: float = 0.0  # 0: never replace another app
    backoff_remaining: float = 0.0  # seconds until the next cast attempt is allowed


@dataclass(frozen=True, slots=True)
class Decision:
    """Result of :func:`decide`."""

    action: Action
    state: DisplayState
    url: str | None = None


def _close_if_ours(s: Situation, state: DisplayState) -> Decision:
    # DashCast is only started by us, so a running DashCast is our dashboard.
    return Decision(Action.STOP if s.dashcast_running else Action.NOTHING, state)


def _cast_unless_backing_off(s: Situation) -> Decision:
    if s.backoff_remaining > 0:
        return Decision(Action.NOTHING, DisplayState.BACKOFF)
    return Decision(Action.CAST, DisplayState.CASTING, s.desired_url)


def decide(s: Situation) -> Decision:
    """Decide what to do with one display right now."""
    if not s.connected:
        return Decision(Action.NOTHING, DisplayState.DISCONNECTED)
    if not s.enabled:
        return _close_if_ours(s, DisplayState.DISABLED)
    if s.desired_url is None:
        return _close_if_ours(s, DisplayState.OUTSIDE_WINDOW)
    if s.speaker_group_active:
        return Decision(Action.NOTHING, DisplayState.SPEAKER_GROUP_ACTIVE)
    if s.assistant_active:
        return _close_if_ours(s, DisplayState.ASSISTANT_ACTIVE)

    if s.dashcast_running:
        # An unknown page (DashCast was running before we started) is cast again, so
        # the display always shows the configured dashboard with a fresh frontend.
        if s.shown_url == s.desired_url and not s.reload:
            return Decision(Action.NOTHING, DisplayState.ACTIVE)
        return _cast_unless_backing_off(s)

    if s.other_app_running:
        abandoned = 0 < s.paused_app_timeout <= s.other_app_paused_seconds
        if not abandoned:
            return Decision(Action.NOTHING, DisplayState.OTHER_APP)
        # An abandoned app has already waited longer than any grace period.
    elif not s.reload and s.idle_seconds < s.idle_grace:
        return Decision(Action.NOTHING, DisplayState.WAITING_FOR_IDLE)

    return _cast_unless_backing_off(s)
