# Chain Toggle, Editor Member Picker, Row Groups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make chain mode an opt-in "Chain" switch (off by default, with a quiet hint), add a member picker to the config editor, and visually group the replay timeline into automations and entities.

**Architecture:** Panel-only change in `custom_components/event_simulator/panel/event-simulator-panel.js`: pure helpers in the first half (node-tested), component wiring in the second half. With Chain off the component replays a lone chain (`loneChain`) exactly as a plain single-automation replay; the chain request still runs (no edits, no exclusions) only to compute the hint.

**Tech Stack:** Vanilla JS web component, `node --test`.

**Spec:** `docs/superpowers/specs/2026-12-07-chain-toggle-and-row-groups-design.md` (builds on `2026-12-06-interacting-automations-design.md`).

**Tracking:** Forgejo me/hass-event-simulator#53 (`Refs #53` in commit bodies).

## Global Constraints

- Chain switch: label "Chain", next to the Auto-run checkbox, off by default, localStorage key `event_simulator.chain`; a loaded saved scenario with a stored `chain` field turns it on.
- Chain off = single-automation replay: no chain section, no simulated helpers, no member tracks, the replay scenario is `buildScenario`'s single-`automation` one; before/after on config edits and the accuracy line stay.
- Chain request while off: only on automation selection and window change, never on edits, with no `configs`/`exclude`.
- Chain on = today's behavior, unchanged.
- Match the existing UI: HA CSS variables, readable in light and dark; escape every HA/user string with the file's `esc`; American English copy.
- Suggest mode unchanged.
- Verify with `node --test tests/panel/*.test.mjs` and `node --check custom_components/event_simulator/panel/event-simulator-panel.js`.

## Review Focus

1. Turning Chain off while members are edited or dropped: the replay must become the plain single-automation one at once (no leftover member tracks, no `automations` scenario), and turning it back on restores the edits and drops. Pinned in Task 2.
2. Toggling Chain while a replay is in flight: the in-flight result for the other mode must not land (superseded like any input change). Pinned in Task 2.
3. A saved scenario without `chain` loaded while Chain is on: it keeps Chain on (the switch is a preference; only a stored `chain` forces it on). Pinned in Task 2.
4. The hint never shows for a chain of one with no simulated helpers, and never in Suggest mode. Pinned in Task 1.
5. The editor picker lists only current (not dropped) members; picking the root returns the editor to the root. Pinned in Task 3.

---

### Task 1: Pure helpers

**Files:** Modify the pure half of the panel file; Test: `tests/panel/chain.test.mjs`

