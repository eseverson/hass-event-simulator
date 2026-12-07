# Interacting automations — design

**Status: implemented on 2026-12-07, branch `feat/interacting-automations`** (Forgejo #53). The design below is as decided; where the build differs, see [Deviations during the build](#deviations-during-the-build).

Decisions made with the user on 2026-12-06, prompted by GitHub issue #1 ("replay multiple interacting automations, with helpers and timers simulated", from an outside user). The issue proposes a hand-picked set of automations and a per-scenario list of domains to execute; the user chose a redesign from first principles instead, recorded here. Layout A (the comparison lives in the main view) and approach 1 (helpers rebuilt from live state) were chosen by the user.

## Why

Real setups spread one behavior across several automations that talk through helpers: A turns on `input_boolean.evening_presence` and starts `timer.hall_occupancy`; B turns the boolean off when the timer finishes; C turns the lights off when the boolean goes off. Today the sandbox records every service call and executes none (design spec non-goal: "applying action side effects to state, or several automations interacting"), so a change to A's timer can never reach B or C. The recorded states of the timer and boolean were produced by the *old* A, so replaying them answers the wrong question.

The question the user actually has is: **"if I change this automation, what changes downstream?"** Everything below serves that question.

## How it works today (verified on HA 2026.2.3)

- **Contexts link a state to the automation run that wrote it.** `AutomationEntity.async_trigger` creates `trigger_context = Context(parent_id=<trigger's context id>)`; the run's service calls carry it, so a helper's state written by that call is stored with `context_id = trigger_context.id`. `automation_triggered` is fired with the same context from `started_action`, i.e. only when the actions actually start (not for `failed_conditions`, and not for a run the script mode drops). The recorder stores `context_id_bin`, `context_user_id_bin` and `context_parent_id_bin` on both `states` and `events`. Core's logbook resolves "which automation did this" by exactly this join (`logbook/processor.py`, `ContextAugmenter`).
- **Timers lose the link when they finish.** `Timer._async_finished` writes `idle` and fires `timer.finished` with no context argument; by then the entity's context from the `timer.start` call is stale, so both get a fresh context, credited to nobody. `active` (from `timer.start`) is credited to the starting automation.
- **Timer restore resumes a running timer.** With `restore: true`, `Timer.async_added_to_hass` reads the last state; `active` with `finishes_at` in the future resumes with the remaining time, past it finishes immediately; `paused` restores `remaining`. The other helpers (`input_*`, `counter`) restore their last state when no `initial` is configured.
- **Helper settings are on their state.** `input_number` (`min`, `max`, `step`, `mode`, unit), `input_select` (`options`), `input_text` (`min`, `max`, `pattern`, `mode`), `input_datetime` (`has_date`, `has_time`), `counter` (`initial`, `step`, `minimum`, `maximum`), `timer` (`duration`, `restore`) all expose their config as state attributes; several are kept out of the recorder (`_unrecorded_attributes`), which `history._unrecorded_attributes` already fills in from the live state.
- **The sandbox already has the pieces:** `scenario.automations` (up to `MAX_AUTOMATIONS` = 25, today deliberately independent, for Suggest), config-entry helpers with their window-start state written into `.storage/core.restore_state` (`_write_own_last_state`) and their states reported in `helper_states`, `RecordingServiceRegistry` intercepting every call, `MAX_RUNS_PER_INSTANT` per automation plus the wall-clock watchdog against loops, and the helper domains already listed as instant (`_INSTANT_DOMAINS`), so executing their real handlers does not change run timing.
- **The live side already queries recorder tables read-only**, logbook-style (`history._query_bus_events`), with a why-comment citing core's precedent.

## Goals

1. **Pick one automation; the tool finds the rest.** The panel's selected automation is the root. The chain is computed downstream from it and shown, with the reason each automation is in it. The user can drop automations from the chain.
2. **The tool decides what is simulated.** A helper entity is simulated when an automation in the chain writes it. The chain's automation entities are simulated too (an `automation.turn_off` from one chain member to another executes). Everything else replays from the recorder, as today.
3. **Recorded history of a simulated entity is dropped only where the sandbox recreates it.** Dropped: changes credited to a chain automation's run that the sandbox starts itself (started inside the window by its own trigger, or by an `automation.trigger` call from another such run), and a simulated timer's own finish (`active` → `idle` credited to nobody). Everything else is kept as an input: changes by a person, by automations outside the chain, by integrations that call with no user (HomeKit), by a chain automation's runs the sandbox does not start (its "Run actions" button or an `automation.trigger` from outside the chain, recognizable by an `automation_triggered` without `source`; runs started before the window), and by chain automations the sandbox refuses (the panel drops a refused automation from the chain and re-requests it, with a notice, so its writes come back as inputs). Recorded bus events the sandbox now fires itself are dropped by the same rule: `timer.*` events of simulated timers, and events fired by chain runs the sandbox starts (otherwise B's `timer.finished` trigger would fire on both the recorded and the simulated finish).
4. **Before and after.** With the automation configs as they are live (baseline) and as edited (after), on the same timeline. The panel shows what changed: runs added or lost, outcomes that changed, service calls that changed, simulated helper tracks that diverged. With no config edit, only the baseline runs, as today.
5. **Accuracy check.** When the timeline is unedited, the baseline is compared with what happened live: each chain automation's recorded `automation_triggered` events against its baseline runs whose actions started, and each simulated helper's recorded track against its simulated one. A mismatch is shown prominently, and the comparison is marked as resting on an inaccurate baseline.
6. **Stale device states are flagged.** A non-simulated entity whose recorded states were (partly) written by chain automations (a light C turns off) is marked stale when the after replay's calls to it differ from the baseline's, and a chain automation reads it: its recorded history reflects the old behavior.
7. **A chain of one simulates its own helpers.** The root's own helpers are simulated even when no other automation is in the chain (user decision): a cooldown timer, an "already notified" boolean or a counter the automation writes and checks on its next run, and a helper it writes that nothing reads. Their recorded history came from the old config, so an edit to the cooldown has to show up in later runs. The panel then sends an `interacting` scenario with `automations: [root]`. This deliberately changes what the panel shows for such automations even without edits; the accuracy check says when the simulation disagrees with what happened. An automation that writes no helper, fires no event and calls no automation gets exactly today's single-automation replay, plus the accuracy check and before/after on config edits.

