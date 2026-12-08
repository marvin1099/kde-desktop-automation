# Agent consistency: consolidated plan

Status (2026-12-08): **Phases 1–5 are implemented**; Phase 6 remains a separate
project. See the phase headings below for what shipped.

Observed MCP sessions show two recurring failure classes for AI agents driving
desktops with this toolkit:

1. **Over-correction loops.** Agents act on stale or assumed geometry, see a
   miss, nudge coordinates, observe, nudge again. A nested-viewer session
   (OpenRCT2 plugin QA) spent several rounds recalibrating menu-row offsets
   (±16 px) before a drag landed.
2. **Regions go unused.** Region handles exist and work, but agents rarely
   create them: creation requires manual display-list math, nothing fails when
   they skip it, and guidance is advisory.

A separate, proven interaction model (T3 `agent-device` driving an Android
emulator) showed what keeps an agent consistent: structural freshness (stale
references are *rejected* with the recovery step in the error), act+observe
fusion (`--settle` returns the resulting UI diff with the action), and
one-step anchoring (actions target refs instead of raw coordinates). Not
everything transfers — accessibility element refs stay an exploration item
(AT-SPI coverage is poor; see `automation-roadmap.md`), and adb-style ground
truth has no generic equivalent. Everything else is folded into the phased
plan below, together with the 2026-12-08 project-docs audit. This doc is the
single prioritized plan; the conventions in
[`automation-roadmap.md`](automation-roadmap.md) and
[`interface.md`](interface.md) still apply to every item.

## Phase 1 — Dynamic (window-anchored) regions *(implemented: `region create-window`, `region rebind`, `kde_region_create_window`, `kde_region_rebind`)*

Today a region is a static rectangle on a named output. Add an anchored form:

- `region create --window WINDOW_ID` (MCP `anchor` argument): the region is
  defined **relative to the window's current frame** — default the full frame,
  optionally a sub-rectangle in window-local logical pixels.
- Every region use (`show`, `observe`, `click`, `drag`) re-inspects the anchor
  window and recomputes the desktop origin **before** acting. The window may
  have moved or resized since creation; local coordinates stay valid.
- Fail closed: if the window is gone, or optional `expected_app_id` /
  `expected_pid` preconditions mismatch, raise `stale_target` with the
  instruction to re-list windows and rebind.
- `region rebind REGION_ID --window NEW_WINDOW_ID` reattaches a handle after an
  app restarts its window, keeping identity preconditions.
- Desktop-shell surfaces are covered by the same mechanism: Plasma panels and
  the desktop-icons surface are windows (`org.kde.plasmashell`), so "panel
  region" and "desktop icon region" are window-anchored regions over those
  windows — findable with the existing
  `window find --app-id org.kde.plasmashell`. Document recipes; no new
  shell-introspection machinery.
- Deliberately deferred: **pid-anchored regions** (one process, many windows —
  the roadmap already rejects PID-only identity; use `expected_pid`
  preconditions plus rebind) and **multi-window spanning regions** (ambiguous
  clamping across outputs).

Safety: recompute-then-act within one call, never a background tracker; nothing
moves on its own. Regions remain convenience scopes, not security boundaries.

Why this is the core phase: it makes freshness structural (the single biggest
over-correction fix), gives agents a one-step anchor from data they already
have (a window ID), and generalizes to panels, icons, and nested viewers.

## Phase 2 — Post-action evidence: settle and region-change waits *(implemented: `settle_seconds` on pointer actions, `kde_region_wait` / `region wait`)*

- `settle_seconds` (bounded, 0–5, default 0 = unchanged behavior) on the
  pointer actions where "did it land?" matters most: `input click-at`,
  `input move`, `button up`, `region click`, `region drag`, `input drag`.
  With a positive value the operation waits the bounded time after submission
  and returns a compact verification block: active-window ID before/after,
  pointer position, window-count/title diff, and (MCP) an embedded downscaled
  screenshot with freshness metadata.
- `region wait REGION_ID --until-changed --timeout`: a bounded readiness
  predicate polling the capture's `content_sha256`, returning the last
  observation on timeout. `window wait` cannot express "wait until this dialog
  actually changed"; this can, using only evidence the toolkit already
  produces. Polled captures reuse the helper and respect downscaling so the
  cost stays low.

Keyboard actions get neither: no readback meaningfully reflects key delivery
beyond what receipts already state.

## Phase 3 — Context-cheap captures *(implemented: `max_width` downscaling, exact `frame_mapping` on shadow-free window captures)*

- `max_width` on the native screenshot helper (QImage smooth scaling — no new
  Python image dependency) and on the MCP-embedded captures
  (`kde_screenshot`, `kde_region_observe`, `kde_desktop_observe`,
  `kde_screenshot_window`), defaulting to ≈1024 px; full resolution stays
  available on request. CLI file output stays native by default.
- **Crop-to-window mapping** (from the interface.md gaps table): window
  screenshots report a verified pixel↔logical mapping (decorations and scale
  included) so clicks computed from window captures stay exact.
- All mapping metadata (pixels-per-logical-pixel, region mapping) must reflect
  the effective resize/crop so coordinate math stays exact; report original
  and effective dimensions.

## Phase 4 — Guidance that changes agent behavior *(implemented in the server instructions and `usage.md`; the observe region-suggestion fallback stays available as a future lever)*

- Reorder the MCP instructions: regions and anchoring first, raw global
  coordinates second; explicit rule: **never iterate blind coordinate nudges —
  re-anchor** (fresh `window inspect`, dynamic region) instead.
- Document the panel/desktop-icon recipes and the press-move-release
  composition with settle in `usage.md`.
- Adoption fallback if agents still skip regions: `observe` returns a ready
  one-call **region suggestion** (window-anchored) rather than forcing it.

## Phase 5 — Launch by desktop-entry ID *(implemented: `session launch-entry`, `kde_session_launch_entry`)*

`session launch` requires a raw argv; agents usually have a desktop entry.
Add a typed launch-by-entry-ID operation (resolution via the desktop entry
database, argv built by the tool, no shell), consistent with the roadmap note
that a future launcher should prefer validated desktop-entry IDs. Keep raw
argv available for explicit cases.

## Phase 6 — Visible desktop-extension output (largest, independent)

Status: not implemented; scheduled as its own project.

The best-specified unimplemented roadmap item: typed create/remove of one
extra **visible** output attached to the explicitly selected `user-desktop`,
with bounded dimensions, verified effective geometry, tracked ownership
(removal only for outputs this tool created), and no Sunshine/streaming/phone
integration. Independent of the consistency phases; schedule it separately.

## Explicitly excluded

- Accessibility element refs and OCR-derived controls: exploration only, per
  the roadmap's provider requirements.
- Pid-anchored and multi-window-spanning regions (Phase 1 deferrals).
- X11, persistent attach, KRDP exclusive-mode research, and the conceptual
  `--target REF` CLI redesign.

## Sequencing

Phase 4 and Phase 1 first (highest consistency value per risk), Phase 2 next
(settle, then the region wait), Phase 3 is small and can interleave, Phase 5
is a small standalone win, Phase 6 is a separate project. Each item follows
the contract discipline: define target semantics, preconditions, selector
freshness, output fields, bounds, and post-action verification before adding
CLI and MCP surfaces, implemented once in the shared operation layer.
