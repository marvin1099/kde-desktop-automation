from __future__ import annotations

import asyncio
import base64
import json
import logging
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, ImageContent, TextContent, ToolAnnotations
from pydantic import Field

from kde_desktop_automation.backends.kwin_input import (
    DEFAULT_DRAG_DURATION_MS,
    DEFAULT_DRAG_END_PAUSE_MS,
    DEFAULT_DRAG_HOLD_MS,
    MAX_DRAG_DURATION_MS,
    MAX_DRAG_PAUSE_MS,
    MAX_DRAG_STEPS,
)
from kde_desktop_automation.backends.power_inhibitors import (
    DEFAULT_POWER_INHIBITOR_SECONDS,
    MAX_POWER_INHIBITOR_SECONDS,
    PowerInhibitor,
)
from kde_desktop_automation.errors import InteractionError
from kde_desktop_automation.holds import DEFAULT_HOLD_SECONDS, MAX_HOLD_SECONDS
from kde_desktop_automation.operations import DesktopOperations
from kde_desktop_automation.paths import RuntimePaths
from kde_desktop_automation.sessions import DEFAULT_SESSION_LEASE_SECONDS, SessionManager

_LOGGER = logging.getLogger(__name__)
_SERVER_INSTRUCTIONS = """\
KDE Desktop Automation exposes session-scoped KDE desktop operations.

Every desktop tool call requires an explicit `session` argument: use a managed
private session ID, or the exact value `user-desktop` to deliberately select
the real desktop. Defaults and environment variables do not select a target for
MCP calls.

Use `session='user-desktop'` to select the real user desktop explicitly for that
call. Never infer or substitute the live desktop when a private session is
missing or stopped. The live target must always be explicitly passed.

Window-targeted key, text, and normalized click input require an already-active
window; activate it explicitly first. They use KWin fake input through
compositor focus, so checking the window ID does not make delivery atomic to that
window. Global pointer click/drag tools instead take logical desktop pixels and
are not window-bound; they can move the pointer and change the active window.
Window UUIDs are valid only for the selected session and while the window exists.
Refresh the window list after `stale_target`; optional `expected_app_id` and
`expected_pid` preconditions guard against an identity mismatch but are not atomic
and do not pin geometry or state to an observation.
Live window activation/minimization and explicit pointer actions may change user
focus. KWin may ignore fake-input events, so a successful tool call is not proof
that an application received the action; verify with a screenshot or independent
application state. Drag paths are bounded to 64 steps and must stay within the
selected desktop's output geometry.

Region handles are saved, target-bound rectangles on one named output. Create
one with `kde_region_create`, then use its ID with the region list/show/delete,
observe, click, and drag tools while selecting the same `session`. Prefer
window-anchored regions: `kde_region_create_window` follows its window across
moves and resizes (geometry is recomputed fresh on every use) and fails closed
when the window or its recorded identity changes; rebind with
`kde_region_rebind`. Plasma panels and the desktop-icons surface are windows
(`org.kde.plasmashell`), so panel and desktop-icon regions are anchored regions
over those windows. Region coordinates are local logical pixels; observations
include a cropped screenshot and only windows intersecting the region. Regions
simplify context and constrain pointer coordinates, but are not a security
boundary. Window-ID tools remain unchanged and are not restricted by a region.

Prefer a region sized to what you intend to control: after creating or entering
a session, decide which windows the task needs and create a region covering a
single window, several windows, or the rectangle they span, then drive them
with the region observe/click/drag tools instead of whole-desktop screenshots
and global coordinates. Keep a region within one output; when target windows
span more than one output, use one region per output or pick the output holding
the interactive controls. Recreate or widen the region only when the task moves
or outgrows it. Never iterate blind coordinate nudges: when an input misses,
re-anchor — refresh the window list, inspect the target, and use a (window-
anchored) region — instead of adjusting offsets by trial and error. For
in-region targeting, `kde_region_ocr` provides space-aware text tokens and
`kde_region_grid` provides positional cells; both are advisory and must be
verified after clicking.

Input receipts always mean events were submitted to the compositor, never that
an application received them. `kde_input_health_check` moves the pointer one
logical pixel, reads the position back, and reports pointer and keyboard paths
separately; it sends no clicks or keys. `kde_window_active` returns the
compositor's active window without sending input, so focus can be verified
between steps. If submitted events never reach an application, suspect the
remote input stack and restart it out-of-band; do not retry inputs blindly.
`kde_input_key_down`/`kde_input_key_up` and
`kde_input_button_down`/`kde_input_button_up` split a key or click into press
and release phases for games and menus that need holds; the button or key stays
held until the matching up call. Holds auto-release at their deadline
(`hold_seconds`, default 300 = five minutes, maximum 86400) unless released
earlier; an explicit up call cancels the pending auto-release. The auto-release
timer lives in the calling process: the long-lived MCP server enforces it,
while one-shot CLI invocations cannot. Always release explicitly, and never
leave a session with a held input. To reposition the pointer while a button is
held (press on a button, choose a menu item, release over the item), use
`kde_input_move` between down and up — motion events do not change button
state. Never call `kde_input_drag` while a button is already held: drag presses
the button again. Verify held-state effects with a screenshot taken between
down and up, since release position often determines the outcome. Prefer
`settle_seconds` on pointer actions so verification arrives with the action
instead of a separate call, and use `kde_region_wait` to confirm a region's
content actually changed.
Screenshots include `captured_at`, a per-server-process `capture_sequence`, and
`content_sha256` so stale or repeated frames are detectable, and rendered
cursors inside nested viewers can desync from the real pointer reported by
`kde_pointer_position`. `kde_desktop_observe` includes `session_lease` with a
private session's remaining auto-stop time; extend it with `kde_session_extend`.
Screen-level captures can come back nearly uniform/black when the compositor
has stopped rendering after idle (display asleep); window captures
(`kde_screenshot_window`) work regardless. A nearly uniform capture carries a
`uniformity_hint`, and live-desktop screen-level captures then wake
automatically - reported in the result as `wakeup`: first a brief non-focus
magenta test window at the top-left corner forces a repaint and the capture is
retaken; if still black with dpms off, dpms is turned on and the capture is
retaken again. Synthesized input does not count as user activity for dpms.

`kde_desktop_observe` returns a fresh window/display/pointer snapshot and the
screenshot image. Screenshot-pixel mapping is explicit when a single display is
captured; composite multi-display mapping is reported as unavailable rather than
guessed. `kde_window_set_geometry` is the precise KWin frame-placement path, while
`kde_input_drag` remains a real global pointer gesture for UI interactions.
`kde_screenshot_window` uses KWin Screenshot2 to capture one selected window UUID
without activating it. Screenshots require the separately installed,
KWin-authorized `kde-desktop-screenshot` native helper; Python is not authorized
to call this restricted D-Bus API directly.

Session IDs select a target; they are not per-client authorization tokens. MCP
clients sharing this server share the Unix user's authority over managed private
sessions, including the ability to list and stop them. `kde_session_use` changes
a persisted CLI default but does not affect MCP desktop calls, which always
require an explicit selector. Use session lifecycle tools only through a
coordinator authorized to manage the selected session. Media tools query the
selected session's MPRIS bus and can reveal its current media metadata; player
names must be selected explicitly. Successful control and seek calls report
request submission, not verified playback effect.

Private sessions auto-stop after six hours by default. `kde_session_create`
accepts `duration_seconds=-1` for an indefinite lease; use `kde_session_extend`
to add time or switch to an indefinite lease, and `kde_session_stop` to close
one immediately. `kde_session_launch_entry` launches a validated desktop-entry
application inside a private session; prefer it over raw argv when the entry ID
is known.

PipeWire audio tools are live-user-desktop only. They require
`session='user-desktop'`, may reveal active application audio streams, and can
change device routing, volume, or microphone mute state. Confirm device and
application selectors with `kde_audio_list` first.

Power inhibitors are also live-user-desktop only. Select one typed inhibitor,
use `duration_seconds=-1` only when it should remain until explicitly released,
and release it with the returned ID when finished. Inhibitors started by this
server are tracked separately; releasing one never touches other applications'
systemd or KDE inhibitors.
"""

