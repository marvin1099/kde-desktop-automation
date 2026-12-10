from __future__ import annotations

import asyncio
import base64
import sys
from pathlib import Path
from threading import Event
from typing import Any, cast

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, ImageContent

from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.mcp_server import OperationsFactory, create_mcp_server


class FakeOperations:
    selected_sessions: list[str | None] = []
    screenshot_png = b"\x89PNG\r\n\x1a\nmock-png"
    screenshot_available = True

    def __init__(self, session: str | None) -> None:
        self.session = session
        self.selected_sessions.append(session)

    def window_list(self) -> dict[str, Any]:
        if self.session is None:
            raise InteractionError(
                "private_default_session_unset",
                "No private default is set.",
            )
        return {"target": {"kind": self.session}}

    def window_wait(
        self,
        *,
        app_id: str | None,
        title: str | None,
        timeout: float,
        fullscreen: bool,
        fills_display: bool,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "app_id": app_id,
            "title": title,
            "timeout": timeout,
            "fullscreen": fullscreen,
            "fills_display": fills_display,
        }

    def window_set_minimized(
        self,
        window_id: str,
        minimized: bool,
        **_preconditions: Any,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session, "window_id": window_id},
            "minimized": minimized,
        }

    def window_set_fullscreen(
        self,
        window_id: str,
        fullscreen: bool,
        **_preconditions: Any,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session, "window_id": window_id},
            "fullscreen": fullscreen,
        }

    def window_set_maximized(
        self,
        window_id: str,
        maximized: bool,
        **preconditions: Any,
    ) -> dict[str, Any]:
        result = {
            "target": {"kind": self.session, "window_id": window_id},
            "maximized": maximized,
        }
        if preconditions:
            result["preconditions"] = preconditions
        return result

    def window_set_geometry(
        self,
        window_id: str,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session, "window_id": window_id},
            "requested_geometry": {"x": x, "y": y, "width": width, "height": height},
            "verified": True,
        }

    def pointer_position(self) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "x": 12, "y": 34}

    def window_active(self) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "window": {"window_id": "window-active", "active": True},
            "note": "Read-only active-window query; no input was sent.",
        }

    def input_health_check(self) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "action": "input-health-check",
            "pointer_delivery_verified": True,
            "keyboard": {"delivery_verifiable": False},
        }

    def input_key_down(self, chord: str, *, hold_seconds: int = 300) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "chord": chord,
            "key_state": "pressed",
            "planned_hold_seconds": hold_seconds,
        }

    def input_key_up(self, chord: str) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "chord": chord, "key_state": "released"}

    def input_button_down(
        self,
        x: int,
        y: int,
        *,
        button: str = "left",
        hold_seconds: int = 300,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "point": [x, y],
            "button": button,
            "button_state": "pressed",
            "planned_hold_seconds": hold_seconds,
        }

    def input_button_up(
        self,
        *,
        button: str = "left",
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "target": {"kind": self.session},
            "button": button,
            "button_state": "released",
        }
        if settle_seconds:
            data["settle"] = {"settle_seconds": settle_seconds}
        return data

    def capabilities(self) -> dict[str, Any]:
        return {"capabilities": {"screenshot.capture": self.screenshot_available}}

    def observe(
        self,
        *,
        screenshot_output: Path | None = None,
        overwrite: bool = False,
        max_width: int | None = None,
    ):
        del overwrite
        if screenshot_output is not None:
            screenshot_output.write_bytes(self.screenshot_png)
        return {
            "target": {"kind": self.session},
            "snapshot_id": "snapshot-test",
            "screenshot": None
            if screenshot_output is None
            else {
                "path": str(screenshot_output),
                "width": 1,
                "height": 1,
            },
        }

    def input_click_at(
        self, x: int, y: int, *, button: str = "left", settle_seconds: int = 0
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"target": {"kind": self.session}, "point": [x, y], "button": button}
        if settle_seconds:
            data["settle"] = {"settle_seconds": settle_seconds}
        return data

    def input_move(self, x: int, y: int, *, settle_seconds: int = 0) -> dict[str, Any]:
        data: dict[str, Any] = {
            "target": {"kind": self.session},
            "point": [x, y],
            "note": "Pointer motion only; button state is unchanged.",
        }
        if settle_seconds:
            data["settle"] = {"settle_seconds": settle_seconds}
        return data

    def input_drag(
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
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "target": {"kind": self.session},
            "path": [start_x, start_y, end_x, end_y],
            "button": button,
            "steps": steps,
            "duration_ms": duration_ms,
            "hold_ms": hold_ms,
            "end_pause_ms": end_pause_ms,
        }
        if settle_seconds:
            data["settle"] = {"settle_seconds": settle_seconds}
        return data

    def region_create(
        self,
        *,
        display_name: str,
        x: int,
        y: int,
        width: int,
        height: int,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "region_id": "region-0123456789ab",
            "display_name": display_name,
            "geometry": {"x": x, "y": y, "width": width, "height": height},
        }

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
        return {
            "target": {"kind": self.session},
            "region_id": "region-0123456789ab",
            "kind": "window",
            "anchor": {"window_id": window_id, "app_id": expected_app_id, "pid": expected_pid},
            "geometry": {"x": x, "y": y, "width": width, "height": height},
        }

    def region_rebind(
        self,
        region_id: str,
        window_id: str,
        *,
        expected_app_id: str | None = None,
        expected_pid: int | None = None,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "region_id": region_id,
            "kind": "window",
            "anchor": {"window_id": window_id, "app_id": expected_app_id, "pid": expected_pid},
        }

    def region_list(self) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "count": 0, "regions": []}

    def region_show(self, region_id: str) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "region_id": region_id}

    def region_delete(self, region_id: str) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "region_id": region_id, "deleted": True}

    def region_observe(
        self,
        region_id: str,
        *,
        screenshot_output: Path,
        overwrite: bool = False,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        del overwrite
        screenshot_output.write_bytes(self.screenshot_png)
        return {
            "target": {"kind": self.session},
            "region": {"region_id": region_id},
            "screenshot": {"path": str(screenshot_output), "width": 1, "height": 1},
        }

    def region_click_at(
        self,
        region_id: str,
        x: int | None,
        y: int | None,
        *,
        button: str = "left",
        settle_seconds: int = 0,
        cell: str | None = None,
        cell_width: int | None = None,
        cell_height: int | None = None,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "target": {"kind": self.session},
            "region_id": region_id,
            "point": [x, y],
            "button": button,
        }
        if cell is not None:
            data["cell"] = cell
        if settle_seconds:
            data["settle"] = {"settle_seconds": settle_seconds}
        return data

    def region_ocr(
        self,
        region_id: str,
        *,
        lang: str | None = None,
        min_confidence: float = 40.0,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        return {
            "region_id": region_id,
            "words": [],
            "lines": [],
            "lang": lang,
            "min_confidence": min_confidence,
        }

    def region_grid(
        self,
        region_id: str,
        *,
        cell_width: int,
        cell_height: int,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        return {
            "region_id": region_id,
            "cell": {"width": cell_width, "height": cell_height},
            "grid": {"rows": 2, "cols": 3},
            "cells": [],
        }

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
        duration_ms: int = 750,
        hold_ms: int = 100,
        end_pause_ms: int = 250,
        settle_seconds: int = 0,
    ) -> dict[str, Any]:
        data: dict[str, Any] = {
            "target": {"kind": self.session},
            "region_id": region_id,
            "path": [start_x, start_y, end_x, end_y],
            "button": button,
            "steps": steps,
            "duration_ms": duration_ms,
            "hold_ms": hold_ms,
            "end_pause_ms": end_pause_ms,
        }
        if settle_seconds:
            data["settle"] = {"settle_seconds": settle_seconds}
        return data

    def region_wait(
        self, region_id: str, *, timeout: float, baseline: dict | None, screenshot_output: Path
    ) -> dict[str, Any]:
        screenshot_output.write_bytes(b"region")
        return {
            "region_id": region_id,
            "changed": True,
            "initial_sha256": "a" * 64,
            "changed_sha256": "b" * 64,
            "timeout_seconds": timeout,
            "waited_seconds": 0.25,
            "observation": {"screenshot": {"path": str(screenshot_output)}},
        }

    def media_players(self) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "players": [{"name": "vlc"}]}

    def media_inspect(self, player: str) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "player": player}

    def media_control(
        self,
        player: str,
        action: str,
        *,
        seconds: float | None = None,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "player": player,
            "action": action,
            "seconds": seconds,
        }

    def media_seek_to(self, player: str, position_seconds: float) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "player": player,
            "position_seconds": position_seconds,
        }

    def media_seek_by(self, player: str, seconds: float) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "player": player,
            "seconds": seconds,
            "action": "seek-by",
        }

    def media_wait_for_status(
        self,
        player: str,
        expected_status: str,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "player": player,
            "expected_status": expected_status,
            "timeout": timeout,
        }

    def audio_list(self) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "devices": {"sinks": [], "sources": []}}

    def audio_set_default(self, direction: str, device_name: str) -> dict[str, Any]:
        return {"target": {"kind": self.session}, "direction": direction, "device": device_name}

    def audio_set_volume(
        self,
        direction: str,
        device_name: str,
        volume_percent: float,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "direction": direction,
            "device": device_name,
            "volume_percent": volume_percent,
        }

    def audio_set_mute(self, direction: str, device_name: str, muted: bool) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "direction": direction,
            "device": device_name,
            "muted": muted,
        }

    def audio_wait_for_mute(
        self,
        direction: str,
        device_name: str,
        muted: bool,
        *,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "direction": direction,
            "device": device_name,
            "muted": muted,
            "timeout": timeout,
        }

    def audio_route_stream(
        self,
        stream_id: int,
        sink_name: str,
        *,
        application_name: str,
        process_id: int | None = None,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "stream_id": stream_id,
            "sink_name": sink_name,
            "application_name": application_name,
            "process_id": process_id,
        }

    def power_inhibit(
        self,
        inhibitor: str,
        *,
        duration_seconds: int,
        reason: str | None,
    ) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "id": "a" * 32,
            "inhibitor": inhibitor,
            "duration_seconds": duration_seconds,
            "reason": reason,
        }

    def power_list_inhibitors(self) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "count": 1,
            "inhibitors": [{"id": "a" * 32}],
        }

    def power_release_inhibitor(self, inhibitor_id: str) -> dict[str, Any]:
        return {
            "target": {"kind": self.session},
            "id": inhibitor_id,
            "released": True,
        }

    def screenshot(
        self,
        output: Path,
        *,
        overwrite: bool = False,
        max_width: int | None = None,
    ) -> dict[str, Any]:
        del overwrite
        output.write_bytes(self.screenshot_png)
        return {
            "target": {"kind": self.session},
            "path": str(output),
            "width": 1,
            "height": 1,
            "max_width": max_width,
        }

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
        del overwrite
        output.write_bytes(self.screenshot_png)
        return {
            "target": {"kind": self.session, "window_id": window_id},
            "path": str(output),
            "width": 1,
            "height": 1,
            "capture_mode": "window",
            "target_window_verified": True,
            "expected_app_id": expected_app_id,
            "expected_pid": expected_pid,
        }


