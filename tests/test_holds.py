from __future__ import annotations

import time

import pytest

from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.holds import (
    DEFAULT_HOLD_SECONDS,
    MAX_HOLD_SECONDS,
    HoldRequest,
    HoldWatchdog,
    validate_hold_seconds,
)


def _request(kind: str = "key", identity: str = "W") -> HoldRequest:
    return HoldRequest(target="user-desktop", kind=kind, identity=identity)


def test_hold_seconds_defaults_to_five_minutes_and_accepts_bounded_overrides() -> None:
    assert DEFAULT_HOLD_SECONDS == 300

    assert validate_hold_seconds(1) == 1
    assert validate_hold_seconds(MAX_HOLD_SECONDS) == MAX_HOLD_SECONDS

    for value in (0, -1, MAX_HOLD_SECONDS + 1, True, 1.5):
        with pytest.raises(InteractionError) as error:
            validate_hold_seconds(value)

        assert error.value.code == "invalid_hold_seconds"


def test_hold_watchdog_releases_at_the_deadline() -> None:
    released: list[HoldRequest] = []
    watchdog = HoldWatchdog(release=released.append)

    watchdog.schedule(_request(), seconds=1)
    assert watchdog.pending() == [_request()]
    watchdog.cancel(_request())

    watchdog.schedule(_request(), seconds=1)
    deadline = time.monotonic() + 5.0
    while not released and time.monotonic() < deadline:
        time.sleep(0.01)

    assert released == [_request()]
    assert watchdog.pending() == []


def test_hold_watchdog_cancel_prevents_the_automatic_release() -> None:
    released: list[HoldRequest] = []
    watchdog = HoldWatchdog(release=released.append)

    watchdog.schedule(_request(kind="button", identity="left"), seconds=1)
    watchdog.cancel(_request(kind="button", identity="left"))

    deadline = time.monotonic() + 0.3
    while time.monotonic() < deadline and not released:
        time.sleep(0.01)

    assert released == []
    assert watchdog.pending() == []


def test_hold_watchdog_reschedules_and_swallows_release_failures() -> None:
    attempts: list[HoldRequest] = []

    def failing_release(request: HoldRequest) -> None:
        attempts.append(request)
        raise InteractionError("target_gone", "The target stopped.")

    watchdog = HoldWatchdog(release=failing_release)

    watchdog.schedule(_request(), seconds=1)
    watchdog.schedule(_request(), seconds=1)
    assert watchdog.pending() == [_request()]

    deadline = time.monotonic() + 5.0
    while not attempts and time.monotonic() < deadline:
        time.sleep(0.01)

    assert attempts == [_request()]
    assert watchdog.pending() == []
