import json

from rich.text import Text
from typer.testing import CliRunner

from kde_desktop_automation import diagnostics
from kde_desktop_automation.cli import app


def test_doctor_json_requires_explicit_user_desktop_commands() -> None:
    result = CliRunner().invoke(app, ["doctor", "--json"])

    assert result.exit_code == 0
    report = json.loads(result.stdout)
    assert report["ok"] is True
    assert report["data"]["user_desktop"]["explicit_command_required"] is True
    assert report["data"]["user_desktop"]["window.list"] is None
    assert report["data"]["user_desktop"]["window.capability_probe_performed"] is False
    assert report["data"]["user_desktop"]["window.set_fullscreen"] is None
    assert report["data"]["user_desktop"]["window.set_maximized"] is None
    assert report["data"]["safety"]["silent_fallback_to_user_desktop"] is False
    assert report["data"]["safety"]["explicit_user_desktop_command_required"] is True
    assert report["data"]["agent_session"]["input.inject"] is False
    assert report["data"]["agent_session"]["input.global_click"] is False
    assert "screenshot.area.capture" in report["data"]["agent_session"]
    assert report["data"]["user_desktop"]["input.global_drag"] is None
    assert report["data"]["agent_session"]["input.effect_ack"] is False
    assert "playerctl" in report["data"]["tools"]
    assert "wpctl" in report["data"]["tools"]
    assert "pactl" in report["data"]["tools"]
    assert "systemd-inhibit" in report["data"]["tools"]


def test_doctor_reports_screenshot_helper_registration_readiness(monkeypatch) -> None:
    status = {
        "available": True,
        "helper": "/home/test/.local/bin/kde-desktop-screenshot",
        "registered": False,
        "desktop_entry": None,
        "ready": False,
        "reason": "desktop_entry_missing_or_untrusted",
    }
    monkeypatch.setattr(diagnostics, "screenshot_helper_status", lambda: status)

    result = CliRunner().invoke(app, ["doctor", "--json"])

    report = json.loads(result.stdout)["data"]
    assert report["screenshot_helper"] == status
    assert report["tools"]["kde-desktop-screenshot"] == status["helper"]
    assert report["agent_session"]["screenshot.capture"] is False


def test_media_control_cli_passes_explicit_player_action_and_seek_offset(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def media_control(self, player, action, *, seconds=None):
            calls.append((self.session, player, action, seconds))
            return {
                "target": {"kind": self.session},
                "player": player,
                "action": action,
                "seconds": seconds,
            }

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)

    result = CliRunner().invoke(
        app,
        [
            "--session",
            "user-desktop",
            "media",
            "control",
            "spotify",
            "seek",
            "--seconds",
            "-15",
            "--json",
        ],
    )

    assert result.exit_code == 0
    assert calls == [("user-desktop", "spotify", "seek", -15.0)]
    assert json.loads(result.stdout)["data"]["seconds"] == -15.0


def test_session_create_and_extend_accept_lease_duration(monkeypatch) -> None:
    calls = []

    class FakeManager:
        def create_agent_session(
            self,
            name,
            width,
            height,
            *,
            make_default=False,
            duration_seconds,
        ):
            calls.append(("create", name, width, height, make_default, duration_seconds))
            return {"session_id": "agent-123456789abc"}

        def public_record(self, record):
            return record

        def extend_session(self, session_id, *, duration_seconds):
            calls.append(("extend", session_id, duration_seconds))
            return {"session_id": session_id, "expires_at": None}

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)
    runner = CliRunner()

    created = runner.invoke(
        app,
        ["session", "create", "--duration", "-1", "--json"],
    )
    extended = runner.invoke(
        app,
        ["session", "extend", "agent-123456789abc", "--duration", "3600", "--json"],
    )

    assert created.exit_code == 0
    assert extended.exit_code == 0
    assert calls == [
        ("create", "agent", 1280, 800, False, -1),
        ("extend", "agent-123456789abc", 3600),
    ]
    assert json.loads(extended.stdout)["data"]["expires_at"] is None