## Non-goals

- Scripts. A chain that continues through `script.*` (the script's run would write a helper or trigger an automation) is not followed: the call is recorded as today, and a `chain_through_script` warning names the script and the automation calling it. (Next phase.)
- A device model (`light.turn_on` → `on`). Device calls stay recorded only. (Maybe later, opt-in.)
- Upstream chains: automations that feed the root are not added; what they wrote replays from the recorder.
- Adding automations to the chain by hand; per-scenario overrides of what is simulated.
- Editing a helper's config in the panel (a timer's duration). The live config is used.
- Suggest mode: unchanged, its multi-automation validation stays independent.

## Anti-goals (a failure even if it works)

- **No change to existing replays.** A scenario without the new keys replays exactly as today; Suggest's `automations` validation stays independent. (The panel sending the new keys for automations that write helpers is the intended change of goal 7, not a breach of this.)
- **No imitation of helper behavior.** Helpers are HA's own integrations running in the sandbox; the engine never writes a simulated helper's state itself.
- **No reading HA's internal storage files** for helper config (`.storage/input_*`); the config comes from public state.
- **No silent comparison on an inaccurate baseline.** If the accuracy check fails, the comparison says so.
- **No code that alters behavior in the live process** (standing rule from the device-trigger design). The live side only reads.

## Approaches considered

