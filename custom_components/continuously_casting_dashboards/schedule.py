"""Time window logic. Pure functions, no Home Assistant imports."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import time
from typing import Protocol

MINUTES_PER_DAY = 24 * 60


class Windowed(Protocol):
    """Anything with a start and end time."""

    @property
    def start(self) -> time: ...

    @property
    def end(self) -> time: ...


def parse_time(value: str | time) -> time:
    """Parse "HH:MM" or "HH:MM:SS" into a time. Raises ValueError on bad input."""
    if isinstance(value, time):
        return value.replace(second=0, microsecond=0)
    parts = value.strip().split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        raise ValueError(f"Invalid time {value!r}, expected HH:MM")
    hour, minute = int(parts[0]), int(parts[1])
    return time(hour, minute)  # raises ValueError for out-of-range values


def format_time(value: time) -> str:
    """Format a time as HH:MM."""
    return f"{value.hour:02d}:{value.minute:02d}"


def _minutes(value: time) -> int:
    return value.hour * 60 + value.minute


def minutes_since_start(start: time, end: time, now: time) -> int | None:
    """Return how many minutes ago the window opened, or None if `now` is outside it.

    Windows are inclusive on both ends at minute granularity and may span midnight.
    A window whose start equals its end covers the whole day.
    """
    s, e, n = _minutes(start), _minutes(end), _minutes(now)
    if s == e:
        return (n - s) % MINUTES_PER_DAY
    length = (e - s) % MINUTES_PER_DAY
    elapsed = (n - s) % MINUTES_PER_DAY
    return elapsed if elapsed <= length else None


def in_window(start: time, end: time, now: time) -> bool:
    """Return True if `now` falls inside the window."""
    return minutes_since_start(start, end, now) is not None


@dataclass(frozen=True, slots=True)
class WindowMatch[T]:
    """The window that applies right now."""

    index: int
    item: T


def active_window[T: Windowed](items: Sequence[T], now: time) -> WindowMatch[T] | None:
    """Pick the window that applies at `now`.

    If several windows match (for example 07:00-18:00 and 18:00-23:59 at 18:00),
    the one that started most recently wins, so hand-overs happen exactly at the
    start time of the next window. Ties keep the configured order.
    """
    best: WindowMatch[T] | None = None
    best_elapsed = MINUTES_PER_DAY + 1
    for index, item in enumerate(items):
        elapsed = minutes_since_start(item.start, item.end, now)
        if elapsed is not None and elapsed < best_elapsed:
            best, best_elapsed = WindowMatch(index, item), elapsed
    return best
