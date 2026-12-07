# Chain: Add and Upstream Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the user add any automation to the chain by hand, and (behind an off-by-default checkbox) include the selected automation's upstream automations.

**Architecture:** `chain.build_chain` gains extra downstream seeds (`include`) and a backward search from the root (`upstream`), and reports each member's `role` and the ancestor count. `async_get_chain`, the `event_simulator/chain` command and the store pass the two new inputs through. The panel adds an "Add automation" picker, Remove on added members, and an upstream checkbox in the Chain section, saved with scenarios. The sandbox engine is unchanged.

**Tech Stack:** Python (Home Assistant custom integration, pytest via `pytest-homeassistant-custom-component`), vanilla JS panel (`node --test`).

**Spec:** `docs/superpowers/specs/2026-12-07-chain-add-and-upstream-design.md`

## Global Constraints

- Root stays `automations[0]` in every chain response.
- No added automations and upstream off gives today's request (no `include`/`upstream` keys sent) and today's members, order and reasons; the response only gains `upstream_count` and `role`.
- `include` and `exclude` naming the same automation: exclude wins. The root is never excluded and never in `include`'s effect (it is already the root).
- Cap: `MAX_AUTOMATIONS` (25) over the whole order; `include` list max `MAX_EXCLUDED`.
- Order: root, then added automations (in `include` order) and everything downstream of root and added (breadth-first), then upstream members (nearest first).
- localStorage key for the checkbox: `event_simulator.chain_upstream` (value `"on"` / `"off"`, as `event_simulator.chain`).
- Copy: checkbox label `Include automations that feed this one (N)`; added member reason `added by you`; upstream reason `feeds <alias>: <link>`.
- Conventional Commits, scope `chain` / `panel` / `store` / `websocket`, body `Refs #53`. American English, no hard-wrapped prose in docs.
- Python tests: `.venv/bin/python -m pytest -q`; panel: `node --test tests/panel/*.test.mjs`.

## Review Focus

- An automation both upstream and downstream of the root (a loop A → root → A): it is a downstream member with role `downstream`, counted once, not in `upstream_count`. (Task 1 test.)
- Dropping an upstream member cuts its own ancestors that only it led to. (Task 1 test.)
- Adding an automation the user had dropped: it leaves `exclude` and joins `include`, otherwise exclude would win silently. (Task 4 test.)
- Picking a different root clears `include` (like `exclude`) but keeps the checkbox. (Task 4 test.)
- An edit that cuts the only link from an upstream member to the root keeps it in the chain via the live graph (ruling R22 in both directions). (Task 2 test.)

---

### Task 1: `build_chain` seeds, upstream search, roles

**Files:**
- Modify: `custom_components/event_simulator/chain.py` (`build_chain`, `build_chains`)
- Test: `tests/test_chain.py`

**Interfaces:**
- Produces: `class ChainResult(NamedTuple): members: list[str]; reasons: dict[str, list[dict]]; left_out: list[str]; roles: dict[str, str]; upstream_count: int`.
- `build_chain(root, nodes, exclude, cap=MAX_AUTOMATIONS, *, include: Collection[str] = (), upstream: bool = False) -> ChainResult`
- `build_chains(root, graphs, exclude, cap=MAX_AUTOMATIONS, *, include=(), upstream=False) -> ChainResult`
- Roles: `"root"`, `"added"` (in `include`, not excluded, in nodes, not root), `"downstream"`, `"upstream"`.
- Reasons: downstream/root unchanged. An added member: `[{"kind": "added"}]` followed by any links into it from other members. An upstream member: its links *out* into members, each the usual link dict plus `"read_by": <target member>` (`written_by` is the upstream member itself).
- `upstream_count`: number of ancestors of the root (transitive, over reversed links, never through `exclude`) not already downstream members, before the cap, computed whether or not `upstream` is on.
- `build_chains`: members/reasons union as today; `roles` from the first graph that has each member; `upstream_count` from the first graph that has the root.