1. **Helpers rebuilt from live state (chosen).** The sandbox sets up `input_*`, `timer` and `counter` from YAML config built from each helper's live state attributes; window-start state through restore data. Works for YAML and UI helpers alike, public data only.
2. **Helpers copied from storage.** Copy `.storage/input_boolean` etc. into the sandbox. Exact config, but misses YAML-defined helpers and reads internal files a HACS review would question. Rejected by the user.
3. **Helpers imitated by the engine.** Write `on` for `turn_on`, schedule timer finishes in our own code. Reimplements HA, drifts from it; what the issue author argued against. Dropped.

Also rejected: running baseline and after in one child (HA cannot cleanly boot twice in one process: singletons, context vars), and a separate "chain mode" in the panel (the user chose layout A: one view, where a chain of one is today's behavior).

## Design

### 1. Live side: attribution (`history.py`)

`async_get_timeline(..., origins=True)` adds `origin` to every event and initial state: `{"kind": "user", "user_id"}`, `{"kind": "automation", "entity_id", "run_started", "own_trigger", "called_by"}`, or `{"kind": "none"}`. Computed in the recorder executor by read-only queries: the requested entities' state rows in the window (`states_meta`, `last_updated_ts`, `context_id_bin`, `context_user_id_bin`), then the `automation_triggered` events whose `context_id_bin` is one of those context ids (by id, not by time, so a run started before the window is found; `context_id_bin` is indexed). A state row whose context matches an `automation_triggered` is credited to that automation, with the run's start (`run_started`), whether its own trigger started it (`own_trigger`: the event data has `source`), and, for a run started by `automation.trigger`, the automation whose run made that call when its context parent is one (`called_by`); otherwise `context_user_id_bin` makes it `user`; otherwise `none`. Rows are matched to timeline events by `(entity_id, last_updated)`. The panel applies goal 3's rule from these fields and the chain. The queries follow `_query_bus_events`'s pattern and carry the same kind of why-comment citing the logbook (HACS review: a deliberate internal API use).

The `history` and `bus_events` websocket commands take `origins: true` and pass it through; recorded bus events get the same `origin`, from their own context.

### 2. Live side: the chain (`chain.py`, new)

`async_get_chain(hass, root, start, end, configs=None, exclude=())` returns:

```json
{
  "automations": [{"entity_id", "alias", "config", "edited": false, "reasons": [{"kind": "reads", "entity_id": "input_boolean.evening_presence", "written_by": "automation.a"}], "reads": ["input_boolean.evening_presence"], "fires": ["hall_clear"], "calls": ["automation.c"]}],
  "simulated": [{"entity_id", "domain", "config", "written_by": ["automation.a"]}],
  "driven": [{"entity_id", "written_by": ["automation.c"]}],
  "live_runs": {"automation.a": ["2026-12-05T18:02:11+00:00", "..."]},
  "recorded": true,
  "warnings": [{"code", "message"}]
}
```

- **Links are only through what the sandbox simulates:** helper entities, event types, and automation calls. A device entity an automation writes (`light.hall`) never links two automations; it can only become stale (goal 6). This keeps chains small and every link real: nothing passes through a device in the sandbox.
- **Writes** of an automation, counting only its own calls (the sandbox records `script.*` and `scene.*` calls and runs neither, so a helper written only through a script or scene is not simulated: it replays from the recorder, and the `chain_through_script` warning names it): (a) static: helper entity ids in its own service-call targets (`target.entity_id`, `data.entity_id`, `entity_id` keys of actions; `area_id`/`device_id`/`label_id` targets resolved through the registries), the event types its `event:` actions fire, and the automation entities its `automation.*` calls target; (b) observed, only where (a) cannot see: for a helper-domain call with a templated target, the helpers of that domain whose recorded changes in the window are credited to it. A `templated_target` warning names each templated target. Observed writes are never taken from other domains (template and group entities copy the context of the change that updated them, so they would look written by the automation).
- **Reads** of an automation: entities referenced by its triggers, conditions (including conditions inside actions: `if`, `choose`, `wait_template`, `wait_for_trigger`), and templates, using the extraction `async_get_automation` already does for tracks, but without action targets.
- **Edges:** A → B when A writes an entity B reads, A fires an event type B has an event trigger on (matching `event_data` when given), A writes a timer and B has an event trigger on `timer.finished`/`timer.started`/... for that timer (`event_data.entity_id`, or none given), or A calls `automation.trigger`/`turn_on`/`turn_off`/`toggle` on B.
- **Chain:** breadth-first from the root over edges, skipping `exclude`, capped at `MAX_AUTOMATIONS` (`chain_truncated` warning naming what was left out, farthest first).
- **Simulated:** entities in the helper domains (`input_boolean`, `input_number`, `input_select`, `input_text`, `input_datetime`, `input_button`, `counter`, `timer`) written by any chain automation. Each carries `config`, its YAML config rebuilt from the live state's attributes (name, and the domain's settings listed above; never `initial`, so it restores; `restore: true` for timers and counters). A helper whose window-start recorded attributes differ from the live config on a setting (a timer's `duration` changed since) gets a `helper_config_changed` warning: the live config is used.
- **Driven:** non-simulated entities with recorded changes credited to chain automations (candidates for stale, goal 6).
- **Live runs:** each chain automation's `automation_triggered` times in the window (for the accuracy check), only of the runs a replay starts too (R25).
- **Fires and calls** (R23): each automation's own `event:` types and the automations its `automation.*` / `homeassistant.turn_*` calls act on, in either config.
- **Recorded** (R26): whether the recorder still has states from the window start on.
- `configs` (`{entity_id: config}`) are the panel's edited configs: they replace the live config for the static reads and writes, so an edit that makes A write a new helper brings that helper (and its readers) in; the live configs' chain is kept as well (R22). Recorder attribution is always of the live automations.

New websocket command `event_simulator/chain` `{entity_id, start, end, configs?, exclude?}` (admin, same window caps as `history`).

### 3. Scenario and engine

New scenario keys, only valid together with `automations`:

- `interacting: true`: chain automations affect each other.
- `simulated: [{entity_id, domain, config}]`: helpers to set up for real.

Engine changes under `interacting`:

- **Helper setup.** Before the automations, each simulated domain is set up with `async_setup_component(domain, {domain: {object_id: config, ...}})`. Each simulated entity's recorded window-start state is taken out of `initial_states` and written as its restored last state (extending `_write_own_last_state`), so it starts as it was, a running timer included. Its states are reported in `helper_states` (extending `_settle_helpers`'s tracking).
- **Execution.** `RecordingServiceRegistry.async_call` still records every call (each recorded call gains `"executed": true|false`), and then executes it with the stock registry when its domain is a simulated domain or `automation`. HA's own handlers act only on entities that exist in the sandbox (the simulated helpers, the chain's automations); a call that resolves to none there is executed as a no-op, as live HA ignores missing targets, and HA's log warning surfaces as usual. Blocking timing is unchanged (these domains are already instant). The `self_service_call` warning is not given for executed calls.
- **Kept inputs on simulated entities.** The panel sends only the kept recorded changes of simulated entities (goal 3), as `simulated_inputs: [{at, entity_id, state, attributes, user_id?}]` rather than in `events` (the packed `events` format would drop the user; a simulated entity in `events` is an `invalid_scenario`). The engine applies each as the service call a dashboard would make, with a `Context(user_id=...)` when the origin had one: `input_boolean` on/off → `turn_on`/`turn_off`; `input_number`/`input_text`/`counter` → `set_value`; `input_select` → `select_option`; `input_datetime` → `set_datetime`; `input_button` → `press`; `timer` `active` → `start` with `duration` = `finishes_at` − `at`, `paused` → `pause`, `idle` → `cancel`. A change that maps to no call (an unknown state) is skipped with a `simulated_input_skipped` warning. The chain's own automation entities keep today's `_play_own` handling for their kept on/off.
- **Scripts.** `script.*` calls stay recorded only; a `chain_through_script` warning per script.
- **Loops.** No new mechanism: a ping-pong between chain automations starts runs at one instant in each, and `MAX_RUNS_PER_INSTANT` (per automation) and the watchdog end it as today.

