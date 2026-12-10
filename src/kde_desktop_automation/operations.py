from __future__ import annotations

import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from math import isfinite
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from kde_desktop_automation.backends.kwin_input import (
    DEFAULT_DRAG_DURATION_MS,
    DEFAULT_DRAG_END_PAUSE_MS,
    DEFAULT_DRAG_HOLD_MS,
)
from kde_desktop_automation.backends.media_players import MprisBackend
from kde_desktop_automation.backends.pipewire_audio import PipeWireAudioBackend
from kde_desktop_automation.backends.power_inhibitors import (
    DEFAULT_POWER_INHIBITOR_SECONDS,
    PowerInhibitorManager,
    power_inhibitor_capabilities,
)
from kde_desktop_automation.backends.user_desktop import UserDesktopBackend
from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.holds import (
    DEFAULT_HOLD_SECONDS,
    HoldRequest,
    HoldWatchdog,
    validate_hold_seconds,
)
from kde_desktop_automation.paths import RuntimePaths
from kde_desktop_automation.process import find_executable, run_command
from kde_desktop_automation.regions import RegionStore
from kde_desktop_automation.sessions import SessionManager

USER_DESKTOP = "user-desktop"
_DISPLAY_COVERAGE_TOLERANCE = 2.0


_HOLD_WATCHDOG: HoldWatchdog | None = None
_HOLD_WATCHDOG_LOCK = threading.Lock()


def _default_hold_watchdog() -> HoldWatchdog:
    global _HOLD_WATCHDOG
    with _HOLD_WATCHDOG_LOCK:
        if _HOLD_WATCHDOG is None:
            _HOLD_WATCHDOG = HoldWatchdog(release=_release_held_input)
        return _HOLD_WATCHDOG


def _release_held_input(request: HoldRequest) -> None:
    # Imported lazily: operations imports this module's watchdog at load time.
    from kde_desktop_automation.operations import DesktopOperations

    operations = DesktopOperations(request.target)
    if request.kind == "button":
        operations.input_button_up(button=request.identity)
    else:
        operations.input_key_up(request.identity)