def test_media_seek_to_cli_passes_absolute_position_to_selected_target(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def media_seek_to(self, player, position_seconds):
            calls.append((self.session, player, position_seconds))
            return {
                "target": {"kind": self.session},
                "player": player,
                "position_seconds": position_seconds,
            }

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)

    result = CliRunner().invoke(
        app,
        [
            "--session",
            "agent-123456789abc",
            "media",
            "seek-to",
            "vlc",
            "142.75",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls == [("agent-123456789abc", "vlc", 142.75)]
    assert json.loads(result.stdout)["data"]["position_seconds"] == 142.75


def test_media_seek_by_and_wait_for_status_cli_use_exact_player_and_target(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def media_seek_by(self, player, seconds):
            calls.append((self.session, "seek-by", player, seconds))
            return {"player": player, "seconds": seconds, "action": "seek-by"}

        def media_wait_for_status(self, player, expected_status, *, timeout):
            calls.append((self.session, "wait", player, expected_status, timeout))
            return {"player": player, "playback_status": expected_status}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)

    seek = CliRunner().invoke(
        app,
        [
            "--session",
            "agent-123456789abc",
            "media",
            "seek-by",
            "vlc",
            "--seconds",
            "-15",
            "--json",
        ],
    )
    wait = CliRunner().invoke(
        app,
        [
            "--session",
            "agent-123456789abc",
            "media",
            "wait-for-status",
            "vlc",
            "Paused",
            "--timeout",
            "4",
            "--json",
        ],
    )

    assert seek.exit_code == 0, seek.stdout + seek.stderr
    assert wait.exit_code == 0, wait.stdout + wait.stderr
    assert calls == [
        ("agent-123456789abc", "seek-by", "vlc", -15.0),
        ("agent-123456789abc", "wait", "vlc", "Paused", 4.0),
    ]
    assert json.loads(wait.stdout)["data"]["playback_status"] == "Paused"


def test_global_pointer_and_window_state_cli_use_explicit_selected_target(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def input_click_at(self, x, y, *, button="left", settle_seconds=0):
            calls.append(("click-at", self.session, x, y, button))
            return {"target": {"kind": self.session}, "x": x, "y": y}

        def input_drag(
            self,
            start_x,
            start_y,
            end_x,
            end_y,
            *,
            button="left",
            steps=8,
            duration_ms=750,
            hold_ms=100,
            end_pause_ms=250,
            settle_seconds=0,
        ):
            calls.append(
                (
                    "drag",
                    self.session,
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
            return {"target": {"kind": self.session}, "steps": steps}

        def window_set_minimized(self, window_id, minimized, **_preconditions):
            calls.append(("minimize", self.session, window_id, minimized))
            return {"target": {"kind": self.session}, "minimized": minimized}

        def window_set_fullscreen(self, window_id, fullscreen, **_preconditions):
            calls.append(("fullscreen", self.session, window_id, fullscreen))
            return {"target": {"kind": self.session}, "fullscreen": fullscreen}

        def window_set_maximized(self, window_id, maximized, **_preconditions):
            calls.append(("maximized", self.session, window_id, maximized))
            return {"target": {"kind": self.session}, "maximized": maximized}

        def window_set_geometry(self, window_id, x, y, width, height, **_preconditions):
            calls.append(("geometry", self.session, window_id, x, y, width, height))
            return {"target": {"kind": self.session}, "verified": True}

        def pointer_position(self):
            calls.append(("pointer-position", self.session))
            return {"target": {"kind": self.session}, "x": 30, "y": 40}

        def observe(self, *, screenshot_output=None, overwrite=False):
            calls.append(("observe", self.session, screenshot_output, overwrite))
            return {"target": {"kind": self.session}, "snapshot_id": "snapshot-test"}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    runner = CliRunner()
    click = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "input",
            "click-at",
            "--json",
            "--",
            "-1200",
            "300",
        ],
    )
    drag = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "input",
            "drag",
            "--steps",
            "4",
            "--json",
            "--",
            "-10",
            "20",
            "40",
            "60",
        ],
    )
    minimize = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "window",
            "set-minimized",
            "window-uuid",
            "minimized",
            "--json",
        ],
    )
    live_alias_minimize = runner.invoke(
        app,
        [
            "user-desktop",
            "window",
            "set-minimized",
            "window-uuid",
            "restored",
            "--json",
        ],
    )
    fullscreen = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "window",
            "set-fullscreen",
            "window-uuid",
            "fullscreen",
            "--json",
        ],
    )
    maximized = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "window",
            "set-maximized",
            "window-uuid",
            "restored",
            "--json",
        ],
    )
    geometry = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "window",
            "set-geometry",
            "window-uuid",
            "10",
            "20",
            "640",
            "480",
            "--json",
        ],
    )
    pointer = runner.invoke(
        app,
        ["--session", "agent-123456789abc", "pointer", "position", "--json"],
    )
    observation = runner.invoke(
        app,
        ["--session", "agent-123456789abc", "observe", "--json"],
    )

    assert click.exit_code == 0, click.stdout + click.stderr
    assert drag.exit_code == 0, drag.stdout + drag.stderr
    assert minimize.exit_code == 0, minimize.stdout + minimize.stderr
    assert live_alias_minimize.exit_code == 0, (
        live_alias_minimize.stdout + live_alias_minimize.stderr
    )
    assert fullscreen.exit_code == 0, fullscreen.stdout + fullscreen.stderr
    assert maximized.exit_code == 0, maximized.stdout + maximized.stderr
    assert geometry.exit_code == 0, geometry.stdout + geometry.stderr
    assert pointer.exit_code == 0, pointer.stdout + pointer.stderr
    assert observation.exit_code == 0, observation.stdout + observation.stderr
    assert calls == [
        ("click-at", "user-desktop", -1200, 300, "left"),
        ("drag", "user-desktop", -10, 20, 40, 60, "left", 4, 750, 100, 250),
        ("minimize", "user-desktop", "window-uuid", True),
        ("minimize", "user-desktop", "window-uuid", False),
        ("fullscreen", "user-desktop", "window-uuid", True),
        ("maximized", "user-desktop", "window-uuid", False),
        ("geometry", "user-desktop", "window-uuid", 10, 20, 640, 480),
        ("pointer-position", "agent-123456789abc"),
        ("observe", "agent-123456789abc", None, False),
    ]