- [ ] **Step 1: Update existing tests** to read the NamedTuple (`result = build_chain(...)`, `result.members`, or `members, reasons, left_out, *_ = ...`). Run `.venv/bin/python -m pytest tests/test_chain.py -q`: FAIL (no `ChainResult` yet) or still PASS if unpacking with `*_`; either is fine.

- [ ] **Step 2: Write failing tests** in `tests/test_chain.py`, using the existing `ABC_NODES` (A writes timer + boolean; B on timer.finished writes boolean; C reads boolean):
  - `test_build_chain_reports_roles_and_upstream_count`: `build_chain("automation.c", ABC_NODES, ())` → `members == ["automation.c"]`, `roles == {"automation.c": "root"}`, `upstream_count == 2`.
  - `test_build_chain_upstream_takes_in_ancestors_transitively`: with `upstream=True` from C → `members == ["automation.c", "automation.a", "automation.b"]` or the nearest-first order your BFS gives (A and B are both one hop from C: A writes the boolean, B writes it; assert set and that both roles are `"upstream"`); `reasons["automation.a"]` contains `{"kind": "reads", "entity_id": "input_boolean.evening_presence", "written_by": "automation.a", "read_by": "automation.c"}`.
  - `test_build_chain_upstream_two_hops`: nodes Z → A → root (Z writes `input_boolean.z` A reads; A writes `input_boolean.a` root reads); upstream from root → members `[root, A, Z]` in that order, `upstream_count == 2`.
  - `test_build_chain_upstream_respects_exclude`: same nodes, `exclude=("automation.a",)` → members `[root]`, `upstream_count == 0` (Z only led through A).
  - `test_build_chain_loop_member_is_downstream_not_upstream`: A → root → A loop: from root with `upstream=True`, A has role `"downstream"`, `upstream_count == 0`.
  - `test_build_chain_include_adds_seed_and_follows_its_downstream`: from C with `include=("automation.a",)` → A role `"added"`, `reasons["automation.a"][0] == {"kind": "added"}`, and B is a member (downstream of A) with role `"downstream"`; order `[C, A, B]`.
  - `test_build_chain_exclude_beats_include`: `include=("automation.a",), exclude=("automation.a",)` → A not a member.
  - `test_build_chain_cap_fills_upstream_last`: cap 2, root with one downstream D and one upstream U, `upstream=True` → members `[root, D]`, `left_out == [U]`.
  - `test_build_chains_upstream_count_from_first_graph`: two graphs, the root's ancestor only in the second → `upstream_count` from the first (0), and with `upstream=True` the second graph's ancestor still joins (union, ruling R22) with role `"upstream"`.

- [ ] **Step 3: Run** `pytest tests/test_chain.py -q`. Expected: the new tests FAIL.

- [ ] **Step 4: Implement.** Compute `links(source)` once per node; build an incoming map (target → [(source, reason)]). Downstream BFS queue starts `[root, *include']` where `include'` is `include` minus root, minus `exclude`, filtered to `nodes`, de-duplicated in given order; `seen = {root, *exclude, *include'}`. Then a backward BFS from the root over the incoming map, `seen` as above plus every downstream member, collecting ancestors nearest first; `upstream_count = len(ancestors)`; append them to `order` only when `upstream`. Cap and reasons as today, with the added/upstream reason rules above.

- [ ] **Step 5: Run** `pytest tests/test_chain.py -q`. Expected: PASS.

- [ ] **Step 6: Commit** `feat(chain): add automations by hand and search upstream of the root`.

### Task 2: chain request, response and store

**Files:**
- Modify: `custom_components/event_simulator/chain.py` (`async_get_chain`), `custom_components/event_simulator/websocket.py` (`ws_chain` schema and call), `custom_components/event_simulator/store.py` (`_CHAIN`, module docstring)
- Test: `tests/test_chain.py` (async tests), `tests/test_websocket_chain.py`, `tests/test_store.py`

