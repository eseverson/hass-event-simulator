# Interacting Automations Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replay the automation being edited together with the chain of automations it sets off through helpers, timers, events and `automation.*` calls, with those helpers running for real in the sandbox, and show the edit as a before/after comparison checked against what happened live.

**Architecture:** The live side credits each recorded state change and bus event to the automation run (or person) that caused it (`attribution.py`), and derives the chain and the entities to simulate from the configs plus that attribution (`chain.py`). The sandbox gains an `interacting` mode in which the chain's helpers are Home Assistant's own integrations, set up from config rebuilt from live state (`sandbox/simulated.py`), and calls to them (and to the chain's automations) execute instead of only being recorded. The panel runs a baseline and an after replay under separate subscription roles and diffs them with pure, node-tested functions.

**Tech Stack:** Python 3.13+ / Home Assistant 2026.2.3+ custom integration, SQLAlchemy reads of the recorder, pytest-homeassistant-custom-component, vanilla-JS web component tested with `node --test`.

**Spec:** `docs/superpowers/specs/2026-12-06-interacting-automations-design.md` (read it first; this plan argues from it). Engine contract: the module docstring of `custom_components/event_simulator/sandbox/engine.py`. Main design: `docs/superpowers/specs/2026-10-05-event-simulator-design.md`.

**Tracking:** Forgejo me/hass-event-simulator#53 (link it in every commit body as `Refs #53`), GitHub issue #1 (reply drafted for the user in Task 12, never posted by an agent).

## Global Constraints

- Minimum Home Assistant `2026.2.3` (`hacs.json`); CI runs `minimum` and `latest`. Every recorder read works on both.
- A scenario without `interacting` replays exactly as today; Suggest's multi-automation validation stays independent (`tests/test_engine_multi.py` must pass unchanged).
- Simulated helper domains, exactly: `input_boolean`, `input_number`, `input_select`, `input_text`, `input_datetime`, `input_button`, `counter`, `timer`.
- Never write a simulated helper's state with `hass.states.async_set` in the sandbox; only its integration writes it.
- Never read `.storage/input_*` or any other HA storage file on the live side; helper config comes from live state attributes.
- No code in the live process that alters behavior; the live side only reads.
- Internal API uses (recorder tables, `automation_triggered` event data) carry a why-comment citing core precedent (`logbook/queries/common.py`, `logbook/processor.py`), as `history._query_bus_events` does.
- Recorder failures surface as `SimulatorError("recorder_failed", ...)` via `history._recorder_failed`, never a traceback.
- New websocket commands are `@websocket_api.require_admin`.
- Limits: `MAX_AUTOMATIONS = 25` per chain, `history.MAX_ENTITIES = 50` per track load, `history.MAX_WINDOW` (7 days) per replay, `runner.MAX_CONCURRENT` slots, 300 s per replay.
- Run pairing tolerance before/after: 1 s. Accuracy-check pairing tolerance: 5 s.
- Prose in code comments, docs and commit bodies is never hard-wrapped (commit bodies wrap at 120). American English. Conventional Commits with scope (`engine`, `history`, `chain`, `websocket`, `store`, `panel`, `docs`).
- Run Python tests with `.venv/bin/python -m pytest`; panel tests with `node --test tests/panel/*.test.mjs`.

## Review Focus

1. **A helper target written as a template** (`entity_id: "input_boolean.{{ room }}_occupied"`): the chain must still include the helpers that template wrote in the window (observed writes) and name the template in a `templated_target` warning, not silently miss the link. Pinned in Task 5.
2. **An `input_datetime` or `input_number` helper whose recorded attributes lack its settings** (`has_date`/`has_time`, `min`/`max`/`step` are kept out of the recorder): the config must come from the live state, and the helper must set up in the sandbox. Pinned in Tasks 1 and 5.
3. **A timer paused at the window start, or active with `finishes_at` already past** (it ran out while HA was down): the paused timer keeps its `remaining`; the overdue one goes `idle` at the window start, and no chain automation reacts to that finish, exactly as live Home Assistant after a restart (it finishes during setup, before automation triggers attach). Pinned in Task 2.
4. **A kept input the helper refuses** (a person set an `input_number` to a value outside today's `min`/`max`, or chose an `input_select` option that no longer exists): skipped with a `simulated_input_skipped` warning; the replay goes on. Pinned in Task 3.
5. **A chain automation that is off at the window start**, which another chain automation turns on: it restores off, the `automation.turn_on` call executes and turns it on, and its own trigger works from then on. Pinned in Task 2.

---

### Task 1: Shared helper definitions (`sandbox/simulated.py`)

Standard library only (like `sandbox/helpers.py`): the live side builds `simulated` entries with it, and the child parses them and maps kept inputs to calls with it.

**Files:**
- Create: `custom_components/event_simulator/sandbox/simulated.py`
- Test: `tests/test_simulated.py`

**Interfaces:**
- Produces:
  - `SIMULATED_DOMAINS: tuple[str, ...]` (the eight domains in Global Constraints, in that order).
  - `@dataclass(slots=True) class Simulated: entity_id: str; domain: str; object_id: str; config: dict[str, Any]; recorded: dict[str, Any] | None = None`.
  - `config_from_state(domain: str, attributes: Mapping[str, Any]) -> dict[str, Any]` — the helper's YAML config from its live state attributes: always `name` (from `friendly_name`, when present) and `icon` (when present); `input_number`: `min`, `max`, `step`, `mode`, `unit_of_measurement`; `input_select`: `options`; `input_text`: `min`, `max`, `pattern`, `mode`; `input_datetime`: `has_date`, `has_time`; `counter`: `initial`, `step`, `minimum`, `maximum`, `restore: True`; `timer`: `duration`, `restore: True`; `input_boolean`/`input_button`: nothing more. Never `initial` for `input_*` (so they restore). Missing optional attributes are left out; `ValueError` naming the attribute when a required one is missing (`input_select.options`, `input_number.min`/`max`, `input_datetime.has_date`/`has_time`, `timer.duration`).
  - `parse_simulated(value: Any, valid_entity_id: Callable[[str], bool]) -> list[Simulated]` — checks `[{entity_id, domain, config}]`: list, at most `MAX_SIMULATED = 50` items, `domain` in `SIMULATED_DOMAINS`, `entity_id` valid and in that domain, no duplicates, `config` an object; `ValueError` naming the offending `simulated[i]` field.
  - `input_call(domain: str, state: str, attributes: Mapping[str, Any], at: datetime) -> tuple[str, dict[str, Any]] | None` — the service call a dashboard makes to produce this recorded state: `input_boolean` on/off → `turn_on`/`turn_off`; `input_number` → `set_value {value: float}`; `input_text` → `set_value {value}`; `counter` → `set_value {value: int}`; `input_select` → `select_option {option}`; `input_datetime` → `set_datetime` with `datetime`, `date` or `time` per `has_date`/`has_time` in `attributes`; `input_button` → `press`; `timer` `active` → `start {duration: <finishes_at − at, as "HH:MM:SS">}`, `paused` → `pause`, `idle` → `cancel`. `None` for `unknown`/`unavailable`, a non-numeric value where a number is needed, or a timer `active` without a parseable `finishes_at` after `at`.

- [ ] **Step 1: Write the failing tests** in `tests/test_simulated.py`:

```python
def test_config_from_state_timer_restores_and_keeps_duration():
    assert config_from_state("timer", {"friendly_name": "Hall", "duration": "0:10:00", "remaining": "0:10:00", "editable": True}) == {"name": "Hall", "duration": "0:10:00", "restore": True}

def test_config_from_state_input_number_never_sets_initial():
    config = config_from_state("input_number", {"min": 0, "max": 30, "step": 0.5, "mode": "slider", "unit_of_measurement": "°C", "initial": 20})
    assert config == {"min": 0, "max": 30, "step": 0.5, "mode": "slider", "unit_of_measurement": "°C"}

def test_config_from_state_input_datetime_requires_has_date_and_has_time():
    with pytest.raises(ValueError, match="has_date"):
        config_from_state("input_datetime", {"has_time": True})

def test_parse_simulated_refuses_entity_outside_its_domain():
    with pytest.raises(ValueError, match=r"simulated\[0\]\.entity_id"):
        parse_simulated([{"entity_id": "light.x", "domain": "input_boolean", "config": {}}], valid_entity_id)

def test_input_call_timer_active_starts_for_remaining_time():
    at = datetime(2026, 10, 4, 1, 0, tzinfo=UTC)
    assert input_call("timer", "active", {"finishes_at": "2026-10-04T01:07:30+00:00"}, at) == ("start", {"duration": "00:07:30"})

@pytest.mark.parametrize(("domain", "state", "attributes", "expected"), [
    ("input_boolean", "on", {}, ("turn_on", {})),
    ("input_number", "21.5", {}, ("set_value", {"value": 21.5})),
    ("counter", "3", {}, ("set_value", {"value": 3})),
    ("input_select", "Away", {}, ("select_option", {"option": "Away"})),
    ("input_datetime", "07:30:00", {"has_date": False, "has_time": True}, ("set_datetime", {"time": "07:30:00"})),
    ("input_button", "2026-10-04T01:00:00+00:00", {}, ("press", {})),
    ("timer", "idle", {}, ("cancel", {})),
    ("input_number", "unknown", {}, None),
    ("input_number", "abc", {}, None),
])
def test_input_call(domain, state, attributes, expected): ...
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_simulated.py -v` — Expected: FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement `sandbox/simulated.py`** with the interfaces above; module docstring in the style of `sandbox/helpers.py` (what an entry is, who builds it, who reads it).
- [ ] **Step 4: Run** the same command — Expected: PASS.
- [ ] **Step 5: Commit** `feat(engine): describe simulated helpers and their dashboard calls`.

---

### Task 2: Engine `interacting` mode: real helpers and executed calls

**Files:**
- Modify: `custom_components/event_simulator/sandbox/engine.py` (`_Scenario`, `_parse_scenario`, `_write_own_last_state`, `_Replay._boot`/`run`, new `_Replay._setup_simulated`, `_settle_helpers`, `_write_states`, `_record_call`, `RecordingServiceRegistry`)
- Test: `tests/test_engine_interacting.py`

**Interfaces:**
- Consumes: Task 1 `parse_simulated`, `Simulated`, `SIMULATED_DOMAINS`.
- Produces (scenario/result contract, used by Tasks 6 and 8–11):
  - Scenario keys `interacting: true` and `simulated: [{entity_id, domain, config}]`, valid only with `automations`; `interacting` without `automations`, or `simulated` without `interacting`, → `invalid_scenario`.
  - Every recorded call gains `"executed": bool`; calls made by an executed `homeassistant.*` handler also carry `"nested": true`.
  - `helper_states` also holds every simulated entity (same shape and cap).
  - `events` naming a simulated entity → `invalid_scenario` ("send it in simulated_inputs"): only the helper's integration writes its state. Kept inputs arrive separately in Task 3.

Behavior to implement (spec §3):
- `_Scenario` gains `interacting: bool = False` and `simulated: list[Simulated]`. Each simulated entity's recorded window-start state is taken out of `initial_states` into `Simulated.recorded`, as `_helpers` does for Trend/Derivative helpers.
- `_write_own_last_state` also writes each simulated entity's recorded state (skip `unknown`/`unavailable`), attributes as recorded (a timer's `finishes_at`/`remaining`/`duration` included).
- `_setup_simulated()` runs right after `_setup_helpers()`: per domain, remove any registry entry the snapshot holds for each simulated entity id and its state (as `_setup_helpers` does; a UI helper's registry entry would otherwise push the YAML entity to `_2`), then `async_setup_component(hass, domain, {domain: {object_id: config, ...}})`. A helper that does not come up → `ScenarioError("helper_failed", ...)` naming it.
- `_settle_helpers` tracks simulated entity ids too.
- `RecordingServiceRegistry` gets `executes: Callable[[str, str, dict[str, Any], dict[str, Any] | None], bool]` (default: never). In `async_call`, after `intercepting`: record the call (with `executed`), then, when `executes(...)` is true, `return await super().async_call(...)` (the stock registry fires `call_service` itself, so the registry's own fire is skipped for executed calls); otherwise behave as today. A `ContextVar` set while an executed `homeassistant.*` call runs marks calls made inside it `nested: true`.
- `_Replay.executes(domain, service, data, target)`: false unless `interacting`; false for any `reload` service; true for a simulated domain; true for `automation.turn_on`/`turn_off`/`toggle`/`trigger`; true for `homeassistant.turn_on`/`turn_off`/`toggle` when a targeted entity id is simulated.
- The `self_service_call` warning is only for calls that are not executed.

- [ ] **Step 1: Write the failing tests** in `tests/test_engine_interacting.py` (run through `run_child`, window `test_engine_fidelity.START`/`END`; a local `interacting(automations, simulated, **extra)` builds the scenario from `test_engine_multi.multi`). Fixture configs: A = issue's automation A (PIR `on` → `input_boolean.turn_on` + `timer.start` of `timer.hall_occupancy`), B (`event: timer.finished`, `event_data: {entity_id: timer.hall_occupancy}` → `input_boolean.turn_off`), C (`input_boolean.evening_presence` → `off` → `light.turn_off light.downstairs`). Timer config `{"name": "Hall occupancy", "duration": "00:10:00", "restore": True}`.

```python
def test_chain_runs_through_real_helpers():
    # PIR on at 01:00.
    _, result, _ = run_child(abc_scenario())
    assert [(ts(r["started"]), r["automation"]) for r in result["runs"]] == [(at(60), 0), (at(70), 1), (at(70), 2)]
    assert ("light", "turn_off") in {(c["domain"], c["service"]) for c in result["service_calls"] if c["automation"] == 2}
    assert [s["state"] for s in result["helper_states"]["timer.hall_occupancy"]] == ["idle", "active", "idle"]
    assert all(c["executed"] for c in result["service_calls"] if c["domain"] in ("input_boolean", "timer"))
    assert not any(c["executed"] for c in result["service_calls"] if c["domain"] == "light")

def test_edited_timer_duration_moves_the_downstream_runs():
    # A starts the timer with duration 00:15:00 instead.
    assert run_starts(run_child(abc_scenario(timer_duration="00:15:00"))[1]) == [at(60), at(75), at(75)]

def test_running_timer_at_window_start_resumes():
    # recorded at start: active, finishes_at = START + 4 min -> B runs at 00:04.
def test_paused_timer_at_window_start_keeps_remaining():          # Review Focus 3
def test_overdue_timer_at_window_start_finishes_at_start():       # Review Focus 3: finishes_at before START -> timer idle at START, no B/C runs (as live after a restart)
def test_chain_automation_off_at_start_is_turned_on_by_another(): # Review Focus 5: own state off; A calls automation.turn_on on B; B fires afterward
def test_ping_pong_between_chain_automations_is_a_runaway_loop(): # A: boolean on -> off, B: off -> on; result warns runaway_loop
def test_reload_calls_are_never_executed():                       # input_boolean.reload recorded with executed False; helper still there afterward
def test_interacting_without_automations_is_invalid_scenario():
def test_simulated_without_interacting_is_invalid_scenario():
def test_timeline_events_on_simulated_entities_are_invalid_scenario():
def test_without_interacting_calls_are_recorded_only():           # same A/B/C as independent automations: B and C never run
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_engine_interacting.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement** the behavior above.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_engine_interacting.py tests/test_engine_multi.py tests/test_engine_helpers.py tests/test_engine_self.py tests/test_engine_runaway.py -v` — Expected: all PASS.
- [ ] **Step 5: Update the engine module docstring** (timeline step 2 and 3, the result section: `executed`, `nested`, `helper_states` for simulated entities, the `interacting` paragraph next to the `automations` one) in the same commit.
- [ ] **Step 6: Commit** `feat(engine): run chain helpers for real in an interacting replay`.

---

### Task 3: Engine: kept inputs as dashboard calls, scripts warned

**Files:**
- Modify: `custom_components/event_simulator/sandbox/engine.py` (`_write_states`, `_record_call`)
- Test: `tests/test_engine_interacting.py`

**Interfaces:**
- Consumes: Task 1 `input_call`; Task 2 `executes`.
- Produces: scenario key `simulated_inputs: [{at, entity_id, state, attributes, user_id?}]` (sorted by `at`, at most `MAX_SIMULATED_INPUTS = 10_000`, `entity_id` must be simulated, within `[start, end)`; sent unpacked because they are few and the packed `events` format drops everything but state and attributes). Each becomes a call at its `at` (`executed: true`, `run: null`, context `Context(user_id=user_id)` when given, so a condition on `trigger.to_state.context.user_id` sees a person, else a fresh `Context()`); warnings `simulated_input_skipped` (no call maps, or the helper's service raised `ServiceValidationError`/`vol.Invalid`) and `chain_through_script` (first `script.*` call per script in an interacting replay: "A calls script.x: the replay records it and does not run it, so whatever it changes is not simulated").

- [ ] **Step 1: Write the failing tests:**

```python
def test_kept_manual_change_on_a_simulated_boolean_is_applied():
    # simulated_inputs: 02:00 input_boolean.evening_presence off, user_id "abc" -> C runs at 02:00, and its trigger's to_state context has user_id "abc"
def test_kept_manual_timer_start_uses_recorded_finishes_at():
    # simulated_inputs: 03:00 timer active, finishes_at 03:05 -> B runs at 03:05 although the config duration is 10 min
def test_out_of_range_input_number_value_is_skipped_with_a_warning():  # Review Focus 4
    # input_number max 30, event value 40 -> warning simulated_input_skipped, later events still apply
def test_removed_input_select_option_is_skipped_with_a_warning():      # Review Focus 4
def test_script_call_in_a_chain_warns_once_per_script():
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_engine_interacting.py -v` — Expected: the new tests FAIL.
- [ ] **Step 3: Implement**: parse `simulated_inputs` in `_parse_scenario`; schedule them with the timeline (`_schedule_events`, after the state writes of the same instant); each runs `hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True, context=...)` as a task and catches the helper's refusal into the warning.
- [ ] **Step 4: Run** the Task 2 Step 4 command — Expected: PASS.
- [ ] **Step 5: Update the engine docstring** (kept inputs, `chain_through_script`) and **commit** `feat(engine): replay kept inputs on simulated helpers as dashboard calls`.

---

### Task 4: Live side: attribution of recorded changes (`attribution.py`)

**Files:**
- Create: `custom_components/event_simulator/attribution.py`
- Modify: `custom_components/event_simulator/history.py` (`async_get_timeline(..., origins: bool = False)`, `_read_timeline`, `async_get_bus_events(..., origins: bool = False)`, `_query_bus_events` also selecting `context_id_bin`/`context_user_id_bin`)
- Test: `tests/test_attribution.py`

**Interfaces:**
- Produces:
  - `read_origins(session: Session, context_ids: Iterable[bytes]) -> dict[bytes, dict[str, Any]]` (recorder executor) — for each context id credited to an automation run: `{"kind": "automation", "entity_id", "run_started": iso, "own_trigger": bool, "called_by": str | None}`. `automation_triggered` rows are selected by `Events.context_id_bin.in_(ids)` in chunks of 500 (indexed, no time bound, so runs started before the window are found). `own_trigger` = the event data has `source`. `called_by`: when the run's `context_parent_id_bin` is itself the context of another `automation_triggered`, that automation's entity id.
  - `origin_of(context_id: bytes | None, user_id: bytes | None, credited: Mapping[bytes, dict]) -> dict[str, Any]` — the credited origin, else `{"kind": "user", "user_id": <hex>}`, else `{"kind": "none"}`.
  - `async_get_timeline(..., origins=True)`: every event and initial state carries `origin`. The state rows' context ids come from one query over `States` for the requested entities in the window (`states_meta` join, `last_updated_ts`, `context_id_bin`, `context_user_id_bin`), matched to events by `(entity_id, last_updated_ts)`.
  - `async_get_bus_events(..., origins=True)`: every bus event carries `origin` from its own context.

- [ ] **Step 1: Write the failing tests** (recorder harness as in `tests/test_history.py`: `async_setup_component` for `input_boolean`, `timer`, `automation`; `freezer.move_to`; `async_wait_recording_done`):

```python
async def test_change_by_an_automation_run_is_credited_to_it(hass, freezer):
    # automation.a turns input_boolean.x on when input_boolean.trigger turns on
    origin = event_for(timeline, "input_boolean.x", "on")["origin"]
    assert origin == {"kind": "automation", "entity_id": "automation.a", "run_started": ANY, "own_trigger": True, "called_by": None}

async def test_change_with_a_user_context_is_credited_to_the_user(hass, freezer):
    # hass.services.async_call(..., context=Context(user_id="0123abcd" * 4))
    assert origin == {"kind": "user", "user_id": "0123abcd" * 4}

async def test_timer_finish_is_credited_to_nobody(hass, freezer):
    # automation.a starts timer.t (5 s); after the finish the idle row is {"kind": "none"}; the active row is automation.a

async def test_run_started_before_the_window_is_found(hass, freezer):
    # automation.a: trigger, delay 10 min, then input_boolean.turn_on; window starts after the trigger -> credited, run_started < start

async def test_automation_trigger_service_run_is_not_own_trigger(hass, freezer):
    # automation.b calls automation.trigger on automation.a -> own_trigger False, called_by "automation.b"

async def test_bus_event_origin(hass, freezer):
    # automation.a fires event "my_event" -> recorded bus event origin credited to automation.a

async def test_origins_off_by_default(hass, freezer):
    assert "origin" not in timeline["events"][0]
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_attribution.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement**, with the why-comment citing `logbook/processor.py` `ContextAugmenter` and `logbook/queries/common.py`; `SQLAlchemyError` → `history._recorder_failed`.
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_attribution.py tests/test_history.py tests/test_websocket_bus_events.py -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(history): credit recorded changes to the run or person that made them`.

---

### Task 5: Live side: the chain (`chain.py`)

**Files:**
- Create: `custom_components/event_simulator/chain.py`
- Modify: `custom_components/event_simulator/history.py` (add `config_reads(hass, config) -> set[str]`, computed from the config dict itself so it works for edited configs that have no entity: `entity_id` and entity-valued options of triggers and of conditions anywhere, including `if`/`choose`/`wait_for_trigger` inside actions, plus `_template_entities` of every template and `_device_automation_entities`, never service-call targets; `async_get_automation` keeps its behavior)
- Test: `tests/test_chain.py`

**Interfaces:**
- Consumes: Task 1 `config_from_state`, `SIMULATED_DOMAINS`; Task 4 attribution (`async_get_timeline(..., origins=True)` for the chain automations' observed writes, `automation_triggered` times).
- Produces:
  - Pure: `config_writes(config: dict[str, Any]) -> Writes` with `@dataclass(frozen=True) class Writes: entities: frozenset[str]; events: frozenset[str]; automations: frozenset[str]; scripts: frozenset[str]; templated: tuple[str, ...]` (`templated`: config paths of helper-domain calls with a templated target; `area_id`/`device_id`/`label_id` targets are resolved by the caller, not here).
  - Pure: `build_chain(root: str, nodes: Mapping[str, Node], exclude: Collection[str], cap: int = MAX_AUTOMATIONS) -> tuple[list[str], dict[str, list[dict]], list[str]]` — `(members in BFS order, reasons by member, left out by the cap)`, with `@dataclass(frozen=True) class Node: reads: frozenset[str]; writes: Writes; event_triggers: tuple[tuple[str, dict], ...]` (event type and its `event_data` filter). Edges per spec §2; a reason is `{"kind": "reads"|"event"|"timer_event"|"calls", "entity_id"|"event_type", "written_by"}`.
  - `async_get_chain(hass, root: str, start: datetime, end: datetime, configs: Mapping[str, dict] | None = None, exclude: Collection[str] = ()) -> dict[str, Any]` — the spec §2 shape: `automations`, `simulated`, `driven`, `live_runs`, `warnings` (`templated_target`, `chain_through_script`, `chain_truncated`, `helper_config_changed`, `helper_config_unreadable`).
  - `simulated[].config` from `config_from_state(domain, live_state.attributes)`; a `ValueError` drops that helper from `simulated` with `helper_config_unreadable`.

- [ ] **Step 1: Write the failing tests:**

```python
def test_config_writes_reads_targets_events_and_automation_calls():
    writes = config_writes(A_CONFIG)
    assert writes.entities == {"input_boolean.evening_presence", "timer.hall_occupancy"}
def test_config_writes_flags_templated_helper_target():                      # Review Focus 1
    assert config_writes({"actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.{{ room }}"}}]}).templated == ("actions/0",)
def test_device_targets_do_not_link_automations():
    # A writes light.hall, B reads light.hall -> chain is [A]
def test_build_chain_follows_helpers_timer_events_and_calls():
    members, reasons, _ = build_chain("automation.a", ABC_NODES, ())
    assert members == ["automation.a", "automation.b", "automation.c"]
    assert reasons["automation.b"] == [{"kind": "timer_event", "event_type": "timer.finished", "entity_id": "timer.hall_occupancy", "written_by": "automation.a"}]
def test_build_chain_exclude_cuts_what_only_it_reached():
def test_build_chain_cap_leaves_out_farthest_first():
async def test_chain_simulates_root_own_helpers_with_no_other_member(hass):  # spec goal 7
    # cooldown automation writes and reads timer.cooldown -> automations == [root], simulated == [timer.cooldown]
async def test_chain_uses_observed_writes_for_templated_targets(hass, freezer):  # Review Focus 1
async def test_chain_helper_config_comes_from_live_state(hass):          # Review Focus 2: input_datetime has_date/has_time, input_number min/max present in config
async def test_chain_warns_when_helper_config_changed_since_window_start(hass, freezer):
async def test_chain_edited_config_brings_in_new_readers(hass):
    # configs={"automation.a": A writing input_boolean.new}; automation.d reads it -> d in chain
async def test_chain_reports_driven_entities_and_live_runs(hass, freezer):
async def test_chain_warns_on_script_in_chain(hass):
```

- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_chain.py -v` — Expected: FAIL.
- [ ] **Step 3: Implement.** `driven` = non-simulated entities whose window rows are credited to chain members. `live_runs` = each member's `automation_triggered` times in the window (one query; reuse Task 4's session pattern).
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/test_chain.py tests/test_history.py -v` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(chain): derive the automations an edit sets off and the helpers to simulate`.

---

### Task 6: Websocket: `chain`, origins, interacting simulate, roles

**Files:**
- Modify: `custom_components/event_simulator/websocket.py`
- Test: `tests/test_websocket_chain.py`; extend `tests/test_websocket_subscribe.py`

**Interfaces:**
- Consumes: Task 4 `origins`, Task 5 `async_get_chain`, Task 2 scenario keys.
- Produces:
  - `event_simulator/chain` `{entity_id, start, end, configs?: {entity_id: dict|str}, exclude?: [entity_id]}` → Task 5's dict. YAML text configs parsed with `parse_automation_yaml`. Window capped at `history.MAX_WINDOW`.
  - `event_simulator/history` and `event_simulator/bus_events` accept `origins: bool` (default false).
  - `SIMULATE_SCENARIO`: exactly one of `automation` / `automations` (list of dict|str, at most 25); optional `interacting: bool`, `simulated: list`, `simulated_inputs: list` (length-capped at 10,000; their entity ids count toward `MAX_ENTITIES`). `async_simulate` parses YAML items, and for `automations` builds `registry` and `device_triggers` from `{"automations": configs}`.
  - `simulate/subscribe` accepts `role: vol.In(("baseline", "after"))` (optional); `_supersede` only cancels an in-flight replay with the same `role` (no role counts as its own role, so today's clients behave as before).

- [ ] **Step 1: Write the failing tests:** `test_chain_command_returns_chain`, `test_chain_command_is_admin_only`, `test_history_origins_flag_passes_through`, `test_simulate_accepts_interacting_automations` (A/B/C through the real runner; B runs), `test_simulate_refuses_both_automation_and_automations`, `test_baseline_and_after_roles_do_not_supersede_each_other`, `test_same_role_supersedes`, `test_no_role_supersedes_as_before`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_websocket_chain.py tests/test_websocket_subscribe.py -v` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `.venv/bin/python -m pytest tests/ -q -k websocket` — Expected: PASS.
- [ ] **Step 5: Update the main design spec** (`2026-10-05-event-simulator-design.md` §5 websocket list and the scenario format block) and **commit** `feat(websocket): serve chains and run interacting replays by role`.

---

### Task 7: Store: optional `chain`

**Files:**
- Modify: `custom_components/event_simulator/store.py` (`SCENARIO_FIELDS`, `_OPTIONAL_KEYS`, module docstring)
- Test: `tests/test_store.py`

**Interfaces:**
- Produces: optional `chain: {"excluded": [entity_id], "configs": {entity_id: dict}}` (at most `MAX_AUTOMATIONS` configs), stored only when sent non-empty, returned by `scenarios/get` as saved; no storage version change.

- [ ] **Step 1: Write the failing tests:** `test_chain_round_trips`, `test_scenario_without_chain_loads_unchanged`, `test_chain_with_too_many_configs_is_refused`.
- [ ] **Step 2: Run** `.venv/bin/python -m pytest tests/test_store.py -v` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the same — Expected: PASS.
- [ ] **Step 5: Commit** `feat(store): keep a scenario's chain and edited configs`.

---

### Task 8: Panel (pure): what the chain replays

**Files:**
- Modify: `custom_components/event_simulator/panel/event-simulator-panel.js` (pure half)
- Test: `tests/panel/chain.test.mjs`

**Interfaces:**
- Consumes: Task 4 `origin`, Task 5 chain shape, Task 6 messages.
- Produces:
  - `chainMessage(entityId, start, end, { configs = {}, exclude = [] })` → the `event_simulator/chain` message (`start`/`end` ISO).
  - `isRecreated(origin, entityId, chain, start)` → true when the sandbox recreates this recorded change (spec goal 3): an automation origin whose `entity_id` is a chain member, `own_trigger` true and `run_started >= start`, or `called_by` a chain member under the same conditions; or a `none` origin on a simulated `timer` whose state is `idle`. False otherwise.
  - `splitSimulatedInputs(tracks, chain, start)` → `{tracks, inputs, dropped}`: simulated entities' tracks leave `tracks`; their recreated events go to `dropped[entity_id]` and the rest to `inputs` (`{at, entity_id, state, attributes, user_id?}`, `user_id` from a `user` origin). Chain automation entities stay in `tracks` with their recreated events moved to `dropped`. Every other track is untouched.
  - `filterRecreatedBusEvents(busEvents, chain, start)` → bus events without the recreated ones (`timer.*` of simulated timers by `data.entity_id`, and events whose origin `isRecreated`).
  - `buildChainScenario({ chain, configs, start, end, tracks, busEvents, calendars, lanes })` → `buildScenario`'s output (from `splitSimulatedInputs(...).tracks`, so simulated entities are never in `events`, while their window-start states stay in `initial_states` for the engine's restore) with `automations` (each member's edited config when in `configs`, else its live config), `interacting: true`, `simulated: chain.simulated.map(({entity_id, domain, config}) => ({entity_id, domain, config}))` and `simulated_inputs`; a chain whose `simulated` is empty and whose only member is the root → exactly `buildScenario({ automation, ... })` (spec goal 7).

- [ ] **Step 1: Write the failing tests** (`node:test`, as in `tests/panel/autorun.test.mjs`): `isRecreated` for each origin kind (member own trigger in window → true; before window → false; `own_trigger: false` from outside → false; `called_by` member → true; user → false; none on timer idle → true; none on input_boolean → false); `splitSimulatedInputs` leaves replayed tracks untouched; `filterRecreatedBusEvents` drops `timer.finished` of `timer.hall_occupancy` only; `buildChainScenario` for A/B/C and for a plain chain of one (deep-equals `buildScenario`).
- [ ] **Step 2: Run** `node --test tests/panel/chain.test.mjs` — Expected: FAIL (missing exports).
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `node --test tests/panel/*.test.mjs` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(panel): build interacting scenarios from a chain`.

---

### Task 9: Panel (pure): comparison, accuracy, stale

**Files:**
- Modify: `custom_components/event_simulator/panel/event-simulator-panel.js` (pure half; `normalizeResult` keeps `automation` on runs and calls and `executed` on calls)
- Test: `tests/panel/compare.test.mjs`

**Interfaces:**
- Consumes: `normalizeResult` output.
- Produces:
  - `PAIR_TOLERANCE_MS = 1000`, `ACCURACY_TOLERANCE_MS = 5000`.
  - `pairRuns(before, after, toleranceMs = PAIR_TOLERANCE_MS)` → `[{before, after}]` (either side may be null), pairing greedily by nearest start within tolerance when `automation` and `trigger.idx` agree.
  - `diffReplays(before, after)` → `{byAutomation: {index: [{before, after, change}]}}` with `change` one of `"same"`, `"added"`, `"lost"`, `"outcome"`, `"calls"` (`calls` compared as `domain.service` + target entity ids + data, in order).
  - `accuracyCheck(liveRuns, baseline, members, toleranceMs = ACCURACY_TOLERANCE_MS)` → `{matched, missing: [{entity_id, at}], extra: [{entity_id, at}]}` comparing each member's live `automation_triggered` times with its baseline runs whose actions started (outcomes `fired`, `aborted`, `error`, `cancelled`, `unfinished`).
  - `helperDivergence(recordedTrack, simulatedStates, start, end)` → `[{from, to}]` spans where the recorded and simulated state differ.
  - `staleEntities(driven, before, after, reads)` → entity ids in `driven` that a member reads and whose targeted calls differ between before and after.

- [ ] **Step 1: Write the failing tests:** pairing within 1 s and not at 1.5 s; different `trigger.idx` never pairs; `diffReplays` marks a run moved 5 min as `lost` + `added`; changed outcome; changed call data; `accuracyCheck` counts dropped/condition-failed baseline runs as not started; `helperDivergence` on identical tracks is `[]`; `staleEntities` ignores a driven entity no member reads.
- [ ] **Step 2: Run** `node --test tests/panel/compare.test.mjs` — Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `node --test tests/panel/*.test.mjs` — Expected: PASS.
- [ ] **Step 5: Commit** `feat(panel): compare before and after replays and check the baseline`.

---

### Task 10: Panel UI: chain section and tracks

**Files:**
- Modify: `custom_components/event_simulator/panel/event-simulator-panel.js` (component half: `_selectAutomation`, track loading, YAML editor state, render)
- Test: `tests/panel/chain.test.mjs` (any new pure helpers the UI needs, e.g. `trackBadge(entityId, chain, stale)` → `"replayed" | "simulated" | "stale"`)

Behavior (spec §5):
- After the root and window are set, request `chainMessage`; show the chain under the automation picker: alias, reasons as sentences ("reads input_boolean.evening_presence, which Hall motion writes"), a drop control (re-request with `exclude`) and an edit control that opens the existing YAML editor for that member. Edits are kept per member (`Map<entity_id, text>`); applying one re-requests the chain with `configs` after `AUTO_RUN_DELAY`. Chain warnings join the existing notices (`groupWarnings`).
- Tracks load for the union of members' reads plus simulated entities with `origins: true` (`history` and `bus_events`); past `MAX_ENTITIES` the existing `too_many_entities` notice names the chain.
- Each track shows its `trackBadge`. A simulated track draws the simulated states (from `helper_states`; after over a ghosted baseline when there is an after replay) over the recorded history as a faint ghost, with dropped changes drawn distinguishably from kept inputs; kept inputs stay editable.
- An automation the replay reports `loaded: false` is dropped from the chain (re-request with `exclude`) with a notice naming it and its error.

- [ ] **Step 1: Write failing tests** for `trackBadge` and any other pure helper introduced.
- [ ] **Step 2: Run** `node --test tests/panel/*.test.mjs` — Expected: new tests FAIL.
- [ ] **Step 3: Implement** the UI.
- [ ] **Step 4: Run** `node --test tests/panel/*.test.mjs` — Expected: PASS. Then verify in a real Home Assistant with the `run` skill: an A/B/C setup shows a chain of three with reasons, a simulated badge on the boolean and timer, and dropping B removes it and its reason.
- [ ] **Step 5: Commit** `feat(panel): show the chain and mark simulated tracks`.

---

### Task 11: Panel UI: two replays, before/after results, accuracy, saving

**Files:**
- Modify: `custom_components/event_simulator/panel/event-simulator-panel.js` (auto-run, results rendering, run details, save/load)
- Test: `tests/panel/autorun.test.mjs`, `tests/panel/scenarios.test.mjs`, `tests/panel/compare.test.mjs`

Behavior (spec §4–§6):
- Two `ReplayScheduler`s, `baseline` and `after`, each sending `simulateSubscribeMessage` with its `role`. Baseline is rescheduled on timeline, window or chain changes; after only when a member's config is edited, and is cleared when no edits remain.
- Results: one row per member labeled with its alias; with an after result, each row is two lanes (before, after) with `diffReplays` marks for `added`, `lost`, `outcome`, `calls`. Selecting a run shows its details and its paired run's.
- Accuracy line above the results when no track or lane is edited (`timelineEdited`): matched/total and an expandable list from `accuracyCheck` plus `helperDivergence` spans; with an edited timeline, the "Accuracy check off: the timeline is edited" line.
- Stale notes on tracks from `staleEntities`.
- Saving: `scenarioPayload` gains `chain` (`{excluded, configs}`, only when non-empty); a new `chainFromScenario(scenario)` next to `helpersFromScenario` returns `{excluded: [], configs: {}}` for a scenario without one, and the load path restores root, exclusions and member edits from it.

- [ ] **Step 1: Write failing tests:** a role-aware scheduling test in `autorun.test.mjs` (an after edit does not cancel the in-flight baseline), `scenarioPayload`/restore round-trip of `chain` in `scenarios.test.mjs`.
- [ ] **Step 2: Run** `node --test tests/panel/*.test.mjs` — Expected: new tests FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `node --test tests/panel/*.test.mjs` — Expected: PASS. Verify with the `run` skill: edit A's timer to 15 min; B and C rows show lost runs at 10 min and added runs at 15 min; the accuracy line reports a match on the unedited timeline; reloading a saved scenario restores the edit.
- [ ] **Step 5: Commit** `feat(panel): replay before and after an edit and show what changed`.

---

### Task 12: Docs and the issue reply

**Files:**
- Modify: `README.md` (a section on chains: what is simulated, what is replayed, the accuracy line, limits: scripts not followed, devices only marked stale), `docs/superpowers/specs/2026-12-06-interacting-automations-design.md` (mark implemented, list any deviation)
- Create: `docs/issue-1-reply.md` (draft reply to GitHub issue #1 for the user to post: what shipped, how it differs from the proposal and why, what is deferred)

- [ ] **Step 1: Write** the README section and the draft reply.
- [ ] **Step 2: Run** the full suites: `.venv/bin/python -m pytest -q` and `node --test tests/panel/*.test.mjs` — Expected: PASS.
- [ ] **Step 3: Commit** `docs(readme): explain replaying chains of automations`; comment the Forgejo issue with the commit list and close it.