def test_cli_passes_window_identity_preconditions(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def window_set_maximized(
            self,
            window_id,
            maximized,
            *,
            expected_app_id=None,
            expected_pid=None,
        ):
            calls.append((self.session, window_id, maximized, expected_app_id, expected_pid))
            return {"target": {"kind": self.session}, "maximized": maximized}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    result = CliRunner().invoke(
        app,
        [
            "--session",
            "user-desktop",
            "window",
            "set-maximized",
            "window-uuid",
            "maximized",
            "--expect-app-id",
            "org.kde.kate",
            "--expect-pid",
            "1234",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls == [("user-desktop", "window-uuid", True, "org.kde.kate", 1234)]


def test_media_list_and_inspect_cli_return_json_for_selected_target(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def media_players(self):
            calls.append((self.session, "list"))
            return {"target": {"kind": self.session}, "players": [{"name": "vlc"}]}

        def media_inspect(self, player):
            calls.append((self.session, "inspect", player))
            return {"target": {"kind": self.session}, "player": player, "position_seconds": 3.5}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    runner = CliRunner()

    listing = runner.invoke(
        app,
        ["--session", "agent-123456789abc", "media", "list", "--json"],
    )
    inspected = runner.invoke(
        app,
        [
            "--session",
            "agent-123456789abc",
            "media",
            "inspect",
            "vlc",
            "--json",
        ],
    )

    assert listing.exit_code == 0
    assert inspected.exit_code == 0
    assert calls == [
        ("agent-123456789abc", "list"),
        ("agent-123456789abc", "inspect", "vlc"),
    ]
    assert json.loads(inspected.stdout)["data"]["position_seconds"] == 3.5


def test_audio_mute_wait_and_route_cli_use_explicit_selectors(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def audio_set_mute(self, direction, device_name, muted):
            calls.append((self.session, "mute", direction, device_name, muted))
            return {"muted": muted}

        def audio_wait_for_mute(self, direction, device_name, muted, *, timeout):
            calls.append((self.session, "wait-mute", direction, device_name, muted, timeout))
            return {"muted": muted}

        def audio_route_stream(
            self,
            stream_id,
            sink_name,
            *,
            application_name,
            process_id=None,
        ):
            calls.append(
                (self.session, "route", stream_id, sink_name, application_name, process_id)
            )
            return {"stream_id": stream_id, "sink_name": sink_name}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    runner = CliRunner()

    muted = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "audio",
            "set-mute",
            "source",
            "usb_mic",
            "mute",
            "--json",
        ],
    )
    waited = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "audio",
            "wait-for-mute",
            "source",
            "usb_mic",
            "unmute",
            "--timeout",
            "3",
            "--json",
        ],
    )
    routed = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "audio",
            "route-stream",
            "17",
            "headphones",
            "--application",
            "Firefox",
            "--process-id",
            "555",
            "--json",
        ],
    )

    assert muted.exit_code == 0, muted.stdout + muted.stderr
    assert waited.exit_code == 0, waited.stdout + waited.stderr
    assert routed.exit_code == 0, routed.stdout + routed.stderr
    assert calls == [
        ("user-desktop", "mute", "source", "usb_mic", True),
        ("user-desktop", "wait-mute", "source", "usb_mic", False, 3.0),
        ("user-desktop", "route", 17, "headphones", "Firefox", 555),
    ]


