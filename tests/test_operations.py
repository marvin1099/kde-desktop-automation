from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest

from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.holds import HoldRequest
from kde_desktop_automation.operations import DesktopOperations
from kde_desktop_automation.regions import RegionStore


class FakeManager:
    def __init__(self, default: str | None = "agent-123456789abc") -> None:
        self.default = default
        self.calls: list[tuple[Any, ...]] = []
        self.capability_record = {
            "status": "running",
            "capabilities": {"window.list": True},
            "window_management_protocol_version": 21,
            "input_protocol_version": 6,
            "limitations": [],
        }

    def default_session_id(self) -> str | None:
        self.calls.append(("default_session_id",))
        return self.default

    def list_windows(self, session_id: str) -> dict[str, Any]:
        self.calls.append(("list_windows", session_id))
        return {"target": {"kind": "agent-session", "session_id": session_id}, "windows": []}

    def inspect_window(self, session_id: str, window_id: str) -> dict[str, Any]:
        self.calls.append(("inspect_window", session_id, window_id))
        return {
            "target": {"kind": "agent-session", "session_id": session_id},
            "window": {
                "window_id": window_id,
                "app_id": "org.kde.kate",
                "pid": 1234,
                "geometry": {
                    "x": 10,
                    "y": 20,
                    "width": 800,
                    "height": 600,
                    "coordinate_space": "logical-desktop-pixels",
                },
            },
        }

    def activate_window(self, session_id: str, window_id: str) -> dict[str, Any]:
        self.calls.append(("activate_window", session_id, window_id))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def find_window(self, session_id: str, *, app_id: str | None, title: str | None):
        self.calls.append(("find_window", session_id, app_id, title))
        return {"target": {"kind": "agent-session", "session_id": session_id}, "window": {}}

    def click(self, session_id: str, x: int, y: int, button: str = "left"):
        self.calls.append(("click", session_id, x, y, button))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def drag(
        self,
        session_id: str,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        *,
        button: str = "left",
        steps: int = 8,
        duration_ms: int = 750,
        hold_ms: int = 100,
        end_pause_ms: int = 250,
    ):
        self.calls.append(
            (
                "drag",
                session_id,
                start_x,
                start_y,
                end_x,
                end_y,
                button,
                steps,
                duration_ms,
                hold_ms,
                end_pause_ms,
            )
        )
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def set_window_minimized(self, session_id: str, window_id: str, minimized: bool):
        self.calls.append(("set_window_minimized", session_id, window_id, minimized))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def set_window_fullscreen(self, session_id: str, window_id: str, fullscreen: bool):
        self.calls.append(("set_window_fullscreen", session_id, window_id, fullscreen))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def set_window_maximized(self, session_id: str, window_id: str, maximized: bool):
        self.calls.append(("set_window_maximized", session_id, window_id, maximized))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def set_window_geometry(self, session_id, window_id, x, y, width, height):
        self.calls.append(("set_window_geometry", session_id, window_id, x, y, width, height))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def pointer_position(self, session_id):
        self.calls.append(("pointer_position", session_id))
        return {"x": 10, "y": 20}

    def displays(self, _session_id):
        self.calls.append(("displays", _session_id))
        return [{"name": "Virtual-0", "x": 0, "y": 0, "width": 1280, "height": 800}]

    def get_session(self, _session_id: str) -> dict[str, Any]:
        return self.capability_record

    def active_window(self, session_id: str) -> dict[str, Any]:
        self.calls.append(("active_window", session_id))
        return {
            "target": {"kind": "agent-session", "session_id": session_id},
            "window": {"window_id": "window-active", "active": True},
        }

    def button_down(self, session_id: str, x: int, y: int, button: str):
        self.calls.append(("button_down", session_id, x, y, button))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def button_up(self, session_id: str, button: str):
        self.calls.append(("button_up", session_id, button))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def key_down(self, session_id: str, chord: str):
        self.calls.append(("key_down", session_id, chord))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def key_up(self, session_id: str, chord: str):
        self.calls.append(("key_up", session_id, chord))
        return {"target": {"kind": "agent-session", "session_id": session_id}}

    def move_pointer(self, session_id: str, x: int, y: int):
        self.calls.append(("move_pointer", session_id, x, y))
        return {
            "target": {"kind": "agent-session", "session_id": session_id},
            "requested_point": {"x": x, "y": y},
        }