**Interfaces — Produces:**
- `CHAIN_MODE_KEY = "event_simulator.chain"`; reading/writing reuse `readAutoRunPref(storage, key)` / `writeAutoRunPref(on, storage, key)` — but the chain default is **off**: add `readChainPref(storage = globalThis.localStorage)` returning `false` when unset (check how `readAutoRunPref` treats unset and do not change it).
- `chainHint(chain)` → `string | null`: null for a missing chain, or one with `automations.length <= 1` and no `simulated`. Else `"Sets off N more automation(s). Turn on Chain to replay them together."` (N = members − 1, "automation"/"automations" by count) when N ≥ 1, else `"Writes helpers other automations may react to. Turn on Chain to simulate them."`.
- `memberOptions(chain, memberEdits, cfgFor)` → `[{entity_id, alias, edited: bool, selected: bool}]` in chain order; `selected` is the member in the editor (`cfgFor`, or the root when `cfgFor` is null); `edited` from `memberEdits` (a Map keyed by entity id; the root's edit state is passed in by the caller as its own key).

- [ ] **Step 1:** Tests: `readChainPref` false when unset, true after `writeAutoRunPref(true, storage, CHAIN_MODE_KEY)`; `chainHint` null for null / lone chain, the two sentences with singular and plural; `memberOptions` order, `selected` root when `cfgFor` null, `edited` flags.
- [ ] **Step 2:** `node --test tests/panel/chain.test.mjs` → FAIL (missing exports).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Full panel suite + `node --check` → PASS.
- [ ] **Step 5:** Commit `feat(panel): add the chain switch's preference and hint helpers`.

### Task 2: Chain switch in the component

**Files:** Modify the component half; Test: any new pure helper in `tests/panel/chain.test.mjs` (component wiring is verified in the browser).

**Interfaces — Consumes:** Task 1 helpers; existing `_chainRoot()`, `_replayChain()`, `_interactingChain()`, `_scheduleChain()`, `_fetchChain(seq)`, `_syncChainTracks`, `_chainHtml()`, `chainFromScenario`, the Auto-run checkbox (`id="auto-run"`) and its handler (`_autoRun`, `writeAutoRunPref`).

Behavior:
- `this._chainOn = readChainPref()`; a "Chain" checkbox (`id="chain-mode"`) beside Auto-run, with a short title tooltip ("Replay the automations this one sets off together, with their helpers simulated").
- Off: `_replayChain()` returns the lone chain; `_chainHtml()` renders only the hint (`chainHint` of the last fetched chain) under the automation picker; `_syncChainTracks` adds no member/helper tracks (and removes ones it added, as dropping does); the chain request is sent without `configs`/`exclude` and only on automation selection or window change. Member edits and exclusions stay in memory, unused; a small note in the config card says other members' edits are kept but not replayed while Chain is off (only when such edits exist).
- Toggling: write the preference, re-request the chain (with edits when turning on), resync tracks, and mark both replays stale so an in-flight result of the other mode is dropped (use the existing stale/supersede path).
- Loading a saved scenario whose record has a `chain` field turns the switch on (and stores the preference); one without leaves the switch as it is.
- Saving while off stores no `chain` field.
- README: one line in the chains section saying chains are behind the Chain switch, off by default.

- [ ] **Step 1:** Implement, then verify by reasoning plus `node --check` and the panel suite (+ any pure helper you extract, with tests).
- [ ] **Step 2:** Commit `feat(panel): put chain replays behind a Chain switch, off by default`.

### Task 3: Editor member picker

**Files:** Modify the component half (config card, around `cfg-title` / `cfg-member`) and CSS.

**Interfaces — Consumes:** Task 1 `memberOptions`; existing `_editMember(entityId)` (already scrolls the editor into view), `_cfgFor`, `_memberEdits`, `_chainExclude`.

Behavior: with Chain on and more than one current member, the config card header shows "Editing:" plus a `<select id="cfg-member-pick">` of `memberOptions` (alias, "• edited" suffix for edited ones); changing it calls `_editMember`. Hidden with Chain off or a lone chain. The chain list's Edit buttons keep working.

- [ ] **Step 1:** Implement; `node --check` + panel suite.
- [ ] **Step 2:** Commit `feat(panel): pick the chain member to edit in the config editor`.

### Task 4: Automation and entity groups in the timeline

**Files:** Modify `_renderTimeline`, `_resultsRow`, `_resultsRows` and CSS.

Behavior: in Replay mode, a small group header row "Automations" before the accuracy line and run rows, and "Entities" before the first lane/helper/calendar/track row (only when there are any). Run rows get a class (e.g. `row automation`) with a light tinted background (`color-mix` of `--primary-color` with the card background, or `--secondary-background-color` with a primary-colored left border; readable in light and dark) and an inline automation icon before the name (inline SVG of mdi:robot, `currentColor`, ~14 px). Suggest mode unchanged. Hit-testing of rows must not shift (headers are not `data-row`).

- [ ] **Step 1:** Implement; `node --check` + panel suite.
- [ ] **Step 2:** Commit `feat(panel): group the timeline into automations and entities`.

### Task 5: Reinstall and browser check

Controller task (no repo code): run the smoke harness (`scratchpad/ha-smoke`) to screenshot Chain off (hint shown, single row), Chain on (chain, picker, groups), and toggling; then reinstall on the live HA per the project memory `live-install.md` and confirm the config entry loads.