def test_power_inhibitor_cli_uses_explicit_live_target_and_release_id(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def power_inhibit(self, inhibitor, *, duration_seconds, reason):
            calls.append((self.session, "inhibit", inhibitor, duration_seconds, reason))
            return {"id": "a" * 32, "inhibitor": inhibitor}

        def power_list_inhibitors(self):
            calls.append((self.session, "list"))
            return {"count": 1, "inhibitors": [{"id": "a" * 32}]}

        def power_release_inhibitor(self, inhibitor_id):
            calls.append((self.session, "release", inhibitor_id))
            return {"id": inhibitor_id, "released": True}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    runner = CliRunner()
    started = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "power",
            "inhibit",
            "screen-lock",
            "--duration",
            "-1",
            "--reason",
            "presentation",
            "--json",
        ],
    )
    listed = runner.invoke(
        app,
        ["--session", "user-desktop", "power", "list", "--json"],
    )
    released = runner.invoke(
        app,
        ["--session", "user-desktop", "power", "release", "a" * 32, "--json"],
    )

    assert started.exit_code == 0, started.stdout + started.stderr
    assert listed.exit_code == 0, listed.stdout + listed.stderr
    assert released.exit_code == 0, released.stdout + released.stderr
    assert calls == [
        ("user-desktop", "inhibit", "screen-lock", -1, "presentation"),
        ("user-desktop", "list"),
        ("user-desktop", "release", "a" * 32),
    ]
    assert json.loads(started.stdout)["data"]["id"] == "a" * 32