class DesktopOperations:
    """Shared target-aware desktop operations used by CLI and MCP transports."""

    def __init__(
        self,
        session: str | None = None,
        *,
        manager: SessionManager | None = None,
        manager_factory: Callable[[], SessionManager] | None = None,
        user_desktop: UserDesktopBackend | None = None,
        user_desktop_factory: Callable[[], UserDesktopBackend] | None = None,
        region_store: RegionStore | None = None,
        hold_watchdog: HoldWatchdog | None = None,
        power_inhibitor_factory: (
            Callable[[Path, Mapping[str, str]], PowerInhibitorManager] | None
        ) = None,
    ) -> None:
        self._power_inhibitor_factory = power_inhibitor_factory or PowerInhibitorManager
        self._hold_watchdog = hold_watchdog or _default_hold_watchdog()
        self._region_store = region_store
        self._session_id: str | None
        self._manager: SessionManager | None
        self._user_desktop: UserDesktopBackend | None
        if session == USER_DESKTOP:
            self._session_id = None
            self._manager = None
            self._user_desktop = user_desktop or (user_desktop_factory or UserDesktopBackend)()
            return

        self._manager = manager or (manager_factory or self._default_manager)()
        selected = session
        if selected is None:
            configured_session = os.environ.get("KDE_DESKTOP_SESSION")
            if configured_session == USER_DESKTOP:
                raise InteractionError(
                    "user_desktop_requires_explicit_selection",
                    "KDE_DESKTOP_SESSION may select only a managed private session. "
                    "Select the live desktop explicitly with --session user-desktop "
                    "or session='user-desktop' in MCP.",
                )
            selected = (
                configured_session
                if configured_session is not None
                else self._manager.default_session_id()
            )
            if selected is None:
                raise InteractionError(
                    "private_default_session_unset",
                    "No private session is selected. Set KDE_DESKTOP_SESSION, configure a "
                    "private default, or pass a session ID (--session in CLI); live "
                    "desktop access always requires explicit selection.",
                )
        if not isinstance(selected, str) or not selected:
            raise InteractionError(
                "invalid_session_selector",
                "The session selector must be a managed session ID or 'user-desktop'.",
            )
        self._session_id = selected
        self._user_desktop = None

    @staticmethod
    def _default_manager() -> SessionManager:
        return SessionManager(RuntimePaths.from_environment())

    @property
    def session_id(self) -> str | None:
        return self._session_id

    def window_list(self) -> dict[str, Any]:
        if self._user_desktop is not None:
            return self._user_desktop.list_windows()
        return self._private_manager().list_windows(self._private_session_id())

    def window_find(self, *, app_id: str | None, title: str | None) -> dict[str, Any]:
        if self._user_desktop is not None:
            return self._user_desktop.find_window(app_id=app_id, title=title)
        return self._private_manager().find_window(
            self._private_session_id(), app_id=app_id, title=title
        )

    def window_inspect(self, window_id: str) -> dict[str, Any]:
        if self._user_desktop is not None:
            return self._user_desktop.inspect_window(window_id)
        return self._private_manager().inspect_window(self._private_session_id(), window_id)

    def window_active(self) -> dict[str, Any]:
        """Read the selected target's active window without sending any input."""
        if self._user_desktop is not None:
            result = self._user_desktop.active_window()
        else:
            result = self._private_manager().active_window(self._private_session_id())
        return result | {
            "note": "Read-only active-window query; no input was sent.",
        }

    def window_activate(
        self,
        window_id: str,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.activate_window(window_id)
        return self._private_manager().activate_window(self._private_session_id(), window_id)

    def window_set_minimized(
        self,
        window_id: str,
        minimized: bool,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.set_window_minimized(window_id, minimized)
        return self._private_manager().set_window_minimized(
            self._private_session_id(), window_id, minimized
        )

    def window_set_fullscreen(
        self,
        window_id: str,
        fullscreen: bool,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.set_window_fullscreen(window_id, fullscreen)
        return self._private_manager().set_window_fullscreen(
            self._private_session_id(), window_id, fullscreen
        )

    def window_set_maximized(
        self,
        window_id: str,
        maximized: bool,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.set_window_maximized(window_id, maximized)
        return self._private_manager().set_window_maximized(
            self._private_session_id(), window_id, maximized
        )

    def window_set_geometry(
        self,
        window_id: str,
        x: int,
        y: int,
        width: int,
        height: int,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.set_window_geometry(window_id, x, y, width, height)
        return self._private_manager().set_window_geometry(
            self._private_session_id(), window_id, x, y, width, height
        )

    def pointer_position(self) -> dict[str, Any]:
        if self._user_desktop is not None:
            position = self._user_desktop.pointer_position()
        else:
            position = self._private_manager().pointer_position(self._private_session_id())
        displays = self.display_list()["displays"]
        position["display_name"] = _display_for_point(position, displays)
        return position

    def observe(
        self,
        *,
        screenshot_output: Path | None = None,
        overwrite: bool = False,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        """Collect one target-scoped desktop snapshot for an inspect/act/verify loop."""
        windows_result = self.window_list()
        displays_result = self.display_list()
        windows = windows_result["windows"]
        displays = displays_result["displays"]
        screenshot: dict[str, Any] | None = None
        mapping: dict[str, Any] | None = None
        if screenshot_output is not None:
            screenshot = self.screenshot(
                screenshot_output, overwrite=overwrite, max_width=max_width
            )
            mapping = _screenshot_mapping(screenshot, displays)

        try:
            pointer: dict[str, Any] = {"available": True} | self.pointer_position()
        except InteractionError as exc:
            pointer = {
                "available": False,
                "error": {"code": exc.code, "message": exc.message},
            }

        active_window = next((window for window in windows if window.get("active") is True), None)
        return {
            "target": self._target(),
            "snapshot_id": f"snapshot-{uuid4().hex}",
            "observed_at": datetime.now(UTC).isoformat(),
            "interaction_context": {
                "keyboard_focus_window_id": (
                    None if active_window is None else active_window.get("window_id")
                ),
                "focus_semantics": "KWin active window; focused child control is not exposed",
                "pointer": pointer,
            },
            "window_count": len(windows),
            "windows": windows,
            "display_count": len(displays),
            "displays": displays,
            "screenshot": screenshot,
            "screenshot_mapping": mapping,
            "session_lease": self._lease_info(),
            "limitations": [
                "Accessibility elements and focused child controls are not currently exposed.",
                "A screenshot-to-desktop transform is only returned for a single display.",
                (
                    "Screenshots may include rendered cursor sprites from nested viewers; "
                    "the separate pointer field is the authoritative pointer location."
                ),
            ],
        }

    def window_wait(
        self,
        *,
        app_id: str | None,
        title: str | None,
        timeout: float = 10.0,
        fullscreen: bool = False,
        fills_display: bool = False,
    ) -> dict[str, Any]:
        if not _is_finite_number(timeout) or timeout < 0.1 or timeout > 60.0:
            raise InteractionError(
                "invalid_timeout",
                "Window wait timeout must be between 0.1 and 60 seconds.",
                details={"timeout_seconds": timeout},
            )
        if fullscreen and fills_display:
            raise InteractionError(
                "invalid_wait_predicate",
                "Choose either KWin fullscreen state or geometry that fills a display.",
                details={"fullscreen": fullscreen, "fills_display": fills_display},
            )
        wait_condition: dict[str, bool] | None = None
        if fullscreen:
            wait_condition = {"fullscreen": True}
        elif fills_display:
            wait_condition = {"fills_display": True}
        started = time.monotonic()
        deadline = started + timeout
        last_observation: dict[str, Any] | None = None
        while True:
            try:
                result = self.window_find(app_id=app_id, title=title)
                window = result["window"]
                display_records = self.display_list()["displays"] if fills_display else []
                matched_displays = (
                    _displays_covered_by_window(window, display_records) if fills_display else []
                )
                last_observation = result | {"matched_displays": matched_displays}
                if (
                    wait_condition is None
                    or (fullscreen and window.get("fullscreen") is True)
                    or (fills_display and bool(matched_displays))
                ):
                    waited_result = result | {
                        "waited_seconds": round(time.monotonic() - started, 3)
                    }
                    if wait_condition is not None:
                        waited_result["wait_condition"] = wait_condition
                    if fills_display:
                        waited_result["matched_displays"] = matched_displays
                    return waited_result
            except InteractionError as exc:
                if exc.code != "window_not_found":
                    raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise InteractionError(
                    "window_wait_timeout",
                    "The requested window state was not observed before the timeout.",
                    details={
                        "app_id": app_id,
                        "title": title,
                        "timeout_seconds": timeout,
                        "session": self._session_id or USER_DESKTOP,
                        "wait_condition": wait_condition,
                        "last_observation": last_observation,
                    },
                ) from None
            time.sleep(min(0.2, remaining))

    def input_key(
        self,
        window_id: str,
        chord: str,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.send_key(window_id, chord)
        return self._private_manager().send_key_to_window(
            self._private_session_id(), window_id, chord
        )

    def input_type(
        self,
        window_id: str,
        text: str,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.send_text(window_id, text)
        return self._private_manager().send_text_to_window(
            self._private_session_id(), window_id, text
        )

    def input_click(
        self,
        window_id: str,
        x: float,
        y: float,
        *,
        button: str = "left",
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )
        if self._user_desktop is not None:
            return self._user_desktop.click_window(window_id, x, y, button=button)
        return self._private_manager().click_window(
            self._private_session_id(), window_id, x, y, button=button
        )

    def _settle_evidence(self, seconds: int) -> dict[str, Any]:
        """Collect bounded post-action verification evidence for an input."""
        time.sleep(seconds)
        evidence: dict[str, Any] = {"settle_seconds": seconds}
        try:
            evidence["active_window"] = self.window_active().get("window")
        except InteractionError as exc:
            evidence["active_window_error"] = {"code": exc.code, "message": exc.message}
        try:
            evidence["pointer"] = self.pointer_position()
        except InteractionError as exc:
            evidence["pointer_error"] = {"code": exc.code, "message": exc.message}
        try:
            windows = self.window_list()["windows"]
            evidence["windows"] = {
                "count": len(windows),
                "titles": [
                    window.get("title")
                    for window in windows
                    if isinstance(window.get("title"), str)
                ],
            }
        except InteractionError as exc:
            evidence["windows_error"] = {"code": exc.code, "message": exc.message}
        return evidence

    def _maybe_settle(self, result: dict[str, Any], settle_seconds: int) -> dict[str, Any]:
        if settle_seconds <= 0:
            return result
        return result | {"settle": self._settle_evidence(settle_seconds)}

    def input_click_at(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        _validate_settle_seconds(settle_seconds)
        if self._user_desktop is not None:
            result = self._user_desktop.click_at(x, y, button=button)
        else:
            result = self._private_manager().click(self._private_session_id(), x, y, button=button)
        return self._maybe_settle(result, settle_seconds)

    def input_drag(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        *,
        button: str = "left",
        steps: int = 8,
        duration_ms: int = DEFAULT_DRAG_DURATION_MS,
        hold_ms: int = DEFAULT_DRAG_HOLD_MS,
        end_pause_ms: int = DEFAULT_DRAG_END_PAUSE_MS,
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        _validate_settle_seconds(settle_seconds)
        if self._user_desktop is not None:
            result = self._user_desktop.drag_at(
                start_x,
                start_y,
                end_x,
                end_y,
                button=button,
                steps=steps,
                duration_ms=duration_ms,
                hold_ms=hold_ms,
                end_pause_ms=end_pause_ms,
            )
        else:
            result = self._private_manager().drag(
                self._private_session_id(),
                start_x,
                start_y,
                end_x,
                end_y,
                button=button,
                steps=steps,
                duration_ms=duration_ms,
                hold_ms=hold_ms,
                end_pause_ms=end_pause_ms,
            )
        return self._maybe_settle(result, settle_seconds)

    def input_health_check(self) -> dict[str, Any]:
        """Move the pointer one pixel, read the position back, and report input paths."""
        result: dict[str, Any] = {
            "target": self._target(),
            "action": "input-health-check",
            "semantics": {
                "ok_means": (
                    "input receipts report events submitted to the compositor, "
                    "not delivery to an application"
                ),
            },
            "troubleshooting": {
                "submitted_but_application_unchanged": (
                    "Suspect the remote input stack and restart it out-of-band; "
                    "do not retry inputs blindly."
                ),
            },
            "keyboard": {
                "delivery_verifiable": False,
                "note": (
                    "There is no application-independent keyboard readback; verify typed "
                    "text in the target application."
                ),
            },
        }
        try:
            before = self.pointer_position()
        except InteractionError as exc:
            result["pointer"] = {
                "available": False,
                "error": {"code": exc.code, "message": exc.message},
            }
            result["pointer_delivery_verified"] = None
            return result

        pointer: dict[str, Any] = {"available": True, "before": before}
        result["pointer"] = pointer
        target = self._pointer_probe_target(before)
        if target is None:
            pointer["delivery_verified"] = None
            pointer["note"] = (
                "Pointer readback succeeded but no containing display was found; "
                "motion was not submitted."
            )
            result["pointer_delivery_verified"] = None
            return result

        pointer["requested_move"] = target | {"space": "logical-desktop-pixels"}
        try:
            self._submit_pointer_move(target["x"], target["y"])
        except InteractionError as exc:
            pointer["error"] = {"code": exc.code, "message": exc.message}
            result["pointer_delivery_verified"] = None
            return result
        try:
            after_move = self.pointer_position()
        except InteractionError as exc:
            pointer["after_move_error"] = {"code": exc.code, "message": exc.message}
            result["pointer_delivery_verified"] = None
            return result
        pointer["after_move"] = after_move
        delivery_verified = (
            after_move.get("x") == target["x"] and after_move.get("y") == target["y"]
        )
        pointer["delivery_verified"] = delivery_verified
        result["pointer_delivery_verified"] = delivery_verified
        try:
            self._submit_pointer_move(before["x"], before["y"])
            restored = self.pointer_position()
            pointer["restored"] = restored
            pointer["restore_verified"] = (
                restored.get("x") == before["x"] and restored.get("y") == before["y"]
            )
        except InteractionError as exc:
            pointer["restore_error"] = {"code": exc.code, "message": exc.message}
        return result

    def input_key_down(
        self,
        chord: str,
        *,
        hold_seconds: int = DEFAULT_HOLD_SECONDS,
    ) -> dict[str, Any]:
        """Press a key or chord at the target's current focus and leave it held."""
        seconds = validate_hold_seconds(hold_seconds)
        if self._user_desktop is not None:
            result = self._user_desktop.key_down(chord)
        else:
            result = self._private_manager().key_down(self._private_session_id(), chord)
        self._hold_watchdog.schedule(
            HoldRequest(target=self._target_id(), kind="key", identity=chord.upper()),
            seconds=seconds,
        )
        return result | {
            "planned_hold_seconds": seconds,
            "auto_release": (
                "released automatically at the deadline unless the matching key-up is "
                "submitted earlier; the auto-release timer lives in the calling process"
            ),
        }

    def input_key_up(self, chord: str) -> dict[str, Any]:
        """Release a held key or chord at the target's current focus."""
        if self._user_desktop is not None:
            result = self._user_desktop.key_up(chord)
        else:
            result = self._private_manager().key_up(self._private_session_id(), chord)
        self._hold_watchdog.cancel(
            HoldRequest(target=self._target_id(), kind="key", identity=chord.upper())
        )
        return result

    def input_button_down(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        hold_seconds: int = DEFAULT_HOLD_SECONDS,
    ) -> dict[str, Any]:
        """Move to a global logical pixel and press the button, leaving it held."""
        seconds = validate_hold_seconds(hold_seconds)
        if self._user_desktop is not None:
            result = self._user_desktop.button_down(x, y, button=button)
        else:
            result = self._private_manager().button_down(
                self._private_session_id(),
                x,
                y,
                button,
            )
        self._hold_watchdog.schedule(
            HoldRequest(target=self._target_id(), kind="button", identity=button.lower()),
            seconds=seconds,
        )
        return result | {
            "planned_hold_seconds": seconds,
            "auto_release": (
                "released automatically at the deadline unless the matching button-up is "
                "submitted earlier; the auto-release timer lives in the calling process"
            ),
        }

    def input_button_up(
        self,
        *,
        button: str = "left",
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        """Release a held pointer button without moving the pointer."""
        _validate_settle_seconds(settle_seconds)
        if self._user_desktop is not None:
            result = self._user_desktop.button_up(button=button)
        else:
            result = self._private_manager().button_up(self._private_session_id(), button)
        self._hold_watchdog.cancel(
            HoldRequest(target=self._target_id(), kind="button", identity=button.lower())
        )
        return self._maybe_settle(result, settle_seconds)

    def input_move(
        self,
        x: int,
        y: int,
        *,
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        """Move the pointer without changing button state; usable between down and up."""
        _validate_settle_seconds(settle_seconds)
        if self._user_desktop is not None:
            result = self._user_desktop.move_pointer(x, y)
        else:
            result = self._private_manager().move_pointer(self._private_session_id(), x, y)
        result = result | {
            "note": "Pointer motion only; button state is unchanged. "
            "Usable between button-down and button-up."
        }
        return self._maybe_settle(result, settle_seconds)

    def display_list(self) -> dict[str, Any]:
        if self._user_desktop is not None:
            displays = self._user_desktop.list_displays()
            return {
                "target": {"kind": USER_DESKTOP},
                "count": len(displays),
                "displays": displays,
            }
        session_id = self._private_session_id()
        displays = self._private_manager().displays(session_id)
        return {
            "target": {"kind": "agent-session", "session_id": session_id},
            "count": len(displays),
            "displays": displays,
        }

    def region_create(
        self,
        *,
        display_name: str,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        _validate_region_rectangle(x, y, width, height)
        displays = self.display_list()["displays"]
        display = _find_display(displays, display_name)
        if x + width > display["width"] or y + height > display["height"]:
            raise InteractionError(
                "invalid_region_bounds",
                "The requested region must fit entirely within its selected output.",
                details={
                    "display_name": display_name,
                    "display": {
                        "width": display["width"],
                        "height": display["height"],
                    },
                    "region": {"x": x, "y": y, "width": width, "height": height},
                },
            )
        record = self._regions().create(
            target=self._target_id(),
            display_name=display_name,
            x=x,
            y=y,
            width=width,
            height=height,
        )
        return self._public_region(
            {
                "record": record,
                "display": display,
                "x": display["x"] + x,
                "y": display["y"] + y,
                "width": width,
                "height": height,
            }
        )

    def region_create_window(
        self,
        window_id: str,
        *,
        x: int = 0,
        y: int = 0,
        width: int | None = None,
        height: int | None = None,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        """Create a region anchored to a window; local coordinates follow it."""
        if any(type(value) is not int for value in (x, y)) or x < 0 or y < 0:
            raise InteractionError(
                "invalid_region_geometry",
                "Window-local region offsets must be non-negative integers.",
                details={"x": x, "y": y},
            )
        if (width is not None and (type(width) is not int or width < 1)) or (
            height is not None and (type(height) is not int or height < 1)
        ):
            raise InteractionError(
                "invalid_region_geometry",
                "Window-local region dimensions must be positive integers.",
                details={"width": width, "height": height},
            )
        window = self.window_inspect(window_id)["window"]
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
            observed_window=window,
        )
        frame = _window_frame_geometry(window)
        local_width = frame["width"] - x if width is None else width
        local_height = frame["height"] - y if height is None else height
        if x + local_width > frame["width"] or y + local_height > frame["height"]:
            raise InteractionError(
                "invalid_region_bounds",
                "The window-local region must fit within the anchor window's frame.",
                details={
                    "window_id": window["window_id"],
                    "window_frame": frame,
                    "region": {"x": x, "y": y, "width": local_width, "height": local_height},
                },
            )
        raw_app_id = window.get("app_id")
        raw_pid = window.get("pid")
        record = self._regions().create_window(
            target=self._target_id(),
            window_id=str(window["window_id"]),
            app_id=raw_app_id if isinstance(raw_app_id, str) and raw_app_id else None,
            pid=(
                raw_pid
                if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0
                else None
            ),
            x=x,
            y=y,
            width=local_width,
            height=local_height,
        )
        return self._public_region(self._resolve_region(record["region_id"]))

    def region_rebind(
        self,
        region_id: str,
        window_id: str,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        """Attach an existing window-anchored region to a new window."""
        record = self._regions().get(region_id)
        self._require_target_id(record)
        if record.get("kind") != "window":
            raise InteractionError(
                "invalid_region_kind",
                "Only window-anchored regions can be rebound; recreate output regions.",
                details={"region_id": region_id, "kind": record.get("kind")},
            )
        window = self.window_inspect(window_id)["window"]
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
            observed_window=window,
        )
        _window_frame_geometry(window)
        raw_app_id = window.get("app_id")
        raw_pid = window.get("pid")
        updated = self._regions().update(
            {
                **record,
                "window_id": str(window["window_id"]),
                "app_id": raw_app_id if isinstance(raw_app_id, str) and raw_app_id else None,
                "pid": (
                    raw_pid
                    if isinstance(raw_pid, int) and not isinstance(raw_pid, bool) and raw_pid > 0
                    else None
                ),
            }
        )
        return self._public_region(self._resolve_region(updated["region_id"]))

    def region_list(self) -> dict[str, Any]:
        records = self._regions().list(target=self._target_id())
        return {
            "target": self._target(),
            "count": len(records),
            "regions": [
                self._public_region({"record": record, "display": None}) for record in records
            ],
        }

    def region_show(self, region_id: str) -> dict[str, Any]:
        resolved = self._resolve_region(region_id)
        return self._public_region(resolved)

    def _region_capture(
        self,
        region_id: str,
        capture_path: Path,
        *,
        overwrite: bool = True,
        max_width: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Capture one fresh region screenshot and return the resolved region with it."""
        resolved = self._resolve_region(region_id)
        if self._user_desktop is not None:
            capture = self._user_desktop.screenshot_area(
                capture_path,
                x=resolved["x"],
                y=resolved["y"],
                width=resolved["width"],
                height=resolved["height"],
                overwrite=overwrite,
                max_width=max_width,
            )
        else:
            capture = self._private_manager().screenshot_area(
                self._private_session_id(),
                capture_path,
                x=resolved["x"],
                y=resolved["y"],
                width=resolved["width"],
                height=resolved["height"],
                overwrite=overwrite,
                max_width=max_width,
            )
        return resolved, capture

    def region_observe(
        self,
        region_id: str,
        *,
        screenshot_output: Path,
        overwrite: bool = False,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        """Capture a region and return only the structured context intersecting it."""
        resolved, screenshot = self._region_capture(
            region_id,
            screenshot_output,
            overwrite=overwrite,
            max_width=max_width,
        )
        return self._region_observation(resolved, screenshot, max_width)

    def _region_observation(
        self, resolved: dict[str, Any], screenshot: dict[str, Any], max_width: int | None
    ) -> dict[str, Any]:
        desktop_x = resolved["x"]
        desktop_y = resolved["y"]
        region_width = resolved["width"]
        region_height = resolved["height"]

        region_bounds = {
            "x": desktop_x,
            "y": desktop_y,
            "width": region_width,
            "height": region_height,
        }
        windows_result = self.window_list()
        windows = _windows_intersecting_region(windows_result["windows"], region_bounds)
        active_window = next(
            (window for window in windows_result["windows"] if window.get("active") is True),
            None,
        )
        visible_window_ids = {window.get("window_id") for window in windows}
        active_window_id = None if active_window is None else active_window.get("window_id")
        active_window_in_region = (
            None
            if active_window is None
            else active_window_id is not None and active_window_id in visible_window_ids
        )
        try:
            pointer_position = self.pointer_position()
            pointer_x, pointer_y = pointer_position.get("x"), pointer_position.get("y")
            inside = (
                _is_finite_number(pointer_x)
                and _is_finite_number(pointer_y)
                and desktop_x <= pointer_x < desktop_x + region_width
                and desktop_y <= pointer_y < desktop_y + region_height
            )
            pointer: dict[str, Any] = {
                "available": True,
                "inside_region": bool(inside),
            }
            if inside:
                pointer.update(
                    {
                        "x": pointer_x - desktop_x,
                        "y": pointer_y - desktop_y,
                        "coordinate_space": "region-local-logical-pixels",
                    }
                )
        except InteractionError as exc:
            pointer = {
                "available": False,
                "error": {"code": exc.code, "message": exc.message},
            }

        public_region = self._public_region(resolved)
        screenshot_scale = screenshot.get("scale")
        return {
            "target": self._target(),
            "region": public_region,
            "snapshot_id": f"snapshot-{uuid4().hex}",
            "observed_at": datetime.now(UTC).isoformat(),
            "interaction_context": {
                "keyboard_focus_window_id": (
                    active_window_id if active_window_in_region is True else None
                ),
                "keyboard_focus_window_in_region": active_window_in_region,
                "focus_semantics": (
                    "KWin active window; its ID is included only when it intersects this region"
                ),
                "pointer": pointer,
            },
            "window_count": len(windows),
            "windows": windows,
            "display_count": 1,
            "displays": [resolved["display"]],
            "screenshot": screenshot,
            "wait_baseline": {
                "region_id": public_region["region_id"],
                "max_width": max_width,
                "content_sha256": screenshot.get("content_sha256"),
            },
            "screenshot_mapping": {
                "status": "region_capture",
                "screenshot_space": "screenshot-pixels",
                "region_space": "region-local-logical-pixels",
                "region_origin": {"x": desktop_x, "y": desktop_y},
                "scale": screenshot_scale,
                "screenshot_pixels_per_logical_pixel": screenshot_scale,
            },
            "session_lease": self._lease_info(),
            "limitations": [
                (
                    "Only windows intersecting this region are included; child controls are not "
                    "exposed."
                ),
                (
                    "The original window frame is retained as desktop_geometry; pointer "
                    "coordinates are region-local."
                ),
                "Screenshot, window, and pointer data are sampled sequentially, not atomically.",
            ],
        }

    def region_delete(self, region_id: str) -> dict[str, Any]:
        record = self._regions().get(region_id)
        self._require_target_id(record)
        self._regions().delete(region_id)
        return {
            "target": self._target(),
            "region_id": region_id,
            "deleted": True,
        }

    def region_click_at(
        self,
        region_id: str,
        x: int | None = None,
        y: int | None = None,
        *,
        button: str = "left",
        settle_seconds: int = 0,
        cell: str | None = None,
        cell_width: int | None = None,
        cell_height: int | None = None,
    ) -> dict[str, Any]:
        _validate_settle_seconds(settle_seconds)
        resolved = self._resolve_region(region_id)
        if cell is not None or cell_width is not None or cell_height is not None:
            if (
                x is not None
                or y is not None
                or type(cell_width) is not int
                or type(cell_height) is not int
                or cell_width < 1
                or cell_height < 1
            ):
                raise InteractionError(
                    "invalid_region_coordinate",
                    "Cell clicks require cell, cell_width, and cell_height and no x/y.",
                    details={"cell": cell, "x": x, "y": y},
                )
            local_x, local_y = _parse_grid_cell(
                cell or "",
                cell_width,
                cell_height,
                resolved["width"],
                resolved["height"],
            )
            x, y = local_x, local_y
        if x is None or y is None:
            raise InteractionError(
                "invalid_region_coordinate",
                "Provide either region-local x/y or a grid cell with cell_width/cell_height.",
            )
        _validate_region_point(region_id, resolved["width"], resolved["height"], x, y)
        desktop_x = resolved["x"] + x
        desktop_y = resolved["y"] + y
        result = self.input_click_at(desktop_x, desktop_y, button=button)
        merged = result | {
            "region_id": region_id,
            "region_local_point": {"x": x, "y": y},
            "desktop_point": {"x": desktop_x, "y": desktop_y},
        }
        if cell is not None:
            merged = merged | {
                "cell": cell,
                "cell_size": {"width": cell_width, "height": cell_height},
            }
        return self._maybe_settle(merged, settle_seconds)

    def region_drag(
        self,
        region_id: str,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        *,
        button: str = "left",
        steps: int = 8,
        duration_ms: int = DEFAULT_DRAG_DURATION_MS,
        hold_ms: int = DEFAULT_DRAG_HOLD_MS,
        end_pause_ms: int = DEFAULT_DRAG_END_PAUSE_MS,
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        _validate_settle_seconds(settle_seconds)
        resolved = self._resolve_region(region_id)
        _validate_region_point(region_id, resolved["width"], resolved["height"], start_x, start_y)
        _validate_region_point(region_id, resolved["width"], resolved["height"], end_x, end_y)
        origin_x = resolved["x"]
        origin_y = resolved["y"]
        result = self.input_drag(
            origin_x + start_x,
            origin_y + start_y,
            origin_x + end_x,
            origin_y + end_y,
            button=button,
            steps=steps,
            duration_ms=duration_ms,
            hold_ms=hold_ms,
            end_pause_ms=end_pause_ms,
        )
        return self._maybe_settle(
            result
            | {
                "region_id": region_id,
                "region_local_path": {
                    "start": {"x": start_x, "y": start_y},
                    "end": {"x": end_x, "y": end_y},
                },
                "desktop_path": {
                    "start": {"x": origin_x + start_x, "y": origin_y + start_y},
                    "end": {"x": origin_x + end_x, "y": origin_y + end_y},
                },
            },
            settle_seconds,
        )

    def region_wait(
        self,
        region_id: str,
        *,
        timeout: float = 10.0,
        baseline: Mapping[str, Any] | None = None,
        screenshot_output: Path | None = None,
    ) -> dict[str, Any]:
        """Wait until the region's captured content differs from its initial frame."""
        if not _is_finite_number(timeout) or timeout < 0.1 or timeout > 60.0:
            raise InteractionError(
                "invalid_timeout",
                "Region wait timeout must be between 0.1 and 60 seconds.",
                details={"timeout_seconds": timeout},
            )
        max_width = None
        initial_sha = None
        if baseline is not None:
            initial_sha = baseline.get("content_sha256")
            max_width = baseline.get("max_width")
            if (
                baseline.get("region_id") != region_id
                or not isinstance(initial_sha, str)
                or not re.fullmatch(r"[0-9a-f]{64}", initial_sha)
                or (
                    max_width is not None
                    and (type(max_width) is not int or not 1 <= max_width <= 7680)
                )
            ):
                raise InteractionError(
                    "invalid_region_baseline",
                    "Pass the wait_baseline returned by an observation of this same region.",
                )
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="kde-region-wait-") as temporary_dir:
            capture_path = screenshot_output or Path(temporary_dir) / "region.png"
            while True:
                resolved, capture = self._region_capture(
                    region_id, capture_path, max_width=max_width
                )
                current_sha = capture["content_sha256"]
                if initial_sha is None:
                    initial_sha = current_sha
                remaining = timeout - (time.monotonic() - started)
                changed = current_sha != initial_sha and capture.get("source_all_zero") is not True
                if changed or remaining <= 0.0:
                    break
                time.sleep(min(0.25, remaining))
            if screenshot_output is None:
                capture = capture | {"path": None}
            result = {
                "region_id": region_id,
                "changed": changed,
                "initial_sha256": initial_sha,
                "last_sha256": current_sha,
                "timeout_seconds": timeout,
                "waited_seconds": round(time.monotonic() - started, 3),
                "observation": self._region_observation(resolved, capture, max_width),
            }
            if changed:
                result["changed_sha256"] = current_sha
            return result

    def region_ocr(
        self,
        region_id: str,
        *,
        lang: str | None = None,
        min_confidence: float = 40.0,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        """Run space-aware OCR over a fresh region capture; tokens are advisory coordinates.

        The capture defaults to native resolution: downscaling starves tesseract on
        small UI text (tokens are small JSON, so context does not motivate it).
        """
        _validate_ocr_lang(lang)
        if (
            isinstance(min_confidence, bool)
            or not isinstance(min_confidence, (int, float))
            or not isfinite(min_confidence)
            or not 0.0 <= min_confidence <= 100.0
        ):
            raise InteractionError(
                "invalid_ocr_confidence",
                "min_confidence must be a number from 0 through 100.",
                details={"min_confidence": min_confidence},
            )
        tesseract = shutil.which("tesseract")
        if tesseract is None:
            raise InteractionError(
                "ocr_unavailable",
                "tesseract is required for region OCR; install it (for example "
                "'tesseract-ocr' on Debian/Ubuntu) and retry.",
                details={"executable": "tesseract"},
            )

        with tempfile.TemporaryDirectory(prefix="kde-region-ocr-") as temporary_dir:
            capture_path = Path(temporary_dir) / "region.png"
            resolved, capture = self._region_capture(
                region_id,
                capture_path,
                overwrite=True,
                max_width=max_width,
            )
            command = [tesseract, str(capture_path), "stdout", "tsv"]
            if lang is not None:
                command.insert(1, lang)
                command.insert(1, "-l")
            result = run_command(command, env=os.environ, timeout=60.0)
            if result.returncode != 0:
                raise InteractionError(
                    "ocr_failed",
                    "tesseract could not process the region capture.",
                    details={"reason": result.stderr.strip()[:500]},
                )

        ratio = capture["width"] / resolved["width"]
        words, lines = _parse_tesseract_tsv(
            result.stdout,
            pixel_ratio=ratio,
            origin_x=resolved["x"],
            origin_y=resolved["y"],
            min_confidence=float(min_confidence),
        )
        return {
            "region_id": region_id,
            "region": self._public_region(resolved),
            "words": words,
            "lines": lines,
            "word_count": len(words),
            "line_count": len(lines),
            "pixel_ratio": ratio,
            "mapping": {
                "screenshot_space": "screenshot-pixels",
                "region_space": "region-local-logical-pixels",
                "pixels_per_logical_pixel": ratio,
            },
            "min_confidence": min_confidence,
            "lang": lang,
            "capture": capture,
            "note": (
                "OCR tokens are advisory coordinates, not actionable controls. Click via "
                "region-local or desktop coordinates and verify with settle_seconds or "
                "kde_region_wait."
            ),
        }

    def region_grid(
        self,
        region_id: str,
        *,
        cell_width: int,
        cell_height: int,
    ) -> dict[str, Any]:
        """Tile the region into positional rectangle targets for uniform UIs."""
        if (
            any(type(value) is not int for value in (cell_width, cell_height))
            or cell_width < 1
            or cell_height < 1
            or cell_width > 32_768
            or cell_height > 32_768
        ):
            raise InteractionError(
                "invalid_grid_cell",
                "Grid cell dimensions must be positive integers.",
                details={"cell_width": cell_width, "cell_height": cell_height},
            )
        resolved = self._resolve_region(region_id)
        cols = resolved["width"] // cell_width
        rows = resolved["height"] // cell_height
        if cols < 1 or rows < 1:
            raise InteractionError(
                "invalid_grid_cell",
                "The cell size must not exceed the region size.",
                details={
                    "cell": {"width": cell_width, "height": cell_height},
                    "region_size": {
                        "width": resolved["width"],
                        "height": resolved["height"],
                    },
                },
            )
        cell_count = rows * cols
        cells_enumerated = cell_count <= 256
        cells: list[dict[str, Any]] = []
        if cells_enumerated:
            for index in range(cell_count):
                row, col = divmod(index, cols)
                center_local_x = col * cell_width + cell_width // 2
                center_local_y = row * cell_height + cell_height // 2
                cells.append(
                    {
                        "cell": f"r{row},c{col}",
                        "row": row,
                        "col": col,
                        "box": {
                            "x": col * cell_width,
                            "y": row * cell_height,
                            "width": cell_width,
                            "height": cell_height,
                            "coordinate_space": "region-local-logical-pixels",
                        },
                        "center_region_local": {"x": center_local_x, "y": center_local_y},
                        "center_desktop": {
                            "x": resolved["x"] + center_local_x,
                            "y": resolved["y"] + center_local_y,
                        },
                    }
                )
        return {
            "region_id": region_id,
            "region": self._public_region(resolved),
            "cell": {"width": cell_width, "height": cell_height},
            "grid": {"rows": rows, "cols": cols},
            "cell_count": cell_count,
            "cells": cells,
            "cells_enumerated": cells_enumerated,
            "note": (
                "Grid cells tile from the region's top-left corner; any remainder at the "
                "right or bottom edge is not part of a cell. Cell names are positional, "
                "not semantic: verify effects after clicking and re-check when the layout "
                "changes."
            ),
        }

    def screenshot(
        self,
        output: Path,
        *,
        overwrite: bool = False,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        if self._user_desktop is not None:
            return self._user_desktop.screenshot(output, overwrite=overwrite, max_width=max_width)
        return self._private_manager().screenshot(
            self._private_session_id(), output, overwrite=overwrite, max_width=max_width
        )

    def _regions(self) -> RegionStore:
        if self._region_store is None:
            if self._manager is not None:
                root = self._manager.paths.regions_root
            else:
                root = RuntimePaths.from_environment().regions_root
            self._region_store = RegionStore(root)
        return self._region_store

    def _submit_pointer_move(self, x: int, y: int) -> None:
        if self._user_desktop is not None:
            self._user_desktop.move_pointer(x, y)
            return
        self._private_manager().move_pointer(self._private_session_id(), x, y)

    def _pointer_probe_target(self, position: dict[str, Any]) -> dict[str, int] | None:
        """Return a one-pixel probe point that stays inside the pointer's display."""
        x, y = position.get("x"), position.get("y")
        if not (_is_finite_number(x) and _is_finite_number(y)):
            return None
        point_x = int(cast("int | float", x))
        point_y = int(cast("int | float", y))
        step_x, step_y = 1, 1
        display_name = position.get("display_name")
        if isinstance(display_name, str):
            display = next(
                (
                    display
                    for display in self.display_list()["displays"]
                    if display.get("name") == display_name
                ),
                None,
            )
            if display is not None:
                if point_x >= display["x"] + display["width"] - 1:
                    step_x = -1
                if point_y >= display["y"] + display["height"] - 1:
                    step_y = -1
        return {"x": point_x + step_x, "y": point_y + step_y}

    def _lease_info(self) -> dict[str, Any] | None:
        """Summarize the private session's remaining lease, or None for other targets."""
        if self._user_desktop is not None:
            return None
        try:
            record = self._private_manager().get_session(self._private_session_id())
        except InteractionError:
            return None
        expires_at = record.get("expires_at")
        lease_indefinite = record.get("lease_indefinite")
        if expires_at is None and lease_indefinite is not True:
            return None
        remaining_seconds: int | None = None
        if isinstance(expires_at, str):
            try:
                expiry = datetime.fromisoformat(expires_at)
                remaining_seconds = max(0, int((expiry - datetime.now(UTC)).total_seconds()))
            except ValueError:
                remaining_seconds = None
        return {
            "expires_at": expires_at,
            "lease_indefinite": lease_indefinite,
            "remaining_seconds": remaining_seconds,
            "extend": (
                "kde_session_extend session_id=... duration_seconds=... in MCP, or "
                "`kde-desktop session extend SESSION_ID --duration SECONDS` in the CLI"
            ),
        }

    def _target_id(self) -> str:
        return USER_DESKTOP if self._user_desktop is not None else self._private_session_id()

    def _require_target_id(self, record: dict[str, Any]) -> None:
        expected = self._target_id()
        if record.get("target") != expected:
            raise InteractionError(
                "region_target_mismatch",
                "The region belongs to a different desktop target.",
                details={
                    "region_id": record.get("region_id"),
                    "expected_target": expected,
                    "actual_target": record.get("target"),
                },
            )

    def _resolve_region(self, region_id: str) -> dict[str, Any]:
        record = self._regions().get(region_id)
        self._require_target_id(record)
        if record.get("kind") == "window":
            return self._resolve_anchored_region(record)
        displays = self.display_list()["displays"]
        try:
            display = _find_display(displays, record["display_name"])
        except InteractionError as exc:
            if exc.code != "display_not_found":
                raise
            raise InteractionError(
                "stale_region",
                "The output associated with this region is no longer available.",
                details={"region_id": region_id, "display_name": record["display_name"]},
            ) from exc
        if (
            record["x"] + record["width"] > display["width"]
            or record["y"] + record["height"] > display["height"]
        ):
            raise InteractionError(
                "stale_region",
                "The region no longer fits within its output's current geometry.",
                details={
                    "region_id": region_id,
                    "display_name": record["display_name"],
                    "region": {
                        "x": record["x"],
                        "y": record["y"],
                        "width": record["width"],
                        "height": record["height"],
                    },
                    "display": {
                        "width": display["width"],
                        "height": display["height"],
                    },
                },
            )
        return {
            "record": record,
            "display": display,
            "x": display["x"] + record["x"],
            "y": display["y"] + record["y"],
            "width": record["width"],
            "height": record["height"],
        }

    def _resolve_anchored_region(self, record: dict[str, Any]) -> dict[str, Any]:
        window = self._inspect_anchor_window(record)
        frame = _window_frame_geometry(window)
        origin_x = frame["x"] + record["x"]
        origin_y = frame["y"] + record["y"]
        width = min(record["width"], frame["x"] + frame["width"] - origin_x)
        height = min(record["height"], frame["y"] + frame["height"] - origin_y)
        if width < 1 or height < 1:
            raise InteractionError(
                "stale_region",
                "The anchor window no longer fits the region rectangle. "
                "Rebind or recreate the region.",
                details={
                    "region_id": record["region_id"],
                    "window_id": record["window_id"],
                    "window_frame": frame,
                    "region": {
                        "x": record["x"],
                        "y": record["y"],
                        "width": record["width"],
                        "height": record["height"],
                    },
                },
            )
        display = self._display_for_rect(origin_x, origin_y, width, height)
        return {
            "record": record,
            "display": display,
            "x": origin_x,
            "y": origin_y,
            "width": width,
            "height": height,
            "window": window,
        }

    def _inspect_anchor_window(self, record: dict[str, Any]) -> dict[str, Any]:
        window_id = record["window_id"]
        try:
            window = cast("dict[str, Any]", self.window_inspect(window_id)["window"])
        except InteractionError as exc:
            raise InteractionError(
                "stale_target",
                "The region's anchor window no longer exists. List windows and rebind "
                "or recreate the region.",
                details={"region_id": record["region_id"], "window_id": window_id},
            ) from exc
        expected = {"app_id": record.get("app_id"), "pid": record.get("pid")}
        mismatches = {
            field: {"expected": value, "observed": window.get(field)}
            for field, value in expected.items()
            if value is not None and window.get(field) != value
        }
        if mismatches:
            raise InteractionError(
                "stale_target",
                "The anchor window no longer matches the region's recorded identity. "
                "Rebind the region to the current window.",
                details={
                    "region_id": record["region_id"],
                    "window_id": window_id,
                    "mismatches": mismatches,
                },
            )
        return window

    def _display_for_rect(
        self,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> dict[str, Any] | None:
        displays = cast("list[dict[str, Any]]", self.display_list()["displays"])
        if not displays:
            return None
        center_x = x + width / 2
        center_y = y + height / 2
        for display in displays:
            if (
                display["x"] <= center_x < display["x"] + display["width"]
                and display["y"] <= center_y < display["y"] + display["height"]
            ):
                return display
        best_overlap = -1
        best = displays[0]
        for display in displays:
            overlap_x = max(
                0, min(x + width, display["x"] + display["width"]) - max(x, display["x"])
            )
            overlap_y = max(
                0, min(y + height, display["y"] + display["height"]) - max(y, display["y"])
            )
            overlap = overlap_x * overlap_y
            if overlap > best_overlap:
                best_overlap = overlap
                best = display
        return best

    def _public_region(self, resolved: dict[str, Any]) -> dict[str, Any]:
        record = resolved["record"]
        display = resolved.get("display")
        self._require_target_id(record)
        kind = record.get("kind", "output")
        result: dict[str, Any] = {
            "region_id": record["region_id"],
            "target": self._target(),
            "kind": kind,
            "geometry": {
                "x": record["x"],
                "y": record["y"],
                "width": record["width"],
                "height": record["height"],
                "coordinate_space": (
                    "window-local-logical-pixels"
                    if kind == "window"
                    else "display-local-logical-pixels"
                ),
            },
        }
        if kind == "output":
            result["display_name"] = record["display_name"]
        else:
            anchor: dict[str, Any] = {
                "kind": "window",
                "window_id": record["window_id"],
                "app_id": record.get("app_id"),
                "pid": record.get("pid"),
            }
            window = resolved.get("window")
            if window is not None:
                anchor["window_title"] = window.get("title")
                anchor["window_geometry"] = _window_frame_geometry(window) | {
                    "coordinate_space": "logical-desktop-pixels"
                }
            result["anchor"] = anchor
        if display is not None:
            result["desktop_geometry"] = {
                "x": resolved["x"],
                "y": resolved["y"],
                "width": resolved["width"],
                "height": resolved["height"],
                "coordinate_space": "logical-desktop-pixels",
            }
        return result

    def screenshot_window(
        self,
        window_id: str,
        output: Path,
        *,
        overwrite: bool = False,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
        include_shadow: bool = True,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        """Capture an exact window directly without activating it."""
        before = self.window_inspect(window_id)["window"]
        self._check_window_precondition(
            window_id,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
            observed_window=before,
        )
        if self._user_desktop is not None:
            capture = self._user_desktop.screenshot_window(
                window_id,
                output,
                overwrite=overwrite,
                include_shadow=include_shadow,
                max_width=max_width,
            )
        else:
            capture = self._private_manager().screenshot_window(
                self._private_session_id(),
                window_id,
                output,
                overwrite=overwrite,
                include_shadow=include_shadow,
                max_width=max_width,
            )
        after = self.window_inspect(window_id)["window"]
        if before.get("window_id") != after.get("window_id"):
            raise InteractionError(
                "screenshot_target_changed",
                "The selected window identity changed while KWin captured it.",
                details={
                    "window_id": window_id,
                    "output": str(output),
                    "window_id_after_capture": after.get("window_id"),
                },
            )

        target = capture.get("target")
        if not isinstance(target, dict):
            target = {}
        return capture | {
            "target": target | {"window_id": after["window_id"]},
            "window": after,
            "focus_changed": before.get("active") != after.get("active"),
            "target_window_verified": True,
            "note": (
                "KWin Screenshot2 captured the selected window directly without activating it. "
                "Focus may still change independently during capture. Window decorations are "
                "included."
            ),
        }

    def capabilities(self) -> dict[str, Any]:
        capabilities = (
            _media_capabilities()
            | _audio_capabilities(live_target=self._user_desktop is not None)
            | power_inhibitor_capabilities(live_target=self._user_desktop is not None)
        )
        if self._user_desktop is not None:
            result = self._user_desktop.capabilities()
            result["capabilities"] = result["capabilities"] | capabilities
            return result
        session = self._private_manager().get_session(self._private_session_id())
        if session["status"] != "running":
            raise InteractionError(
                "session_not_running",
                "The configured private target is not running.",
                details={"session_id": self._private_session_id(), "status": session["status"]},
            )
        return {
            "target": {"kind": "agent-session", "session_id": self._private_session_id()},
            "capabilities": session["capabilities"] | capabilities,
            "window_management_protocol_version": session["window_management_protocol_version"],
            "input_protocol_version": session["input_protocol_version"],
            "limitations": [
                *session["limitations"],
                "MPRIS uses playerctl on the selected session bus; "
                "player availability is checked per call",
            ],
        }

    def _check_window_precondition(
        self,
        window_id: str,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
        observed_window: dict[str, Any] | None = None,
    ) -> None:
        if expected_app_id is None and expected_pid is None:
            return
        if expected_app_id is not None and (
            not isinstance(expected_app_id, str)
            or not expected_app_id
            or len(expected_app_id) > 512
        ):
            raise InteractionError(
                "invalid_window_precondition",
                "Expected app ID must be a non-empty string of at most 512 characters.",
                details={"expected_app_id": expected_app_id},
            )
        if expected_pid is not None and (
            isinstance(expected_pid, bool) or not isinstance(expected_pid, int) or expected_pid <= 0
        ):
            raise InteractionError(
                "invalid_window_precondition",
                "Expected PID must be a positive integer.",
                details={"expected_pid": expected_pid},
            )

        current = observed_window or self.window_inspect(window_id)["window"]
        observed = {"app_id": current.get("app_id"), "pid": current.get("pid")}
        expected = {"app_id": expected_app_id, "pid": expected_pid}
        mismatches = {
            field: {"expected": value, "observed": observed[field]}
            for field, value in expected.items()
            if value is not None and observed[field] != value
        }
        if mismatches:
            raise InteractionError(
                "stale_target",
                "The selected window no longer matches the supplied identity precondition.",
                details={
                    "window_id": current.get("window_id", window_id),
                    "expected_identity": {
                        key: value for key, value in expected.items() if value is not None
                    },
                    "observed_identity": observed,
                    "mismatches": mismatches,
                },
            )

    def media_players(self) -> dict[str, Any]:
        return self._media_backend().list_players(target=self._target())

    def media_inspect(self, player: str) -> dict[str, Any]:
        return self._media_backend().inspect_player(player, target=self._target())

    def media_control(
        self,
        player: str,
        action: str,
        *,
        seconds: float | None = None,
    ) -> dict[str, Any]:
        return self._media_backend().control_player(
            player,
            action,
            target=self._target(),
            seconds=seconds,
        )

    def media_seek_to(self, player: str, position_seconds: float) -> dict[str, Any]:
        return self._media_backend().seek_to_player(
            player,
            position_seconds,
            target=self._target(),
        )

    def media_seek_by(self, player: str, seconds: float) -> dict[str, Any]:
        return self._media_backend().seek_by_player(
            player,
            seconds,
            target=self._target(),
        )

    def media_wait_for_status(
        self,
        player: str,
        expected_status: str,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        return self._media_backend().wait_for_status(
            player,
            expected_status,
            timeout=timeout,
            target=self._target(),
        )

    def audio_list(self) -> dict[str, Any]:
        return self._pipewire_audio_backend().list_audio(target=self._target())

    def audio_set_default(self, direction: str, device_name: str) -> dict[str, Any]:
        return self._pipewire_audio_backend().set_default(
            direction,
            device_name,
            target=self._target(),
        )

    def audio_set_volume(
        self,
        direction: str,
        device_name: str,
        volume_percent: float,
    ) -> dict[str, Any]:
        return self._pipewire_audio_backend().set_volume(
            direction,
            device_name,
            volume_percent,
            target=self._target(),
        )

    def audio_set_mute(self, direction: str, device_name: str, muted: bool) -> dict[str, Any]:
        return self._pipewire_audio_backend().set_mute(
            direction,
            device_name,
            muted,
            target=self._target(),
        )

    def audio_wait_for_mute(
        self,
        direction: str,
        device_name: str,
        muted: bool,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        return self._pipewire_audio_backend().wait_for_mute(
            direction,
            device_name,
            muted,
            timeout=timeout,
            target=self._target(),
        )

    def audio_route_stream(
        self,
        stream_id: int,
        sink_name: str,
        *,
        application_name: str,
        process_id: int | None = None,
    ) -> dict[str, Any]:
        return self._pipewire_audio_backend().route_stream(
            stream_id,
            sink_name,
            application_name=application_name,
            process_id=process_id,
            target=self._target(),
        )

    def power_inhibit(
        self,
        inhibitor: str,
        *,
        duration_seconds: int = DEFAULT_POWER_INHIBITOR_SECONDS,
        reason: str | None = None,
    ) -> dict[str, Any]:
        result = self._power_inhibitor_backend().inhibit(
            inhibitor,
            duration_seconds=duration_seconds,
            reason=reason,
        )
        return result | {"target": self._target()}

    def power_list_inhibitors(self) -> dict[str, Any]:
        inhibitors = self._power_inhibitor_backend().list()
        return {
            "target": self._target(),
            "count": len(inhibitors),
            "inhibitors": inhibitors,
        }

    def power_release_inhibitor(self, inhibitor_id: str) -> dict[str, Any]:
        result = self._power_inhibitor_backend().release(inhibitor_id)
        return result | {"target": self._target()}

    def _private_manager(self) -> SessionManager:
        if self._manager is None:
            raise InteractionError("invalid_target", "No private session manager is selected.")
        return self._manager

    def _private_session_id(self) -> str:
        if self._session_id is None:
            raise InteractionError("invalid_target", "No managed private session is selected.")
        return self._session_id

    def _media_backend(self) -> MprisBackend:
        if self._user_desktop is not None:
            environ = self._user_desktop.environ
        else:
            environ = self._private_manager().runtime_environment(self._private_session_id())
        return MprisBackend(environ)

    def _pipewire_audio_backend(self) -> PipeWireAudioBackend:
        if self._user_desktop is None:
            raise InteractionError(
                "audio_requires_live_target",
                "PipeWire audio operations are live-desktop only; explicitly select "
                "--session user-desktop.",
                details={"selected_session": self._session_id},
            )
        return PipeWireAudioBackend(self._user_desktop.environ)

    def _power_inhibitor_backend(self) -> PowerInhibitorManager:
        if self._user_desktop is None:
            raise InteractionError(
                "power_inhibitors_require_live_target",
                "Power inhibitors affect the current host and are live-desktop only; "
                "explicitly select --session user-desktop.",
                details={"selected_session": self._session_id},
            )
        paths = RuntimePaths.from_environment(self._user_desktop.environ)
        return self._power_inhibitor_factory(
            paths.power_inhibitors_root,
            self._user_desktop.environ,
        )

    def _target(self) -> dict[str, str]:
        if self._user_desktop is not None:
            return {"kind": USER_DESKTOP}
        return {"kind": "agent-session", "session_id": self._private_session_id()}


def _displays_covered_by_window(
    window: dict[str, Any],
    displays: list[dict[str, Any]],
) -> list[str]:
    """Return displays fully covered by logical-pixel window geometry (2px tolerance)."""
    geometry = window.get("geometry")
    if not isinstance(geometry, dict):
        return []
    if geometry.get("coordinate_space") != "logical-desktop-pixels":
        return []
    fields = ("x", "y", "width", "height")
    values = [geometry.get(field) for field in fields]
    if not all(_is_finite_number(value) for value in values):
        return []
    x, y, width, height = (float(cast(int | float, value)) for value in values)
    if width <= 0 or height <= 0:
        return []

    right = x + width
    bottom = y + height
    matches: list[str] = []
    for display in displays:
        if display.get("coordinate_space") != "logical-desktop-pixels":
            continue
        display_values = [display.get(field) for field in fields]
        if not all(_is_finite_number(value) for value in display_values):
            continue
        display_x, display_y, display_width, display_height = (
            float(cast(int | float, value)) for value in display_values
        )
        if display_width <= 0 or display_height <= 0:
            continue
        if (
            x <= display_x + _DISPLAY_COVERAGE_TOLERANCE
            and y <= display_y + _DISPLAY_COVERAGE_TOLERANCE
            and right >= display_x + display_width - _DISPLAY_COVERAGE_TOLERANCE
            and bottom >= display_y + display_height - _DISPLAY_COVERAGE_TOLERANCE
        ):
            name = display.get("name")
            if isinstance(name, str) and name:
                matches.append(name)
    return matches


def _is_finite_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _validate_settle_seconds(seconds: int) -> int:
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 0 <= seconds <= 5:
        raise InteractionError(
            "invalid_settle_seconds",
            "Settle seconds must be an integer from 0 (off) through 5.",
            details={"settle_seconds": seconds},
        )
    return seconds


def _validate_region_rectangle(x: int, y: int, width: int, height: int) -> None:
    if any(type(value) is not int for value in (x, y, width, height)):
        raise InteractionError(
            "invalid_region_geometry",
            "Region coordinates and dimensions must be integers.",
        )
    if (
        x < 0
        or y < 0
        or width < 1
        or height < 1
        or width > 32_768
        or height > 32_768
        or width * height > 16_777_216
    ):
        raise InteractionError(
            "invalid_region_geometry",
            "Region geometry must be positive, non-negative in origin, and within size limits.",
            details={"x": x, "y": y, "width": width, "height": height},
        )


def _find_display(displays: list[dict[str, Any]], name: str) -> dict[str, Any]:
    matches = [display for display in displays if display.get("name") == name]
    if not matches:
        raise InteractionError(
            "display_not_found",
            "No output with the requested name exists in the selected desktop.",
            details={"display_name": name},
        )
    if len(matches) != 1:
        raise InteractionError(
            "display_ambiguous",
            "More than one output has the requested name.",
            details={"display_name": name},
        )
    display = matches[0]
    if any(type(display.get(field)) is not int for field in ("x", "y", "width", "height")):
        raise InteractionError(
            "invalid_backend_data",
            "The selected output has invalid logical geometry.",
            details={"display_name": name},
        )
    return display


def _validate_ocr_lang(lang: str | None) -> None:
    if lang is None:
        return
    if not isinstance(lang, str) or not re.fullmatch(r"[A-Za-z0-9_+-]{1,16}", lang):
        raise InteractionError(
            "invalid_ocr_lang",
            "The OCR language must be a short tesseract language code such as 'eng' or 'deu+eng'.",
            details={"lang": lang},
        )


def _parse_tesseract_tsv(
    tsv: str,
    *,
    pixel_ratio: float,
    origin_x: int,
    origin_y: int,
    min_confidence: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Parse tesseract TSV into space-aware word and line tokens in logical coordinates."""
    words: list[dict[str, Any]] = []
    line_groups: dict[tuple[int, int, int], list[dict[str, Any]]] = {}
    for row in tsv.splitlines():
        fields = row.split("\t")
        if len(fields) != 12 or fields[0] != "5":
            continue
        try:
            left, top, width, height = (int(fields[column]) for column in (6, 7, 8, 9))
            confidence = float(fields[10])
        except ValueError:
            continue
        text = fields[11].strip()
        if not text or confidence < 0 or confidence < min_confidence:
            continue
        box_x = left / pixel_ratio
        box_y = top / pixel_ratio
        box_width = width / pixel_ratio
        box_height = height / pixel_ratio
        center_local = {"x": box_x + box_width / 2, "y": box_y + box_height / 2}
        word: dict[str, Any] = {
            "text": text,
            "confidence": round(confidence, 2),
            "box": {
                "x": box_x,
                "y": box_y,
                "width": box_width,
                "height": box_height,
                "coordinate_space": "region-local-logical-pixels",
            },
            "center_region_local": center_local,
            "center_desktop": {
                "x": origin_x + center_local["x"],
                "y": origin_y + center_local["y"],
            },
        }
        words.append(word)
        key = (int(fields[2]), int(fields[3]), int(fields[4]))
        line_groups.setdefault(key, []).append(word)

    lines: list[dict[str, Any]] = []
    for group_words in line_groups.values():
        group_words.sort(key=lambda word: word["box"]["x"])
        left = min(word["box"]["x"] for word in group_words)
        top = min(word["box"]["y"] for word in group_words)
        right = max(word["box"]["x"] + word["box"]["width"] for word in group_words)
        bottom = max(word["box"]["y"] + word["box"]["height"] for word in group_words)
        center_local = {"x": left + (right - left) / 2, "y": top + (bottom - top) / 2}
        lines.append(
            {
                "text": " ".join(word["text"] for word in group_words),
                "confidence": round(min(word["confidence"] for word in group_words), 2),
                "box": {
                    "x": left,
                    "y": top,
                    "width": right - left,
                    "height": bottom - top,
                    "coordinate_space": "region-local-logical-pixels",
                },
                "center_region_local": center_local,
                "center_desktop": {
                    "x": origin_x + center_local["x"],
                    "y": origin_y + center_local["y"],
                },
            }
        )
    lines.sort(key=lambda line: (line["box"]["y"], line["box"]["x"]))
    return words, lines


def _parse_grid_cell(
    cell: str,
    cell_width: int,
    cell_height: int,
    region_width: int,
    region_height: int,
) -> tuple[int, int]:
    """Return the region-local center point of one grid cell.

    Accepts both the displayed cell name ('r2,c5') and the bare address ('2,5').
    """
    match = re.fullmatch(r"(?:r(\d+)|(\d+))\s*,\s*(?:c(\d+)|(\d+))", cell or "")
    if match is None:
        raise InteractionError(
            "invalid_region_cell",
            "A grid cell must be addressed as 'row,col' or 'rrow,ccol' "
            "(for example '2,5' or 'r2,c5').",
            details={"cell": cell},
        )
    row_text = match.group(1) or match.group(2) or ""
    col_text = match.group(3) or match.group(4) or ""
    row, col = int(row_text), int(col_text)
    cols = region_width // cell_width
    rows = region_height // cell_height
    if not (0 <= row < rows and 0 <= col < cols) or cols < 1 or rows < 1:
        raise InteractionError(
            "region_coordinate_out_of_bounds",
            "The grid cell must lie inside the region for the given cell size.",
            details={
                "cell": cell,
                "grid": {"rows": rows, "cols": cols},
                "cell_size": {"width": cell_width, "height": cell_height},
            },
        )
    return col * cell_width + cell_width // 2, row * cell_height + cell_height // 2


def _validate_region_point(region_id: str, width: int, height: int, x: int, y: int) -> None:
    if type(x) is not int or type(y) is not int:
        raise InteractionError(
            "invalid_region_coordinate",
            "Region-local pointer coordinates must be integers.",
        )
    if not (0 <= x < width and 0 <= y < height):
        raise InteractionError(
            "region_coordinate_out_of_bounds",
            "The pointer coordinate must lie inside the selected region.",
            details={
                "region_id": region_id,
                "point": {"x": x, "y": y},
                "region_size": {"width": width, "height": height},
            },
        )


def _window_frame_geometry(window: dict[str, Any]) -> dict[str, int]:
    """Return the anchor window's frame as integer logical pixels.

    Live KWin reports fractional frames (its D-Bus basis may carry scaled
    fractions); private sessions report integers. Both are accepted and
    rounded.
    """
    geometry = window.get("geometry")
    if (
        not isinstance(geometry, dict)
        or geometry.get("coordinate_space") != "logical-desktop-pixels"
    ):
        raise InteractionError(
            "invalid_backend_data",
            "The anchor window has no usable logical-desktop frame geometry.",
            details={"window_id": window.get("window_id") if isinstance(window, dict) else None},
        )
    values = [geometry.get(field) for field in ("x", "y", "width", "height")]
    if not all(_is_finite_number(value) for value in values):
        raise InteractionError(
            "invalid_backend_data",
            "The anchor window has no usable logical-desktop frame geometry.",
            details={"window_id": window.get("window_id") if isinstance(window, dict) else None},
        )
    x, y, width, height = (int(round(float(cast("int | float", value)))) for value in values)
    if width < 1 or height < 1:
        raise InteractionError(
            "invalid_backend_data",
            "The anchor window frame rounds to an empty rectangle.",
            details={"window_id": window.get("window_id")},
        )
    return {"x": x, "y": y, "width": width, "height": height}


def _windows_intersecting_region(
    windows: list[dict[str, Any]],
    region: dict[str, int],
) -> list[dict[str, Any]]:
    region_right = region["x"] + region["width"]
    region_bottom = region["y"] + region["height"]
    visible: list[dict[str, Any]] = []
    for window in windows:
        geometry = window.get("geometry")
        if (
            not isinstance(geometry, dict)
            or geometry.get("coordinate_space") != "logical-desktop-pixels"
        ):
            continue
        values = [geometry.get(field) for field in ("x", "y", "width", "height")]
        if not all(_is_finite_number(value) for value in values):
            continue
        x, y, width, height = (float(cast(int | float, value)) for value in values)
        if width <= 0 or height <= 0:
            continue
        left = max(x, region["x"])
        top = max(y, region["y"])
        right = min(x + width, region_right)
        bottom = min(y + height, region_bottom)
        if left >= right or top >= bottom:
            continue
        visible_geometry = {
            "x": left - region["x"],
            "y": top - region["y"],
            "width": right - left,
            "height": bottom - top,
            "coordinate_space": "region-local-logical-pixels",
        }
        visible.append(
            window
            | {
                "desktop_geometry": geometry,
                "geometry": visible_geometry,
            }
        )
    return visible


def _display_for_point(
    point: dict[str, Any],
    displays: list[dict[str, Any]],
) -> str | None:
    x, y = point.get("x"), point.get("y")
    if not (_is_finite_number(x) and _is_finite_number(y)):
        return None
    for display in displays:
        values = [display.get(field) for field in ("x", "y", "width", "height")]
        if not all(_is_finite_number(value) for value in values):
            continue
        display_x, display_y, width, height = (float(cast(int | float, value)) for value in values)
        if (
            display_x <= float(cast(int | float, x)) < display_x + width
            and display_y <= float(cast(int | float, y)) < display_y + height
        ):
            name = display.get("name")
            return name if isinstance(name, str) else None
    return None


def _screenshot_mapping(
    screenshot: dict[str, Any],
    displays: list[dict[str, Any]],
) -> dict[str, Any]:
    if len(displays) != 1:
        return {
            "status": "unavailable_for_composite_capture",
            "reason": "The screenshot is a composite of multiple displays.",
        }
    display = displays[0]
    width, height = screenshot.get("width"), screenshot.get("height")
    logical_width, logical_height = display.get("width"), display.get("height")
    if not all(
        _is_finite_number(value) for value in (width, height, logical_width, logical_height)
    ):
        return {
            "status": "unavailable",
            "reason": "Screenshot or display dimensions are missing.",
        }
    pixel_width, pixel_height = float(cast(int | float, width)), float(cast(int | float, height))
    desktop_width = float(cast(int | float, logical_width))
    desktop_height = float(cast(int | float, logical_height))
    if min(pixel_width, pixel_height, desktop_width, desktop_height) <= 0:
        return {
            "status": "unavailable",
            "reason": "Screenshot or display dimensions are invalid.",
        }
    return {
        "status": "single_display_ratio",
        "display_name": display.get("name"),
        "screenshot_space": "screenshot-pixels",
        "desktop_space": "logical-desktop-pixels",
        "screenshot_origin": {"x": 0, "y": 0},
        "desktop_origin": {"x": display.get("x"), "y": display.get("y")},
        "logical_pixels_per_screenshot_pixel": {
            "x": desktop_width / pixel_width,
            "y": desktop_height / pixel_height,
        },
        "formula": (
            "desktop_x = desktop_origin_x + screenshot_x * x_ratio; "
            "desktop_y = desktop_origin_y + screenshot_y * y_ratio"
        ),
    }


def _media_capabilities() -> dict[str, bool]:
    available = find_executable("playerctl") is not None
    return {
        "media.players": available,
        "media.inspect": available,
        "media.control": available,
        "media.seek_by": available,
        "media.seek_to": available,
        "media.wait_for_status": available,
    }


def _audio_capabilities(*, live_target: bool) -> dict[str, bool]:
    available = (
        live_target
        and find_executable("wpctl") is not None
        and find_executable("pactl") is not None
    )
    return {
        "audio.devices": available,
        "audio.default": available,
        "audio.volume": available,
        "audio.mute": available,
        "audio.wait_for_mute": available,
        "audio.route_stream": available,
    }