class FakeUserDesktop:
    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.active_window_id: str | None = None
        self.window_identity = {"app_id": "org.kde.kate", "pid": 1234}
        self.pointer = {"x": 15, "y": 25}
        self.move_ignored = False
        self.screenshot_payloads: list[bytes] | None = None
        self.window_records: dict[str, dict[str, Any]] = {}
        self.missing_windows: set[str] = set()
        self.display_geometry = {
            "name": "DP-1",
            "x": 0,
            "y": 0,
            "width": 1920,
            "height": 1080,
        }
        self.windows: list[dict[str, Any]] = []

    def list_windows(self) -> dict[str, Any]:
        self.calls.append(("list_windows",))
        return {
            "target": {"kind": "user-desktop"},
            "count": len(self.windows),
            "windows": self.windows,
        }

    def click_at(self, x: int, y: int, button: str = "left") -> dict[str, Any]:
        self.calls.append(("click_at", x, y, button))
        return {"target": {"kind": "user-desktop"}}

    def drag_at(
        self,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        *,
        button: str = "left",
        steps: int = 8,
        duration_ms: int = 750,
        hold_ms: int = 100,
        end_pause_ms: int = 250,
    ) -> dict[str, Any]:
        self.calls.append(
            (
                "drag_at",
                start_x,
                start_y,
                end_x,
                end_y,
                button,
                steps,
                duration_ms,
                hold_ms,
                end_pause_ms,
            )
        )
        return {"target": {"kind": "user-desktop"}}

    def set_window_minimized(self, window_id: str, minimized: bool) -> dict[str, Any]:
        self.calls.append(("set_window_minimized", window_id, minimized))
        return {"target": {"kind": "user-desktop", "window_id": window_id}}

    def set_window_fullscreen(self, window_id: str, fullscreen: bool) -> dict[str, Any]:
        self.calls.append(("set_window_fullscreen", window_id, fullscreen))
        return {"target": {"kind": "user-desktop", "window_id": window_id}}

    def set_window_maximized(self, window_id: str, maximized: bool) -> dict[str, Any]:
        self.calls.append(("set_window_maximized", window_id, maximized))
        return {"target": {"kind": "user-desktop", "window_id": window_id}}

    def set_window_geometry(self, window_id, x, y, width, height):
        self.calls.append(("set_window_geometry", window_id, x, y, width, height))
        return {"target": {"kind": "user-desktop", "window_id": window_id}}

    def inspect_window(self, window_id: str) -> dict[str, Any]:
        self.calls.append(("inspect_window", window_id))
        if window_id in self.missing_windows:
            raise InteractionError(
                "stale_target",
                "The selected window no longer exists in the live KDE session.",
                details={"window_id": window_id},
            )
        anchored = self.window_records.get(window_id)
        if anchored is not None:
            return {"target": {"kind": "user-desktop"}, "window": anchored}
        return {
            "target": {"kind": "user-desktop"},
            "window": {
                "window_id": window_id,
                "active": self.active_window_id == window_id,
                **self.window_identity,
            },
        }

    def activate_window(self, window_id: str) -> dict[str, Any]:
        self.calls.append(("activate_window", window_id))
        self.active_window_id = window_id
        return {"active_window_verified": True}

    def screenshot_window(
        self,
        window_id: str,
        output: Path,
        *,
        overwrite: bool = False,
        include_shadow: bool = True,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            ("screenshot_window", window_id, str(output), overwrite, include_shadow, max_width)
        )
        return {
            "target": {"kind": "user-desktop", "window_id": window_id},
            "path": str(output),
            "capture_mode": "window",
            "coordinate_space": "screenshot-pixels",
        }

    def screenshot_area(
        self,
        output: Path,
        *,
        x: int,
        y: int,
        width: int,
        height: int,
        overwrite: bool = False,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        self.calls.append(
            ("screenshot_area", str(output), x, y, width, height, overwrite, max_width)
        )
        payload = self.screenshot_payloads.pop(0) if self.screenshot_payloads else b"cropped"
        output.write_bytes(payload)
        return {
            "target": {"kind": "user-desktop"},
            "path": str(output),
            "capture_mode": "area",
            "logical_area": {"x": x, "y": y, "width": width, "height": height},
            "width": width,
            "height": height,
            "scale": 1.0,
            "content_sha256": sha256(payload).hexdigest(),
        }

    def pointer_position(self):
        self.calls.append(("pointer_position",))
        return dict(self.pointer)

    def move_pointer(self, x: int, y: int):
        self.calls.append(("move_pointer", x, y))
        if not self.move_ignored:
            self.pointer = {"x": x, "y": y}
        return {"target": {"kind": "user-desktop"}, "requested_point": {"x": x, "y": y}}

    def active_window(self) -> dict[str, Any]:
        self.calls.append(("active_window",))
        return {
            "target": {"kind": "user-desktop"},
            "window": (
                None
                if self.active_window_id is None
                else {"window_id": self.active_window_id, "active": True}
            ),
        }

    def button_down(self, x: int, y: int, button: str = "left") -> dict[str, Any]:
        self.calls.append(("button_down", x, y, button))
        return {"target": {"kind": "user-desktop"}, "button_state": "pressed"}

    def button_up(self, button: str = "left") -> dict[str, Any]:
        self.calls.append(("button_up", button))
        return {"target": {"kind": "user-desktop"}, "button_state": "released"}

    def key_down(self, chord: str) -> dict[str, Any]:
        self.calls.append(("key_down", chord))
        return {"target": {"kind": "user-desktop"}, "key_state": "pressed"}

    def key_up(self, chord: str) -> dict[str, Any]:
        self.calls.append(("key_up", chord))
        return {"target": {"kind": "user-desktop"}, "key_state": "released"}

    def list_displays(self):
        self.calls.append(("list_displays",))
        return [self.display_geometry]


def test_private_default_target_is_resolved_without_live_desktop_fallback(monkeypatch) -> None:
    monkeypatch.delenv("KDE_DESKTOP_SESSION", raising=False)
    manager = FakeManager()
    live_desktop = FakeUserDesktop()

    operations = DesktopOperations(
        manager=manager,  # type: ignore[arg-type]
        user_desktop=live_desktop,  # type: ignore[arg-type]
    )
    result = operations.window_list()

    assert result["target"] == {"kind": "agent-session", "session_id": manager.default}
    assert manager.calls == [("default_session_id",), ("list_windows", manager.default)]
    assert live_desktop.calls == []


def test_missing_private_default_fails_closed(monkeypatch) -> None:
    monkeypatch.delenv("KDE_DESKTOP_SESSION", raising=False)
    manager = FakeManager(default=None)
    live_desktop = FakeUserDesktop()

    with pytest.raises(InteractionError) as error:
        DesktopOperations(
            manager=manager,  # type: ignore[arg-type]
            user_desktop=live_desktop,  # type: ignore[arg-type]
        )

    assert error.value.code == "private_default_session_unset"
    assert live_desktop.calls == []


def test_region_click_uses_region_local_coordinates_and_checks_bounds(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.display_geometry["x"] = -1920
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create(
        display_name="DP-1",
        x=25,
        y=40,
        width=300,
        height=200,
    )

    operations.region_click_at(region["region_id"], 3, 4)

    assert backend.calls == [
        ("list_displays",),
        ("list_displays",),
        ("click_at", -1892, 44, "left"),
    ]
    with pytest.raises(InteractionError) as error:
        operations.region_click_at(region["region_id"], 300, 4)
    assert error.value.code == "region_coordinate_out_of_bounds"
    with pytest.raises(InteractionError) as error:
        operations.region_create(
            display_name="DP-1",
            x=1900,
            y=0,
            width=21,
            height=10,
        )
    assert error.value.code == "invalid_region_bounds"

    # Existing desktop-global coordinates remain unchanged by the region feature.
    operations.input_click_at(10, 20)
    assert backend.calls[-1] == ("click_at", 10, 20, "left")


def test_region_observe_captures_only_the_region_and_localizes_pointer(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.windows = [
        {
            "window_id": "window-inside",
            "active": True,
            "geometry": {
                "x": 20,
                "y": 30,
                "width": 20,
                "height": 10,
                "coordinate_space": "logical-desktop-pixels",
            },
        },
        {
            "window_id": "window-outside",
            "geometry": {
                "x": 200,
                "y": 300,
                "width": 20,
                "height": 10,
                "coordinate_space": "logical-desktop-pixels",
            },
        },
    ]
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create(
        display_name="DP-1",
        x=10,
        y=20,
        width=100,
        height=80,
    )

    observed = operations.region_observe(
        region["region_id"],
        screenshot_output=tmp_path / "region.png",
    )

    assert observed["region"]["region_id"] == region["region_id"]
    assert observed["interaction_context"]["keyboard_focus_window_in_region"] is True
    assert observed["interaction_context"]["keyboard_focus_window_id"] == "window-inside"
    assert observed["interaction_context"]["pointer"] == {
        "available": True,
        "inside_region": True,
        "x": 5,
        "y": 5,
        "coordinate_space": "region-local-logical-pixels",
    }
    assert observed["window_count"] == 1
    assert observed["windows"][0]["window_id"] == "window-inside"
    assert observed["windows"][0]["geometry"] == {
        "x": 10.0,
        "y": 10.0,
        "width": 20.0,
        "height": 10.0,
        "coordinate_space": "region-local-logical-pixels",
    }
    assert observed["windows"][0]["desktop_geometry"]["x"] == 20
    assert ("screenshot_area", str(tmp_path / "region.png"), 10, 20, 100, 80, False, None) in (
        backend.calls
    )
    assert (tmp_path / "region.png").read_bytes() == b"cropped"


def test_region_handle_can_be_reused_listed_and_deleted_across_operations(tmp_path) -> None:
    region_root = tmp_path / "regions"
    backend = FakeUserDesktop()
    creator = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(region_root),
    )
    region = creator.region_create(
        display_name="DP-1",
        x=5,
        y=7,
        width=80,
        height=60,
    )
    other_process_view = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(region_root),
    )

    assert other_process_view.region_list()["count"] == 1
    assert other_process_view.region_show(region["region_id"])["desktop_geometry"] == {
        "x": 5,
        "y": 7,
        "width": 80,
        "height": 60,
        "coordinate_space": "logical-desktop-pixels",
    }
    record = region_root / f"{region['region_id']}.json"
    assert record.stat().st_mode & 0o777 == 0o600
    assert other_process_view.region_delete(region["region_id"])["deleted"] is True

    with pytest.raises(InteractionError) as error:
        creator.region_show(region["region_id"])
    assert error.value.code == "region_not_found"


def test_private_region_is_bound_to_its_session_and_rejects_another_target(tmp_path) -> None:
    store = RegionStore(tmp_path / "regions")
    manager = FakeManager()
    operations = DesktopOperations(
        manager.default,
        manager=manager,  # type: ignore[arg-type]
        region_store=store,
    )
    region = operations.region_create(
        display_name="Virtual-0",
        x=100,
        y=50,
        width=300,
        height=200,
    )

    operations.region_click_at(region["region_id"], 10, 20)

    assert ("click", manager.default, 110, 70, "left") in manager.calls
    other_target = DesktopOperations(
        "agent-abcdef123456",
        manager=FakeManager(),  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    with pytest.raises(InteractionError) as error:
        other_target.region_click_at(region["region_id"], 10, 20)
    assert error.value.code == "region_target_mismatch"


def test_region_drag_translates_local_path_and_rejects_outside_endpoint(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.display_geometry.update({"x": 500, "y": -200})
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create(
        display_name="DP-1",
        x=40,
        y=30,
        width=100,
        height=80,
    )

    operations.region_drag(region["region_id"], 0, 0, 99, 79, steps=4)

    assert (
        "drag_at",
        540,
        -170,
        639,
        -91,
        "left",
        4,
        750,
        100,
        250,
    ) in backend.calls
    with pytest.raises(InteractionError) as error:
        operations.region_drag(region["region_id"], 0, 0, 100, 79)
    assert error.value.code == "region_coordinate_out_of_bounds"


def test_explicit_live_target_never_constructs_private_manager(monkeypatch) -> None:
    monkeypatch.setenv("KDE_DESKTOP_SESSION", "agent-111111111111")
    live_desktop = FakeUserDesktop()

    def unexpected_manager_factory():
        raise AssertionError("explicit user-desktop must not create a private manager")

    operations = DesktopOperations(
        "user-desktop",
        manager_factory=unexpected_manager_factory,  # type: ignore[arg-type]
        user_desktop=live_desktop,  # type: ignore[arg-type]
    )
    result = operations.window_list()

    assert result["target"]["kind"] == "user-desktop"
    assert live_desktop.calls == [("list_windows",)]


def test_window_screenshot_captures_selected_window_without_changing_focus(
    tmp_path: Path,
) -> None:
    live_desktop = FakeUserDesktop()
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    result = operations.screenshot_window("window-1", tmp_path / "window.png")

    assert [call[0] for call in live_desktop.calls] == [
        "inspect_window",
        "screenshot_window",
        "inspect_window",
    ]
    assert live_desktop.calls[1][1] == "window-1"
    assert result["capture_mode"] == "window"
    assert result["window"]["active"] is False
    assert result["focus_changed"] is False
    assert result["target_window_verified"] is True


def test_window_screenshot_preserves_focus_when_target_is_already_active(tmp_path: Path) -> None:
    live_desktop = FakeUserDesktop()
    live_desktop.active_window_id = "window-1"
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    result = operations.screenshot_window("window-1", tmp_path / "window.png")

    assert [call[0] for call in live_desktop.calls] == [
        "inspect_window",
        "screenshot_window",
        "inspect_window",
    ]
    assert live_desktop.calls[1][1] == "window-1"
    assert result["focus_changed"] is False


def test_global_pointer_and_minimize_operations_use_the_explicit_live_target() -> None:
    live_desktop = FakeUserDesktop()
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    operations.input_click_at(-400, 250)
    operations.input_drag(10, 20, 30, 40, steps=4)
    operations.window_set_minimized("window-uuid", True)

    assert live_desktop.calls == [
        ("click_at", -400, 250, "left"),
        ("drag_at", 10, 20, 30, 40, "left", 4, 750, 100, 250),
        ("set_window_minimized", "window-uuid", True),
    ]


def test_fullscreen_and_maximize_operations_use_explicit_desired_states() -> None:
    live_desktop = FakeUserDesktop()
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    operations.window_set_fullscreen("window-uuid", True)
    operations.window_set_fullscreen("window-uuid", False)
    operations.window_set_maximized("window-uuid", True)
    operations.window_set_maximized("window-uuid", False)

    manager = FakeManager()
    private_operations = DesktopOperations("agent-123456789abc", manager=manager)  # type: ignore[arg-type]
    private_operations.window_set_fullscreen("window-uuid", False)
    private_operations.window_set_maximized("window-uuid", True)

    assert live_desktop.calls == [
        ("set_window_fullscreen", "window-uuid", True),
        ("set_window_fullscreen", "window-uuid", False),
        ("set_window_maximized", "window-uuid", True),
        ("set_window_maximized", "window-uuid", False),
    ]
    assert manager.calls == [
        ("set_window_fullscreen", "agent-123456789abc", "window-uuid", False),
        ("set_window_maximized", "agent-123456789abc", "window-uuid", True),
    ]


def test_window_identity_preconditions_are_checked_before_live_mutation() -> None:
    live_desktop = FakeUserDesktop()
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    operations.window_set_maximized(
        "window-uuid",
        True,
        expected_app_id="org.kde.kate",
        expected_pid=1234,
    )

    assert live_desktop.calls == [
        ("inspect_window", "window-uuid"),
        ("set_window_maximized", "window-uuid", True),
    ]


@pytest.mark.parametrize(
    ("expected_app_id", "expected_pid", "observed_identity"),
    [
        ("org.kde.konsole", None, {"app_id": "org.kde.kate", "pid": 1234}),
        (None, 5678, {"app_id": "org.kde.kate", "pid": 1234}),
    ],
)
def test_stale_window_identity_precondition_fails_before_mutation(
    expected_app_id: str | None,
    expected_pid: int | None,
    observed_identity: dict[str, Any],
) -> None:
    live_desktop = FakeUserDesktop()
    live_desktop.window_identity = observed_identity
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    with pytest.raises(InteractionError) as error:
        operations.window_set_maximized(
            "window-uuid",
            True,
            expected_app_id=expected_app_id,
            expected_pid=expected_pid,
        )

    assert error.value.code == "stale_target"
    assert error.value.details["mismatches"]
    assert live_desktop.calls == [("inspect_window", "window-uuid")]


def test_window_precondition_routes_inspection_to_selected_private_session() -> None:
    manager = FakeManager()
    operations = DesktopOperations("agent-123456789abc", manager=manager)  # type: ignore[arg-type]

    operations.window_activate(
        "window-uuid",
        expected_app_id="org.kde.kate",
        expected_pid=1234,
    )

    assert manager.calls == [
        ("inspect_window", "agent-123456789abc", "window-uuid"),
        ("activate_window", "agent-123456789abc", "window-uuid"),
    ]


def test_geometry_and_pointer_queries_route_to_the_explicit_live_target() -> None:
    live_desktop = FakeUserDesktop()
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    operations.window_set_geometry("window-uuid", 0, 10, 800, 600)
    pointer = operations.pointer_position()

    assert pointer["display_name"] == "DP-1"
    assert live_desktop.calls == [
        ("set_window_geometry", "window-uuid", 0, 10, 800, 600),
        ("pointer_position",),
        ("list_displays",),
    ]


def test_observe_returns_structured_context_and_reports_pointer_display() -> None:
    live_desktop = FakeUserDesktop()
    operations = DesktopOperations("user-desktop", user_desktop=live_desktop)  # type: ignore[arg-type]

    result = operations.observe()

    assert result["target"] == {"kind": "user-desktop"}
    assert result["snapshot_id"].startswith("snapshot-")
    assert result["interaction_context"]["keyboard_focus_window_id"] is None
    assert result["interaction_context"]["pointer"] == {
        "available": True,
        "x": 15,
        "y": 25,
        "display_name": "DP-1",
    }
    assert result["screenshot"] is None


def test_global_pointer_operations_route_to_selected_private_session() -> None:
    manager = FakeManager()
    operations = DesktopOperations("agent-222222222222", manager=manager)  # type: ignore[arg-type]

    operations.input_click_at(10, 20)
    operations.input_drag(10, 20, 30, 40, steps=4)
    operations.window_set_minimized("window-uuid", False)

    assert manager.calls == [
        ("click", "agent-222222222222", 10, 20, "left"),
        ("drag", "agent-222222222222", 10, 20, 30, 40, "left", 4, 750, 100, 250),
        ("set_window_minimized", "agent-222222222222", "window-uuid", False),
    ]


def test_geometry_and_pointer_queries_route_to_the_selected_private_session() -> None:
    manager = FakeManager()
    operations = DesktopOperations("agent-222222222222", manager=manager)  # type: ignore[arg-type]

    operations.window_set_geometry("window-uuid", 10, 20, 640, 480)
    pointer = operations.pointer_position()

    assert pointer["display_name"] == "Virtual-0"
    assert manager.calls == [
        ("set_window_geometry", "agent-222222222222", "window-uuid", 10, 20, 640, 480),
        ("pointer_position", "agent-222222222222"),
        ("displays", "agent-222222222222"),
    ]


def test_environment_session_overrides_private_default(monkeypatch) -> None:
    monkeypatch.setenv("KDE_DESKTOP_SESSION", "agent-222222222222")
    manager = FakeManager(default="agent-111111111111")

    operations = DesktopOperations(manager=manager)  # type: ignore[arg-type]
    result = operations.window_list()

    assert result["target"] == {"kind": "agent-session", "session_id": "agent-222222222222"}
    assert manager.calls == [("list_windows", "agent-222222222222")]


def test_explicit_private_session_overrides_environment_session(monkeypatch) -> None:
    monkeypatch.setenv("KDE_DESKTOP_SESSION", "agent-111111111111")
    manager = FakeManager()

    operations = DesktopOperations("agent-222222222222", manager=manager)  # type: ignore[arg-type]
    result = operations.window_list()

    assert result["target"]["session_id"] == "agent-222222222222"
    assert manager.calls == [("list_windows", "agent-222222222222")]


def test_environment_cannot_persistently_select_live_desktop(monkeypatch) -> None:
    monkeypatch.setenv("KDE_DESKTOP_SESSION", "user-desktop")
    manager = FakeManager()
    live_desktop = FakeUserDesktop()

    with pytest.raises(InteractionError) as error:
        DesktopOperations(
            manager=manager,  # type: ignore[arg-type]
            user_desktop=live_desktop,  # type: ignore[arg-type]
        )

    assert error.value.code == "user_desktop_requires_explicit_selection"
    assert live_desktop.calls == []


def test_environment_session_selects_target(monkeypatch) -> None:
    monkeypatch.setenv("KDE_DESKTOP_SESSION", "agent-333333333333")
    manager = FakeManager(default="agent-111111111111")

    operations = DesktopOperations(manager=manager)  # type: ignore[arg-type]
    result = operations.window_list()

    assert result["target"] == {"kind": "agent-session", "session_id": "agent-333333333333"}
    assert manager.calls == [("list_windows", "agent-333333333333")]


def test_private_capabilities_fail_when_selected_default_is_stopped() -> None:
    manager = FakeManager()
    manager.capability_record["status"] = "stopped"
    operations = DesktopOperations("agent-123456789abc", manager=manager)  # type: ignore[arg-type]

    with pytest.raises(InteractionError) as error:
        operations.capabilities()

    assert error.value.code == "session_not_running"


def test_private_capabilities_do_not_advertise_live_pipewire_controls() -> None:
    operations = DesktopOperations(
        "agent-123456789abc",
        manager=FakeManager(),  # type: ignore[arg-type]
    )

    result = operations.capabilities()

    assert result["capabilities"]["audio.devices"] is False
    assert result["capabilities"]["audio.route_stream"] is False
    assert result["capabilities"]["audio.wait_for_mute"] is False
    assert result["capabilities"]["power.inhibit"] is False
    assert result["capabilities"]["power.screen_lock_inhibit"] is False
    assert result["capabilities"]["power.kde_power_management_inhibit"] is False


def test_power_inhibitors_reject_private_session_targets() -> None:
    operations = DesktopOperations(
        "agent-123456789abc",
        manager=FakeManager(),  # type: ignore[arg-type]
    )

    with pytest.raises(InteractionError) as error:
        operations.power_inhibit("sleep", duration_seconds=60)

    assert error.value.code == "power_inhibitors_require_live_target"


def test_power_inhibitor_operations_route_only_to_explicit_live_desktop(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    environ = {
        "XDG_RUNTIME_DIR": str(runtime),
        "XDG_STATE_HOME": str(tmp_path / "state"),
        "DBUS_SESSION_BUS_ADDRESS": "unix:path=/tmp/mock-session-bus",
    }
    live_desktop = FakeUserDesktop()
    live_desktop.environ = environ
    calls: list[tuple[Any, ...]] = []

    class FakePowerInhibitors:
        def __init__(self, root: Path, selected_environment: dict[str, str]) -> None:
            calls.append(("init", root, selected_environment))

        def inhibit(self, inhibitor, *, duration_seconds, reason):
            calls.append(("inhibit", inhibitor, duration_seconds, reason))
            return {"id": "a" * 32, "inhibitor": inhibitor}

        def list(self):
            calls.append(("list",))
            return [{"id": "a" * 32}]

        def release(self, inhibitor_id):
            calls.append(("release", inhibitor_id))
            return {"id": inhibitor_id, "released": True}

    operations = DesktopOperations(
        "user-desktop",
        user_desktop=live_desktop,  # type: ignore[arg-type]
        power_inhibitor_factory=FakePowerInhibitors,  # type: ignore[arg-type]
    )

    started = operations.power_inhibit(
        "sleep",
        duration_seconds=-1,
        reason="long render",
    )
    listed = operations.power_list_inhibitors()
    released = operations.power_release_inhibitor("a" * 32)

    assert started["target"] == {"kind": "user-desktop"}
    assert listed["count"] == 1
    assert released["released"] is True
    assert calls == [
        (
            "init",
            runtime / "kde-desktop-automation" / "power-inhibitors",
            environ,
        ),
        ("inhibit", "sleep", -1, "long render"),
        (
            "init",
            runtime / "kde-desktop-automation" / "power-inhibitors",
            environ,
        ),
        ("list",),
        (
            "init",
            runtime / "kde-desktop-automation" / "power-inhibitors",
            environ,
        ),
        ("release", "a" * 32),
    ]


def test_input_health_check_moves_and_restores_the_pointer() -> None:
    backend = FakeUserDesktop()
    backend.pointer = {"x": 100, "y": 100}
    operations = DesktopOperations("user-desktop", user_desktop=backend)  # type: ignore[arg-type]

    result = operations.input_health_check()

    assert result["action"] == "input-health-check"
    assert result["pointer_delivery_verified"] is True
    assert result["pointer"]["before"] == {"x": 100, "y": 100, "display_name": "DP-1"}
    assert result["pointer"]["requested_move"]["x"] == 101
    assert result["pointer"]["after_move"]["x"] == 101
    assert result["pointer"]["restore_verified"] is True
    assert result["keyboard"]["delivery_verifiable"] is False
    assert (
        "the remote input stack" in result["troubleshooting"]["submitted_but_application_unchanged"]
    )
    assert ("move_pointer", 101, 101) in backend.calls
    assert ("move_pointer", 100, 100) in backend.calls


def test_input_move_routes_to_the_selected_target_without_button_state() -> None:
    backend = FakeUserDesktop()
    backend.pointer = {"x": 10, "y": 10}
    live = DesktopOperations("user-desktop", user_desktop=backend)  # type: ignore[arg-type]

    live.input_move(50, 60)

    assert backend.pointer == {"x": 50, "y": 60}
    assert ("move_pointer", 50, 60) in backend.calls

    manager = FakeManager()
    private = DesktopOperations(manager.default, manager=manager)  # type: ignore[arg-type]

    private.input_move(5, 6)

    assert ("move_pointer", manager.default, 5, 6) in manager.calls


def test_input_health_check_reports_unverified_pointer_delivery() -> None:
    backend = FakeUserDesktop()
    backend.pointer = {"x": 50, "y": 50}
    backend.move_ignored = True
    operations = DesktopOperations("user-desktop", user_desktop=backend)  # type: ignore[arg-type]

    result = operations.input_health_check()

    assert result["pointer_delivery_verified"] is False
    assert result["pointer"]["after_move"]["x"] == 50


def test_input_health_check_survives_unavailable_pointer_readback() -> None:
    class NoPointerBackend(FakeUserDesktop):
        def pointer_position(self):
            self.calls.append(("pointer_position",))
            raise InteractionError("pointer_unavailable", "kdotool is unavailable.")

    backend = NoPointerBackend()
    operations = DesktopOperations("user-desktop", user_desktop=backend)  # type: ignore[arg-type]

    result = operations.input_health_check()

    assert result["pointer"]["available"] is False
    assert result["pointer"]["error"]["code"] == "pointer_unavailable"
    assert result["pointer_delivery_verified"] is None
    assert result["keyboard"]["delivery_verifiable"] is False


def test_input_health_check_probe_avoids_display_edges() -> None:
    backend = FakeUserDesktop()
    backend.pointer = {"x": 1919, "y": 1079}
    operations = DesktopOperations("user-desktop", user_desktop=backend)  # type: ignore[arg-type]

    result = operations.input_health_check()

    assert ("move_pointer", 1918, 1078) in backend.calls
    assert result["pointer"]["requested_move"] == {
        "x": 1918,
        "y": 1078,
        "space": "logical-desktop-pixels",
    }


def test_window_active_queries_the_active_window_without_input() -> None:
    backend = FakeUserDesktop()
    backend.active_window_id = "window-live"
    operations = DesktopOperations("user-desktop", user_desktop=backend)  # type: ignore[arg-type]

    result = operations.window_active()

    assert result["window"] == {"window_id": "window-live", "active": True}
    assert result["note"] == "Read-only active-window query; no input was sent."
    assert ("active_window",) in backend.calls

    manager = FakeManager()
    private = DesktopOperations(manager.default, manager=manager)  # type: ignore[arg-type]
    private_result = private.window_active()

    assert private_result["window"]["active"] is True
    assert ("active_window", manager.default) in manager.calls


def test_settle_evidence_and_bounds_and_region_wait(tmp_path, monkeypatch) -> None:
    sleeps: list[float] = []
    monkeypatch.setattr("kde_desktop_automation.operations.time.sleep", sleeps.append)
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )

    with pytest.raises(InteractionError) as error:
        operations.input_click_at(10, 20, settle_seconds=6)
    assert error.value.code == "invalid_settle_seconds"

    result = operations.input_click_at(10, 20, settle_seconds=2)

    assert sleeps == [2]
    assert result["settle"]["settle_seconds"] == 2
    assert result["settle"]["active_window"] is None
    assert "pointer" in result["settle"]
    assert "windows" in result["settle"]

    # Region wait: content changes on the second capture.
    backend.screenshot_payloads = [b"first", b"second"]
    region = operations.region_create_window("w-anchor")
    waited = operations.region_wait(region["region_id"], timeout=5.0)

    assert waited["changed"] is True
    backend.calls.clear()
    backend.screenshot_payloads = [b"new frame"]
    baseline = waited["observation"]["wait_baseline"] | {"max_width": 128}
    waited_again = operations.region_wait(region["region_id"], timeout=5.0, baseline=baseline)
    assert waited_again["changed"] is True
    assert waited_again["initial_sha256"] == waited["last_sha256"]
    assert waited_again["observation"]["screenshot"]["path"] is None
    captures = [call for call in backend.calls if call[0] == "screenshot_area"]
    assert len(captures) == 1
    assert captures[0][-1] == 128
    assert waited["initial_sha256"] != waited["changed_sha256"]

    # Constant content times out with the last hash reported.
    waited_out = operations.region_wait(region["region_id"], timeout=0.3)

    assert waited_out["changed"] is False
    assert waited_out["last_sha256"] == waited_out["initial_sha256"]

    with pytest.raises(InteractionError) as error:
        operations.region_wait(region["region_id"], baseline=baseline | {"region_id": "other"})
    assert error.value.code == "invalid_region_baseline"

    with pytest.raises(InteractionError) as error:
        operations.region_wait(region["region_id"], timeout=90.0)
    assert error.value.code == "invalid_timeout"


def test_window_active_reports_none_when_no_window_is_active() -> None:
    backend = FakeUserDesktop()
    operations = DesktopOperations("user-desktop", user_desktop=backend)  # type: ignore[arg-type]

    result = operations.window_active()

    assert result["window"] is None


def test_key_and_button_holds_route_to_the_selected_target() -> None:
    class FakeWatchdog:
        def __init__(self) -> None:
            self.scheduled: list[tuple[HoldRequest, int]] = []
            self.cancelled: list[HoldRequest] = []

        def schedule(self, request: HoldRequest, *, seconds: int) -> None:
            self.scheduled.append((request, seconds))

        def cancel(self, request: HoldRequest) -> None:
            self.cancelled.append(request)

    watchdog = FakeWatchdog()
    backend = FakeUserDesktop()
    live = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        hold_watchdog=watchdog,  # type: ignore[arg-type]
    )

    live.input_key_down("W")
    live.input_key_up("W")
    live.input_button_down(30, 41, button="right")
    live.input_button_up(button="right")

    assert backend.calls == [
        ("key_down", "W"),
        ("key_up", "W"),
        ("button_down", 30, 41, "right"),
        ("button_up", "right"),
    ]
    assert watchdog.scheduled == [
        (HoldRequest(target="user-desktop", kind="key", identity="W"), 300),
        (HoldRequest(target="user-desktop", kind="button", identity="right"), 300),
    ]
    assert watchdog.cancelled == [
        HoldRequest(target="user-desktop", kind="key", identity="W"),
        HoldRequest(target="user-desktop", kind="button", identity="right"),
    ]

    manager = FakeManager()
    private = DesktopOperations(
        manager.default,
        manager=manager,  # type: ignore[arg-type]
        hold_watchdog=watchdog,  # type: ignore[arg-type]
    )

    private.input_key_down("CTRL", hold_seconds=10)
    private.input_key_up("ctrl")
    private.input_button_down(5, 6, hold_seconds=600)
    private.input_button_up()

    assert manager.calls == [
        ("key_down", manager.default, "CTRL"),
        ("key_up", manager.default, "ctrl"),
        ("button_down", manager.default, 5, 6, "left"),
        ("button_up", manager.default, "left"),
    ]
    assert watchdog.scheduled[-2:] == [
        (HoldRequest(target=manager.default, kind="key", identity="CTRL"), 10),
        (HoldRequest(target=manager.default, kind="button", identity="left"), 600),
    ]
    # Chord identity matching is case-insensitive so case changes do not strand a hold.
    assert watchdog.cancelled[-2] == HoldRequest(
        target=manager.default, kind="key", identity="CTRL"
    )

    with pytest.raises(InteractionError) as error:
        private.input_key_down("W", hold_seconds=0)

    assert error.value.code == "invalid_hold_seconds"


def test_private_observe_includes_remaining_lease_and_live_observe_omits_it() -> None:
    manager = FakeManager()
    manager.capability_record = {
        **manager.capability_record,
        "expires_at": (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        "lease_indefinite": False,
    }
    live_operations = DesktopOperations(
        "user-desktop",
        user_desktop=FakeUserDesktop(),  # type: ignore[arg-type]
    )
    private_operations = DesktopOperations(
        manager.default,
        manager=manager,  # type: ignore[arg-type]
    )

    assert live_operations.observe()["session_lease"] is None
    lease = private_operations.observe()["session_lease"]

    assert lease["lease_indefinite"] is False
    assert 7_000 < lease["remaining_seconds"] <= 7_201
    assert "kde_session_extend" in lease["extend"]


def _anchored_window(window_id: str, x: int, y: int) -> dict[str, Any]:
    return {
        "window_id": window_id,
        "title": "Example",
        "app_id": "org.example.app",
        "pid": 4321,
        "geometry": {
            "x": x,
            "y": y,
            "width": 400,
            "height": 300,
            "coordinate_space": "logical-desktop-pixels",
        },
    }


def test_window_anchored_region_follows_the_window(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create_window("w-anchor")

    assert region["kind"] == "window"
    assert region["anchor"]["window_id"] == "w-anchor"
    assert region["anchor"]["app_id"] == "org.example.app"
    assert region["geometry"]["coordinate_space"] == "window-local-logical-pixels"
    assert region["desktop_geometry"] == {
        "x": 100,
        "y": 50,
        "width": 400,
        "height": 300,
        "coordinate_space": "logical-desktop-pixels",
    }

    # The window moved: same region-local point resolves to the new position.
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 500, 200)
    operations.region_click_at(region["region_id"], 10, 20)

    assert ("click_at", 510, 220, "left") in backend.calls


def test_window_anchored_region_fails_closed_on_stale_anchor(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create_window("w-anchor")
    backend.missing_windows.add("w-anchor")

    with pytest.raises(InteractionError) as error:
        operations.region_click_at(region["region_id"], 1, 2)

    assert error.value.code == "stale_target"
    assert "rebind" in error.value.message.lower()


def test_window_anchored_region_rejects_identity_drift_and_rebinds(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create_window("w-anchor")

    # Different window reusing the same UUID with a changed app identity.
    drifted = _anchored_window("w-anchor", 100, 50)
    drifted["app_id"] = "org.example.other"
    backend.window_records["w-anchor"] = drifted

    with pytest.raises(InteractionError) as error:
        operations.region_click_at(region["region_id"], 1, 2)

    assert error.value.code == "stale_target"
    assert error.value.details["mismatches"]["app_id"]["observed"] == "org.example.other"

    # Rebinding to a fresh window keeps the handle usable.
    backend.window_records["w-new"] = _anchored_window("w-new", 30, 40)
    rebound = operations.region_rebind(region["region_id"], "w-new")

    assert rebound["anchor"]["window_id"] == "w-new"
    operations.region_click_at(region["region_id"], 5, 5)
    assert ("click_at", 35, 45, "left") in backend.calls


def test_window_anchored_region_supports_subrects_and_clamps_resizes(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create_window("w-anchor", x=10, y=20, width=100, height=50)

    assert region["desktop_geometry"] == {
        "x": 110,
        "y": 70,
        "width": 100,
        "height": 50,
        "coordinate_space": "logical-desktop-pixels",
    }
    with pytest.raises(InteractionError) as error:
        operations.region_create_window("w-anchor", x=390, y=0, width=20, height=10)
    assert error.value.code == "invalid_region_bounds"

    # Window shrinks below the stored rect: the effective region clamps and
    # stays usable with the same local coordinates.
    shrunk = _anchored_window("w-anchor", 100, 50)
    shrunk["geometry"]["width"] = 80
    shrunk["geometry"]["height"] = 40
    backend.window_records["w-anchor"] = shrunk

    shown = operations.region_show(region["region_id"])
    assert shown["desktop_geometry"] == {
        "x": 110,
        "y": 70,
        "width": 70,
        "height": 20,
        "coordinate_space": "logical-desktop-pixels",
    }

    # Shrink past the offset so the intersection becomes empty: fail closed.
    tiny = _anchored_window("w-anchor", 100, 50)
    tiny["geometry"]["width"] = 8
    tiny["geometry"]["height"] = 8
    backend.window_records["w-anchor"] = tiny

    with pytest.raises(InteractionError) as error:
        operations.region_show(region["region_id"])
    assert error.value.code == "stale_region"


def test_window_anchored_region_accepts_fractional_live_geometry(tmp_path) -> None:
    backend = FakeUserDesktop()
    fractional = _anchored_window("w-frac", 0, 0)
    fractional["geometry"] = {
        "x": 508.4848484848485,
        "y": 229.27272727272728,
        "width": 1528.0,
        "height": 1026.757575757576,
        "coordinate_space": "logical-desktop-pixels",
    }
    backend.window_records["w-frac"] = fractional
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )

    region = operations.region_create_window("w-frac")

    assert region["desktop_geometry"] == {
        "x": 508,
        "y": 229,
        "width": 1528,
        "height": 1027,
        "coordinate_space": "logical-desktop-pixels",
    }


def test_region_store_roundtrips_both_region_kinds(tmp_path) -> None:
    store = RegionStore(tmp_path / "regions")
    output_region = store.create(
        target="user-desktop",
        display_name="DP-1",
        x=1,
        y=2,
        width=30,
        height=40,
    )
    window_region = store.create_window(
        target="agent-0123456789ab",
        window_id="w-1",
        app_id="org.example.app",
        pid=7,
        x=3,
        y=4,
        width=50,
        height=60,
    )

    assert store.get(output_region["region_id"])["kind"] == "output"
    reloaded = store.get(window_region["region_id"])
    assert reloaded["kind"] == "window"
    assert reloaded["window_id"] == "w-1"
    assert reloaded["app_id"] == "org.example.app"
    assert reloaded["pid"] == 7

    reloaded["app_id"] = "org.example.other"
    store.update(reloaded)
    assert store.get(window_region["region_id"])["app_id"] == "org.example.other"

    # Legacy records without a kind stay readable as output regions.
    legacy_path = tmp_path / "regions" / "region-aaaaaaaaaaaa.json"
    legacy_path.write_text(
        '{"region_id": "region-aaaaaaaaaaaa", "target": "user-desktop", '
        '"display_name": "DP-1", "x": 0, "y": 0, "width": 10, "height": 10}',
        encoding="utf-8",
    )
    assert store.get("region-aaaaaaaaaaaa")["kind"] == "output"


def test_region_grid_and_cell_click_address_uniform_uis(tmp_path) -> None:
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create_window("w-anchor")

    grid = operations.region_grid(region["region_id"], cell_width=100, cell_height=100)

    assert grid["grid"] == {"rows": 3, "cols": 4}
    assert grid["cell_count"] == 12
    assert grid["cells"][0]["cell"] == "r0,c0"
    assert grid["cells"][0]["center_desktop"] == {"x": 150, "y": 100}
    assert grid["cells"][-1]["center_desktop"] == {"x": 450, "y": 300}
    assert "capture" not in grid
    assert grid["cells_enumerated"] is True
    compact = operations.region_grid(region["region_id"], cell_width=1, cell_height=1)
    assert compact["cell_count"] == 120_000
    assert compact["cells_enumerated"] is False
    assert compact["cells"] == []
    assert not any(call[0] == "screenshot_area" for call in backend.calls)

    with pytest.raises(InteractionError) as error:
        operations.region_grid(region["region_id"], cell_width=500, cell_height=100)
    assert error.value.code == "invalid_grid_cell"

    clicked = operations.region_click_at(
        region["region_id"], cell="r1,c1", cell_width=100, cell_height=100
    )

    assert ("click_at", 250, 200, "left") in backend.calls
    assert clicked["region_local_point"] == {"x": 150, "y": 150}
    assert clicked["cell"] == "r1,c1"

    with pytest.raises(InteractionError) as error:
        operations.region_click_at(region["region_id"], cell="5,5", cell_width=100, cell_height=100)
    assert error.value.code == "region_coordinate_out_of_bounds"

    with pytest.raises(InteractionError) as error:
        operations.region_click_at(region["region_id"], cell="1,1")
    assert error.value.code == "invalid_region_coordinate"


def test_region_ocr_returns_space_aware_tokens(tmp_path, monkeypatch) -> None:
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create_window("w-anchor")
    tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth"
        "\theight\tconf\ttext\n"
        "5\t1\t1\t1\t1\t1\t100\t200\t80\t20\t95.5\tNew\n"
        "5\t1\t1\t1\t1\t2\t190\t200\t60\t20\t90.1\tGame\n"
    )
    captured_commands: list[tuple[str, ...]] = []

    def fake_run_command(argv, *, env, timeout):
        captured_commands.append(tuple(str(part) for part in argv))
        return type("Result", (), {"returncode": 0, "stdout": tsv, "stderr": ""})()

    monkeypatch.setattr("kde_desktop_automation.operations.run_command", fake_run_command)

    result = operations.region_ocr(region["region_id"])

    assert captured_commands[0][-2:] == ("stdout", "tsv")
    assert result["word_count"] == 2
    assert result["words"][0] == {
        "text": "New",
        "confidence": 95.5,
        "box": {
            "x": 100.0,
            "y": 200.0,
            "width": 80.0,
            "height": 20.0,
            "coordinate_space": "region-local-logical-pixels",
        },
        "center_region_local": {"x": 140.0, "y": 210.0},
        "center_desktop": {"x": 240.0, "y": 260.0},
    }
    assert result["lines"][0]["text"] == "New Game"
    assert result["lines"][0]["center_desktop"] == {"x": 275.0, "y": 260.0}
    assert result["mapping"]["pixels_per_logical_pixel"] == 1.0
    assert "advisory" in result["note"]

    with pytest.raises(InteractionError) as error:
        operations.region_ocr(region["region_id"], lang="eng$")
    assert error.value.code == "invalid_ocr_lang"


def test_region_ocr_requires_tesseract(tmp_path, monkeypatch) -> None:
    backend = FakeUserDesktop()
    backend.window_records["w-anchor"] = _anchored_window("w-anchor", 100, 50)
    operations = DesktopOperations(
        "user-desktop",
        user_desktop=backend,  # type: ignore[arg-type]
        region_store=RegionStore(tmp_path / "regions"),
    )
    region = operations.region_create_window("w-anchor")
    monkeypatch.setattr("kde_desktop_automation.operations.shutil.which", lambda name: None)

    with pytest.raises(InteractionError) as error:
        operations.region_ocr(region["region_id"])

    assert error.value.code == "ocr_unavailable"
