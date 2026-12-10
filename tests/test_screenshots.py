import json
import os
import struct
import zlib
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from kde_desktop_automation.backends import screenshots
from kde_desktop_automation.backends.screenshots import _safe_output_parent
from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.process import CommandResult


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", checksum)


def _png_image(width: int, height: int, compressed_data: bytes | None = None) -> bytes:
    header = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    row = b"\0" + b"\0\0\0\xff" * width
    image_data = compressed_data if compressed_data is not None else zlib.compress(row * height)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", header)
        + _png_chunk(b"IDAT", image_data)
        + _png_chunk(b"IEND", b"")
    )


@pytest.fixture(autouse=True)
def screenshot_helper_is_ready(monkeypatch) -> None:
    monkeypatch.setattr(
        screenshots,
        "screenshot_helper_status",
        lambda _env=None: {
            "available": True,
            "helper": "/usr/bin/kde-desktop-screenshot",
            "registered": True,
            "desktop_entry": "/home/test/.local/share/applications/kde-desktop-screenshot.desktop",
            "ready": True,
            "reason": None,
        },
    )


def test_capture_window_uses_kwin_screenshot2_for_exact_uuid(tmp_path, monkeypatch) -> None:
    output = tmp_path / "window.png"
    window_id = "e1a03123-8d0c-488d-9d55-1be270c44d50"
    session_env = {
        "WAYLAND_DISPLAY": "agent-wayland",
        "DBUS_SESSION_BUS_ADDRESS": "private-bus",
    }

    def fake_run(argv, *, env, timeout):
        assert argv[1:4] == ["capture-window", "--window-id", window_id]
        assert argv[4] == "--output"
        assert env == session_env
        assert timeout == 30.0
        Path(argv[-1]).write_bytes(_png_image(520, 360))
        metadata = json.dumps({"width": 520, "height": 360, "scale": 1.25, "window_id": window_id})
        return CommandResult(tuple(argv), 0, metadata, "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)
    result = screenshots.capture_window(output, window_id=window_id, env=session_env)

    assert result["source"] == "kwin-screenshot2"
    assert result["api"] == "org.kde.KWin.ScreenShot2"
    assert result["capture_mode"] == "window"
    assert result["window_id"] == window_id
    assert result["scale"] == 1.25
    assert result["width"] == 520
    assert result["height"] == 360
    assert os.stat(output).st_mode & 0o777 == 0o600


def test_capture_fails_with_actionable_error_without_authorized_registration(
    tmp_path,
    monkeypatch,
) -> None:
    output = tmp_path / "not-authorized.png"
    monkeypatch.setattr(
        screenshots,
        "screenshot_helper_status",
        lambda _env=None: {
            "available": True,
            "helper": "/usr/bin/kde-desktop-screenshot",
            "registered": False,
            "desktop_entry": None,
            "ready": False,
            "reason": "desktop_entry_missing_or_untrusted",
        },
    )

    with pytest.raises(InteractionError) as error:
        screenshots.capture_fullscreen(output, env={})

    assert error.value.code == "screenshot_helper_not_authorized"
    assert not output.exists()


def test_capture_fullscreen_uses_kwin_screenshot2_in_requested_environment(
    tmp_path, monkeypatch
) -> None:
    output = tmp_path / "private.png"
    session_env = {"WAYLAND_DISPLAY": "agent-wayland"}

    def fake_run(argv, *, env, timeout):
        assert argv[1] == "capture-workspace"
        assert env == session_env
        assert timeout == 30.0
        Path(argv[-1]).write_bytes(_png_image(1280, 800))
        return CommandResult(tuple(argv), 0, '{"width": 1280, "height": 800, "scale": 1.0}', "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)
    result = screenshots.capture_fullscreen(output, env=session_env)

    assert result["width"] == 1280
    assert result["height"] == 800
    assert os.stat(output).st_mode & 0o777 == 0o600


def test_capture_refuses_to_overwrite_existing_file(tmp_path, monkeypatch) -> None:
    output = tmp_path / "existing.png"
    output.write_bytes(b"keep")
    with pytest.raises(InteractionError, match="Refusing to overwrite"):
        screenshots.capture_fullscreen(output, env={})
    assert output.read_bytes() == b"keep"


def test_capture_removes_invalid_temporary_output(tmp_path, monkeypatch) -> None:
    output = tmp_path / "bad.png"

    def fake_run(argv, *, env, timeout):
        Path(argv[-1]).write_bytes(b"not a png")
        return CommandResult(tuple(argv), 0, "", "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)

    with pytest.raises(InteractionError, match="not a complete, valid PNG"):
        screenshots.capture_fullscreen(output, env={})
    assert not output.exists()


def test_failed_overwrite_preserves_existing_screenshot(tmp_path, monkeypatch) -> None:
    output = tmp_path / "existing.png"
    output.write_bytes(b"keep the previous capture")

    def fake_run(argv, *, env, timeout):
        Path(argv[-1]).write_bytes(_png_image(1024, 768))
        return CommandResult(tuple(argv), 0, '{"width": 1024, "height": 768, "scale": 1.0}', "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)

    with pytest.raises(InteractionError, match="did not match"):
        screenshots.capture_fullscreen(
            output,
            env={},
            overwrite=True,
            expected_size=(800, 600),
        )

    assert output.read_bytes() == b"keep the previous capture"


def test_capture_rejects_unsafe_shared_output_directory(tmp_path, monkeypatch) -> None:
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)

    def unexpected_run(*args, **kwargs):
        raise AssertionError("must not invoke KWin Screenshot2")

    monkeypatch.setattr(screenshots, "run_command", unexpected_run)

    with pytest.raises(InteractionError, match="Shared screenshot output directories"):
        screenshots.capture_fullscreen(shared / "capture.png", env={})


def test_shared_output_parent_requires_trusted_sticky_directory() -> None:
    assert _safe_output_parent(0o1777, 0)
    assert not _safe_output_parent(0o1777, os.getuid() + 1)
    assert not _safe_output_parent(0o777, os.getuid())


def test_capture_rejects_truncated_png_before_install(tmp_path, monkeypatch) -> None:
    output = tmp_path / "truncated.png"

    def fake_run(argv, *, env, timeout):
        Path(argv[-1]).write_bytes(_png_image(10, 10)[:24])
        return CommandResult(tuple(argv), 0, "", "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)

    with pytest.raises(InteractionError, match="not a complete, valid PNG"):
        screenshots.capture_fullscreen(output, env={})
    assert not output.exists()


def test_capture_rejects_invalid_compressed_image_data(tmp_path, monkeypatch) -> None:
    output = tmp_path / "invalid-idat.png"

    def fake_run(argv, *, env, timeout):
        Path(argv[-1]).write_bytes(_png_image(10, 10, compressed_data=b"not-zlib"))
        return CommandResult(tuple(argv), 0, "", "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)

    with pytest.raises(InteractionError, match="compressed image data is invalid"):
        screenshots.capture_fullscreen(output, env={})
    assert not output.exists()


def test_capture_area_uses_logical_rect_and_reports_cropped_image(tmp_path, monkeypatch) -> None:
    output = tmp_path / "region.png"
    session_env = {"WAYLAND_DISPLAY": "agent-wayland", "DBUS_SESSION_BUS_ADDRESS": "private-bus"}

    def fake_run(argv, *, env, timeout):
        assert argv[1:10] == [
            "capture-area",
            "--x",
            "-1920",
            "--y",
            "40",
            "--width",
            "300",
            "--height",
            "200",
        ]
        assert argv[10] == "--output"
        assert env == session_env
        assert timeout == 30.0
        Path(argv[-1]).write_bytes(_png_image(450, 300))
        return CommandResult(tuple(argv), 0, '{"width": 450, "height": 300, "scale": 1.5}', "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)
    result = screenshots.capture_area(
        output,
        x=-1920,
        y=40,
        width=300,
        height=200,
        env=session_env,
    )

    assert result["capture_mode"] == "area"
    assert result["logical_area"] == {"x": -1920, "y": 40, "width": 300, "height": 200}
    assert (result["width"], result["height"], result["scale"]) == (450, 300, 1.5)


def test_capture_reports_freshness_metadata_for_stale_frame_detection(
    tmp_path, monkeypatch
) -> None:
    output_one = tmp_path / "first.png"
    output_two = tmp_path / "second.png"
    png = _png_image(10, 10)

    def fake_run(argv, *, env, timeout):
        Path(argv[-1]).write_bytes(png)
        return CommandResult(tuple(argv), 0, '{"width": 10, "height": 10, "scale": 1.0}', "")

    monkeypatch.setattr(screenshots, "run_command", fake_run)

    first = screenshots.capture_fullscreen(output_one, env={})
    second = screenshots.capture_window(
        output_two,
        window_id="c47d2ff5-2c5a-4a35-9d0f-5ff2e5a1b7a1",
        env={},
    )

    assert first["capture_sequence"] < second["capture_sequence"]
    assert first["content_sha256"] == sha256(png).hexdigest()
    assert second["content_sha256"] == first["content_sha256"]
    captured_at = datetime.fromisoformat(first["captured_at"])
    assert datetime.now(UTC).replace(tzinfo=captured_at.tzinfo) - captured_at < timedelta(minutes=1)


@pytest.mark.parametrize(
    ("source_flags", "allow_dpms", "expected_calls", "expected_actions"),
    [
        ([False], True, ["capture-workspace"], []),
        (
            [True, False],
            True,
            ["capture-workspace", "test-window", "capture-workspace"],
            ["test-window"],
        ),
        (
            [True, True],
            False,
            ["capture-workspace", "test-window", "capture-workspace"],
            ["test-window"],
        ),
        (
            [True, True, False],
            True,
            ["capture-workspace", "test-window", "capture-workspace", "dpms", "capture-workspace"],
            ["test-window", "dpms-on"],
        ),
    ],
)
def test_capture_recovers_only_zero_filled_frames(
    tmp_path, monkeypatch, source_flags, allow_dpms, expected_calls, expected_actions
) -> None:
    output = tmp_path / "blank.png"
    selected_env = {"WAYLAND_DISPLAY": "private-wayland", "DBUS_SESSION_BUS_ADDRESS": "private"}
    frames = iter(source_flags)
    calls = []

    def fake_run(argv, *, env, timeout):
        assert env == selected_env
        assert not output.exists()
        calls.append(argv[1])
        if argv[1] == "test-window":
            return CommandResult(tuple(argv), 0, "", "")
        Path(argv[-1]).write_bytes(_png_image(10, 10))
        metadata = json.dumps(
            {"width": 10, "height": 10, "scale": 1.0, "source_all_zero": next(frames)}
        )
        return CommandResult(tuple(argv), 0, metadata, "")

    def wake():
        calls.append("dpms")
        return True

    monkeypatch.setattr(screenshots, "run_command", fake_run)
    monkeypatch.setattr(screenshots.time, "sleep", lambda seconds: None)
    result = screenshots.capture_fullscreen(
        output, env=selected_env, wake_display=wake if allow_dpms else None
    )
    assert calls == expected_calls
    assert result.get("wakeup", []) == expected_actions
    assert result["source_all_zero"] is source_flags[-1]
    assert ("uniformity_hint" in result) is source_flags[-1]


def test_capture_passes_max_width_and_reports_original_dimensions(tmp_path, monkeypatch) -> None:
    output = tmp_path / "downscaled.png"

    def fake_run(argv, *, env, timeout):
        assert argv[-4:-2] == ["--max-width", "512"]
        Path(argv[-1]).write_bytes(_png_image(256, 144))
        return CommandResult(
            tuple(argv),
            0,
            '{"width": 256, "height": 144, "scale": 0.5, '
            '"original_width": 1024, "original_height": 576, "max_width": 512}',
            "",
        )

    monkeypatch.setattr(screenshots, "run_command", fake_run)

    result = screenshots.capture_fullscreen(
        output, env={}, max_width=512, expected_size=(1024, 576)
    )

    assert result["width"] == 256
    assert result["original_width"] == 1024
    assert result["original_height"] == 576
    assert result["max_width"] == 512
    assert result["scale"] == 0.5

    with pytest.raises(InteractionError) as error:
        screenshots.capture_fullscreen(output, env={}, overwrite=True, max_width=0)
    assert error.value.code == "invalid_max_width"


def test_window_capture_without_shadow_reports_exact_frame_mapping(tmp_path, monkeypatch) -> None:
    output = tmp_path / "window.png"
    window_id = "e1a03123-8d0c-488d-9d55-1be270c44d50"
    seen: list[list[str]] = []

    def fake_run(argv, *, env, timeout):
        seen.append(list(argv))
        Path(argv[-1]).write_bytes(_png_image(520, 360))
        return CommandResult(
            tuple(argv),
            0,
            json.dumps({"width": 520, "height": 360, "scale": 1.25, "window_id": window_id}),
            "",
        )

    monkeypatch.setattr(screenshots, "run_command", fake_run)

    with_shadow = screenshots.capture_window(output, window_id=window_id, env={})
    without_shadow = screenshots.capture_window(
        output,
        window_id=window_id,
        env={},
        overwrite=True,
        include_shadow=False,
    )

    assert "--no-shadow" not in seen[0]
    assert "--no-shadow" in seen[1]
    assert "frame_mapping" not in with_shadow
    assert without_shadow["frame_mapping"]["status"] == "window_frame"
    assert without_shadow["frame_mapping"]["pixels_per_logical_pixel"] == 1.25
