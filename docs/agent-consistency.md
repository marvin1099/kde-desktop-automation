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
- `region wait REGION_ID --timeout`: a readiness predicate polling the capture's
  `content_sha256`. Pass the preceding observation's `wait_baseline` as
  `--baseline` (MCP: `baseline`) to catch changes before the wait starts and reuse
  the original capture sizing. The response includes the latest observation on
  change or timeout.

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

## Phase 7 — Region targets: detection-first addressing (OCR and grid implemented)

Goal: give agents click targets inside a region without accessibility trees —
text labels, uniform boxes, and a positional fallback — while never treating a
detected candidate as automatically actionable.

### Design decision: detection first, grid demoted

A uniform grid misaligns with variable-size UI (30×30 cells over 16 px menu
rows put cell centers between rows), so detection-derived targets are primary
and the grid is a convenience plus fallback, not the substrate:

1. **`region ocr REGION_ID [--lang]` — primary target generator (first).**
   Runs `tesseract <png> stdout tsv` over a fresh downscaled region capture
   (PNG read directly by tesseract; no new Python dependencies) and returns
   text tokens: `{text, confidence, box, center_region_local, center_desktop}`.
   OCR line boxes are naturally row-aligned, which makes them correct targets
   for menus, lists, and dialogs without any grid. Each token also reports the
   region capture's freshness metadata. Explicitly advisory: text is not a
   control; agents click by the returned coordinates and verify with
   `settle_seconds` / `kde_region_wait`. Capability-gated on tesseract, like
   `playerctl`. Stays out of `observe`; explicit tool only.
2. **`region grid REGION_ID --cell-width W --cell-height H` — uniform-UI
   convenience and fallback (second).** The agent chooses the pitch from what
   it sees (for example OCR line heights), so cells align where the UI is
   actually uniform — toolbars, tiled panels. The geometry-only result
   enumerates cells for grids of up to 256 cells. `kde_region_click` supports
   `--cell "row,col"` (mutually exclusive with x/y) computing the center;
   cell clicks assume uniform elements at that pitch and must be verified.
   Documented as fallback for areas detection missed.
3. **`region boxes REGION_ID` — advisory uniform-rectangle candidates
   (deferred).** Connected uniform-color rectangles from the capture (pure
   Python scan at downscaled resolution, or in the native helper), named by
   position with centers. Only added if OCR + grids leave real gaps; false
   positives (text fields, rows, panels) must be expected and labeled.

### Gotchas encoded in the design

- **Alignment:** cell pitch must match the UI; detection-derived targets are
  preferred over cell centers whenever they exist.
- **Positional names are positional, not semantic:** layout changes re-label
  boxes; mitigate with window-anchored regions (stable coordinates), settle
  verification after clicks, and re-OCR when uncertain.
- **Games with stylized/bitmap fonts OCR poorly** (OpenRCT2 UI text is weak);
  OCR shines on normal toolkit text — menus, rows, dialogs, forms. Icon-only
  buttons rely on grid/box addressing.
- **Rendered cursors and hover effects** can alter captures; freshness
  metadata distinguishes frames.

### Surfaces and sequencing

Shared operations first (`region_ocr`, `region_grid`, cell-addressed
`region_click_at`), then CLI routes (`region ocr`, `region grid`, `--cell` on
`region click`) and MCP tools (`kde_region_ocr`, `kde_region_grid`,
`--cell` on `kde_region_click`) per the catalog discipline. Order: OCR, then
grid + cell click, then (conditionally) boxes. Docs follow the established
pattern: detection is advisory, verification is mandatory, grid is fallback.

## Explicitly excluded

- Accessibility element refs and OCR-derived controls *as actionable elements*:
  OCR output is advisory coordinates only; semantic element tools remain an
  exploration item per the roadmap's provider requirements.
- Icon recognition / template matching (knowing *which* icon is which).
- Pid-anchored and multi-window-spanning regions (Phase 1 deferrals).
- X11, persistent attach, KRDP exclusive-mode research, and the conceptual
  `--target REF` CLI redesign.

## Sequencing

Phases 1–5 are implemented. Phase 7 (region targets) follows the order above:
OCR first, grid + cell click second, boxes conditionally. Phase 6 is a separate
project. Each item follows
the contract discipline: define target semantics, preconditions, selector
freshness, output fields, bounds, and post-action verification before adding
CLI and MCP surfaces, implemented once in the shared operation layer.