def test_session_list_json_is_empty_without_starting_a_session(tmp_path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    result = CliRunner().invoke(app, ["session", "list", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"] == []


def test_unknown_session_error_is_json_when_requested(tmp_path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    result = CliRunner().invoke(app, ["session", "show", "agent-000000000000", "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["ok"] is False
    assert payload["error"]["code"] == "session_not_found"


def test_key_command_requires_a_managed_session(tmp_path, monkeypatch) -> None:
    runtime = tmp_path / "runtime"
    runtime.mkdir(mode=0o700)
    runtime.chmod(0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))

    result = CliRunner().invoke(
        app,
        ["session", "key", "agent-000000000000", "CTRL+N", "--json"],
    )

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "session_not_found"


def test_user_desktop_window_list_requires_explicit_namespace_and_returns_json(
    monkeypatch,
) -> None:
    class FakeUserDesktopBackend:
        def list_windows(self):
            return {
                "target": {"kind": "user-desktop"},
                "count": 0,
                "windows": [],
            }

    monkeypatch.setattr("kde_desktop_automation.cli.UserDesktopBackend", FakeUserDesktopBackend)
    runner = CliRunner()

    result = runner.invoke(app, ["user-desktop", "window", "list", "--json"])
    root_help = runner.invoke(app, ["--help"])

    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"]["target"]["kind"] == "user-desktop"
    assert "user-desktop" in root_help.stdout


def test_nested_help_explains_global_target_placement_and_live_audio_limit() -> None:
    runner = CliRunner()

    root_help = runner.invoke(app, ["--help"])
    window_help = runner.invoke(app, ["window", "--help"])
    window_list_help = runner.invoke(app, ["window", "list", "--help"])
    audio_help = runner.invoke(app, ["audio", "--help"])
    audio_list_help = runner.invoke(app, ["audio", "list", "--help"])
    root_help_text = " ".join(Text.from_ansi(root_help.stdout).plain.split())
    window_help_text = " ".join(Text.from_ansi(window_help.stdout).plain.split())
    window_list_help_text = " ".join(Text.from_ansi(window_list_help.stdout).plain.split())
    audio_help_text = " ".join(Text.from_ansi(audio_help.stdout).plain.split())
    audio_list_help_text = " ".join(Text.from_ansi(audio_list_help.stdout).plain.split())

    assert root_help.exit_code == 0
    assert "--session before the command group" in root_help_text
    assert window_help.exit_code == 0
    assert "global --session before 'window'" in window_help_text
    assert window_list_help.exit_code == 0
    assert "global --session before 'window'" in window_list_help_text
    assert audio_help.exit_code == 0
    assert "--session user-desktop before 'audio'" in audio_help_text
    assert audio_list_help.exit_code == 0
    assert "live only" in audio_list_help_text
    assert "--session user-desktop before audio" in audio_list_help_text


def test_shared_window_commands_use_explicit_user_desktop_session_only(monkeypatch) -> None:
    class FakeUserDesktopBackend:
        def list_windows(self):
            return {"target": {"kind": "user-desktop"}, "count": 0, "windows": []}

    def unexpected_private_manager():
        raise AssertionError("user-desktop must not instantiate or call a private session manager")

    monkeypatch.setattr("kde_desktop_automation.cli.UserDesktopBackend", FakeUserDesktopBackend)
    monkeypatch.setattr("kde_desktop_automation.cli._manager", unexpected_private_manager)

    result = CliRunner().invoke(
        app,
        ["--session", "user-desktop", "window", "list", "--json"],
    )

    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"]["target"]["kind"] == "user-desktop"


def test_shared_commands_without_selector_use_private_default_only(monkeypatch) -> None:
    monkeypatch.delenv("KDE_DESKTOP_SESSION", raising=False)
    default_id = "agent-123456789abc"
    calls: list[str] = []

    class FakeManager:
        def default_session_id(self):
            return default_id

        def list_windows(self, session_id):
            calls.append(session_id)
            return {
                "target": {"kind": "agent-session", "session_id": session_id},
                "count": 0,
                "windows": [],
            }

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)

    result = CliRunner().invoke(app, ["window", "list", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"]["target"] == {
        "kind": "agent-session",
        "session_id": default_id,
    }
    assert calls == [default_id]


def test_environment_session_selects_private_target_for_shared_cli(monkeypatch) -> None:
    environment_id = "agent-123456789abc"
    default_id = "agent-abcdef123456"
    monkeypatch.setenv("KDE_DESKTOP_SESSION", environment_id)
    calls: list[str] = []

    class FakeManager:
        def default_session_id(self):
            return default_id

        def list_windows(self, session_id):
            calls.append(session_id)
            return {
                "target": {"kind": "agent-session", "session_id": session_id},
                "count": 0,
                "windows": [],
            }

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)
    result = CliRunner().invoke(app, ["window", "list", "--json"])

    assert result.exit_code == 0
    assert json.loads(result.stdout)["data"]["target"]["session_id"] == environment_id
    assert calls == [environment_id]


def test_missing_private_default_never_falls_back_to_user_desktop(monkeypatch) -> None:
    class FakeManager:
        def default_session_id(self):
            return None

    def unexpected_user_desktop():
        raise AssertionError("missing private default must not attach to the live desktop")

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)
    monkeypatch.setattr("kde_desktop_automation.cli.UserDesktopBackend", unexpected_user_desktop)

    result = CliRunner().invoke(app, ["window", "list", "--json"])

    assert result.exit_code == 2
    payload = json.loads(result.stdout)
    assert payload["error"]["code"] == "private_default_session_unset"


def test_shared_input_uses_matching_window_command_for_private_target(monkeypatch) -> None:
    session_id = "agent-123456789abc"
    window_id = "b5ff2329-3976-4c31-bf31-1538cb97c8f0"
    calls: list[tuple[str, str, str]] = []

    class FakeManager:
        def send_key_to_window(self, target_session_id, target_window_id, chord):
            calls.append((target_session_id, target_window_id, chord))
            return {
                "target": {
                    "kind": "agent-session",
                    "session_id": target_session_id,
                    "window_id": target_window_id,
                },
                "action": f"key {chord}",
                "effect_verified": False,
            }

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)

    result = CliRunner().invoke(
        app,
        ["--session", session_id, "input", "key", window_id, "CTRL+S", "--json"],
    )

    assert result.exit_code == 0
    assert calls == [(session_id, window_id, "CTRL+S")]
    assert json.loads(result.stdout)["data"]["target"]["window_id"] == window_id


def test_window_wait_returns_a_unique_match_for_selected_target(monkeypatch) -> None:
    session_id = "agent-123456789abc"

    class FakeManager:
        def find_window(self, target_session_id, *, app_id, title):
            assert target_session_id == session_id
            assert app_id == "org.kde.kate"
            assert title == "notes"
            return {
                "target": {"kind": "agent-session", "session_id": target_session_id},
                "observed_at": "2026-11-10T12:00:00+00:00",
                "window": {
                    "window_id": "b5ff2329-3976-4c31-bf31-1538cb97c8f0",
                    "fullscreen": True,
                },
            }

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)

    result = CliRunner().invoke(
        app,
        [
            "--session",
            session_id,
            "window",
            "wait",
            "--app-id",
            "org.kde.kate",
            "--title",
            "notes",
            "--timeout",
            "1",
            "--fullscreen",
            "--json",
        ],
    )

    assert result.exit_code == 0
    data = json.loads(result.stdout)["data"]
    assert data["window"]["window_id"] == "b5ff2329-3976-4c31-bf31-1538cb97c8f0"
    assert data["waited_seconds"] >= 0
    assert data["wait_condition"] == {"fullscreen": True}


def test_window_wait_cli_supports_borderless_display_coverage(monkeypatch) -> None:
    session_id = "agent-123456789abc"

    class FakeManager:
        def find_window(self, target_session_id, *, app_id, title):
            assert target_session_id == session_id
            assert app_id == "org.example.Game"
            assert title is None
            return {
                "target": {"kind": "agent-session", "session_id": target_session_id},
                "observed_at": "2026-11-10T12:00:00+00:00",
                "window": {
                    "window_id": "b5ff2329-3976-4c31-bf31-1538cb97c8f0",
                    "app_id": app_id,
                    "geometry": {
                        "x": 0,
                        "y": 0,
                        "width": 1920,
                        "height": 1080,
                        "coordinate_space": "logical-desktop-pixels",
                    },
                },
            }

        def displays(self, target_session_id):
            assert target_session_id == session_id
            return [
                {
                    "name": "DP-1",
                    "x": 0,
                    "y": 0,
                    "width": 1920,
                    "height": 1080,
                    "coordinate_space": "logical-desktop-pixels",
                }
            ]

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)

    result = CliRunner().invoke(
        app,
        [
            "--session",
            session_id,
            "window",
            "wait",
            "--app-id",
            "org.example.Game",
            "--fills-display",
            "--json",
        ],
    )

    assert result.exit_code == 0
    data = json.loads(result.stdout)["data"]
    assert data["wait_condition"] == {"fills_display": True}
    assert data["matched_displays"] == ["DP-1"]