OperationsFactory = Callable[[str], DesktopOperations]
ManagerFactory = Callable[[], SessionManager]
TargetSession = Annotated[
    str,
    Field(
        min_length=12,
        max_length=18,
        pattern=r"^(?:user-desktop|agent-[0-9a-f]{12})$",
        description=(
            "Required target selector: a managed private session ID, or the exact value "
            "'user-desktop' to explicitly opt into the real user desktop."
        ),
    ),
]
PrivateSessionId = Annotated[
    str,
    Field(
        min_length=18,
        max_length=18,
        pattern=r"^agent-[0-9a-f]{12}$",
        description=(
            "Managed private session ID returned by kde_session_create or kde_session_list."
        ),
    ),
]
SessionLeaseSeconds = Annotated[
    int,
    Field(
        ge=-1,
        description=(
            "Lease duration in seconds; positive values are timed, -1 means indefinite. "
            "Zero is invalid."
        ),
        json_schema_extra={
            "anyOf": [
                {"const": -1},
                {"minimum": 1},
            ]
        },
    ),
]
WindowId = Annotated[
    str,
    Field(
        min_length=1,
        max_length=64,
        description="Window UUID from list/find in this exact selected session.",
    ),
]
RegionId = Annotated[
    str,
    Field(
        min_length=19,
        max_length=19,
        pattern=r"^region-[0-9a-f]{12}$",
        description="Saved region reference returned by kde_region_create.",
    ),
]
Selector = Annotated[str, Field(min_length=1, max_length=512)]
PowerInhibitorId = Annotated[
    str,
    Field(
        min_length=32,
        max_length=32,
        pattern=r"^[0-9a-f]{32}$",
        description="32-character ID returned by kde_power_inhibit.",
    ),
]
ExpectedAppId = Annotated[
    str,
    Field(
        min_length=1,
        max_length=512,
        description="Optional identity precondition; mismatch fails with stale_target.",
    ),
]
ExpectedPid = Annotated[
    int,
    Field(
        strict=True,
        gt=0,
        description="Optional process identity precondition; mismatch fails with stale_target.",
    ),
]
LogicalCoordinate = Annotated[int, Field(strict=True)]
WindowFrameCoordinate = Annotated[int, Field(strict=True, ge=-32_768, le=32_768)]
MediaAction = Literal["play", "pause", "play-pause", "stop", "next", "previous", "seek"]
MediaPlaybackStatus = Literal["Playing", "Paused", "Stopped"]
AudioDirection = Literal["sink", "source"]
LiveDesktopTarget = Literal["user-desktop"]


class WindowPreconditionKwargs(TypedDict, total=False):
    expected_app_id: str
    expected_pid: int


def _default_manager() -> SessionManager:
    return SessionManager(RuntimePaths.from_environment())


def _success(data: dict[str, Any]) -> CallToolResult:
    envelope = {"schema_version": "1", "ok": True, "data": data}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(envelope, ensure_ascii=False))],
        structuredContent=envelope,
    )


def _failure(error: InteractionError) -> CallToolResult:
    envelope = {"schema_version": "1", "ok": False, "error": error.as_dict()}
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(envelope, ensure_ascii=False))],
        structuredContent=envelope,
        isError=True,
    )


def _invoke(action: Callable[[], dict[str, Any]]) -> CallToolResult:
    try:
        return _success(action())
    except InteractionError as exc:
        return _failure(exc)


async def _invoke_in_worker(action: Callable[[], dict[str, Any]]) -> CallToolResult:
    """Run blocking bounded waits off the MCP event loop."""
    return await asyncio.to_thread(_invoke, action)


async def _invoke_with_image(
    action: Callable[[], tuple[dict[str, Any], bytes | None]],
) -> CallToolResult:
    """Run an action off the event loop, attaching optional image content."""
    try:
        data, image = await asyncio.to_thread(action)
    except InteractionError as exc:
        return _failure(exc)
    envelope = {"schema_version": "1", "ok": True, "data": data}
    content: list[Any] = [TextContent(type="text", text=json.dumps(envelope, ensure_ascii=False))]
    if image is not None:
        content.append(
            ImageContent(
                type="image",
                data=base64.b64encode(image).decode("ascii"),
                mimeType="image/png",
            )
        )
    return CallToolResult(content=content, structuredContent=envelope)


def _settle_image(operations: DesktopOperations, data: dict[str, Any]) -> bytes | None:
    """Capture one desktop screenshot for a settle block and return its PNG bytes."""
    settle = data.get("settle")
    if not isinstance(settle, dict):
        return None
    with tempfile.TemporaryDirectory(prefix="kde-desktop-settle-") as temporary_dir:
        screenshot_path = Path(temporary_dir) / "settle.png"
        settle["screenshot"] = operations.screenshot(screenshot_path, max_width=1024) | {
            "image_embedded": True
        }
        image_bytes = screenshot_path.read_bytes()
    settle["screenshot"] = settle["screenshot"] | {"path": None}
    return image_bytes


def _window_precondition_kwargs(
    expected_app_id: str | None,
    expected_pid: int | None,
) -> WindowPreconditionKwargs:
    preconditions: WindowPreconditionKwargs = {}
    if expected_app_id is not None:
        preconditions["expected_app_id"] = expected_app_id
    if expected_pid is not None:
        preconditions["expected_pid"] = expected_pid
    return preconditions


