"""Canonical contract connecting shared operations to CLI and MCP transports.

CLI and MCP adapters keep transport-specific argument validation and rendering,
but every public ``DesktopOperations`` method must appear here with one route on
each surface. The parity test compares this catalog against the live registries.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class OperationSurface:
    operation: str
    cli_route: tuple[str, ...]
    mcp_tool: str


SHARED_OPERATION_CATALOG = (
    OperationSurface("window_list", ("window", "list"), "kde_window_list"),
    OperationSurface("window_find", ("window", "find"), "kde_window_find"),
    OperationSurface("window_wait", ("window", "wait"), "kde_window_wait"),
    OperationSurface("window_inspect", ("window", "inspect"), "kde_window_inspect"),
    OperationSurface("window_active", ("window", "active"), "kde_window_active"),
    OperationSurface("window_activate", ("window", "activate"), "kde_window_activate"),
    OperationSurface(
        "window_set_minimized",
        ("window", "set-minimized"),
        "kde_window_set_minimized",
    ),
    OperationSurface(
        "window_set_fullscreen",
        ("window", "set-fullscreen"),
        "kde_window_set_fullscreen",
    ),
    OperationSurface(
        "window_set_maximized",
        ("window", "set-maximized"),
        "kde_window_set_maximized",
    ),
    OperationSurface(
        "window_set_geometry",
        ("window", "set-geometry"),
        "kde_window_set_geometry",
    ),
    OperationSurface("screenshot_window", ("window", "screenshot"), "kde_screenshot_window"),
    OperationSurface("pointer_position", ("pointer", "position"), "kde_pointer_position"),
    OperationSurface("observe", ("observe",), "kde_desktop_observe"),
    OperationSurface("input_key", ("input", "key"), "kde_input_key"),
    OperationSurface("input_type", ("input", "type"), "kde_input_type"),
    OperationSurface("input_click", ("input", "click"), "kde_input_click"),
    OperationSurface("input_click_at", ("input", "click-at"), "kde_input_click_at"),
    OperationSurface("input_move", ("input", "move"), "kde_input_move"),
    OperationSurface("input_drag", ("input", "drag"), "kde_input_drag"),
    OperationSurface("input_key_down", ("input", "key-down"), "kde_input_key_down"),
    OperationSurface("input_key_up", ("input", "key-up"), "kde_input_key_up"),
    OperationSurface("input_button_down", ("input", "button-down"), "kde_input_button_down"),
    OperationSurface("input_button_up", ("input", "button-up"), "kde_input_button_up"),
    OperationSurface(
        "input_health_check",
        ("input", "health-check"),
        "kde_input_health_check",
    ),
    OperationSurface("display_list", ("display", "list"), "kde_display_list"),
    OperationSurface("region_create", ("region", "create"), "kde_region_create"),
    OperationSurface(
        "region_create_window",
        ("region", "create-window"),
        "kde_region_create_window",
    ),
    OperationSurface("region_rebind", ("region", "rebind"), "kde_region_rebind"),
    OperationSurface("region_list", ("region", "list"), "kde_region_list"),
    OperationSurface("region_show", ("region", "show"), "kde_region_show"),
    OperationSurface("region_delete", ("region", "delete"), "kde_region_delete"),
    OperationSurface("region_observe", ("region", "observe"), "kde_region_observe"),
    OperationSurface("region_click_at", ("region", "click"), "kde_region_click"),
    OperationSurface("region_drag", ("region", "drag"), "kde_region_drag"),
    OperationSurface("region_wait", ("region", "wait"), "kde_region_wait"),
    OperationSurface("region_ocr", ("region", "ocr"), "kde_region_ocr"),
    OperationSurface("region_grid", ("region", "grid"), "kde_region_grid"),
    OperationSurface("media_players", ("media", "list"), "kde_media_list"),
    OperationSurface("media_inspect", ("media", "inspect"), "kde_media_inspect"),
    OperationSurface("media_control", ("media", "control"), "kde_media_control"),
    OperationSurface("media_seek_to", ("media", "seek-to"), "kde_media_seek_to"),
    OperationSurface("media_seek_by", ("media", "seek-by"), "kde_media_seek_by"),
    OperationSurface(
        "media_wait_for_status",
        ("media", "wait-for-status"),
        "kde_media_wait_for_status",
    ),
    OperationSurface("audio_list", ("audio", "list"), "kde_audio_list"),
    OperationSurface("audio_set_default", ("audio", "set-default"), "kde_audio_set_default"),
    OperationSurface("audio_set_volume", ("audio", "set-volume"), "kde_audio_set_volume"),
    OperationSurface("audio_set_mute", ("audio", "set-mute"), "kde_audio_set_mute"),
    OperationSurface(
        "audio_wait_for_mute",
        ("audio", "wait-for-mute"),
        "kde_audio_wait_for_mute",
    ),
    OperationSurface("audio_route_stream", ("audio", "route-stream"), "kde_audio_route_stream"),
    OperationSurface("power_inhibit", ("power", "inhibit"), "kde_power_inhibit"),
    OperationSurface(
        "power_list_inhibitors",
        ("power", "list"),
        "kde_power_list_inhibitors",
    ),
    OperationSurface(
        "power_release_inhibitor",
        ("power", "release"),
        "kde_power_release_inhibitor",
    ),
    OperationSurface("screenshot", ("screenshot",), "kde_screenshot"),
    OperationSurface("capabilities", ("capabilities",), "kde_capabilities"),
)

SHARED_CLI_ROOTS = frozenset(
    {
        "observe",
        "screenshot",
        "capabilities",
        "window",
        "input",
        "pointer",
        "display",
        "region",
        "media",
        "audio",
        "power",
    }
)

MCP_TRANSPORT_ONLY_TOOLS = frozenset(
    {
        "kde_session_list",
        "kde_session_create",
        "kde_session_show",
        "kde_session_use",
        "kde_session_stop",
        "kde_session_extend",
        "kde_session_launch",
        "kde_session_launch_entry",
    }
)