**Interfaces:**
- Consumes: Task 1's `build_chains(..., include=, upstream=)` and `ChainResult`.
- Produces: `async_get_chain(hass, root, start, end, configs=None, exclude=(), include=(), upstream=False)`; response adds top-level `"upstream_count": int` and per automation `"role": str`. An `include` entry with no live or edited automation raises `SimulatorError("not_found", f"No automation {entity_id}")`.
- Websocket `event_simulator/chain`: `vol.Optional("include", default=list): vol.All([cv.entity_id], vol.Length(max=MAX_EXCLUDED))`, `vol.Optional("upstream", default=False): cv.boolean`.
- Store `_CHAIN`: `vol.Optional("included"): vol.All([cv.entity_id], vol.Length(max=MAX_EXCLUDED))`, `vol.Optional("upstream"): cv.boolean`.

- [ ] **Step 1: Write failing tests:**
  - `tests/test_chain.py::test_async_get_chain_includes_and_reports_roles`: with the existing live ABC fixture, root C, `include=["automation.a"]` → automations' `role`s `["root", "added", "downstream"]`, simulated helpers include the timer A writes.
  - `tests/test_chain.py::test_async_get_chain_upstream`: root C, `upstream=True` → A and B present with role `"upstream"`, `upstream_count == 2`; without `upstream`, members `[C]`, `upstream_count == 2`, and no `include`/`upstream` effect on other fields.
  - `tests/test_chain.py::test_async_get_chain_upstream_survives_an_edit_that_cuts_the_link`: root C, `upstream=True`, `configs={"automation.a": <A without the boolean write>}` → A still a member (live graph), role `"upstream"`.
  - `tests/test_chain.py::test_async_get_chain_include_unknown_is_not_found`.
  - `tests/test_websocket_chain.py::test_chain_command_includes_and_upstream`: the command passes `include` and `upstream` through (members and `upstream_count` in the result).
  - `tests/test_store.py::test_scenario_chain_keeps_included_and_upstream`: a scenario with `chain: {"excluded": [], "included": ["automation.a"], "upstream": True}` round-trips; a non-entity id in `included` is refused.

- [ ] **Step 2: Run** those tests. Expected: FAIL.

- [ ] **Step 3: Implement** the pass-through; validate `include` against `used` before building; add `role` from `ChainResult.roles` and `upstream_count` to the response; extend `ws_chain`'s docstring and `async_get_chain`'s docstring by one sentence each.

- [ ] **Step 4: Run** the full Python suite. Expected: PASS (count = previous + new).

- [ ] **Step 5: Commit** `feat(chain): take added automations and upstream in the chain command`.

### Task 3: panel pure helpers

