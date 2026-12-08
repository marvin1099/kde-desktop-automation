# Agent consistency: lessons and plan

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
emulator) showed what actually keeps an agent consistent. This doc records what
transfers, what does not, and the prioritized plan. It follows the safety
conventions in [`automation-roadmap.md`](automation-roadmap.md) and
[`interface.md`](interface.md).

## What the proven model does (observed)

- A semantic snapshot yields short-lived element refs; actions target refs, not
  raw coordinates.
- Actions **refuse stale refs structurally**: the error states that the frame
  no longer authorizes the ref and names the exact recovery step. The agent
  re-snapshots and proceeds — no over-correction, ever.
- Each action returns the resulting UI diff (`--settle`): act and observe are
  one round trip.
- Ground truth comes from the application itself (preference files over adb).
- Pixel verification is done with manual crop/zoom of screenshots.

## What transfers

| Lesson | kde-desktop mapping | Status |
| --- | --- | --- |
| Structural freshness | Window-anchored dynamic regions: every use re-reads the anchor window and fails closed with `stale_region`/`stale_target` | Plan P1 |
| Act + observe fusion | Optional bounded `settle` on pointer actions returning a fresh window diff and screenshot metadata | Plan P2 |
| Context-cheap visuals | Regions already crop; add bounded downscaling for embedded MCP screenshots | Plan P3 |
| Anchor-first guidance | Region creation from an existing window ID (one step); instructions put regions first and forbid blind coordinate nudging | Plan P4 |

## What does not transfer

- **Accessibility element refs.** The AT-SPI probe (see
  `automation-roadmap.md`) found no general control coverage; semantic element
  tools stay an exploration item with the safety requirements already written
  there. Not in this plan.
- **adb-style ground truth.** There is no generic equivalent for arbitrary
  Linux apps. Verification stays window-state-based (`window inspect`,
  `window active`) plus screenshots.
- **A selector mini-language.** Current app-id / title / window-id selectors
  are sufficient; refs would add a second idiom without new coverage.

## Plan

### P1 — Dynamic (window-anchored) regions

Today a region is a static rectangle on a named output. Add an anchored form:

- `region create --window WINDOW_ID` (MCP `anchor` argument): the region is
  defined **relative to the window's current frame** — default the full frame,
  optionally a sub-rectangle in window-local logical pixels.
- Every region use (`show`, `observe`, `click`, `drag`) re-inspects the anchor
  window and recomputes the desktop origin **before** acting. The window may
  have moved or resized since creation; local coordinates stay valid.
- Fail closed: if the window is gone, or optional `expected_app_id` /
  `expected_pid` preconditions mismatch, raise `stale_target` (not
  `stale_region`) with the instruction to re-list windows and rebind.
- `region rebind REGION_ID --window NEW_WINDOW_ID` reattaches a handle after an
  app restarts its window, keeping identity preconditions.
- This also covers desktop-shell surfaces: Plasma panels and the desktop icons
  surface are windows (`org.kde.plasmashell`), so "panel region" and "desktop
  icon region" are window-anchored regions over those windows — findable with
  the existing `window find --app-id org.kde.plasmashell`. Document recipes;
  no new shell-introspection machinery.
- Deliberately deferred: **pid-anchored regions** (one process, many windows —
  the roadmap already rejects PID-only identity) and **multi-window spanning
  regions** (ambiguous clamping across outputs). Cover the common case first;
  rebind plus preconditions handle restarts.

Safety: following is recompute-then-act within one call, never a background
tracker; nothing moves on its own. Regions remain convenience scopes, not
security boundaries.

### P2 — Post-action settle evidence

Add optional `settle_seconds` (bounded, 0–5, default 0 = unchanged behavior) to
the pointer actions where "did it land?" matters most: `input click-at`,
`input move`, `button up`, `region click`, `region drag`, `input drag`.
With a positive value the operation, after submission, waits the bounded time
and returns a compact verification block: active-window ID before/after,
pointer position, window-count/title diff, and (MCP) an embedded downscaled
screenshot with freshness metadata. This fuses act and verify the way
`--settle` does, and removes the largest source of over-correction: acting on
an assumption for one more round trip.

Keyboard actions are excluded for now: there is no readback that meaningfully
reflects key delivery beyond what receipts already state.

### P3 — Bounded screenshot downscaling

- Extend the native helper with a `--max-width` option (QImage smooth scaling)
  so no Python image dependency is introduced.
- MCP-embedded screenshots (`kde_screenshot`, `kde_region_observe`,
  `kde_desktop_observe`, `kde_screenshot_window`) gain `max_width`
  (default ≈1024 px); agents can request full resolution explicitly. CLI file
  output stays native-resolution by default.
- All mapping metadata (pixels-per-logical-pixel, region mapping) must reflect
  the effective resize so coordinate math stays exact; report original and
  effective dimensions.

### P4 — Guidance that changes agent behavior

- Reorder the MCP instructions: regions and anchoring first, raw global
  coordinates second; add an explicit rule: **never iterate blind coordinate
  nudges — re-anchor** (fresh `window inspect`, dynamic region) instead.
- Document the panel/desktop-icon recipes (plasmashell-anchored regions) and
  the press-move-release composition with `settle` in `usage.md`.
- Track adoption honestly: if agents still skip regions, the next lever is
  making `observe` return a ready `region suggestion` (window-anchored, one
  call to accept) rather than forcing it.

### Candidate: bounded region-change wait

The doc audit (2026-12-08) surfaced one more consistency primitive that needs
only reliable screenshot evidence: a bounded wait on a region's *content*
(`region wait REGION_ID --until-changed --timeout`), polling the capture's
`content_sha256`. It gives agents a typed readiness predicate — "wait until
this dialog actually changed" — that `window wait` cannot express, and pairs
naturally with P2's settle evidence. Bounds and last-observation-on-timeout
follow the existing wait-operation conventions; polled captures must reuse the
helper and respect downscaling so the cost stays low.

## Sequencing

P4 (docs/instructions) and P1 are the highest consistency value for the least
risk; P2 follows; P3 is independent and small. Each item follows the existing
contract discipline: define target semantics, preconditions, selector
freshness, output fields, bounds, and post-action verification before adding
CLI and MCP surfaces, implemented once in the shared operation layer.
