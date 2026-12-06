"""Pure logic: time windows and the casting decision."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import time

import pytest

from custom_components.continuously_casting_dashboards.const import DisplayState
from custom_components.continuously_casting_dashboards.policy import Action, Situation, decide
from custom_components.continuously_casting_dashboards.schedule import (
    active_window,
    in_window,
    parse_time,
)


@dataclass(frozen=True)
class W:
    start: time
    end: time


def t(value: str) -> time:
    return parse_time(value)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("07:00", time(7)),
        ("7:05", time(7, 5)),
        ("23:59:59", time(23, 59)),
        (time(8, 1, 2), time(8, 1)),
    ],
)
def test_parse_time(value: str | time, expected: time) -> None:
    assert parse_time(value) == expected


@pytest.mark.parametrize("value", ["", "7", "25:00", "aa:bb", "07:60", "1:2:3:4"])
def test_parse_time_rejects(value: str) -> None:
    with pytest.raises(ValueError):
        parse_time(value)


@pytest.mark.parametrize(
    ("start", "end", "now", "expected"),
    [
        ("07:00", "23:00", "07:00", True),
        ("07:00", "23:00", "23:00", True),  # end is inclusive (whole minute)
        ("07:00", "23:00", "23:01", False),
        ("07:00", "23:00", "06:59", False),
        ("22:00", "06:00", "23:30", True),  # spans midnight
        ("22:00", "06:00", "03:00", True),
        ("22:00", "06:00", "12:00", False),
        ("00:00", "00:00", "13:37", True),  # start == end: all day (2.x: never)
        ("07:00", "07:00", "06:59", True),
    ],
)
def test_in_window(start: str, end: str, now: str, expected: bool) -> None:
    assert in_window(t(start), t(end), t(now)) is expected


def test_active_window_hands_over_at_start_of_next() -> None:
    day, night = W(t("07:00"), t("18:00")), W(t("18:00"), t("23:59"))
    windows = [day, night]
    assert active_window(windows, t("17:59")).item is day  # type: ignore[union-attr]
    assert active_window(windows, t("18:00")).item is night  # type: ignore[union-attr]
    assert active_window(windows, t("23:59")).item is night  # type: ignore[union-attr]
    assert active_window(windows, t("00:00")) is None


def test_active_window_most_recent_start_wins_over_list_order() -> None:
    all_day, evening = W(t("00:00"), t("00:00")), W(t("19:00"), t("22:00"))
    assert active_window([all_day, evening], t("20:00")).item is evening  # type: ignore[union-attr]
    assert active_window([all_day, evening], t("12:00")).item is all_day  # type: ignore[union-attr]


BASE = Situation(
    connected=True,
    enabled=True,
    desired_url="http://ha/dash",
    speaker_group_active=False,
    assistant_active=False,
    dashcast_running=False,
    other_app_running=False,
    shown_url=None,
    idle_seconds=100,
    idle_grace=30,
    backoff_remaining=0,
)


@pytest.mark.parametrize(
    ("changes", "action", "state"),
    [
        ({}, Action.CAST, DisplayState.CASTING),
        ({"connected": False}, Action.NOTHING, DisplayState.DISCONNECTED),
        ({"enabled": False}, Action.NOTHING, DisplayState.DISABLED),
        ({"enabled": False, "dashcast_running": True}, Action.STOP, DisplayState.DISABLED),
        ({"desired_url": None}, Action.NOTHING, DisplayState.OUTSIDE_WINDOW),
        ({"desired_url": None, "dashcast_running": True}, Action.STOP, DisplayState.OUTSIDE_WINDOW),
        ({"speaker_group_active": True}, Action.NOTHING, DisplayState.SPEAKER_GROUP_ACTIVE),
        (
            {"speaker_group_active": True, "dashcast_running": True},
            Action.NOTHING,
            DisplayState.SPEAKER_GROUP_ACTIVE,
        ),
        ({"assistant_active": True}, Action.NOTHING, DisplayState.ASSISTANT_ACTIVE),
        (
            {"assistant_active": True, "dashcast_running": True},
            Action.STOP,
            DisplayState.ASSISTANT_ACTIVE,
        ),
        # A page we did not cast (DashCast ran before we started) is cast again.
        ({"dashcast_running": True}, Action.CAST, DisplayState.CASTING),
        (  # "Cast now" reloads the page that is showing
            {"dashcast_running": True, "shown_url": "http://ha/dash", "reload": True},
            Action.CAST,
            DisplayState.CASTING,
        ),
        (  # ...but never interrupts another app
            {"other_app_running": True, "reload": True},
            Action.NOTHING,
            DisplayState.OTHER_APP,
        ),
        (  # ...and does not wait for the idle grace
            {"idle_seconds": 0, "reload": True},
            Action.CAST,
            DisplayState.CASTING,
        ),
        (
            {"dashcast_running": True, "shown_url": "http://ha/dash"},
            Action.NOTHING,
            DisplayState.ACTIVE,
        ),
        (
            {"dashcast_running": True, "shown_url": "http://ha/other"},
            Action.CAST,
            DisplayState.CASTING,
        ),
        (
            {"dashcast_running": True, "shown_url": "http://ha/other", "backoff_remaining": 5},
            Action.NOTHING,
            DisplayState.BACKOFF,
        ),
        ({"other_app_running": True}, Action.NOTHING, DisplayState.OTHER_APP),
        (
            {"other_app_running": True, "other_app_paused_seconds": 299, "paused_app_timeout": 300},
            Action.NOTHING,
            DisplayState.OTHER_APP,
        ),
        (
            {"other_app_running": True, "other_app_paused_seconds": 300, "paused_app_timeout": 300},
            Action.CAST,
            DisplayState.CASTING,
        ),
        (  # an abandoned app does not wait for the idle grace again
            {
                "other_app_running": True,
                "other_app_paused_seconds": 300,
                "paused_app_timeout": 300,
                "idle_seconds": 0,
            },
            Action.CAST,
            DisplayState.CASTING,
        ),
        (  # 0 turns replacing off
            {"other_app_running": True, "other_app_paused_seconds": 9999, "paused_app_timeout": 0},
            Action.NOTHING,
            DisplayState.OTHER_APP,
        ),
        (  # still respects the back-off
            {
                "other_app_running": True,
                "other_app_paused_seconds": 300,
                "paused_app_timeout": 300,
                "backoff_remaining": 5,
            },
            Action.NOTHING,
            DisplayState.BACKOFF,
        ),
        ({"idle_seconds": 10}, Action.NOTHING, DisplayState.WAITING_FOR_IDLE),
        ({"idle_seconds": 10, "idle_grace": 0}, Action.CAST, DisplayState.CASTING),
        ({"backoff_remaining": 5}, Action.NOTHING, DisplayState.BACKOFF),
    ],
)
def test_decide(changes: dict[str, object], action: Action, state: DisplayState) -> None:
    decision = decide(replace(BASE, **changes))  # type: ignore[arg-type]
    assert (decision.action, decision.state) == (action, state)
    if action is Action.CAST:
        assert decision.url == "http://ha/dash"