A scenario without `interacting` replays exactly as today. `interacting` without `automations`, or `simulated` without `interacting`, is an `invalid_scenario`.

### 4. Two replays

`event_simulator/simulate/subscribe` gains `role` (`"baseline"` / `"after"`, default as today); a newer replay supersedes only the one in flight with the same role on that connection. The panel runs:

- **baseline**: live configs, on the current (possibly edited) timeline. Re-run when the timeline, window or chain changes.
- **after**: edited configs, same timeline. Run only when some chain automation's config is edited, and on each such edit (auto-run, as today).

Both draw on the existing two replay slots.

### 5. Panel (layout A)

- **Chain.** After the root and window are picked, the panel calls `chain` and shows the chain under the automation picker: each automation with its alias and why it is in ("reads `input_boolean.evening_presence`, which A writes"), a control to drop it (re-requests the chain with `exclude`), and an edit control opening the existing YAML editor for that automation. Edits re-request the chain with `configs` (debounced like auto-run). Warnings from the chain show with the other notices.
- **Tracks.** Tracks load for the union of the chain automations' reads plus the simulated entities, with `origins: true`. Each track is marked *replayed*, *simulated* or *stale*. A simulated track draws the simulated state (baseline; after when there is one, with baseline as a ghost) and the recorded history as a faint ghost, with the dropped changes distinguishable from the kept inputs. Kept inputs stay editable like any change.
- **Results.** One results row per chain automation, labeled with its alias. With an after replay, each row splits into before and after lanes; runs that only one side has, and runs whose outcome or service calls differ, are marked. A run pairs across the two sides when automation, trigger index and start time (within 1 s: time-trigger jitter is seeded but its draws can shift after an edit) agree; anything else is added or lost. Selecting a run shows its details as today, with the other side's paired run when there is one.
- **Accuracy.** A summary line above the results when the timeline is unedited: "Baseline matches what happened: 14 of 14 runs" or "Baseline differs: B fired 3× live, 2× in the replay", expandable to the list of unmatched live runs and replayed runs (pairing within 5 s) and the helper tracks that diverge. With an edited timeline: "Accuracy check off: the timeline is edited".
- **Stale.** A driven entity becomes *stale* when the after replay's recorded calls targeting it differ from the baseline's and a chain automation reads it; the track carries a note saying its recorded history came from the automations being changed.
- Pure functions (chain pruning state, run pairing, diffing, accuracy matching, stale detection, input filtering by origin) live in the panel's pure half with `node --test` coverage, as the existing ones do.