**Files:**
- Modify: `custom_components/event_simulator/panel/event-simulator-panel.js` (`chainMessage`, `reasonText`, `chainFromScenario`, the scenario builder's `savedChain`, new `UPSTREAM_KEY`/`readUpstreamPref`, new `addOptions`)
- Test: `tests/panel/chain.test.mjs`, `tests/panel/scenarios.test.mjs`

**Interfaces:**
- `chainMessage(entityId, start, end, { configs = {}, exclude = [], include = [], upstream = false } = {})`: adds `include` only when non-empty, `upstream: true` only when true.
- `export const UPSTREAM_KEY = "event_simulator.chain_upstream"`; `readUpstreamPref(storage = globalThis.localStorage) -> boolean` (true only for `"on"`); writing reuses `writeAutoRunPref(on, storage, UPSTREAM_KEY)`.
- `reasonText(reason, chain)`: `{kind: "added"}` → `"added by you"`; a reason with `read_by` → `` `feeds ${aliasOf(read_by)}: ${link}` `` where link is `writes ${entity_id}` (reads), `fires ${event_type} events` (event), `runs ${entity_id}, whose ${event_type} it listens for` (timer_event), `turns it on or off, or triggers it` (calls).
- `addOptions(automations, chain, exclude) -> [{entity_id, alias}]`: every automation in `automations` (the panel's `[{entity_id, alias}]` list) not a chain member, sorted by alias then entity id; dropped ones (in `exclude`) are included (adding one un-drops it).
- `chainFromScenario(scenario) -> {excluded, included, upstream, configs}` (`included` strings only, default `[]`; `upstream` `true` only when the saved value is `true`).
- Scenario builder: `savedChain` gains `included` when non-empty and `upstream: true` when on (input `chain.included`, `chain.upstream`).

- [ ] **Step 1: Write failing tests** for each function above in `tests/panel/chain.test.mjs` (message shape with and without the new keys; reason text for `added`, each `read_by` kind, alias fallback to entity id; `addOptions` excludes members, keeps dropped, sorts) and `tests/panel/scenarios.test.mjs` (`chainFromScenario` defaults and parsing; builder output with `included`/`upstream` and without).
- [ ] **Step 2: Run** `node --test tests/panel/*.test.mjs`. Expected: new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the panel suite. Expected: PASS.
- [ ] **Step 5: Commit** `feat(panel): add the chain's add and upstream helpers`.

### Task 4: panel Chain section controls

**Files:**
- Modify: `custom_components/event_simulator/panel/event-simulator-panel.js` (component: state init near `this._chainExclude`, `_fetchChain`, `_chainHtml`, action dispatch near `chain-drop`, root reset near line 4423, save near line 5858, load near line 6034, the result-cache key parts near line 5876, CSS)
- Test: `tests/panel/component.test.mjs`

**Interfaces:**
- Consumes: Task 3's helpers; the response's `role` and `upstream_count`.
- State: `this._chainInclude = []`, `this._chainUpstream = readUpstreamPref()`.
- Controls (only with Chain on, inside the Chain `<details>`): `<label class="chain-upstream"><input type="checkbox" id="chain-upstream"> Include automations that feed this one (N)</label>` (N = `upstream_count`; disabled when N is 0 and it is off); `<select id="chain-add">` with a first `Add automation…` option and `addOptions(...)`; members with role `added` get `<button data-action="chain-remove">Remove</button>` instead of Drop; a small chip `added` / `upstream` beside the alias.
- Behavior: checkbox change → set `_chainUpstream`, write the pref, re-request the chain (same path as Drop). Add → remove from `_chainExclude` if there, append to `_chainInclude`, re-request, reset the select. Remove → drop from `_chainInclude` (and from `_memberEdits`), re-request. Selecting a different root clears `_chainInclude`. Save stores `included`/`upstream`; load sets `_chainInclude` from `included` (minus the root) and `_chainUpstream` from `upstream`. Both go into the result-cache key.

- [ ] **Step 1: Write failing harness tests** in `tests/panel/component.test.mjs`:
  - the chain request carries `include` and `upstream: true` after Add and checking the box, and neither key with both unused;
  - Add of a dropped automation removes it from `exclude` in the next request;
  - Remove on an added member drops it from `include`;
  - selecting another automation clears `include` but the checkbox stays checked;
  - the checkbox label shows `upstream_count` and is disabled at 0 when off;
  - a saved scenario with `chain: {excluded: [], included: ["automation.a"], upstream: true}` loads with both applied to the next request;
  - with Chain off, neither control renders.
- [ ] **Step 2: Run** the panel suite. Expected: new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the panel suite and `node --check custom_components/event_simulator/panel/event-simulator-panel.js`. Expected: PASS.
- [ ] **Step 5: Update README** "Chains of automations": a paragraph on Add automation / Remove and the upstream checkbox (off by default, remembered, saved with scenarios; feeders of feeders; downstream first under the 25 cap). One line per paragraph.
- [ ] **Step 6: Commit** `feat(panel): add automations to the chain and include upstream ones`.

### Task 5 (controller): browser check and reinstall

- [ ] Smoke harness (`scratchpad/ha-smoke`): pick C in an A/B/C setup; check the box → A and B appear as upstream; Add an unrelated automation → appears as added, Remove works; save and reload the scenario.
- [ ] Reinstall on the live HA per project memory `live-install.md`; confirm the config entry loads with no log errors.
- [ ] Update `docs/issue-1-reply.md` (Chain switch sentence; upstream/add replace the "not added by hand" deferral) and the spec status line; comment on #53.
