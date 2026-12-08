from __future__ import annotations

import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from kde_desktop_automation import models
from kde_desktop_automation.backends.displays import DisplayInfo
from kde_desktop_automation.backends.kwin_input import InputReceipt
from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.models import ProcessIdentity, SessionRecord
from kde_desktop_automation.paths import RuntimePaths
from kde_desktop_automation.process import process_matches
from kde_desktop_automation.sessions import DEFAULT_SESSION_LEASE_SECONDS, SessionManager


class FakeBackend:
    name = "fake"

    def __init__(self) -> None:
        self.running: set[str] = set()
        self.launch_calls: list[tuple[str, ...]] = []
        self.launch_delay = 0.0
        self.drag_calls: list[tuple[int, int, int, int, str, int, int, int, int]] = []
        self.minimized_calls: list[tuple[str, bool]] = []
        self.window_state_calls: list[tuple[str, str, bool]] = []
        self.window_state_verified = True
        self.geometry_calls: list[tuple[str, int, int, int, int]] = []

    def start(self, session_id: str, name: str, width: int, height: int) -> SessionRecord:
        self.running.add(session_id)
        process = ProcessIdentity(
            pid=os.getpid(),
            start_ticks=1,
            executable="/fake/kwin",
            marker=session_id,
            command=("/fake/kwin",),
        )
        return SessionRecord(
            session_id=session_id,
            name=name,
            backend=self.name,
            created_at="2026-11-09T00:00:00+00:00",
            stopped_at=None,
            width=width,
            height=height,
            runtime_dir="/fake/runtime",
            home_dir="/fake/home",
            wayland_display="fake-display",
            dbus_address="unix:path=/fake/bus",
            kwin_process=process,
            dbus_process=process,
            fake_input_version=6,
        )

    def is_running(self, session: SessionRecord) -> bool:
        return session.session_id in self.running

    def stop(self, session: SessionRecord) -> list[str]:
        self.running.discard(session.session_id)
        return []

    def environment(self, session: SessionRecord) -> dict[str, str]:
        return {"DBUS_SESSION_BUS_ADDRESS": session.dbus_address}

    def displays(self, session: SessionRecord) -> list[DisplayInfo]:
        return [DisplayInfo("Virtual-0", 0, 0, session.width, session.height, 1.0, "normal", 60.0)]

    def screenshot(
        self,
        session: SessionRecord,
        output: Path,
        *,
        overwrite: bool,
        max_width: int | None = None,
    ) -> dict[str, object]:
        return {"path": str(output), "width": session.width, "height": session.height}

    def screenshot_area(
        self,
        session: SessionRecord,
        output: Path,
        *,
        x: int,
        y: int,
        width: int,
        height: int,
        overwrite: bool,
        max_width: int | None = None,
    ) -> dict[str, object]:
        return {
            "path": str(output),
            "logical_area": {"x": x, "y": y, "width": width, "height": height},
            "overwrite": overwrite,
        }

    def screenshot_window(
        self,
        session: SessionRecord,
        window_id: str,
        output: Path,
        *,
        overwrite: bool,
        include_shadow: bool = True,
        max_width: int | None = None,
    ) -> dict[str, object]:
        return {
            "path": str(output),
            "width": 320,
            "height": 240,
            "capture_mode": "window",
            "window_id": window_id,
        }

    def launch_application(
        self,
        session: SessionRecord,
        argv: tuple[str, ...],
    ) -> ProcessIdentity:
        self.launch_calls.append(argv)
        time.sleep(self.launch_delay)
        return ProcessIdentity(
            pid=999_999 + len(self.launch_calls),
            start_ticks=2,
            executable="/usr/bin/kate",
            marker=f"{session.session_id}-app-{uuid.uuid4().hex}",
            command=argv,
        )

    def stop_application(self, identity: ProcessIdentity) -> None:
        pass

    def send_key(self, session: SessionRecord, chord: str) -> InputReceipt:
        return InputReceipt(f"key {chord}", 4, True)

    def send_text(self, session: SessionRecord, text: str) -> InputReceipt:
        return InputReceipt(f"type text ({len(text)} Unicode characters)", len(text) * 2, True)

    def click(self, session: SessionRecord, x: int, y: int, button: str) -> InputReceipt:
        return InputReceipt(f"click {button} at ({x}, {y})", 3, True)

    def move_pointer(self, session: SessionRecord, x: int, y: int) -> InputReceipt:
        return InputReceipt(f"move pointer to ({x}, {y})", 1, True)

    def button_down(self, session: SessionRecord, x: int, y: int, button: str) -> InputReceipt:
        return InputReceipt(f"press {button} at ({x}, {y})", 2, True)

    def button_up(self, session: SessionRecord, button: str) -> InputReceipt:
        return InputReceipt(f"release {button} button", 1, True)

    def key_down(self, session: SessionRecord, chord: str) -> InputReceipt:
        return InputReceipt(f"press key {chord.upper()}", 1, True)

    def key_up(self, session: SessionRecord, chord: str) -> InputReceipt:
        return InputReceipt(f"release key {chord.upper()}", 1, True)

    def active_window(self, session: SessionRecord) -> dict[str, object]:
        return {"window": {"window_id": "window-active", "active": True}}

    def drag(
        self,
        session: SessionRecord,
        start_x: int,
        start_y: int,
        end_x: int,
        end_y: int,
        button: str,
        steps: int,
        duration_ms: int,
        hold_ms: int,
        end_pause_ms: int,
    ) -> InputReceipt:
        self.drag_calls.append(
            (start_x, start_y, end_x, end_y, button, steps, duration_ms, hold_ms, end_pause_ms)
        )
        return InputReceipt("drag left from (10, 20) to (50, 40)", steps + 3, True)

    def set_window_minimized(
        self,
        session: SessionRecord,
        window_id: str,
        minimized: bool,
    ) -> dict[str, object]:
        self.minimized_calls.append((window_id, minimized))
        return {"window_id": window_id, "minimized": minimized, "active": False}

    def set_window_fullscreen(
        self,
        _session: SessionRecord,
        window_id: str,
        fullscreen: bool,
    ) -> dict[str, object]:
        self.window_state_calls.append(("fullscreen", window_id, fullscreen))
        return {
            "window": {"window_id": window_id, "fullscreen": fullscreen},
            "verified": self.window_state_verified,
            "changed": True,
            "focus_changed": False,
        }

    def set_window_maximized(
        self,
        _session: SessionRecord,
        window_id: str,
        maximized: bool,
    ) -> dict[str, object]:
        self.window_state_calls.append(("maximized", window_id, maximized))
        return {
            "window": {"window_id": window_id, "maximized": maximized},
            "verified": self.window_state_verified,
            "changed": True,
            "focus_changed": False,
        }

    def set_window_geometry(
        self,
        _session: SessionRecord,
        window_id: str,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> dict[str, object]:
        self.geometry_calls.append((window_id, x, y, width, height))
        return {
            "window_id": window_id,
            "verified": True,
            "effective_geometry": {"x": x, "y": y, "width": width, "height": height},
        }

    def pointer_position(self, _session: SessionRecord) -> dict[str, object]:
        return {"x": 3, "y": 4, "coordinate_space": "logical-desktop-pixels"}


@pytest.fixture
def manager(tmp_path) -> SessionManager:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    paths = RuntimePaths.from_environment(
        {"XDG_RUNTIME_DIR": str(runtime), "XDG_STATE_HOME": str(tmp_path / "state")}
    )
    return SessionManager(
        paths,
        backend=FakeBackend(),
        lease_worker_starter=lambda _session_id: None,
    )


def test_session_lifecycle_is_scoped_to_agent_session(manager: SessionManager) -> None:
    created = manager.create_agent_session("triage", 1280, 800)
    public = manager.get_session(created.session_id)

    assert public["kind"] == "agent-session"
    assert public["status"] == "running"
    assert public["expires_at"] is not None
    assert public["lease_indefinite"] is False
    assert public["lease_monitor_active"] is False
    assert public["isolation"]["physical_displays"] == "unaffected"
    assert public["capabilities"]["input.inject"] is True
    assert public["capabilities"]["input.effect_ack"] is False
    assert public["is_default"] is True
    assert manager.default_session_id() == created.session_id

    displays = manager.displays(created.session_id)
    assert displays[0]["name"] == "Virtual-0"
    assert displays[0]["coordinate_space"] == "logical-desktop-pixels"

    stopped, warnings = manager.stop(created.session_id)
    assert not warnings
    assert stopped["status"] == "stopped"
    assert manager.default_session_id() is None
    assert manager.list_sessions()[0]["status"] == "stopped"


def test_stopping_default_allows_next_session_to_become_default(manager: SessionManager) -> None:
    first = manager.create_agent_session("first-default", 640, 480)
    manager.stop(first.session_id)

    second = manager.create_agent_session("second-default", 640, 480)

    assert manager.default_session_id() == second.session_id
    assert manager.get_session(second.session_id)["is_default"] is True


def test_session_lease_defaults_to_six_hours_and_supports_indefinite(
    manager: SessionManager,
) -> None:
    before_creation = datetime.now(UTC)
    created = manager.create_agent_session("default-lease", 640, 480)
    after_creation = datetime.now(UTC)
    expiration = datetime.fromisoformat(created.expires_at or "")

    assert before_creation + timedelta(seconds=DEFAULT_SESSION_LEASE_SECONDS) <= expiration
    assert expiration <= after_creation + timedelta(seconds=DEFAULT_SESSION_LEASE_SECONDS)

    indefinite = manager.create_agent_session("indefinite-lease", 640, 480, duration_seconds=-1)
    assert indefinite.expires_at is None
    assert indefinite.lease_worker is None
    assert manager.get_session(indefinite.session_id)["lease_indefinite"] is True


def test_session_lease_can_be_extended_and_made_indefinite(manager: SessionManager) -> None:
    created = manager.create_agent_session(
        "extend-lease",
        640,
        480,
        duration_seconds=60,
    )
    original_expiration = datetime.fromisoformat(created.expires_at or "")

    extended = manager.extend_session(created.session_id, duration_seconds=120)
    extended_expiration = datetime.fromisoformat(extended["expires_at"])

    assert extended_expiration == original_expiration + timedelta(seconds=120)
    assert extended["lease_indefinite"] is False

    indefinite = manager.extend_session(created.session_id, duration_seconds=-1)
    assert indefinite["expires_at"] is None
    assert indefinite["lease_indefinite"] is True
    assert manager.store.load(created.session_id).lease_worker is None


def test_indefinite_session_can_be_given_a_finite_lease(manager: SessionManager) -> None:
    created = manager.create_agent_session(
        "finite-again",
        640,
        480,
        duration_seconds=-1,
    )
    before_extension = datetime.now(UTC)

    updated = manager.extend_session(created.session_id, duration_seconds=90)
    expiration = datetime.fromisoformat(updated["expires_at"])

    assert before_extension + timedelta(seconds=90) <= expiration
    assert updated["lease_indefinite"] is False


def test_session_lease_rejects_zero(manager: SessionManager) -> None:
    with pytest.raises(InteractionError) as error:
        manager.create_agent_session("zero-lease", 640, 480, duration_seconds=0)

    assert error.value.code == "invalid_session_lease"


def test_expired_session_lease_stops_backend_and_cannot_be_extended(
    manager: SessionManager,
) -> None:
    created = manager.create_agent_session("expired-lease", 640, 480, duration_seconds=60)
    expired = replace(created, expires_at=(datetime.now(UTC) - timedelta(seconds=1)).isoformat())
    manager.store.save(expired)

    assert manager.get_session(created.session_id)["status"] == "stopped"
    assert created.session_id not in manager.backend.running

    with pytest.raises(InteractionError) as error:
        manager.extend_session(created.session_id, duration_seconds=60)
    assert error.value.code == "session_not_running"


def test_lease_worker_expires_session_without_a_manager_request(manager: SessionManager) -> None:
    created = manager.create_agent_session("worker-expiry", 640, 480, duration_seconds=1)
    expiration = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    worker = ProcessIdentity(
        pid=os.getpid(),
        start_ticks=1,
        executable="/fake/lease-worker",
        marker=created.session_id,
        command=("lease-worker",),
    )
    manager.store.save(replace(created, expires_at=expiration, lease_worker=worker))

    manager.run_session_lease_worker(created.session_id, os.getpid())

    assert created.session_id not in manager.backend.running
    assert manager.store.load(created.session_id).stopped_at is not None


def test_default_lease_monitor_starts_and_stops_with_session(manager: SessionManager) -> None:
    monitored_manager = SessionManager(manager.paths, backend=FakeBackend())
    created = monitored_manager.create_agent_session(
        "monitored-lease",
        640,
        480,
        duration_seconds=3600,
    )

    assert created.lease_worker is not None
    assert process_matches(created.lease_worker)
    assert monitored_manager.get_session(created.session_id)["lease_monitor_active"] is True

    stopped, warnings = monitored_manager.stop(created.session_id)

    assert stopped["status"] == "stopped"
    assert warnings == []
    assert not process_matches(created.lease_worker)


def test_private_capabilities_report_screenshot_executable_availability(
    manager: SessionManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = manager.create_agent_session("screenshot-capability", 640, 480)
    monkeypatch.setattr(models, "screenshot_helper_ready", lambda: True)

    assert manager.get_session(session.session_id)["capabilities"]["screenshot.capture"] is True
    assert (
        manager.get_session(session.session_id)["capabilities"]["screenshot.window.capture"]
        is False
    )

    session = replace(session, window_management_version=13)
    manager.store.save(session)
    assert manager.get_session(session.session_id)["capabilities"]["window.set_fullscreen"] is True
    assert manager.get_session(session.session_id)["capabilities"]["window.set_maximized"] is True
    assert (
        manager.get_session(session.session_id)["capabilities"]["screenshot.window.capture"] is True
    )

    monkeypatch.setattr(models, "screenshot_helper_ready", lambda: False)
    assert manager.get_session(session.session_id)["capabilities"]["screenshot.capture"] is False
    assert (
        manager.get_session(session.session_id)["capabilities"]["screenshot.window.capture"]
        is False
    )


def test_runtime_environment_is_for_one_running_private_session(manager: SessionManager) -> None:
    created = manager.create_agent_session("media", 640, 480)

    environment = manager.runtime_environment(created.session_id)

    assert environment == {"DBUS_SESSION_BUS_ADDRESS": "unix:path=/fake/bus"}
    manager.stop(created.session_id)
    with pytest.raises(InteractionError) as error:
        manager.runtime_environment(created.session_id)
    assert error.value.code == "session_not_running"


def test_private_default_selection_is_explicit_and_does_not_follow_new_sessions(
    manager: SessionManager,
) -> None:
    first = manager.create_agent_session("first", 640, 480)
    second = manager.create_agent_session("second", 640, 480)

    assert manager.default_session_id() == first.session_id
    assert manager.get_session(second.session_id)["is_default"] is False

    selected = manager.set_default_session(second.session_id)

    assert selected["is_default"] is True
    assert manager.get_session(first.session_id)["is_default"] is False
    assert manager.default_session_id() == second.session_id


def test_first_default_claim_is_serialized_across_concurrent_creators(
    manager: SessionManager,
) -> None:
    first = manager.create_agent_session("first", 640, 480)
    second = manager.create_agent_session("second", 640, 480)
    manager.store.default_path.unlink()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(
            executor.map(
                manager.store.set_default_session_if_unset,
                (first.session_id, second.session_id),
            )
        )

    assert sorted(results) == [False, True]
    assert manager.default_session_id() in {first.session_id, second.session_id}


def test_failed_first_default_selection_stops_and_records_the_new_session(
    manager: SessionManager,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail_default(_session_id: str) -> bool:
        raise InteractionError("default_session_write_failed", "cannot write default")

    monkeypatch.setattr(manager.store, "set_default_session_if_unset", fail_default)

    with pytest.raises(InteractionError) as error:
        manager.create_agent_session("default-failure", 640, 480)

    session_id = error.value.details["session_id"]
    assert error.value.code == "session_default_selection_failed"
    assert manager.store.load(session_id).stopped_at is not None
    assert session_id not in manager.backend.running


def test_private_window_operations_fail_closed_when_protocol_was_not_probed(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("no-window-protocol", 640, 480)

    with pytest.raises(InteractionError) as error:
        manager.list_windows(session.session_id)

    assert error.value.code == "capability_unavailable"
    assert error.value.details["capability"] == (
        "window.list / window.find / window.wait / window.inspect / "
        "window.activate / window-targeted input / window.set_minimized"
    )


def test_session_capabilities_follow_the_probed_fake_input_version(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("versioned-input", 1280, 800)
    session = replace(session, window_management_version=13)

    older = replace(session, fake_input_version=5).public_dict(status="running")
    assert older["capabilities"]["input.inject"] is True
    assert older["capabilities"]["input.key"] is False
    assert older["capabilities"]["input.text"] is False
    assert older["capabilities"]["input.click"] is True
    assert older["capabilities"]["input.global_click"] is True
    assert older["capabilities"]["input.global_drag"] is True
    assert older["capabilities"]["input.active_window_guard"] is True
    assert "input.window_targeted" not in older["capabilities"]
    assert older["capabilities"]["window.wait"] is True
    assert older["input_semantics"]["delivery_acknowledged"] is False
    assert "focus can still change" in older["input_semantics"]["window_targeting"]

    legacy_record = session.to_dict()
    legacy_record.pop("application_processes")
    legacy_record.pop("fake_input_version")
    restored = SessionRecord.from_dict(legacy_record)
    assert restored.application_processes == ()
    assert restored.fake_input_version is None


def test_global_drag_is_bounded_to_the_private_virtual_output(manager: SessionManager) -> None:
    session = manager.create_agent_session("global-drag", 640, 480)

    result = manager.drag(session.session_id, 10, 20, 50, 40, steps=4)

    assert result["target"]["kind"] == "agent-session"
    assert result["target"]["session_id"] == session.session_id
    assert result["target"]["keyboard_focus"] == "not targeted by this global pointer action"
    assert result["requested_path"] == {
        "start": {"x": 10, "y": 20},
        "end": {"x": 50, "y": 40},
        "steps": 4,
        "duration_ms": 750,
        "hold_ms": 100,
        "end_pause_ms": 250,
        "space": "logical-desktop-pixels",
    }
    assert manager.backend.drag_calls == [(10, 20, 50, 40, "left", 4, 750, 100, 250)]

    with pytest.raises(InteractionError) as error:
        manager.drag(session.session_id, 10, 20, 640, 40, steps=4)

    assert error.value.code == "coordinates_out_of_bounds"


def test_private_global_click_reports_desktop_coordinates_and_pointer_routing(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("global-click", 640, 480)

    result = manager.click(session.session_id, 20, 30)

    assert result["requested_point"] == {
        "x": 20,
        "y": 30,
        "space": "logical-desktop-pixels",
    }
    assert result["input_routing"] == "global pointer coordinates; not directly window-bound"
    assert result["input_semantics"]["targeting"] == "global-coordinate"


@pytest.mark.parametrize("coordinate", [True, 10.5])
def test_private_click_rejects_non_integer_coordinates(
    manager: SessionManager,
    coordinate: bool | float,
) -> None:
    session = manager.create_agent_session("invalid-click-coordinate", 640, 480)

    with pytest.raises(InteractionError) as error:
        manager.click(session.session_id, coordinate, 20)  # type: ignore[arg-type]

    assert error.value.code == "invalid_coordinates"


def test_private_window_minimized_state_is_explicit_and_verified(manager: SessionManager) -> None:
    session = manager.create_agent_session("minimize-window", 640, 480)
    session = replace(session, window_management_version=13)
    manager.store.save(session)

    result = manager.set_window_minimized(session.session_id, "window-uuid", True)

    assert result["action"] == "set-minimized"
    assert result["minimized"] is True
    assert result["verified"] is True
    assert manager.backend.minimized_calls == [("window-uuid", True)]


def test_private_window_fullscreen_and_maximize_states_are_explicit_and_verified(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("window-state", 640, 480)
    manager.store.save(replace(session, window_management_version=13))

    fullscreen = manager.set_window_fullscreen(session.session_id, "window-uuid", True)
    restore_maximize = manager.set_window_maximized(session.session_id, "window-uuid", False)

    assert fullscreen["action"] == "set-fullscreen"
    assert fullscreen["fullscreen"] is True
    assert fullscreen["verified"] is True
    assert restore_maximize["action"] == "set-maximized"
    assert restore_maximize["maximized"] is False
    assert restore_maximize["verified"] is True
    assert manager.backend.window_state_calls == [
        ("fullscreen", "window-uuid", True),
        ("maximized", "window-uuid", False),
    ]


def test_private_window_state_requires_backend_readback_to_match(manager: SessionManager) -> None:
    session = manager.create_agent_session("unverified-window-state", 640, 480)
    manager.store.save(replace(session, window_management_version=13))
    manager.backend.window_state_verified = False

    with pytest.raises(InteractionError) as error:
        manager.set_window_fullscreen(session.session_id, "window-uuid", True)

    assert error.value.code == "window_state_unverified"


def test_private_window_geometry_and_pointer_position_are_target_scoped(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("window-geometry", 640, 480)
    manager.store.save(replace(session, window_management_version=13))

    geometry = manager.set_window_geometry(session.session_id, "window-uuid", 10, 20, 400, 300)
    pointer = manager.pointer_position(session.session_id)

    assert geometry["action"] == "set-geometry"
    assert geometry["verified"] is True
    assert geometry["target"]["session_id"] == session.session_id
    assert manager.backend.geometry_calls == [("window-uuid", 10, 20, 400, 300)]
    assert pointer["target"]["session_id"] == session.session_id
    assert pointer["x"] == 3


@pytest.mark.parametrize(
    ("name", "width", "height"),
    [("bad/name", 1280, 800), ("ok", 100, 800), ("ok", 7680, 4320)],
)
def test_invalid_session_requests_are_rejected(
    manager: SessionManager,
    name: str,
    width: int,
    height: int,
) -> None:
    with pytest.raises(InteractionError):
        manager.create_agent_session(name, width, height)


def test_unknown_session_is_not_retargeted(manager: SessionManager) -> None:
    with pytest.raises(InteractionError, match="No managed session"):
        manager.get_session("agent-000000000000")


def test_application_launch_is_persisted_and_keeps_arguments_separate(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("kate", 1280, 800)

    result = manager.launch_application(session.session_id, ("kate", "--new"))

    assert result["target"] == {"kind": "agent-session", "session_id": session.session_id}
    assert result["process_started"] is True
    assert result["window_opened"] is None
    assert manager.backend.launch_calls == [("kate", "--new")]
    assert manager.get_session(session.session_id)["launched_processes"] == [
        {"pid": 1_000_000, "executable": "/usr/bin/kate"}
    ]


def test_concurrent_application_launches_preserve_all_cleanup_records(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("parallel-launch", 1280, 800)
    manager.backend.launch_delay = 0.05

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [
            executor.submit(
                manager.launch_application,
                session.session_id,
                ("kate", f"--new-{index}"),
            )
            for index in range(2)
        ]
        [future.result(timeout=2.0) for future in futures]

    processes = manager.get_session(session.session_id)["launched_processes"]
    assert len(processes) == 2
    assert len({process["pid"] for process in processes}) == 2


def test_input_receipts_do_not_claim_the_effect_was_verified(manager: SessionManager) -> None:
    session = manager.create_agent_session("input", 640, 480)

    receipt = manager.send_key(session.session_id, "CTRL+N")

    assert receipt["action"] == "key CTRL+N"
    assert receipt["server_roundtrip_completed"] is True
    assert receipt["effect_verified"] is False
    assert receipt["target"]["session_id"] == session.session_id


def test_click_requires_coordinates_inside_the_selected_private_output(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("input", 640, 480)

    with pytest.raises(InteractionError, match="inside the private output"):
        manager.click(session.session_id, 640, 0)


def test_mismatched_record_session_id_cannot_retarget_stop(manager: SessionManager) -> None:
    first = manager.create_agent_session("first", 1280, 800)
    second = manager.create_agent_session("second", 1280, 800)
    first_path = manager.store.root / f"{first.session_id}.json"
    second_path = manager.store.root / f"{second.session_id}.json"
    first_path.write_text(second_path.read_text(encoding="utf-8"), encoding="utf-8")

    with pytest.raises(InteractionError, match="does not match its requested record path"):
        manager.stop(first.session_id)

    assert manager.backend.is_running(first)
    assert manager.backend.is_running(second)


def test_stopped_session_cannot_be_screenshotted(manager: SessionManager, tmp_path) -> None:
    session = manager.create_agent_session("triage", 1280, 800)
    manager.stop(session.session_id)

    with pytest.raises(InteractionError, match="not running"):
        manager.screenshot(session.session_id, tmp_path / "shot.png")


def test_private_screenshot_includes_target_and_shared_coordinate_space(
    manager: SessionManager,
    tmp_path: Path,
) -> None:
    session = manager.create_agent_session("triage", 1280, 800)

    capture = manager.screenshot(session.session_id, tmp_path / "shot.png")

    assert capture["target"] == {"kind": "agent-session", "session_id": session.session_id}
    assert capture["coordinate_space"] == "screenshot-pixels"


def test_private_area_screenshot_keeps_area_and_target(
    manager: SessionManager,
    tmp_path: Path,
) -> None:
    session = manager.create_agent_session("region-screenshot", 1280, 800)

    capture = manager.screenshot_area(
        session.session_id,
        tmp_path / "region.png",
        x=20,
        y=30,
        width=400,
        height=300,
        overwrite=True,
    )

    assert capture["target"] == {"kind": "agent-session", "session_id": session.session_id}
    assert capture["coordinate_space"] == "screenshot-pixels"
    assert capture["logical_area"] == {"x": 20, "y": 30, "width": 400, "height": 300}
    assert capture["overwrite"] is True


def test_private_selected_window_screenshot_reports_target_and_mode(
    manager: SessionManager,
    tmp_path: Path,
) -> None:
    session = manager.create_agent_session("window-screenshot", 800, 600)

    window_id = "b8e51b61-fdca-4886-8981-d6a10d6ee445"
    capture = manager.screenshot_window(
        session.session_id,
        window_id,
        tmp_path / "window.png",
    )

    assert capture["target"] == {
        "kind": "agent-session",
        "session_id": session.session_id,
        "window_id": window_id,
    }
    assert capture["coordinate_space"] == "screenshot-pixels"
    assert capture["capture_mode"] == "window"
    assert capture["window_id"] == window_id


def test_private_move_pointer_reports_requested_point_without_button_events(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("pointer-probe", 800, 600)

    result = manager.move_pointer(session.session_id, 10, 20)

    assert result["requested_point"] == {"x": 10, "y": 20, "space": "logical-desktop-pixels"}
    assert result["events_submitted"] == 1
    assert result["effect_verified"] is False

    with pytest.raises(InteractionError) as error:
        manager.move_pointer(session.session_id, 800, 600)

    assert error.value.code == "coordinates_out_of_bounds"


def test_private_active_window_returns_read_only_record(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("active-probe", 800, 600)

    result = manager.active_window(session.session_id)

    assert result["target"] == {"kind": "agent-session", "session_id": session.session_id}
    assert result["window"]["window_id"] == "window-active"


def test_private_key_holds_submit_press_and_release_phases_only(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("key-hold", 800, 600)

    down = manager.key_down(session.session_id, "W")
    up = manager.key_up(session.session_id, "W")

    assert down["action"] == "press key W"
    assert down["events_submitted"] == 1
    assert down["target"]["session_id"] == session.session_id
    assert up["action"] == "release key W"
    assert up["events_submitted"] == 1


def test_private_button_hold_reports_point_state_and_rejects_out_of_bounds(
    manager: SessionManager,
) -> None:
    session = manager.create_agent_session("button-hold", 800, 600)

    down = manager.button_down(session.session_id, 10, 20)
    up = manager.button_up(session.session_id)

    assert down["requested_point"] == {"x": 10, "y": 20, "space": "logical-desktop-pixels"}
    assert down["button_state"] == "pressed"
    assert down["events_submitted"] == 2
    assert up["button_state"] == "released"
    assert up["events_submitted"] == 1

    with pytest.raises(InteractionError) as error:
        manager.button_down(session.session_id, 800, 600)

    assert error.value.code == "coordinates_out_of_bounds"


def _write_desktop_entry(tmp_path: Path, name: str, exec_value: str, **extras: str) -> Path:
    applications = tmp_path / "applications"
    applications.mkdir(parents=True, exist_ok=True)
    lines = ["[Desktop Entry]", "Type=Application", f"Exec={exec_value}", f"Name={name}"]
    lines.extend(f"{key}={value}" for key, value in extras.items())
    entry = applications / name
    entry.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return entry


def test_launch_desktop_entry_resolves_exec_and_substitutes_arguments(
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = tmp_path / "bin-editor"
    editor.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    editor.chmod(0o755)
    _write_desktop_entry(
        tmp_path,
        "org.example.editor.desktop",
        f"{editor} %F --verbose",
    )
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_DIRS", raising=False)
    session = manager.create_agent_session("entry-launch", 800, 600)

    result = manager.launch_desktop_entry(
        session.session_id,
        "org.example.editor",
        ("/tmp/a.txt", "/tmp/b.txt"),
    )

    assert result["desktop_entry"] == "org.example.editor.desktop"
    assert result["resolved_argv"] == [
        str(editor),
        "/tmp/a.txt",
        "/tmp/b.txt",
        "--verbose",
    ]
    launched_argv = manager.backend.launch_calls[-1]
    assert launched_argv == (str(editor), "/tmp/a.txt", "/tmp/b.txt", "--verbose")


def test_launch_desktop_entry_rejects_missing_hidden_and_dbus_only_entries(
    manager: SessionManager,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.delenv("XDG_DATA_DIRS", raising=False)
    session = manager.create_agent_session("entry-guard", 800, 600)

    with pytest.raises(InteractionError) as error:
        manager.launch_desktop_entry(session.session_id, "org.missing.app")
    assert error.value.code == "desktop_entry_not_found"

    _write_desktop_entry(
        tmp_path,
        "org.example.hidden.desktop",
        "hidden-app",
        NoDisplay="true",
    )
    with pytest.raises(InteractionError) as error:
        manager.launch_desktop_entry(session.session_id, "org.example.hidden")
    assert error.value.code == "desktop_entry_hidden"

    dbus_only = _write_desktop_entry(tmp_path, "org.example.dbus.desktop", "")
    dbus_only.write_text(
        "[Desktop Entry]\nType=Application\nName=dbus\nDBusActivatable=true\n",
        encoding="utf-8",
    )
    with pytest.raises(InteractionError) as error:
        manager.launch_desktop_entry(session.session_id, "org.example.dbus")
    assert error.value.code == "desktop_entry_invalid"
