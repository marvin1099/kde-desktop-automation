from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from kde_desktop_automation.errors import InteractionError

DEFAULT_HOLD_SECONDS = 300
MIN_HOLD_SECONDS = 1
MAX_HOLD_SECONDS = 86_400


@dataclass(frozen=True, slots=True)
class HoldRequest:
    """Identify one held input by target and pressed button or key chord."""

    target: str
    kind: str
    identity: str


def validate_hold_seconds(hold_seconds: int) -> int:
    if (
        isinstance(hold_seconds, bool)
        or not isinstance(hold_seconds, int)
        or not MIN_HOLD_SECONDS <= hold_seconds <= MAX_HOLD_SECONDS
    ):
        raise InteractionError(
            "invalid_hold_seconds",
            "Hold seconds must be an integer from 1 through 86400; the default is 300 "
            "(five minutes).",
            details={"hold_seconds": hold_seconds},
        )
    return hold_seconds


class HoldWatchdog:
    """Release held inputs automatically at their declared deadline."""

    def __init__(self, release: Callable[[HoldRequest], None]) -> None:
        self._release = release
        self._lock = threading.Lock()
        self._timers: dict[HoldRequest, threading.Timer] = {}

    def schedule(self, request: HoldRequest, *, seconds: int) -> None:
        """Arm an automatic release, replacing any pending timer for the same input."""
        self.cancel(request)
        timer = threading.Timer(float(seconds), self._fire, args=(request,))
        timer.daemon = True
        with self._lock:
            self._timers[request] = timer
        timer.start()

    def cancel(self, request: HoldRequest) -> None:
        """Drop the pending automatic release, for example after an explicit up call."""
        with self._lock:
            timer = self._timers.pop(request, None)
        if timer is not None:
            timer.cancel()

    def pending(self) -> list[HoldRequest]:
        with self._lock:
            return list(self._timers)

    def _fire(self, request: HoldRequest) -> None:
        with self._lock:
            self._timers.pop(request, None)
        # The target may already be stopped; a held input dies with its session.
        with suppress(Exception):
            self._release(request)