def test_window_screenshot_cli_uses_shared_selected_window_operation(monkeypatch, tmp_path) -> None:
    calls = []
    output = tmp_path / "inactive-window.png"
    window_id = "b5ff2329-3976-4c31-bf31-1538cb97c8f0"

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def screenshot_window(
            self,
            selected_window_id,
            selected_output,
            *,
            overwrite=False,
            expected_app_id=None,
            expected_pid=None,
            include_shadow=True,
            max_width=None,
        ):
            calls.append(
                (
                    self.session,
                    selected_window_id,
                    selected_output,
                    overwrite,
                    expected_app_id,
                    expected_pid,
                    include_shadow,
                    max_width,
                )
            )
            return {
                "target": {"kind": self.session, "window_id": selected_window_id},
                "path": str(selected_output),
                "capture_mode": "window",
                "focus_changed": False,
            }

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    result = CliRunner().invoke(
        app,
        [
            "--session",
            "user-desktop",
            "window",
            "screenshot",
            window_id,
            "--output",
            str(output),
            "--overwrite",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls == [("user-desktop", window_id, output, True, None, None, True, None)]
    payload = json.loads(result.stdout)
    assert payload["data"]["target"]["window_id"] == window_id
    assert payload["data"]["focus_changed"] is False


def test_region_cli_uses_explicit_target_and_region_local_coordinates(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def region_create(self, *, display_name, x, y, width, height):
            calls.append(("create", self.session, display_name, x, y, width, height))
            return {"region_id": "region-0123456789ab", "target": {"kind": self.session}}

        def region_click_at(
            self,
            region_id,
            x,
            y,
            *,
            button="left",
            settle_seconds=0,
            cell=None,
            cell_width=None,
            cell_height=None,
        ):
            calls.append(("click", self.session, region_id, x, y, button))
            return {"region_id": region_id, "point": [x, y], "button": button}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    runner = CliRunner()
    created = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "region",
            "create",
            "DP-2",
            "25",
            "40",
            "300",
            "200",
            "--json",
        ],
    )
    clicked = runner.invoke(
        app,
        [
            "--session",
            "user-desktop",
            "region",
            "click",
            "region-0123456789ab",
            "7",
            "8",
            "--button",
            "right",
            "--json",
        ],
    )

    assert created.exit_code == 0, created.stdout + created.stderr
    assert clicked.exit_code == 0, clicked.stdout + clicked.stderr
    assert calls == [
        ("create", "user-desktop", "DP-2", 25, 40, 300, 200),
        ("click", "user-desktop", "region-0123456789ab", 7, 8, "right"),
    ]
    assert json.loads(clicked.stdout)["data"]["point"] == [7, 8]


def test_input_hold_cli_uses_explicit_target_and_split_phases(monkeypatch) -> None:
    calls = []

    class FakeOperations:
        def __init__(self, session, **_kwargs):
            self.session = session

        def input_move(self, x, y, *, settle_seconds=0):
            calls.append(("move", self.session, x, y))
            return {"point": [x, y]}

        def input_key_down(self, chord, *, hold_seconds=300):
            calls.append(("key-down", self.session, chord, hold_seconds))
            return {"key_state": "pressed", "chord": chord}

        def input_key_up(self, chord):
            calls.append(("key-up", self.session, chord))
            return {"key_state": "released", "chord": chord}

        def input_button_down(self, x, y, *, button="left", hold_seconds=300):
            calls.append(("button-down", self.session, x, y, button, hold_seconds))
            return {"button_state": "pressed"}

        def input_button_up(self, *, button="left", settle_seconds=0):
            calls.append(("button-up", self.session, button))
            return {"button_state": "released"}

    monkeypatch.setattr("kde_desktop_automation.cli.DesktopOperations", FakeOperations)
    runner = CliRunner()
    arguments = [
        ["--session", "user-desktop", "input", "key-down", "W", "--json"],
        ["--session", "user-desktop", "input", "key-up", "W", "--json"],
        ["--session", "user-desktop", "input", "move", "120", "80", "--json"],
        [
            "--session",
            "user-desktop",
            "input",
            "button-down",
            "30",
            "41",
            "--button",
            "right",
            "--hold-seconds",
            "60",
            "--json",
        ],
        ["--session", "user-desktop", "input", "button-up", "--button", "right", "--json"],
    ]

    results = [runner.invoke(app, argv) for argv in arguments]

    assert all(result.exit_code == 0 for result in results), [r.stdout for r in results]
    assert calls == [
        ("key-down", "user-desktop", "W", 300),
        ("key-up", "user-desktop", "W"),
        ("move", "user-desktop", 120, 80),
        ("button-down", "user-desktop", 30, 41, "right", 60),
        ("button-up", "user-desktop", "right"),
    ]


def test_launch_entry_cli_resolves_the_desktop_entry(monkeypatch, tmp_path) -> None:
    calls = []

    class FakeManager:
        def launch_desktop_entry(self, session_id, entry, args):
            calls.append(("launch-entry", session_id, entry, args))
            return {"session_id": session_id, "desktop_entry": entry}

    monkeypatch.setattr("kde_desktop_automation.cli._manager", FakeManager)

    result = CliRunner().invoke(
        app,
        [
            "session",
            "launch-entry",
            "agent-0123456789ab",
            "org.kde.kate",
            "/tmp/note.txt",
            "--json",
        ],
    )

    assert result.exit_code == 0, result.stdout + result.stderr
    assert calls == [("launch-entry", "agent-0123456789ab", "org.kde.kate", ("/tmp/note.txt",))]
    assert json.loads(result.stdout)["data"]["desktop_entry"] == "org.kde.kate"