def _server() -> FastMCP:
    FakeOperations.selected_sessions.clear()
    return create_mcp_server(operations_factory=cast(OperationsFactory, FakeOperations))


def test_mcp_registers_shared_desktop_and_private_lifecycle_tools() -> None:
    server = _server()

    tools = asyncio.run(server.list_tools())
    names = {tool.name for tool in tools}

    assert {
        "kde_session_list",
        "kde_session_create",
        "kde_session_stop",
        "kde_session_extend",
        "kde_session_launch",
        "kde_window_list",
        "kde_window_find",
        "kde_window_wait",
        "kde_window_active",
        "kde_window_activate",
        "kde_window_set_minimized",
        "kde_window_set_fullscreen",
        "kde_window_set_maximized",
        "kde_window_set_geometry",
        "kde_input_key",
        "kde_input_type",
        "kde_input_click",
        "kde_input_click_at",
        "kde_input_move",
        "kde_input_drag",
        "kde_input_key_down",
        "kde_input_key_up",
        "kde_input_button_down",
        "kde_input_button_up",
        "kde_input_health_check",
        "kde_pointer_position",
        "kde_display_list",
        "kde_region_create",
        "kde_region_create_window",
        "kde_region_rebind",
        "kde_region_list",
        "kde_region_show",
        "kde_region_delete",
        "kde_region_observe",
        "kde_region_click",
        "kde_region_drag",
        "kde_region_wait",
        "kde_region_ocr",
        "kde_region_grid",
        "kde_media_list",
        "kde_media_inspect",
        "kde_media_control",
        "kde_media_seek_to",
        "kde_media_seek_by",
        "kde_media_wait_for_status",
        "kde_audio_list",
        "kde_audio_set_default",
        "kde_audio_set_volume",
        "kde_audio_set_mute",
        "kde_audio_wait_for_mute",
        "kde_audio_route_stream",
        "kde_power_inhibit",
        "kde_power_list_inhibitors",
        "kde_power_release_inhibitor",
        "kde_screenshot",
        "kde_screenshot_window",
        "kde_desktop_observe",
        "kde_capabilities",
    } <= names

    listing_tool = next(tool for tool in tools if tool.name == "kde_window_list")
    assert "session" in listing_tool.inputSchema["properties"]
    assert "session" in listing_tool.inputSchema.get("required", [])
    assert (
        "Required target selector"
        in listing_tool.inputSchema["properties"]["session"]["description"]
    )
    assert "user-desktop" in listing_tool.inputSchema["properties"]["session"]["description"]
    window_screenshot_tool = next(tool for tool in tools if tool.name == "kde_screenshot_window")
    assert {"session", "window_id"} <= set(window_screenshot_tool.inputSchema.get("required", []))
    desktop_tool_names = {
        "kde_window_list",
        "kde_window_find",
        "kde_window_wait",
        "kde_window_inspect",
        "kde_window_active",
        "kde_window_activate",
        "kde_window_set_minimized",
        "kde_window_set_fullscreen",
        "kde_window_set_maximized",
        "kde_window_set_geometry",
        "kde_input_key",
        "kde_input_type",
        "kde_input_click",
        "kde_input_click_at",
        "kde_input_move",
        "kde_input_drag",
        "kde_input_key_down",
        "kde_input_key_up",
        "kde_input_button_down",
        "kde_input_button_up",
        "kde_input_health_check",
        "kde_pointer_position",
        "kde_display_list",
        "kde_region_create",
        "kde_region_create_window",
        "kde_region_rebind",
        "kde_region_list",
        "kde_region_show",
        "kde_region_delete",
        "kde_region_observe",
        "kde_region_click",
        "kde_region_drag",
        "kde_region_wait",
        "kde_region_ocr",
        "kde_region_grid",
        "kde_media_list",
        "kde_media_inspect",
        "kde_media_control",
        "kde_media_seek_to",
        "kde_media_seek_by",
        "kde_media_wait_for_status",
        "kde_audio_list",
        "kde_audio_set_default",
        "kde_audio_set_volume",
        "kde_audio_set_mute",
        "kde_audio_wait_for_mute",
        "kde_audio_route_stream",
        "kde_power_inhibit",
        "kde_power_list_inhibitors",
        "kde_power_release_inhibitor",
        "kde_screenshot",
        "kde_screenshot_window",
        "kde_desktop_observe",
        "kde_capabilities",
    }
    for tool in tools:
        if tool.name in desktop_tool_names:
            assert "session" in tool.inputSchema.get("required", []), tool.name
    wait_tool = next(tool for tool in tools if tool.name == "kde_window_wait")
    assert {"session", "fullscreen", "fills_display"} <= set(wait_tool.inputSchema["properties"])
    target_schema = wait_tool.inputSchema["properties"]["session"]
    assert target_schema["pattern"] == r"^(?:user-desktop|agent-[0-9a-f]{12})$"
    assert wait_tool.inputSchema["properties"]["timeout"]["minimum"] == 0.1
    assert wait_tool.inputSchema["properties"]["timeout"]["maximum"] == 60.0
    media_control_tool = next(tool for tool in tools if tool.name == "kde_media_control")
    assert {"session", "player", "action", "seconds"} <= set(
        media_control_tool.inputSchema["properties"]
    )
    assert media_control_tool.inputSchema["properties"]["action"]["enum"] == [
        "play",
        "pause",
        "play-pause",
        "stop",
        "next",
        "previous",
        "seek",
    ]
    media_seek_to_tool = next(tool for tool in tools if tool.name == "kde_media_seek_to")
    assert media_seek_to_tool.inputSchema["properties"]["position_seconds"]["minimum"] == 0.0
    assert media_seek_to_tool.inputSchema["properties"]["position_seconds"]["maximum"] == 86_400.0
    media_seek_by_tool = next(tool for tool in tools if tool.name == "kde_media_seek_by")
    assert media_seek_by_tool.inputSchema["properties"]["seconds"]["minimum"] == -86_400.0
    assert media_seek_by_tool.inputSchema["properties"]["seconds"]["maximum"] == 86_400.0
    assert media_seek_by_tool.inputSchema["properties"]["seconds"]["not"] == {"const": 0}
    wait_status_tool = next(tool for tool in tools if tool.name == "kde_media_wait_for_status")
    assert wait_status_tool.inputSchema["properties"]["expected_status"]["enum"] == [
        "Playing",
        "Paused",
        "Stopped",
    ]
    assert wait_status_tool.inputSchema["properties"]["timeout"]["minimum"] == 0.1
    assert wait_status_tool.inputSchema["properties"]["timeout"]["maximum"] == 60.0
    audio_mute_tool = next(tool for tool in tools if tool.name == "kde_audio_set_mute")
    assert {"session", "direction", "device_name", "muted"} <= set(
        audio_mute_tool.inputSchema["properties"]
    )
    assert audio_mute_tool.inputSchema["properties"]["direction"]["enum"] == ["sink", "source"]
    power_inhibit_tool = next(tool for tool in tools if tool.name == "kde_power_inhibit")
    assert {"session", "inhibitor", "duration_seconds"} <= set(
        power_inhibit_tool.inputSchema["properties"]
    )
    assert power_inhibit_tool.inputSchema["properties"]["session"]["const"] == "user-desktop"
    assert power_inhibit_tool.inputSchema["properties"]["duration_seconds"]["minimum"] == -1
    assert power_inhibit_tool.inputSchema["properties"]["duration_seconds"]["maximum"] == 86_400
    assert power_inhibit_tool.inputSchema["properties"]["duration_seconds"]["anyOf"] == [
        {"const": -1},
        {"minimum": 1, "maximum": 86_400},
    ]
    assert power_inhibit_tool.inputSchema["properties"]["inhibitor"]["enum"] == [
        "screen-lock",
        "power-management",
        "sleep",
        "idle",
        "shutdown",
        "handle-power-key",
        "handle-suspend-key",
        "handle-hibernate-key",
        "handle-lid-switch",
    ]
    power_release_tool = next(tool for tool in tools if tool.name == "kde_power_release_inhibitor")
    assert power_release_tool.inputSchema["properties"]["session"]["const"] == "user-desktop"
    assert power_release_tool.inputSchema["properties"]["inhibitor_id"]["pattern"] == (
        r"^[0-9a-f]{32}$"
    )
    audio_wait_tool = next(tool for tool in tools if tool.name == "kde_audio_wait_for_mute")
    assert audio_wait_tool.inputSchema["properties"]["timeout"]["minimum"] == 0.1
    assert audio_wait_tool.inputSchema["properties"]["timeout"]["maximum"] == 60.0
    audio_list_tool = next(tool for tool in tools if tool.name == "kde_audio_list")
    assert audio_list_tool.inputSchema["properties"]["session"]["const"] == "user-desktop"
    volume_tool = next(tool for tool in tools if tool.name == "kde_audio_set_volume")
    assert volume_tool.inputSchema["properties"]["volume_percent"]["minimum"] == 0.0
    assert volume_tool.inputSchema["properties"]["volume_percent"]["maximum"] == 100.0
    click_tool = next(tool for tool in tools if tool.name == "kde_input_click")
    assert click_tool.inputSchema["properties"]["x"]["minimum"] == 0.0
    assert click_tool.inputSchema["properties"]["x"]["maximum"] == 1.0
    drag_tool = next(tool for tool in tools if tool.name == "kde_input_drag")
    assert drag_tool.inputSchema["properties"]["steps"]["minimum"] == 1
    assert drag_tool.inputSchema["properties"]["steps"]["maximum"] == 64
    assert drag_tool.inputSchema["properties"]["button"]["enum"] == ["left", "middle", "right"]
    minimized_tool = next(tool for tool in tools if tool.name == "kde_window_set_minimized")
    assert minimized_tool.inputSchema["properties"]["minimized"]["type"] == "boolean"
    fullscreen_tool = next(tool for tool in tools if tool.name == "kde_window_set_fullscreen")
    assert fullscreen_tool.inputSchema["properties"]["fullscreen"]["type"] == "boolean"
    maximized_tool = next(tool for tool in tools if tool.name == "kde_window_set_maximized")
    assert maximized_tool.inputSchema["properties"]["maximized"]["type"] == "boolean"
    assert maximized_tool.inputSchema["properties"]["expected_app_id"]["anyOf"][0]["minLength"] == 1
    assert (
        maximized_tool.inputSchema["properties"]["expected_pid"]["anyOf"][0]["exclusiveMinimum"]
        == 0
    )
    assert "expected_app_id" not in maximized_tool.inputSchema.get("required", [])
    assert "expected_pid" not in maximized_tool.inputSchema.get("required", [])
    geometry_tool = next(tool for tool in tools if tool.name == "kde_window_set_geometry")
    assert geometry_tool.inputSchema["properties"]["width"]["minimum"] == 1
    assert geometry_tool.inputSchema["properties"]["width"]["maximum"] == 32_768
    assert "session" in geometry_tool.inputSchema.get("required", [])
    text_tool = next(tool for tool in tools if tool.name == "kde_input_type")
    assert text_tool.inputSchema["properties"]["text"]["maxLength"] == 4096
    create_tool = next(tool for tool in tools if tool.name == "kde_session_create")
    assert create_tool.inputSchema["properties"]["width"]["minimum"] == 320
    assert create_tool.inputSchema["properties"]["width"]["maximum"] == 7680
    assert create_tool.inputSchema["properties"]["duration_seconds"]["default"] == 21_600
    assert create_tool.inputSchema["properties"]["duration_seconds"]["anyOf"] == [
        {"const": -1},
        {"minimum": 1},
    ]
    extend_tool = next(tool for tool in tools if tool.name == "kde_session_extend")
    assert extend_tool.inputSchema["properties"]["duration_seconds"]["default"] == 21_600
    assert extend_tool.inputSchema["properties"]["duration_seconds"]["anyOf"] == [
        {"const": -1},
        {"minimum": 1},
    ]
    launch_tool = next(tool for tool in tools if tool.name == "kde_session_launch")
    assert launch_tool.inputSchema["properties"]["argv"]["minItems"] == 1
    assert launch_tool.inputSchema["properties"]["argv"]["maxItems"] == 128
    route_tool = next(tool for tool in tools if tool.name == "kde_audio_route_stream")
    assert route_tool.inputSchema["properties"]["stream_id"]["minimum"] == 0
    assert route_tool.inputSchema["properties"]["process_id"]["anyOf"][0]["exclusiveMinimum"] == 0