### 6. Saved scenarios

A saved scenario keeps the root, the excluded automations and each edited chain config (today it keeps one config), as an optional `chain` field stored only when the chain has more than the root or an exclusion, following the store's pattern for optional fields (`labels`, `helpers`, `lane_shifts`): no version bump, and a scenario without it loads as a chain of one with its one config. (Planning-time call: the store's established pattern beats a migration.)

## Constraints

- Minimum HA stays 2026.2.3 (`hacs.json`); recorder schema reads must work on it and on current releases, failing as a `recorder_failed` SimulatorError, not a traceback, as today.
- Internal API uses (recorder tables, `automation_triggered` data) carry why-comments citing core precedent, for HACS review.
- Existing limits apply: `MAX_ENTITIES` per history request (the chain's tracks count against it; past it a `too_many_entities` error names the chain), `MAX_AUTOMATIONS`, window caps, two replay slots, 300 s per replay.
- Every new websocket command is admin-only.

## Left to the builder

- The exact recorder query shape and how rows are matched to timeline events at equal timestamps.
- Static extraction details for writes (which action keys carry targets beyond the common ones; `homeassistant.turn_on`/`turn_off`/`toggle` targeting helpers count as writes of those helpers; in the engine such a call executes when it targets a simulated entity, and the per-domain calls its handler makes go through the same execute-or-record rule, marked as nested so the result does not count them twice).
- Visual details of the before/after lanes, track badges, ghosts and the accuracy summary, within the existing panel style.
- Order of the build, as long as each step leaves today's behavior intact.

## Deviations during the build

Rulings that changed or refined what this spec says (numbers from the build ledger).

- R5: a timer that was active at the window start but whose `finishes_at` is already past goes idle at the start, and no chain automation reacts to that finish (live HA misses it the same way after a restart).
- R6: `homeassistant.turn_on/turn_off/toggle` executes when its targets include a simulated helper or a chain automation entity.
- R7: calls execute only for domains this scenario simulates, not for every helper domain.
- R8, R9: an automation stopped for `runaway_loop` stays off: an executed `automation.turn_on`, `toggle` or `trigger` from another chain member is recorded but not executed for it.
- R10: the sandbox writes a user per kept-input `user_id` into its own temporary auth store, so a kept input's context shows the person.
- R11: kept inputs a helper refuses (`vol.Invalid`, `HomeAssistantError`, `ValueError`) are skipped with a warning.
- R12: `called_by` is set only for runs not started by their own trigger.
- R13: more than 50 simulated helpers is refused as `too_many_simulated`, not truncated.
- R14: a timer that is not idle shows its current run's duration, so its configured one is read from the window-start state when that was idle, and otherwise kept with a `helper_config_uncertain` warning.
- R15: observed writes and driven entities look back 24 hours before the window for runs started earlier.
- R16: executed `homeassistant.*` calls resolve area, device and label targets through the sandbox registries.
- R17: a recorded change counts as recreated only when the run's own automation is a chain member, started inside the window, and started by its own trigger or by a member's call.
- R20: the chain response gives each automation its `reads`, which the panel uses to load tracks and detect stale ones.
- R21: a track is stale only when a chain automation reads it (a driven entity nobody in the chain reads is not).
- R22: with edits, the chain is the union of the edited configs' chain and the live configs' (`build_chains`): the edits' members first, then the ones only the live graph reaches, capped at 25 together; reasons from both; a helper either config of a member writes is simulated. §2's "edited configs replace live" hid a subtractive edit (A no longer writes what B reads drops B from both replays); now B runs in both and its runs show as lost.
- R23: a recorded change of a simulated helper is recreated only when the run's automation is in that helper's `written_by`; a member's own on/off only when the run's automation is that member or `calls` it; a recorded bus event only when the crediting member `fires` that event type itself. Scripts and scenes run in the caller's context, so what a member made through one is credited to its run, but the sandbox only records those calls: such changes are kept as inputs. The chain response gains `automations[].fires` and `automations[].calls`, and a `chain_through_scene` warning names each scene a member calls (`scene.turn_on`, `homeassistant.turn_on` of a scene, `scene.apply`), as `chain_through_script` does for scripts.
- R24: an interacting chain loads every member's own entity as a track, after the simulated helpers, so each member's recorded on/off and `last_triggered` restore and replay (a member off at the window start stays off). A plain replay of one automation is unchanged.
- R25: `live_runs` keeps a run only when its own trigger started it (`automation_triggered` with `source`) or a kept member run called it (its parent context): a run from the editor's Run actions or an `automation.trigger` from outside the chain, and what it called, no longer count as missing from the baseline.
- R26: the chain response's `recorded` says whether the recorder still holds the window start (the recorder's oldest state, as core's history `has_states_before` reads it); when it does not, the accuracy line reads "Accuracy check off: the recorder no longer has this window".
- The panel files the per-domain calls an executed `homeassistant.*` call makes (`nested`) under that call, out of counts, diffs and stale checks.
- Window errors from the chain command use the code `window_too_long`; its `exclude`, and a saved chain's `excluded`, hold at most 100 automations.

Deferred, as the non-goals say: scripts, a device model, upstream chains, hand-added members and overrides.