def create_mcp_server(
    *,
    operations_factory: OperationsFactory = DesktopOperations,
    manager_factory: ManagerFactory = _default_manager,
) -> FastMCP:
    """Build the stdio MCP server; factories allow operation-level transport tests."""
    server = FastMCP(
        "kde-desktop-automation",
        instructions=_SERVER_INSTRUCTIONS,
    )

    def desktop_operations(session: str) -> DesktopOperations:
        return operations_factory(session)

    @server.tool(
        name="kde_session_list",
        description="List managed private KWin sessions and identify the private default.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def session_list() -> CallToolResult:
        """Return the user's managed private sessions. Does not inspect the live desktop."""
        return _invoke(lambda: {"sessions": manager_factory().list_sessions()})

    @server.tool(
        name="kde_session_create",
        description=(
            "Create an isolated private KWin session; never creates or attaches "
            "to the live desktop."
        ),
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
        structured_output=False,
    )
    def session_create(
        name: Annotated[str, Field(min_length=1, max_length=128)] = "agent",
        width: Annotated[int, Field(ge=320, le=7680)] = 1280,
        height: Annotated[int, Field(ge=240, le=4320)] = 800,
        make_default: bool = False,
        duration_seconds: SessionLeaseSeconds = DEFAULT_SESSION_LEASE_SECONDS,
    ) -> CallToolResult:
        """Create a private desktop with a six-hour default lease; -1 means indefinite."""

        def create() -> dict[str, Any]:
            manager = manager_factory()
            record = manager.create_agent_session(
                name,
                width,
                height,
                make_default=make_default,
                duration_seconds=duration_seconds,
            )
            return manager.public_record(record)

        return _invoke(create)

    @server.tool(
        name="kde_session_show",
        description="Inspect a managed private KWin session by ID.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def session_show(session_id: PrivateSessionId) -> CallToolResult:
        """Return status, isolation details, and capabilities for a private session."""
        return _invoke(lambda: manager_factory().get_session(session_id))

    @server.tool(
        name="kde_session_use",
        description=(
            "Set the persisted private default for CLI clients that omit --session. "
            "This does not change MCP desktop calls, which require an explicit session."
        ),
        annotations=ToolAnnotations(
            destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
        structured_output=False,
    )
    def session_use(session_id: PrivateSessionId) -> CallToolResult:
        """Select a running private session as the default; cannot select user-desktop."""
        return _invoke(lambda: manager_factory().set_default_session(session_id))

    @server.tool(
        name="kde_session_stop",
        description=(
            "Stop a managed private session and its tracked applications. "
            "Does not affect the live desktop. On shared servers, use only through "
            "the coordinator authorized to manage that session."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def session_stop(session_id: PrivateSessionId) -> CallToolResult:
        """Stop only the named private KWin session; its applications will be terminated."""
        return _invoke(lambda: _stop_private_session(manager_factory(), session_id))

    @server.tool(
        name="kde_session_extend",
        description=(
            "Extend a running private session lease. Positive seconds are added to its current "
            "expiry; from an indefinite lease they start a finite lease from now. Use -1 for "
            "indefinite, or kde_session_stop to close it immediately."
        ),
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
        structured_output=False,
    )
    def session_extend(
        session_id: PrivateSessionId,
        duration_seconds: SessionLeaseSeconds = DEFAULT_SESSION_LEASE_SECONDS,
    ) -> CallToolResult:
        """Extend a session by the requested seconds, or use -1 for an indefinite lease."""
        return _invoke(
            lambda: manager_factory().extend_session(
                session_id,
                duration_seconds=duration_seconds,
            )
        )

    @server.tool(
        name="kde_session_launch",
        description=(
            "Launch an executable with argv inside a managed private KWin session; "
            "no shell is used."
        ),
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
        structured_output=False,
    )
    def session_launch(
        session_id: PrivateSessionId,
        argv: Annotated[
            list[Annotated[str, Field(min_length=1, max_length=4096)]],
            Field(min_length=1, max_length=128),
        ],
    ) -> CallToolResult:
        """Launch a process in a private session.

        argv[0] is the executable; shell parsing is not performed.
        """
        return _invoke(lambda: manager_factory().launch_application(session_id, tuple(argv)))

    @server.tool(
        name="kde_session_launch_entry",
        description=(
            "Launch a validated desktop-entry application (for example 'org.kde.kate') inside "
            "a managed private KWin session. The entry's Exec line is parsed and its "
            "executable resolved; hidden entries are rejected. No shell is used."
        ),
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
        structured_output=False,
    )
    def session_launch_entry(
        session_id: PrivateSessionId,
        entry: Annotated[str, Field(min_length=1, max_length=256)],
        args: Annotated[
            list[Annotated[str, Field(min_length=1, max_length=4096)]],
            Field(max_length=64),
        ]
        | None = None,
    ) -> CallToolResult:
        """Launch a desktop entry by ID with optional arguments inside a private session."""
        return _invoke(
            lambda: manager_factory().launch_desktop_entry(
                session_id,
                entry,
                tuple(args or []),
            )
        )

    @server.tool(
        name="kde_window_list",
        description="List windows in a private session or explicitly selected user-desktop.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def window_list(session: TargetSession) -> CallToolResult:
        """List window IDs, titles, app IDs, fullscreen/active state, and geometry."""
        return _invoke(lambda: desktop_operations(session).window_list())

    @server.tool(
        name="kde_window_find",
        description=(
            "Find exactly one window by app ID and/or title substring; "
            "ambiguity returns candidates."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def window_find(
        session: TargetSession,
        app_id: Annotated[str | None, Field(min_length=1, max_length=512)] = None,
        title: Annotated[str | None, Field(min_length=1, max_length=512)] = None,
    ) -> CallToolResult:
        """Find one window. app_id is exact; title is a case-insensitive substring."""
        return _invoke(lambda: desktop_operations(session).window_find(app_id=app_id, title=title))

    @server.tool(
        name="kde_window_wait",
        description=(
            "Wait up to 60 seconds for a unique matching window, optionally until KWin "
            "reports fullscreen or its geometry fills a logical display."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    async def window_wait(
        session: TargetSession,
        app_id: Annotated[str | None, Field(min_length=1, max_length=512)] = None,
        title: Annotated[str | None, Field(min_length=1, max_length=512)] = None,
        timeout: Annotated[float, Field(ge=0.1, le=60.0)] = 10.0,
        fullscreen: bool = False,
        fills_display: bool = False,
    ) -> CallToolResult:
        """Wait for a unique window match and optional fullscreen state; ambiguity fails."""
        return await _invoke_in_worker(
            lambda: desktop_operations(session).window_wait(
                app_id=app_id,
                title=title,
                timeout=timeout,
                fullscreen=fullscreen,
                fills_display=fills_display,
            )
        )

    @server.tool(
        name="kde_window_inspect",
        description="Inspect one window using a UUID from the same selected session.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def window_inspect(session: TargetSession, window_id: WindowId) -> CallToolResult:
        """Inspect a target window's state, geometry, app ID, and title."""
        return _invoke(lambda: desktop_operations(session).window_inspect(window_id))

    @server.tool(
        name="kde_window_active",
        description=(
            "Read the selected target's active window without sending any input. Use it to "
            "verify focus after actions; nested viewers report their own compositor window."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def window_active(session: TargetSession) -> CallToolResult:
        """Return the compositor's active window record, or null when none is active."""
        return _invoke(lambda: desktop_operations(session).window_active())

    @server.tool(
        name="kde_window_activate",
        description="Activate a selected window. user-desktop activation changes real user focus.",
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=True),
        structured_output=False,
    )
    def window_activate(
        session: TargetSession,
        window_id: WindowId,
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Activate by session-scoped UUID and optional current identity precondition."""
        return _invoke(
            lambda: desktop_operations(session).window_activate(
                window_id,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_window_set_minimized",
        description=(
            "Set a window's minimized state explicitly and verify it. Setting false restores it; "
            "live changes may change user focus."
        ),
        annotations=ToolAnnotations(
            destructiveHint=True,
            idempotentHint=True,
            openWorldHint=True,
        ),
        structured_output=False,
    )
    def window_set_minimized(
        session: TargetSession,
        window_id: WindowId,
        minimized: bool,
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Set minimized state, optionally requiring matching app ID/PID."""
        return _invoke(
            lambda: desktop_operations(session).window_set_minimized(
                window_id,
                minimized,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_window_set_fullscreen",
        description=(
            "Set a window's fullscreen state explicitly and verify it. Setting false restores "
            "the window; enabling fullscreen requires it not be minimized or maximized. "
            "Live changes affect the real workspace and may change focus."
        ),
        annotations=ToolAnnotations(
            destructiveHint=True,
            idempotentHint=True,
            openWorldHint=True,
        ),
        structured_output=False,
    )
    def window_set_fullscreen(
        session: TargetSession,
        window_id: WindowId,
        fullscreen: bool,
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Set an explicit fullscreen boolean for one window in the selected session."""
        return _invoke(
            lambda: desktop_operations(session).window_set_fullscreen(
                window_id,
                fullscreen,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_window_set_maximized",
        description=(
            "Set a window's maximized state explicitly and verify it. Setting false restores "
            "the window; enabling maximization requires it not be minimized or fullscreen. "
            "Live changes affect the real workspace and may change focus."
        ),
        annotations=ToolAnnotations(
            destructiveHint=True,
            idempotentHint=True,
            openWorldHint=True,
        ),
        structured_output=False,
    )
    def window_set_maximized(
        session: TargetSession,
        window_id: WindowId,
        maximized: bool,
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Set an explicit maximized boolean for one window in the selected session."""
        return _invoke(
            lambda: desktop_operations(session).window_set_maximized(
                window_id,
                maximized,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_window_set_geometry",
        description=(
            "Set an explicit KWin frame rectangle in logical desktop pixels and verify its "
            "effective geometry. This is window placement, not a simulated mouse drag."
        ),
        annotations=ToolAnnotations(
            destructiveHint=True,
            idempotentHint=True,
            openWorldHint=True,
        ),
        structured_output=False,
    )
    def window_set_geometry(
        session: TargetSession,
        window_id: WindowId,
        x: WindowFrameCoordinate,
        y: WindowFrameCoordinate,
        width: Annotated[int, Field(strict=True, ge=1, le=32_768)],
        height: Annotated[int, Field(strict=True, ge=1, le=32_768)],
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Set and verify one window's KWin frame x/y/width/height."""
        return _invoke(
            lambda: desktop_operations(session).window_set_geometry(
                window_id,
                x,
                y,
                width,
                height,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_input_key",
        description="Send a key chord to an already-active target window; no implicit activation.",
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def input_key(
        session: TargetSession,
        window_id: WindowId,
        chord: Annotated[str, Field(min_length=1, max_length=128)],
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Submit a key chord with optional current app ID/PID preconditions."""
        return _invoke(
            lambda: desktop_operations(session).input_key(
                window_id,
                chord,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_input_type",
        description=(
            "Type literal text into an already-active target window; no implicit activation."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def input_type(
        session: TargetSession,
        window_id: WindowId,
        text: Annotated[str, Field(max_length=4096)],
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Submit text with optional current app ID/PID preconditions."""
        return _invoke(
            lambda: desktop_operations(session).input_type(
                window_id,
                text,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_input_click",
        description=(
            "Click an already-active target window at normalized window coordinates [0, 1]."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def input_click(
        session: TargetSession,
        window_id: WindowId,
        x: Annotated[float, Field(ge=0.0, le=1.0)],
        y: Annotated[float, Field(ge=0.0, le=1.0)],
        button: Literal["left", "middle", "right"] = "left",
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Click with optional current app ID/PID preconditions; target must be active."""
        return _invoke(
            lambda: desktop_operations(session).input_click(
                window_id,
                x,
                y,
                button=button,
                **_window_precondition_kwargs(expected_app_id, expected_pid),
            )
        )

    @server.tool(
        name="kde_input_click_at",
        description=(
            "Click a global logical-desktop pixel coordinate, not a window-relative point. "
            "The point must lie on a listed display; this may move the pointer or change focus. "
            "settle_seconds optionally waits afterwards and attaches verification evidence "
            "(active window, pointer, window list, screenshot)."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def input_click_at(
        session: TargetSession,
        x: LogicalCoordinate,
        y: LogicalCoordinate,
        button: Literal["left", "middle", "right"] = "left",
        settle_seconds: Annotated[int, Field(strict=True, ge=0, le=5)] = 0,
    ) -> CallToolResult:
        """Click global logical desktop pixels, including negative multi-monitor origins."""

        def action() -> tuple[dict[str, Any], bytes | None]:
            operations = desktop_operations(session)
            data = operations.input_click_at(x, y, button=button, settle_seconds=settle_seconds)
            return data, _settle_image(operations, data)

        return await _invoke_with_image(action)

    @server.tool(
        name="kde_input_drag",
        description=(
            "Drag between global logical-desktop pixel coordinates. Every interpolated point "
            f"must lie on a listed display; steps are limited to 1–{MAX_DRAG_STEPS}. "
            "Duration and start/end pauses are bounded to make real UI drag-and-drop gestures "
            "deliverable without changing their global-coordinate semantics. "
            "This can move the pointer or change the active window and is not bound to a "
            "particular window. settle_seconds optionally attaches verification evidence."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def input_drag(
        session: TargetSession,
        start_x: LogicalCoordinate,
        start_y: LogicalCoordinate,
        end_x: LogicalCoordinate,
        end_y: LogicalCoordinate,
        button: Literal["left", "middle", "right"] = "left",
        steps: Annotated[int, Field(strict=True, ge=1, le=MAX_DRAG_STEPS)] = 8,
        duration_ms: Annotated[
            int, Field(strict=True, ge=0, le=MAX_DRAG_DURATION_MS)
        ] = DEFAULT_DRAG_DURATION_MS,
        hold_ms: Annotated[int, Field(strict=True, ge=0, le=MAX_DRAG_PAUSE_MS)] = (
            DEFAULT_DRAG_HOLD_MS
        ),
        end_pause_ms: Annotated[
            int, Field(strict=True, ge=0, le=MAX_DRAG_PAUSE_MS)
        ] = DEFAULT_DRAG_END_PAUSE_MS,
        settle_seconds: Annotated[int, Field(strict=True, ge=0, le=5)] = 0,
    ) -> CallToolResult:
        """Submit a bounded global pointer drag in logical desktop coordinates."""

        def action() -> tuple[dict[str, Any], bytes | None]:
            operations = desktop_operations(session)
            data = operations.input_drag(
                start_x,
                start_y,
                end_x,
                end_y,
                button=button,
                steps=steps,
                duration_ms=duration_ms,
                hold_ms=hold_ms,
                end_pause_ms=end_pause_ms,
                settle_seconds=settle_seconds,
            )
            return data, _settle_image(operations, data)

        return await _invoke_with_image(action)

    @server.tool(
        name="kde_input_key_down",
        description=(
            "Press a key or chord at the target's current keyboard focus and leave it held "
            "until kde_input_key_up or automatic release at the deadline (hold_seconds, "
            "default 300 = five minutes). For games and menus that need holds."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def input_key_down(
        session: TargetSession,
        chord: Annotated[str, Field(min_length=1, max_length=128)],
        hold_seconds: Annotated[int, Field(strict=True, ge=1, le=MAX_HOLD_SECONDS)] = (
            DEFAULT_HOLD_SECONDS
        ),
    ) -> CallToolResult:
        """Submit key press events only; modifiers press first."""
        return _invoke(
            lambda: desktop_operations(session).input_key_down(chord, hold_seconds=hold_seconds)
        )

    @server.tool(
        name="kde_input_key_up",
        description="Release a key or chord previously held with kde_input_key_down.",
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def input_key_up(
        session: TargetSession,
        chord: Annotated[str, Field(min_length=1, max_length=128)],
    ) -> CallToolResult:
        """Submit key release events only; keys release before modifiers."""
        return _invoke(lambda: desktop_operations(session).input_key_up(chord))

    @server.tool(
        name="kde_input_button_down",
        description=(
            "Move the pointer to a global logical-desktop pixel and press the button, leaving "
            "it held until kde_input_button_up or automatic release at the deadline "
            "(hold_seconds, default 300 = five minutes). May move the pointer or change focus."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def input_button_down(
        session: TargetSession,
        x: LogicalCoordinate,
        y: LogicalCoordinate,
        button: Literal["left", "middle", "right"] = "left",
        hold_seconds: Annotated[int, Field(strict=True, ge=1, le=MAX_HOLD_SECONDS)] = (
            DEFAULT_HOLD_SECONDS
        ),
    ) -> CallToolResult:
        """Submit absolute motion plus a button press; the button stays held."""
        return _invoke(
            lambda: desktop_operations(session).input_button_down(
                x,
                y,
                button=button,
                hold_seconds=hold_seconds,
            )
        )

    @server.tool(
        name="kde_input_button_up",
        description=(
            "Release a pointer button previously held with kde_input_button_down, without "
            "moving the pointer. settle_seconds optionally attaches verification evidence."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def input_button_up(
        session: TargetSession,
        button: Literal["left", "middle", "right"] = "left",
        settle_seconds: Annotated[int, Field(strict=True, ge=0, le=5)] = 0,
    ) -> CallToolResult:
        """Submit the button release event only."""

        def action() -> tuple[dict[str, Any], bytes | None]:
            operations = desktop_operations(session)
            data = operations.input_button_up(button=button, settle_seconds=settle_seconds)
            return data, _settle_image(operations, data)

        return await _invoke_with_image(action)

    @server.tool(
        name="kde_input_move",
        description=(
            "Move the pointer to a global logical-desktop pixel without pressing or releasing "
            "any button; button state is unchanged, so this composes with kde_input_button_down "
            "and kde_input_button_up. settle_seconds optionally attaches verification evidence."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def input_move(
        session: TargetSession,
        x: LogicalCoordinate,
        y: LogicalCoordinate,
        settle_seconds: Annotated[int, Field(strict=True, ge=0, le=5)] = 0,
    ) -> CallToolResult:
        """Submit absolute pointer motion only."""

        def action() -> tuple[dict[str, Any], bytes | None]:
            operations = desktop_operations(session)
            data = operations.input_move(x, y, settle_seconds=settle_seconds)
            return data, _settle_image(operations, data)

        return await _invoke_with_image(action)

    @server.tool(
        name="kde_input_health_check",
        description=(
            "Probe input paths: move the pointer one logical pixel, read the position back, "
            "and report pointer and keyboard paths separately. Sends no clicks or keys and "
            "restores the pointer. ok:true always means submitted, not delivered."
        ),
        annotations=ToolAnnotations(
            destructiveHint=False, idempotentHint=True, openWorldHint=False
        ),
        structured_output=False,
    )
    def input_health_check(session: TargetSession) -> CallToolResult:
        """Verify the pointer path by round-tripping a one-pixel motion."""
        return _invoke(lambda: desktop_operations(session).input_health_check())

    @server.tool(
        name="kde_pointer_position",
        description="Read the selected session's current pointer position without moving it.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def pointer_position(session: TargetSession) -> CallToolResult:
        """Return the current pointer coordinates and display in logical desktop pixels."""
        return _invoke(lambda: desktop_operations(session).pointer_position())

    @server.tool(
        name="kde_display_list",
        description="List logical display geometry in the selected target session.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def display_list(session: TargetSession) -> CallToolResult:
        """List displays and coordinate spaces for the selected session."""
        return _invoke(lambda: desktop_operations(session).display_list())

    @server.tool(
        name="kde_region_create",
        description=(
            "Create a persistent rectangular view inside one named output. x/y are local to "
            "that output; the region must fit entirely within it."
        ),
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
        structured_output=False,
    )
    def region_create(
        session: TargetSession,
        display_name: Annotated[str, Field(min_length=1, max_length=128)],
        x: Annotated[int, Field(strict=True, ge=0, le=32_767)],
        y: Annotated[int, Field(strict=True, ge=0, le=32_767)],
        width: Annotated[int, Field(strict=True, ge=1, le=32_768)],
        height: Annotated[int, Field(strict=True, ge=1, le=32_768)],
    ) -> CallToolResult:
        """Create a reusable region ID bound to the selected session and output."""
        return _invoke(
            lambda: desktop_operations(session).region_create(
                display_name=display_name,
                x=x,
                y=y,
                width=width,
                height=height,
            )
        )

    @server.tool(
        name="kde_region_create_window",
        description=(
            "Create a region anchored to a window: coordinates are window-local and the "
            "region follows the window across moves and resizes (recomputed fresh on every "
            "use; fails closed when the window or its recorded identity changes). Use it for "
            "the window you intend to control — Plasma panels and the desktop-icons surface "
            "are windows too."
        ),
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
        structured_output=False,
    )
    def region_create_window(
        session: TargetSession,
        window_id: WindowId,
        x: Annotated[int, Field(strict=True, ge=0, le=32_767)] = 0,
        y: Annotated[int, Field(strict=True, ge=0, le=32_767)] = 0,
        width: Annotated[int | None, Field(strict=True, ge=1, le=32_768)] = None,
        height: Annotated[int | None, Field(strict=True, ge=1, le=32_768)] = None,
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Anchor a reusable region to a window; defaults to the full frame."""
        return _invoke(
            lambda: desktop_operations(session).region_create_window(
                window_id,
                x=x,
                y=y,
                width=width,
                height=height,
                expected_app_id=expected_app_id,
                expected_pid=expected_pid,
            )
        )

    @server.tool(
        name="kde_region_rebind",
        description=(
            "Attach an existing window-anchored region to a new window (for example after the "
            "application restarted its window), optionally recording fresh identity "
            "preconditions."
        ),
        annotations=ToolAnnotations(destructiveHint=False, openWorldHint=False),
        structured_output=False,
    )
    def region_rebind(
        session: TargetSession,
        region_id: RegionId,
        window_id: WindowId,
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
    ) -> CallToolResult:
        """Rebind a window-anchored region to a new anchor window."""
        return _invoke(
            lambda: desktop_operations(session).region_rebind(
                region_id,
                window_id,
                expected_app_id=expected_app_id,
                expected_pid=expected_pid,
            )
        )

    @server.tool(
        name="kde_region_list",
        description="List saved regions for the explicitly selected desktop target.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def region_list(session: TargetSession) -> CallToolResult:
        """List region handles bound to the selected target."""
        return _invoke(lambda: desktop_operations(session).region_list())

    @server.tool(
        name="kde_region_show",
        description="Inspect one region handle in the explicitly selected target session.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def region_show(session: TargetSession, region_id: RegionId) -> CallToolResult:
        """Return the current logical desktop geometry for one region."""
        return _invoke(lambda: desktop_operations(session).region_show(region_id))

    @server.tool(
        name="kde_region_delete",
        description="Delete one saved region handle belonging to the selected target.",
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=False),
        structured_output=False,
    )
    def region_delete(session: TargetSession, region_id: RegionId) -> CallToolResult:
        """Remove one region record without affecting its desktop or windows."""
        return _invoke(lambda: desktop_operations(session).region_delete(region_id))

    @server.tool(
        name="kde_region_observe",
        description=(
            "Capture a cropped region screenshot and return only windows intersecting the "
            "region. The selected session must match the region's owner."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def region_observe(
        session: TargetSession,
        region_id: RegionId,
        output: Annotated[str | None, Field(min_length=1, max_length=4096)] = None,
        overwrite: bool = False,
        max_width: Annotated[int, Field(strict=True, ge=128, le=7680)] = 1024,
    ) -> CallToolResult:
        """Observe one region and deliver its cropped screenshot as image content."""
        try:
            if output is None and overwrite:
                raise InteractionError(
                    "invalid_screenshot_options",
                    "overwrite requires an explicit output path.",
                )
            operations = desktop_operations(session)
            if output is None:
                with tempfile.TemporaryDirectory(prefix="kde-desktop-region-") as temporary_dir:
                    screenshot_path = Path(temporary_dir) / "region.png"
                    data = operations.region_observe(
                        region_id,
                        screenshot_output=screenshot_path,
                        max_width=max_width,
                    )
                    image_bytes = screenshot_path.read_bytes()
                screenshot = data.get("screenshot")
                if isinstance(screenshot, dict):
                    data["screenshot"] = screenshot | {"path": None, "image_embedded": True}
            else:
                screenshot_path = Path(output).expanduser()
                data = operations.region_observe(
                    region_id,
                    screenshot_output=screenshot_path,
                    overwrite=overwrite,
                    max_width=max_width,
                )
                image_bytes = screenshot_path.read_bytes()
                screenshot = data.get("screenshot")
                if isinstance(screenshot, dict):
                    data["screenshot"] = screenshot | {"image_embedded": True}
            envelope = {"schema_version": "1", "ok": True, "data": data}
            return CallToolResult(
                content=[
                    TextContent(type="text", text=json.dumps(envelope, ensure_ascii=False)),
                    ImageContent(
                        type="image",
                        data=base64.b64encode(image_bytes).decode("ascii"),
                        mimeType="image/png",
                    ),
                ],
                structuredContent=envelope,
            )
        except InteractionError as exc:
            return _failure(exc)
        except OSError as exc:
            return _failure(
                InteractionError(
                    "screenshot_read_failed",
                    "The region was captured but its PNG could not be read for MCP delivery.",
                    details={"reason": str(exc), "output": output},
                )
            )

    @server.tool(
        name="kde_region_click",
        description=(
            "Click a region-local logical-pixel coordinate. Coordinates outside the selected "
            "region are rejected; live clicks may move the pointer or change focus. "
            "settle_seconds optionally waits afterwards and attaches verification evidence."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def region_click(
        session: TargetSession,
        region_id: RegionId,
        x: LogicalCoordinate | None = None,
        y: LogicalCoordinate | None = None,
        button: Literal["left", "middle", "right"] = "left",
        settle_seconds: Annotated[int, Field(strict=True, ge=0, le=5)] = 0,
        cell: Annotated[
            str | None,
            Field(pattern=r"^(?:r\d+|d?\d+)\s*,\s*(?:c\d+|\d+)$"),
        ] = None,
        cell_width: Annotated[int | None, Field(strict=True, ge=1, le=32_768)] = None,
        cell_height: Annotated[int | None, Field(strict=True, ge=1, le=32_768)] = None,
    ) -> CallToolResult:
        """Click using region-local pixels or a grid cell address after bounds checks."""

        def action() -> tuple[dict[str, Any], bytes | None]:
            operations = desktop_operations(session)
            data = operations.region_click_at(
                region_id,
                x,
                y,
                button=button,
                settle_seconds=settle_seconds,
                cell=cell,
                cell_width=cell_width,
                cell_height=cell_height,
            )
            return data, _settle_image(operations, data)

        return await _invoke_with_image(action)

    @server.tool(
        name="kde_region_ocr",
        description=(
            "Space-aware OCR over a fresh downscaled capture of the region: returns word and "
            "line tokens with region-local and desktop coordinates (tesseract TSV). Tokens "
            "are advisory coordinates, not actionable controls — click them via the "
            "coordinates and verify. Requires tesseract."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    async def region_ocr(
        session: TargetSession,
        region_id: RegionId,
        lang: Annotated[str | None, Field(pattern=r"^[A-Za-z0-9_+-]{1,16}$")] = None,
        min_confidence: Annotated[float, Field(ge=0.0, le=100.0)] = 40.0,
        max_width: Annotated[int | None, Field(strict=True, ge=128, le=7680)] = None,
    ) -> CallToolResult:
        """Run space-aware OCR over the region and return positioned text tokens.

        Captures at native resolution by default: downscaling starves tesseract on
        small UI text, and the token result is small JSON either way.
        """
        return await _invoke_in_worker(
            lambda: desktop_operations(session).region_ocr(
                region_id,
                lang=lang,
                min_confidence=min_confidence,
                max_width=max_width,
            )
        )

    @server.tool(
        name="kde_region_grid",
        description=(
            "Tile the region into positional rectangle targets (cells named 'r{row},c{col}') "
            "for uniform UIs such as toolbars. Cells assume the given pitch matches the "
            "elements; verify clicks and re-check when the layout changes."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def region_grid(
        session: TargetSession,
        region_id: RegionId,
        cell_width: Annotated[int, Field(strict=True, ge=1, le=32_768)],
        cell_height: Annotated[int, Field(strict=True, ge=1, le=32_768)],
        max_width: Annotated[int, Field(strict=True, ge=128, le=7680)] = 1024,
    ) -> CallToolResult:
        """Return positional grid cells over the region with one downscaled capture."""
        return _invoke(
            lambda: desktop_operations(session).region_grid(
                region_id,
                cell_width=cell_width,
                cell_height=cell_height,
                max_width=max_width,
            )
        )

    @server.tool(
        name="kde_region_drag",
        description=(
            "Drag between region-local logical-pixel coordinates. Both endpoints must be inside "
            f"the region; steps are limited to 1–{MAX_DRAG_STEPS}. "
            "settle_seconds optionally attaches verification evidence."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def region_drag(
        session: TargetSession,
        region_id: RegionId,
        start_x: LogicalCoordinate,
        start_y: LogicalCoordinate,
        end_x: LogicalCoordinate,
        end_y: LogicalCoordinate,
        button: Literal["left", "middle", "right"] = "left",
        steps: Annotated[int, Field(strict=True, ge=1, le=MAX_DRAG_STEPS)] = 8,
        duration_ms: Annotated[
            int, Field(strict=True, ge=0, le=MAX_DRAG_DURATION_MS)
        ] = DEFAULT_DRAG_DURATION_MS,
        hold_ms: Annotated[int, Field(strict=True, ge=0, le=MAX_DRAG_PAUSE_MS)] = (
            DEFAULT_DRAG_HOLD_MS
        ),
        end_pause_ms: Annotated[
            int, Field(strict=True, ge=0, le=MAX_DRAG_PAUSE_MS)
        ] = DEFAULT_DRAG_END_PAUSE_MS,
        settle_seconds: Annotated[int, Field(strict=True, ge=0, le=5)] = 0,
    ) -> CallToolResult:
        """Drag using local coordinates while keeping the full straight path in the region."""

        def action() -> tuple[dict[str, Any], bytes | None]:
            operations = desktop_operations(session)
            data = operations.region_drag(
                region_id,
                start_x,
                start_y,
                end_x,
                end_y,
                button=button,
                steps=steps,
                duration_ms=duration_ms,
                hold_ms=hold_ms,
                end_pause_ms=end_pause_ms,
                settle_seconds=settle_seconds,
            )
            return data, _settle_image(operations, data)

        return await _invoke_with_image(action)

    @server.tool(
        name="kde_region_wait",
        description=(
            "Wait until the region's captured content differs from its initial frame (bounded "
            "poll of the region screenshot's content hash). Use after actions to confirm a "
            "visible change; reports the initial and last hashes on timeout."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    async def region_wait(
        session: TargetSession,
        region_id: RegionId,
        timeout: Annotated[float, Field(ge=0.1, le=60.0)] = 10.0,
    ) -> CallToolResult:
        """Poll the region capture until its content hash changes or the timeout expires."""
        return await _invoke_in_worker(
            lambda: desktop_operations(session).region_wait(region_id, timeout=timeout)
        )

    @server.tool(
        name="kde_media_list",
        description="List MPRIS players registered on the selected session's D-Bus.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def media_list(session: TargetSession) -> CallToolResult:
        """List exact MPRIS player names available in one target session."""
        return _invoke(lambda: desktop_operations(session).media_players())

    @server.tool(
        name="kde_media_inspect",
        description=(
            "Read playback status, title/artist/album, current position, and duration "
            "from one explicitly selected MPRIS player."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def media_inspect(session: TargetSession, player: Selector) -> CallToolResult:
        """Inspect metadata and playback position for one exact listed player."""
        return _invoke(lambda: desktop_operations(session).media_inspect(player))

    @server.tool(
        name="kde_media_control",
        description=(
            "Submit play, pause, play-pause, stop, next, previous, or a relative seek "
            "to one explicitly selected MPRIS player. For seek, seconds is required, "
            "must be non-zero, and is an offset (negative rewinds). Use kde_media_seek_to "
            "when you need an absolute playback position."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def media_control(
        session: TargetSession,
        player: Selector,
        action: MediaAction,
        seconds: Annotated[float | None, Field(ge=-86_400.0, le=86_400.0)] = None,
    ) -> CallToolResult:
        """Send a typed transport request; seconds is required only for relative seek."""
        return _invoke(
            lambda: desktop_operations(session).media_control(
                player,
                action,
                seconds=seconds,
            )
        )

    @server.tool(
        name="kde_media_seek_to",
        description=(
            "Seek one exact listed MPRIS player to an absolute position from 0 through "
            "86400 seconds. The request is not verified; inspect the player afterward."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def media_seek_to(
        session: TargetSession,
        player: Selector,
        position_seconds: Annotated[float, Field(ge=0.0, le=86_400.0)],
    ) -> CallToolResult:
        """Submit an absolute position request to one explicitly selected player."""
        return _invoke(lambda: desktop_operations(session).media_seek_to(player, position_seconds))

    @server.tool(
        name="kde_media_seek_by",
        description=(
            "Submit a non-zero relative seek from -86400 through 86400 seconds to one exact "
            "listed MPRIS player. Negative rewinds; positive skips ahead. The request is not "
            "verified; inspect the player afterward."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def media_seek_by(
        session: TargetSession,
        player: Selector,
        seconds: Annotated[
            float,
            Field(
                ge=-86_400.0,
                le=86_400.0,
                json_schema_extra={"not": {"const": 0}},
            ),
        ],
    ) -> CallToolResult:
        """Submit a relative offset to one explicitly selected MPRIS player."""
        return _invoke(lambda: desktop_operations(session).media_seek_by(player, seconds))

    @server.tool(
        name="kde_media_wait_for_status",
        description=(
            "Wait up to 60 seconds for one exact listed MPRIS player's status to become "
            "Playing, Paused, or Stopped. A timeout includes the last status observation."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def media_wait_for_status(
        session: TargetSession,
        player: Selector,
        expected_status: MediaPlaybackStatus,
        timeout: Annotated[float, Field(ge=0.1, le=60.0)] = 10.0,
    ) -> CallToolResult:
        """Wait a bounded time for one explicitly selected player's playback status."""
        return await _invoke_in_worker(
            lambda: desktop_operations(session).media_wait_for_status(
                player,
                expected_status,
                timeout=timeout,
            )
        )

    @server.tool(
        name="kde_audio_list",
        description=(
            "List live PipeWire outputs, inputs, defaults, volume/mute, and active output "
            "streams. Requires session='user-desktop'."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def audio_list(session: LiveDesktopTarget) -> CallToolResult:
        """Inspect live-user PipeWire audio devices and active output streams."""
        return _invoke(lambda: desktop_operations(session).audio_list())

    @server.tool(
        name="kde_audio_set_default",
        description="Set and verify the live default output sink or input source.",
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def audio_set_default(
        session: LiveDesktopTarget,
        direction: AudioDirection,
        device_name: Selector,
    ) -> CallToolResult:
        """Set an exact listed sink/source as default; only for user-desktop."""
        return _invoke(
            lambda: desktop_operations(session).audio_set_default(direction, device_name)
        )

    @server.tool(
        name="kde_audio_set_volume",
        description="Set and verify a live sink/source volume from 0 through 100 percent.",
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def audio_set_volume(
        session: LiveDesktopTarget,
        direction: AudioDirection,
        device_name: Selector,
        volume_percent: Annotated[float, Field(ge=0.0, le=100.0)],
    ) -> CallToolResult:
        """Set the absolute percentage on one exact listed sink/source."""
        return _invoke(
            lambda: desktop_operations(session).audio_set_volume(
                direction,
                device_name,
                volume_percent,
            )
        )

    @server.tool(
        name="kde_audio_set_mute",
        description="Explicitly mute or unmute one live sink/source and verify the result.",
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def audio_set_mute(
        session: LiveDesktopTarget,
        direction: AudioDirection,
        device_name: Selector,
        muted: bool,
    ) -> CallToolResult:
        """Set a boolean mute state; toggling is deliberately not exposed."""
        return _invoke(
            lambda: desktop_operations(session).audio_set_mute(direction, device_name, muted)
        )

    @server.tool(
        name="kde_audio_wait_for_mute",
        description=(
            "Wait, without changing state, for one exact live sink/source to be muted or unmuted; "
            "requires session='user-desktop'."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    async def audio_wait_for_mute(
        session: LiveDesktopTarget,
        direction: AudioDirection,
        device_name: Selector,
        muted: bool,
        timeout: Annotated[float, Field(ge=0.1, le=60.0)] = 10.0,
    ) -> CallToolResult:
        """Wait a bounded time for one exact device mute state; this tool never toggles mute."""
        return await _invoke_in_worker(
            lambda: desktop_operations(session).audio_wait_for_mute(
                direction,
                device_name,
                muted,
                timeout=timeout,
            )
        )

    @server.tool(
        name="kde_audio_route_stream",
        description=(
            "Move one live output stream to an exact listed sink after checking its stream ID and "
            "application name. Combined sinks are allowed; monitor endpoints and arbitrary "
            "PipeWire link edits are not. Requires session='user-desktop'."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    def audio_route_stream(
        session: LiveDesktopTarget,
        stream_id: Annotated[int, Field(ge=0)],
        sink_name: Selector,
        application_name: Selector,
        process_id: Annotated[int | None, Field(gt=0)] = None,
    ) -> CallToolResult:
        """Move only the selected sink-input; optional PID further guards identity."""
        return _invoke(
            lambda: desktop_operations(session).audio_route_stream(
                stream_id,
                sink_name,
                application_name=application_name,
                process_id=process_id,
            )
        )

    @server.tool(
        name="kde_power_inhibit",
        description=(
            "Temporarily inhibit one typed power-management action on the live desktop. "
            "Requires session='user-desktop'. Duration is seconds; -1 means indefinite and "
            "must later be released with kde_power_release_inhibitor. Finite duration is "
            "limited to 86400 seconds."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def power_inhibit(
        session: LiveDesktopTarget,
        inhibitor: PowerInhibitor,
        duration_seconds: Annotated[
            int,
            Field(
                strict=True,
                ge=-1,
                le=MAX_POWER_INHIBITOR_SECONDS,
                json_schema_extra={
                    "anyOf": [
                        {"const": -1},
                        {"minimum": 1, "maximum": MAX_POWER_INHIBITOR_SECONDS},
                    ]
                },
                description="Duration in seconds, 1–86400; use -1 for indefinite.",
            ),
        ] = DEFAULT_POWER_INHIBITOR_SECONDS,
        reason: Annotated[
            str | None,
            Field(min_length=1, max_length=512),
        ] = None,
    ) -> CallToolResult:
        """Start a temporary inhibitor; indefinite inhibitors require explicit release."""
        return await _invoke_in_worker(
            lambda: desktop_operations(session).power_inhibit(
                inhibitor,
                duration_seconds=duration_seconds,
                reason=reason,
            )
        )

    @server.tool(
        name="kde_power_list_inhibitors",
        description=(
            "List active temporary power inhibitors started through this application. "
            "Requires session='user-desktop'."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    async def power_list_inhibitors(session: LiveDesktopTarget) -> CallToolResult:
        """List tracked inhibitors on the live desktop."""
        return await _invoke_in_worker(lambda: desktop_operations(session).power_list_inhibitors())

    @server.tool(
        name="kde_power_release_inhibitor",
        description=(
            "Release one inhibitor previously started through this application. "
            "Requires session='user-desktop' and the returned inhibitor ID."
        ),
        annotations=ToolAnnotations(destructiveHint=True, openWorldHint=True),
        structured_output=False,
    )
    async def power_release_inhibitor(
        session: LiveDesktopTarget,
        inhibitor_id: PowerInhibitorId,
    ) -> CallToolResult:
        """Stop only the selected inhibitor process started by this application."""
        return await _invoke_in_worker(
            lambda: desktop_operations(session).power_release_inhibitor(inhibitor_id)
        )

    @server.tool(
        name="kde_capabilities",
        description="Report supported operations and known limitations for a selected target.",
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def capabilities(session: TargetSession) -> CallToolResult:
        """Return target-scoped capability flags and backend limitations."""
        return _invoke(lambda: desktop_operations(session).capabilities())

    @server.tool(
        name="kde_desktop_observe",
        description=(
            "Return a fresh desktop snapshot with windows, logical display geometry, pointer/focus "
            "context, and screenshot metadata/image content when the KWin Screenshot2 helper "
            "is available."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def desktop_observe(
        session: TargetSession,
        max_width: Annotated[int, Field(strict=True, ge=128, le=7680)] = 1024,
    ) -> CallToolResult:
        """Deliver one visual and structured observation for an iterative agent loop."""
        try:
            operations = desktop_operations(session)
            capabilities = operations.capabilities().get("capabilities", {})
            if (
                not isinstance(capabilities, dict)
                or capabilities.get("screenshot.capture") is not True
            ):
                data = operations.observe()
                data["observation_note"] = (
                    "Screenshot is unavailable on this target; returned structured state only."
                )
                return _success(data)
            with tempfile.TemporaryDirectory(prefix="kde-desktop-observe-") as temporary_dir:
                screenshot_path = Path(temporary_dir) / "screenshot.png"
                data = operations.observe(
                    screenshot_output=screenshot_path,
                    max_width=max_width,
                )
                image_bytes = screenshot_path.read_bytes()
            data["screenshot"] = data["screenshot"] | {"path": None, "image_embedded": True}
            envelope = {"schema_version": "1", "ok": True, "data": data}
            return CallToolResult(
                content=[
                    TextContent(type="text", text=json.dumps(envelope, ensure_ascii=False)),
                    ImageContent(
                        type="image",
                        data=base64.b64encode(image_bytes).decode("ascii"),
                        mimeType="image/png",
                    ),
                ],
                structuredContent=envelope,
            )
        except InteractionError as exc:
            return _failure(exc)
        except OSError as exc:
            return _failure(
                InteractionError(
                    "screenshot_read_failed",
                    "The observation was captured but its PNG could not be read for MCP delivery.",
                    details={"reason": str(exc)},
                )
            )

    @server.tool(
        name="kde_screenshot",
        description=(
            "Capture the selected desktop and return the PNG as an MCP image result. "
            "Embedded captures are downscaled to max_width (default 1024) to keep context "
            "small; pass a larger value or an output path for full resolution."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def screenshot(
        session: TargetSession,
        output: str | None = None,
        overwrite: bool = False,
        max_width: Annotated[int, Field(strict=True, ge=128, le=7680)] = 1024,
    ) -> CallToolResult:
        """Capture a screenshot and return image pixels, optionally saving to output."""
        try:
            if output is None:
                with tempfile.TemporaryDirectory(prefix="kde-desktop-mcp-") as temporary_dir:
                    screenshot_path = Path(temporary_dir) / "screenshot.png"
                    data = desktop_operations(session).screenshot(
                        screenshot_path, max_width=max_width
                    )
                    image_bytes = screenshot_path.read_bytes()
                data = data | {"path": None, "image_embedded": True}
            else:
                screenshot_path = Path(output).expanduser()
                data = desktop_operations(session).screenshot(
                    screenshot_path,
                    overwrite=overwrite,
                    max_width=max_width,
                )
                image_bytes = screenshot_path.read_bytes()
                data = data | {"image_embedded": True}
            envelope = {"schema_version": "1", "ok": True, "data": data}
            return CallToolResult(
                content=[
                    TextContent(type="text", text=json.dumps(envelope, ensure_ascii=False)),
                    ImageContent(
                        type="image",
                        data=base64.b64encode(image_bytes).decode("ascii"),
                        mimeType="image/png",
                    ),
                ],
                structuredContent=envelope,
            )
        except InteractionError as exc:
            return _failure(exc)
        except OSError as exc:
            return _failure(
                InteractionError(
                    "screenshot_read_failed",
                    "The screenshot was captured but its PNG could not be read for MCP delivery.",
                    details={"reason": str(exc), "output": output},
                )
            )

    @server.tool(
        name="kde_screenshot_window",
        description=(
            "Capture one selected window UUID directly through KWin Screenshot2 without "
            "activating it. Requires the authorized native helper. Returns the PNG as an MCP "
            "image; embedded captures are downscaled to max_width (default 1024). Shadow is "
            "excluded by default so the image covers the frame exactly and "
            "frame_mapping gives the exact pixel-to-logical ratio; set include_shadow true "
            "to include it."
        ),
        annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False),
        structured_output=False,
    )
    def screenshot_window(
        session: TargetSession,
        window_id: WindowId,
        output: str | None = None,
        overwrite: bool = False,
        expected_app_id: ExpectedAppId | None = None,
        expected_pid: ExpectedPid | None = None,
        include_shadow: bool = False,
        max_width: Annotated[int, Field(strict=True, ge=128, le=7680)] = 1024,
    ) -> CallToolResult:
        """Capture a selected window as image content, optionally saving its PNG."""
        try:
            operations = desktop_operations(session)
            if output is None:
                with tempfile.TemporaryDirectory(
                    prefix="kde-desktop-window-shot-"
                ) as temporary_dir:
                    screenshot_path = Path(temporary_dir) / "window.png"
                    data = operations.screenshot_window(
                        window_id,
                        screenshot_path,
                        expected_app_id=expected_app_id,
                        expected_pid=expected_pid,
                        include_shadow=include_shadow,
                        max_width=max_width,
                    )
                    image_bytes = screenshot_path.read_bytes()
                data = data | {"path": None, "image_embedded": True}
            else:
                screenshot_path = Path(output).expanduser()
                data = operations.screenshot_window(
                    window_id,
                    screenshot_path,
                    overwrite=overwrite,
                    expected_app_id=expected_app_id,
                    expected_pid=expected_pid,
                    include_shadow=include_shadow,
                    max_width=max_width,
                )
                image_bytes = screenshot_path.read_bytes()
                data = data | {"image_embedded": True}
            envelope = {"schema_version": "1", "ok": True, "data": data}
            return CallToolResult(
                content=[
                    TextContent(type="text", text=json.dumps(envelope, ensure_ascii=False)),
                    ImageContent(
                        type="image",
                        data=base64.b64encode(image_bytes).decode("ascii"),
                        mimeType="image/png",
                    ),
                ],
                structuredContent=envelope,
            )
        except InteractionError as exc:
            return _failure(exc)
        except OSError as exc:
            return _failure(
                InteractionError(
                    "screenshot_read_failed",
                    "The selected-window screenshot was captured but its PNG could not be "
                    "read for MCP delivery.",
                    details={"reason": str(exc), "output": output, "window_id": window_id},
                )
            )

    return server


def _stop_private_session(manager: SessionManager, session_id: str) -> dict[str, Any]:
    stopped, warnings = manager.stop(session_id)
    return {"session": stopped, "warnings": warnings}


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    _LOGGER.info("Starting KDE Desktop Automation MCP server over stdio")
    create_mcp_server().run(transport="stdio")


if __name__ == "__main__":
    main()