def test_mcp_session_lifecycle_routes_lease_duration() -> None:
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
            calls.append(("create", duration_seconds))
            return {"session_id": "agent-123456789abc"}

        def public_record(self, record):
            return record

        def extend_session(self, session_id, *, duration_seconds):
            calls.append(("extend", session_id, duration_seconds))
            return {"session_id": session_id, "expires_at": None}

    server = create_mcp_server(manager_factory=FakeManager)

    async def invoke() -> tuple[CallToolResult, CallToolResult]:
        created = await server.call_tool(
            "kde_session_create",
            {"duration_seconds": -1},
        )
        extended = await server.call_tool(
            "kde_session_extend",
            {"session_id": "agent-123456789abc", "duration_seconds": 3600},
        )
        return cast(CallToolResult, created), cast(CallToolResult, extended)

    created, extended = asyncio.run(invoke())

    assert created.structuredContent["data"]["session_id"] == "agent-123456789abc"
    assert extended.structuredContent["data"]["expires_at"] is None
    assert calls == [
        ("create", -1),
        ("extend", "agent-123456789abc", 3600),
    ]


def test_mcp_session_launch_entry_resolves_entries_via_manager() -> None:
    calls = []

    class FakeManager:
        def launch_desktop_entry(self, session_id, entry, args):
            calls.append(("launch-entry", session_id, entry, args))
            return {"session_id": session_id, "desktop_entry": entry}

    server = create_mcp_server(manager_factory=FakeManager)

    result = asyncio.run(
        server.call_tool(
            "kde_session_launch_entry",
            {
                "session_id": "agent-123456789abc",
                "entry": "org.kde.kate",
                "args": ["/tmp/note.txt"],
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"]["desktop_entry"] == "org.kde.kate"
    assert calls == [("launch-entry", "agent-123456789abc", "org.kde.kate", ("/tmp/note.txt",))]


def test_mcp_routes_real_desktop_only_when_explicitly_selected() -> None:
    server = _server()

    result = asyncio.run(server.call_tool("kde_window_list", {"session": "user-desktop"}))

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent == {
        "schema_version": "1",
        "ok": True,
        "data": {"target": {"kind": "user-desktop"}},
    }
    assert FakeOperations.selected_sessions == ["user-desktop"]


def test_mcp_routes_explicit_private_session_id_without_default_lookup() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    result = asyncio.run(server.call_tool("kde_window_list", {"session": session_id}))

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent == {
        "schema_version": "1",
        "ok": True,
        "data": {"target": {"kind": session_id}},
    }
    assert FakeOperations.selected_sessions == [session_id]


def test_mcp_region_click_requires_explicit_target_and_uses_region_local_point() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    result = asyncio.run(
        server.call_tool(
            "kde_region_click",
            {
                "session": session_id,
                "region_id": "region-0123456789ab",
                "x": 12,
                "y": 34,
                "button": "right",
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"] == {
        "target": {"kind": session_id},
        "region_id": "region-0123456789ab",
        "point": [12, 34],
        "button": "right",
    }
    assert FakeOperations.selected_sessions == [session_id]


def test_mcp_region_create_window_and_rebind_use_explicit_session() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    async def invoke_all() -> list[CallToolResult]:
        return [
            await server.call_tool(
                "kde_region_create_window",
                {
                    "session": session_id,
                    "window_id": "87157adb-32b6-4afa-8470-be07a3e3e394",
                    "expected_app_id": "org.example.app",
                },
            ),
            await server.call_tool(
                "kde_region_rebind",
                {
                    "session": session_id,
                    "region_id": "region-0123456789ab",
                    "window_id": "87157adb-32b6-4afa-8470-be07a3e3e394",
                },
            ),
        ]

    results = asyncio.run(invoke_all())

    assert all(isinstance(result, CallToolResult) and result.isError is False for result in results)
    created = results[0].structuredContent["data"]
    rebound = results[1].structuredContent["data"]
    assert created["kind"] == "window"
    assert created["anchor"]["app_id"] == "org.example.app"
    assert rebound["region_id"] == "region-0123456789ab"
    assert FakeOperations.selected_sessions == [session_id, session_id]


def test_mcp_region_observe_embeds_cropped_screenshot() -> None:
    server = _server()

    result = asyncio.run(
        server.call_tool(
            "kde_region_observe",
            {
                "session": "user-desktop",
                "region_id": "region-0123456789ab",
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert len(result.content) == 2
    assert result.structuredContent["data"]["screenshot"] == {
        "path": None,
        "width": 1,
        "height": 1,
        "image_embedded": True,
    }


def test_mcp_active_window_query_and_health_check_use_explicit_session() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    active = asyncio.run(server.call_tool("kde_window_active", {"session": session_id}))
    health = asyncio.run(server.call_tool("kde_input_health_check", {"session": session_id}))

    assert isinstance(active, CallToolResult)
    assert active.isError is False
    assert active.structuredContent["data"]["window"]["window_id"] == "window-active"
    assert FakeOperations.selected_sessions == [session_id, session_id]
    assert health.structuredContent["data"]["pointer_delivery_verified"] is True
    assert health.structuredContent["data"]["keyboard"]["delivery_verifiable"] is False


def test_mcp_input_move_and_holds_use_explicit_session_and_split_phases() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    async def invoke_all() -> list[CallToolResult]:
        return [
            await server.call_tool(
                "kde_input_key_down",
                {"session": session_id, "chord": "W", "hold_seconds": 600},
            ),
            await server.call_tool("kde_input_key_up", {"session": session_id, "chord": "W"}),
            await server.call_tool(
                "kde_input_button_down",
                {"session": session_id, "x": 30, "y": 41, "button": "right"},
            ),
            await server.call_tool(
                "kde_input_button_up",
                {"session": session_id, "button": "right"},
            ),
            await server.call_tool(
                "kde_input_move",
                {"session": session_id, "x": 100, "y": 200},
            ),
        ]

    results = asyncio.run(invoke_all())

    assert all(isinstance(result, CallToolResult) and result.isError is False for result in results)
    payloads = [result.structuredContent["data"] for result in results]
    assert payloads[0] == {
        "target": {"kind": session_id},
        "chord": "W",
        "key_state": "pressed",
        "planned_hold_seconds": 600,
    }
    assert payloads[1]["key_state"] == "released"
    assert payloads[2]["planned_hold_seconds"] == 300
    assert payloads[2]["button_state"] == "pressed"
    assert payloads[3]["button_state"] == "released"
    assert payloads[4]["point"] == [100, 200]
    assert "button state is unchanged" in payloads[4]["note"]
    assert FakeOperations.selected_sessions == [session_id] * 5

    hold_tools = {
        tool.name: tool
        for tool in asyncio.run(server.list_tools())
        if tool.name in {"kde_input_key_down", "kde_input_button_down"}
    }
    for name, tool in hold_tools.items():
        hold_schema = tool.inputSchema["properties"]["hold_seconds"]
        assert hold_schema["default"] == 300, name
        assert hold_schema["maximum"] == 86_400, name


def test_mcp_settle_evidence_and_region_wait_use_explicit_session() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    async def invoke_all() -> list[CallToolResult]:
        return [
            await server.call_tool(
                "kde_input_click_at",
                {"session": session_id, "x": 10, "y": 20, "settle_seconds": 1},
            ),
            await server.call_tool(
                "kde_region_wait",
                {"session": session_id, "region_id": "region-0123456789ab", "timeout": 5.0},
            ),
        ]

    results = asyncio.run(invoke_all())

    assert all(isinstance(result, CallToolResult) and result.isError is False for result in results)
    click_data = results[0].structuredContent["data"]
    assert click_data["settle"]["settle_seconds"] == 1
    assert click_data["settle"]["screenshot"]["image_embedded"] is True
    assert click_data["settle"]["screenshot"]["path"] is None
    assert any(isinstance(block, ImageContent) for block in results[0].content)
    assert FakeOperations.selected_sessions == [session_id, session_id]
    wait_data = results[1].structuredContent["data"]
    assert wait_data["changed"] is True
    assert wait_data["timeout_seconds"] == 5.0
    assert wait_data["observation"]["screenshot"] == {"path": None, "image_embedded": True}
    assert any(isinstance(block, ImageContent) for block in results[1].content)


def test_mcp_keeps_the_input_receipt_if_settle_capture_fails(monkeypatch) -> None:
    def failed_capture(*args, **kwargs):
        raise InteractionError("screenshot_target_mismatch", "The capture failed.")

    monkeypatch.setattr(FakeOperations, "screenshot", failed_capture)
    result = asyncio.run(
        _server().call_tool(
            "kde_input_click_at",
            {"session": "agent-123456789abc", "x": 10, "y": 20, "settle_seconds": 1},
        )
    )
    assert not result.isError
    data = result.structuredContent["data"]
    assert data["settle"]["screenshot_error"]["code"] == "screenshot_target_mismatch"
    assert "screenshot" not in data["settle"]
    assert not any(isinstance(block, ImageContent) for block in result.content)


def test_mcp_media_control_requires_and_uses_explicit_session() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    result = asyncio.run(
        server.call_tool(
            "kde_media_control",
            {
                "session": session_id,
                "player": "vlc",
                "action": "seek",
                "seconds": -15.0,
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"] == {
        "target": {"kind": session_id},
        "player": "vlc",
        "action": "seek",
        "seconds": -15.0,
    }
    assert FakeOperations.selected_sessions == [session_id]


def test_mcp_media_seek_by_and_status_wait_use_explicit_selected_session() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    async def invoke_all() -> list[CallToolResult]:
        results = await asyncio.gather(
            server.call_tool(
                "kde_media_seek_by",
                {"session": session_id, "player": "vlc", "seconds": -15.0},
            ),
            server.call_tool(
                "kde_media_wait_for_status",
                {
                    "session": session_id,
                    "player": "vlc",
                    "expected_status": "Paused",
                    "timeout": 4.0,
                },
            ),
        )
        return [cast(CallToolResult, result) for result in results]

    seek, wait = asyncio.run(invoke_all())

    assert seek.isError is False
    assert seek.structuredContent["data"] == {
        "target": {"kind": session_id},
        "player": "vlc",
        "seconds": -15.0,
        "action": "seek-by",
    }
    assert wait.isError is False
    assert wait.structuredContent["data"] == {
        "target": {"kind": session_id},
        "player": "vlc",
        "expected_status": "Paused",
        "timeout": 4.0,
    }
    assert FakeOperations.selected_sessions == [session_id, session_id]


@pytest.mark.parametrize(
    ("wait_tool", "wait_args"),
    [
        ("kde_window_wait", {"app_id": "org.example.App", "timeout": 5.0}),
        (
            "kde_media_wait_for_status",
            {"player": "vlc", "expected_status": "Playing", "timeout": 5.0},
        ),
        (
            "kde_audio_wait_for_mute",
            {
                "direction": "sink",
                "device_name": "Games",
                "muted": True,
                "timeout": 5.0,
            },
        ),
    ],
)
def test_mcp_bounded_waits_do_not_block_other_tool_calls(
    wait_tool: str,
    wait_args: dict[str, Any],
) -> None:
    started = Event()
    release = Event()

    class BlockingWaitOperations(FakeOperations):
        def _block_wait(self) -> None:
            started.set()
            release.wait(timeout=2.0)

        def window_wait(
            self,
            *,
            app_id: str | None,
            title: str | None,
            timeout: float,
            fullscreen: bool,
            fills_display: bool,
        ) -> dict[str, Any]:
            self._block_wait()
            return super().window_wait(
                app_id=app_id,
                title=title,
                timeout=timeout,
                fullscreen=fullscreen,
                fills_display=fills_display,
            )

        def media_wait_for_status(
            self,
            player: str,
            expected_status: str,
            *,
            timeout: float = 10.0,
        ) -> dict[str, Any]:
            self._block_wait()
            return super().media_wait_for_status(player, expected_status, timeout=timeout)

        def audio_wait_for_mute(
            self,
            direction: str,
            device_name: str,
            muted: bool,
            *,
            timeout: float = 10.0,
        ) -> dict[str, Any]:
            self._block_wait()
            return super().audio_wait_for_mute(
                direction,
                device_name,
                muted,
                timeout=timeout,
            )

    server = create_mcp_server(operations_factory=cast(OperationsFactory, BlockingWaitOperations))
    arguments = {"session": "user-desktop", **wait_args}

    async def invoke_concurrently() -> tuple[CallToolResult, CallToolResult]:
        wait_task = asyncio.create_task(server.call_tool(wait_tool, arguments))
        try:
            assert await asyncio.wait_for(
                asyncio.to_thread(started.wait, timeout=1.0),
                timeout=1.5,
            )
            quick_result = cast(
                CallToolResult,
                await asyncio.wait_for(
                    server.call_tool("kde_audio_list", {"session": "user-desktop"}),
                    timeout=0.5,
                ),
            )
        finally:
            release.set()
        wait_result = cast(CallToolResult, await asyncio.wait_for(wait_task, timeout=1.5))
        return wait_result, quick_result

    wait_result, quick_result = asyncio.run(invoke_concurrently())

    assert wait_result.isError is False
    assert quick_result.isError is False
    assert quick_result.structuredContent["data"]["devices"] == {"sinks": [], "sources": []}


def test_mcp_global_pointer_and_minimized_tools_use_explicit_target() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    async def invoke_all() -> list[CallToolResult]:
        results = await asyncio.gather(
            server.call_tool(
                "kde_input_click_at",
                {"session": session_id, "x": -1200, "y": 240, "button": "right"},
            ),
            server.call_tool(
                "kde_input_drag",
                {
                    "session": session_id,
                    "start_x": 10,
                    "start_y": 20,
                    "end_x": 30,
                    "end_y": 40,
                    "steps": 4,
                },
            ),
            server.call_tool(
                "kde_window_set_minimized",
                {"session": session_id, "window_id": "window-uuid", "minimized": False},
            ),
        )
        return [cast(CallToolResult, result) for result in results]

    click, drag, minimized = asyncio.run(invoke_all())

    assert click.structuredContent["data"]["point"] == [-1200, 240]
    assert click.structuredContent["data"]["button"] == "right"
    assert drag.structuredContent["data"]["steps"] == 4
    assert minimized.structuredContent["data"]["minimized"] is False
    assert FakeOperations.selected_sessions == [session_id, session_id, session_id]


def test_mcp_fullscreen_and_maximize_tools_use_explicit_target_and_state() -> None:
    server = _server()
    session_id = "user-desktop"

    async def invoke_all() -> list[CallToolResult]:
        results = await asyncio.gather(
            server.call_tool(
                "kde_window_set_fullscreen",
                {"session": session_id, "window_id": "window-uuid", "fullscreen": True},
            ),
            server.call_tool(
                "kde_window_set_maximized",
                {"session": session_id, "window_id": "window-uuid", "maximized": False},
            ),
        )
        return [cast(CallToolResult, result) for result in results]

    fullscreen, maximized = asyncio.run(invoke_all())

    assert fullscreen.isError is False
    assert fullscreen.structuredContent["data"]["fullscreen"] is True
    assert maximized.isError is False
    assert maximized.structuredContent["data"]["maximized"] is False
    assert FakeOperations.selected_sessions == [session_id, session_id]


def test_mcp_window_state_tool_forwards_identity_preconditions() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    result = asyncio.run(
        server.call_tool(
            "kde_window_set_maximized",
            {
                "session": session_id,
                "window_id": "window-uuid",
                "maximized": True,
                "expected_app_id": "org.kde.kate",
                "expected_pid": 1234,
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"]["preconditions"] == {
        "expected_app_id": "org.kde.kate",
        "expected_pid": 1234,
    }
    assert FakeOperations.selected_sessions == [session_id]


def test_mcp_geometry_and_pointer_position_are_generic_explicit_tools() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    async def invoke_all() -> list[CallToolResult]:
        results = await asyncio.gather(
            server.call_tool(
                "kde_window_set_geometry",
                {
                    "session": session_id,
                    "window_id": "window-uuid",
                    "x": 10,
                    "y": 20,
                    "width": 640,
                    "height": 480,
                },
            ),
            server.call_tool("kde_pointer_position", {"session": session_id}),
        )
        return [cast(CallToolResult, result) for result in results]

    geometry, pointer = asyncio.run(invoke_all())

    assert geometry.structuredContent["data"]["verified"] is True
    assert geometry.structuredContent["data"]["requested_geometry"] == {
        "x": 10,
        "y": 20,
        "width": 640,
        "height": 480,
    }
    assert pointer.structuredContent["data"]["x"] == 12
    assert FakeOperations.selected_sessions == [session_id, session_id]


def test_mcp_observe_returns_structured_snapshot_and_screenshot_image() -> None:
    server = _server()

    result = asyncio.run(server.call_tool("kde_desktop_observe", {"session": "user-desktop"}))

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"]["snapshot_id"] == "snapshot-test"
    assert result.structuredContent["data"]["screenshot"]["path"] is None
    assert result.structuredContent["data"]["screenshot"]["image_embedded"] is True
    image = next(item for item in result.content if isinstance(item, ImageContent))
    assert base64.b64decode(image.data) == FakeOperations.screenshot_png


def test_mcp_observe_returns_structured_snapshot_without_unavailable_screenshot() -> None:
    server = _server()
    FakeOperations.screenshot_available = False

    try:
        result = asyncio.run(server.call_tool("kde_desktop_observe", {"session": "user-desktop"}))
    finally:
        FakeOperations.screenshot_available = True

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"]["screenshot"] is None
    assert "unavailable" in result.structuredContent["data"]["observation_note"]
    assert not any(isinstance(item, ImageContent) for item in result.content)


def test_mcp_media_seek_to_uses_explicit_session_and_absolute_position() -> None:
    server = _server()
    session_id = "agent-123456789abc"

    result = asyncio.run(
        server.call_tool(
            "kde_media_seek_to",
            {
                "session": session_id,
                "player": "vlc",
                "position_seconds": 142.75,
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"] == {
        "target": {"kind": session_id},
        "player": "vlc",
        "position_seconds": 142.75,
    }
    assert FakeOperations.selected_sessions == [session_id]


def test_mcp_audio_routing_requires_and_uses_explicit_live_target() -> None:
    server = _server()

    result = asyncio.run(
        server.call_tool(
            "kde_audio_route_stream",
            {
                "session": "user-desktop",
                "stream_id": 17,
                "sink_name": "headphones",
                "application_name": "Firefox",
                "process_id": 555,
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"] == {
        "target": {"kind": "user-desktop"},
        "stream_id": 17,
        "sink_name": "headphones",
        "application_name": "Firefox",
        "process_id": 555,
    }
    assert FakeOperations.selected_sessions == ["user-desktop"]


def test_mcp_power_inhibitors_require_and_use_explicit_live_target() -> None:
    server = _server()

    async def invoke_all() -> tuple[CallToolResult, CallToolResult, CallToolResult]:
        started = cast(
            CallToolResult,
            await server.call_tool(
                "kde_power_inhibit",
                {
                    "session": "user-desktop",
                    "inhibitor": "screen-lock",
                    "duration_seconds": -1,
                    "reason": "presentation",
                },
            ),
        )
        listed = cast(
            CallToolResult,
            await server.call_tool(
                "kde_power_list_inhibitors",
                {"session": "user-desktop"},
            ),
        )
        released = cast(
            CallToolResult,
            await server.call_tool(
                "kde_power_release_inhibitor",
                {"session": "user-desktop", "inhibitor_id": "a" * 32},
            ),
        )
        return started, listed, released

    started, listed, released = asyncio.run(invoke_all())

    assert started.isError is False
    assert started.structuredContent["data"] == {
        "target": {"kind": "user-desktop"},
        "id": "a" * 32,
        "inhibitor": "screen-lock",
        "duration_seconds": -1,
        "reason": "presentation",
    }
    assert listed.structuredContent["data"]["count"] == 1
    assert released.structuredContent["data"]["released"] is True
    assert FakeOperations.selected_sessions == ["user-desktop"] * 3


def test_mcp_audio_mute_wait_is_read_only_and_requires_live_target() -> None:
    server = _server()

    result = asyncio.run(
        server.call_tool(
            "kde_audio_wait_for_mute",
            {
                "session": "user-desktop",
                "direction": "source",
                "device_name": "Microphone",
                "muted": True,
                "timeout": 4.5,
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.isError is False
    assert result.structuredContent["data"] == {
        "target": {"kind": "user-desktop"},
        "direction": "source",
        "device": "Microphone",
        "muted": True,
        "timeout": 4.5,
    }
    assert FakeOperations.selected_sessions == ["user-desktop"]


def test_mcp_screenshot_returns_png_image_and_metadata(tmp_path: Path) -> None:
    server = _server()
    output = tmp_path / "mcp-capture.png"

    result = asyncio.run(
        server.call_tool(
            "kde_screenshot",
            {"session": "agent-123456789abc", "output": str(output)},
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.structuredContent is not None
    assert result.structuredContent["schema_version"] == "1"
    assert result.structuredContent["ok"] is True
    assert output.read_bytes() == FakeOperations.screenshot_png
    images = [block for block in result.content if isinstance(block, ImageContent)]
    assert len(images) == 1
    assert images[0].mimeType == "image/png"
    assert base64.b64decode(images[0].data) == FakeOperations.screenshot_png


def test_mcp_window_screenshot_returns_selected_window_image_and_metadata(
    tmp_path: Path,
) -> None:
    server = _server()
    output = tmp_path / "window.png"
    window_id = "12345678-1234-5678-1234-567812345678"

    result = asyncio.run(
        server.call_tool(
            "kde_screenshot_window",
            {
                "session": "user-desktop",
                "window_id": window_id,
                "output": str(output),
            },
        )
    )

    assert isinstance(result, CallToolResult)
    assert result.structuredContent["ok"] is True
    assert result.structuredContent["data"]["target"] == {
        "kind": "user-desktop",
        "window_id": window_id,
    }
    assert result.structuredContent["data"]["capture_mode"] == "window"
    assert result.structuredContent["data"]["target_window_verified"] is True
    assert output.read_bytes() == FakeOperations.screenshot_png
    image = next(block for block in result.content if isinstance(block, ImageContent))
    assert base64.b64decode(image.data) == FakeOperations.screenshot_png
    assert FakeOperations.selected_sessions == ["user-desktop"]


def test_mcp_instructions_state_live_desktop_safety() -> None:
    server = _server()
    instructions = " ".join((server.instructions or "").split())

    assert "Every desktop tool call requires an explicit `session` argument" in instructions
    assert "Never infer or substitute the live desktop" in instructions
    assert "not per-client authorization tokens" in instructions
    assert "kde_session_use" in instructions
    assert "player names must be selected explicitly" in instructions
    assert "PipeWire audio tools are live-user-desktop only" in instructions
    assert "not window-bound" in instructions
    assert "may change user focus" in instructions
    assert "without activating it" in instructions
    assert "Prefer a region sized to what you intend to control" in instructions
    assert "a single window, several windows, or the rectangle they span" in instructions


def test_mcp_session_selector_is_not_implicit_for_any_server_mode() -> None:
    server = _server()
    listing_tool = next(
        tool for tool in asyncio.run(server.list_tools()) if tool.name == "kde_window_list"
    )

    assert "session" in listing_tool.inputSchema.get("required", [])


def test_shared_mcp_routes_concurrent_calls_to_their_explicit_sessions() -> None:
    server = _server()
    sessions = ["agent-111111111111", "agent-222222222222"]

    async def invoke_both() -> list[CallToolResult]:
        results = await asyncio.gather(
            *(
                server.call_tool("kde_window_list", {"session": session_id})
                for session_id in sessions
            )
        )
        return [cast(CallToolResult, result) for result in results]

    results = asyncio.run(invoke_both())

    assert all(not result.isError for result in results)
    assert FakeOperations.selected_sessions == sessions


def test_mcp_server_completes_stdio_handshake_and_lists_tools() -> None:
    async def verify() -> set[str]:
        params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "kde_desktop_automation.mcp_server"],
        )
        async with (
            stdio_client(params) as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as client,
        ):
            await client.initialize()
            listing = await client.list_tools()
            return {tool.name for tool in listing.tools}

    names = asyncio.run(verify())

    assert "kde_window_list" in names
    assert "kde_screenshot" in names
    assert "kde_screenshot_window" in names
    assert "kde_session_create" in names
