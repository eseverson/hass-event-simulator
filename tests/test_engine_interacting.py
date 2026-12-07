"""#53: interacting automations (`scenario.interacting`): the chain's helpers are Home Assistant's own integrations in the sandbox, and calls to them and to the chain's automations execute, so one automation's writes reach the next.

The chain is the one from GitHub issue #1, without its sun condition: A turns on a presence boolean and starts an occupancy timer when the hall PIR goes on, B turns the boolean off when the timer finishes, C turns the downstairs light off when the boolean goes off. Same harness as test_engine.py: every scenario runs through a real child process.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from datetime import datetime, timedelta
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er
import pytest

from custom_components.event_simulator import history
from custom_components.event_simulator.sandbox.engine import MAX_RUNS_PER_INSTANT

from .test_engine import run_child, ts, utc
from .test_engine_fidelity import START, scenario
from .test_engine_multi import multi

PIR = "binary_sensor.hall_pir"
DOOR = "binary_sensor.door"
BUTTON = "binary_sensor.button"
PRESENCE = "input_boolean.evening_presence"
TIMER = "timer.hall_occupancy"
LIGHT = "light.downstairs"
LEVEL = "input_number.level"
MODE = "input_select.house_mode"
VISITS = "counter.visits"
TIMER_CONFIG = {"name": "Hall occupancy", "duration": "00:10:00", "restore": True}
SIMULATED = [
    {"entity_id": PRESENCE, "domain": "input_boolean", "config": {"name": "Evening presence"}},
    {"entity_id": TIMER, "domain": "timer", "config": TIMER_CONFIG},
]


def at(minutes: float) -> datetime:
    return utc(START) + timedelta(minutes=minutes)


def change(minutes: float, entity_id: str, state: str) -> dict[str, Any]:
    return {"at": at(minutes).isoformat(), "entity_id": entity_id, "state": state, "attributes": {}}


def automation_a(timer_duration: str | None = None) -> dict[str, Any]:
    start = {"action": "timer.start", "target": {"entity_id": TIMER}}
    if timer_duration is not None:
        start["data"] = {"duration": timer_duration}
    return {
        "id": "a",
        "alias": "A presence on",
        "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
        "actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": PRESENCE}}, start],
    }


AUTOMATION_B = {
    "id": "b",
    "alias": "B presence off",
    "triggers": [{"trigger": "event", "event_type": "timer.finished", "event_data": {"entity_id": TIMER}}],
    "actions": [{"action": "input_boolean.turn_off", "target": {"entity_id": PRESENCE}}],
}
AUTOMATION_C = {
    "id": "c",
    "alias": "C lights off",
    "triggers": [{"trigger": "state", "entity_id": PRESENCE, "to": "off"}],
    "actions": [{"action": "light.turn_off", "target": {"entity_id": LIGHT}}],
}


def timer_state(state: str, **attributes: Any) -> dict[str, Any]:
    """The timer's recorded state at the window start, with the attributes a live timer carries."""
    return {"state": state, "attributes": {"duration": "0:10:00", "editable": False, "restore": True, "friendly_name": "Hall occupancy", **attributes}}


def interacting(automations: list[Any], simulated: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    built = multi(automations, **extra)
    built["interacting"] = True
    built["simulated"] = simulated
    return built


def abc_scenario(timer_duration: str | None = None, presence: str = "off", timer: dict[str, Any] | None = None, events: list[dict[str, Any]] | None = None, **extra: Any) -> dict[str, Any]:
    """The A/B/C chain; by default the PIR goes on at 01:00 with the boolean off and the timer idle."""
    return interacting(
        [automation_a(timer_duration), AUTOMATION_B, AUTOMATION_C],
        SIMULATED,
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": presence, "attributes": {"friendly_name": "Evening presence"}}, TIMER: timer or timer_state("idle")},
        events=[change(60, PIR, "on")] if events is None else events,
        **extra,
    )


def kept(minutes: float, entity_id: str, state: str, attributes: dict[str, Any] | None = None, user_id: str | None = None) -> dict[str, Any]:
    """A kept recorded change of a simulated helper, as the panel sends it in `simulated_inputs`."""
    item = {"at": at(minutes).isoformat(), "entity_id": entity_id, "state": state, "attributes": attributes or {}}
    if user_id is not None:
        item["user_id"] = user_id
    return item


def on_change(automation_id: str, entity_id: str) -> dict[str, Any]:
    """Turns on a light named after the automation on every state change of `entity_id`."""
    return {
        "id": automation_id,
        "alias": f"{automation_id} follows",
        "triggers": [{"trigger": "state", "entity_id": entity_id, "to": None}],
        "actions": [{"action": "light.turn_on", "target": {"entity_id": f"light.{automation_id}"}}],
    }


def one_helper(entity_id: str, domain: str, config: dict[str, Any], initial: dict[str, Any], inputs: list[dict[str, Any]]) -> dict[str, Any]:
    """An automation following one simulated helper, which only kept inputs change."""
    return interacting([on_change("follow", entity_id)], [{"entity_id": entity_id, "domain": domain, "config": config}], initial_states={entity_id: initial}, simulated_inputs=inputs)


def run_starts(result: dict[str, Any]) -> list[datetime | None]:
    return [ts(run["started"]) for run in result["runs"]]


def runs(result: dict[str, Any]) -> list[tuple[datetime | None, int]]:
    return [(ts(run["started"]), run["automation"]) for run in result["runs"]]


def states(result: dict[str, Any], entity_id: str) -> list[str]:
    return [item["state"] for item in result["helper_states"][entity_id]]


def codes(result: dict[str, Any]) -> list[str]:
    return [warning["code"] for warning in result["warnings"]]


def trigger_to_state(run: dict[str, Any]) -> dict[str, Any]:
    """The `trigger.to_state` a run started with, from its full trace."""
    (step,) = [elements[0] for path, elements in run["trace"]["trace"].items() if path.startswith("trigger")]
    return step["changed_variables"]["trigger"]["to_state"]


def kept_calls(result: dict[str, Any]) -> list[tuple[datetime | None, str, dict[str, Any], bool, Any, Any, Any]]:
    """The calls no automation made: (at, service, data, executed, run, automation, user)."""
    return [
        (ts(call["at"]), f"{call['domain']}.{call['service']}", call["data"], call["executed"], call["run"], call["automation"], call["context"]["user_id"])
        for call in result["service_calls"]
        if call["automation"] is None
    ]


def skipped(result: dict[str, Any]) -> list[tuple[datetime | None, str]]:
    return [(ts(warning["at"]), warning["message"]) for warning in result["warnings"] if warning["code"] == "simulated_input_skipped"]


# B is off at the window start and only fires once A turns it on.
DOOR_LIGHT = {
    "id": "b",
    "alias": "B door light",
    "triggers": [{"trigger": "state", "entity_id": DOOR, "to": "on"}],
    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}],
}
TURNS_ON_B = {
    "id": "a",
    "alias": "A enables B",
    "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
    "actions": [{"action": "automation.turn_on", "target": {"entity_id": "automation.b_door_light"}}],
}

CASES: dict[str, dict[str, Any]] = {
    "chain": abc_scenario(),
    "longer_timer": abc_scenario(timer_duration="00:15:00"),
    # Recorded at the start: the timer running, due at 00:04, and the boolean A turned on.
    "running_timer": abc_scenario(presence="on", timer=timer_state("active", finishes_at=at(4).isoformat(), remaining="0:10:00"), events=[]),
    # Paused with 3 minutes left: A's `timer.start` resumes it with those 3 minutes rather than its 10.
    "paused_timer": abc_scenario(timer=timer_state("paused", remaining="0:03:00")),
    # Due at 23:55 the day before: it ran out while Home Assistant was down, and finishes as the sandbox sets it up.
    "overdue_timer": abc_scenario(presence="on", timer=timer_state("active", finishes_at=at(-5).isoformat(), remaining="0:10:00"), events=[]),
    "off_at_start": interacting(
        [TURNS_ON_B, DOOR_LIGHT],
        [],
        initial_states={PIR: {"state": "off"}, DOOR: {"state": "off"}, "automation.b_door_light": {"state": "off", "attributes": {"id": "b", "friendly_name": "B door light"}}},
        events=[change(30, DOOR, "on"), change(31, DOOR, "off"), change(60, PIR, "on"), change(120, DOOR, "on")],
    ),
    # A turns B off through the generic service; B's own door trigger works until then.
    "generic_turn_off": interacting(
        [
            {
                "id": "a",
                "alias": "A disables B",
                "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
                "actions": [{"action": "homeassistant.turn_off", "target": {"entity_id": "automation.b_door_light"}}],
            },
            DOOR_LIGHT,
        ],
        [],
        initial_states={PIR: {"state": "off"}, DOOR: {"state": "off"}},
        events=[change(30, DOOR, "on"), change(31, DOOR, "off"), change(60, PIR, "on"), change(120, DOOR, "on")],
    ),
    "ping_pong": interacting(
        [
            {"id": "a", "alias": "A off", "triggers": [{"trigger": "state", "entity_id": PRESENCE, "to": "on"}], "actions": [{"action": "input_boolean.turn_off", "target": {"entity_id": PRESENCE}}]},
            {
                "id": "b",
                "alias": "B on",
                "triggers": [{"trigger": "state", "entity_id": PRESENCE, "to": "off"}, {"trigger": "state", "entity_id": PIR, "to": "on"}],
                "actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": PRESENCE}}],
            },
        ],
        SIMULATED[:1],
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": "off"}},
        events=[change(60, PIR, "on")],
        traces="none",
    ),
    # The ping-pong at 01:00 again; at 02:00 C tries to turn both back on, to run A, and toggles the boolean that would restart the loop; the same calls turn on and run D, off at the start.
    "revived_runaway": interacting(
        [
            {"id": "a", "alias": "A off", "triggers": [{"trigger": "state", "entity_id": PRESENCE, "to": "on"}], "actions": [{"action": "input_boolean.turn_off", "target": {"entity_id": PRESENCE}}]},
            {
                "id": "b",
                "alias": "B on",
                "triggers": [{"trigger": "state", "entity_id": PRESENCE, "to": "off"}, {"trigger": "state", "entity_id": PIR, "to": "on"}],
                "actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": PRESENCE}}],
            },
            {
                "id": "c",
                "alias": "C revives",
                "triggers": [{"trigger": "state", "entity_id": BUTTON, "to": "on"}],
                "actions": [
                    {"action": "automation.toggle", "target": {"entity_id": "automation.a_off"}},
                    {"action": "automation.turn_on", "target": {"entity_id": ["automation.b_on", "automation.d_door_light"]}},
                    {"action": "automation.trigger", "target": {"entity_id": ["automation.a_off", "automation.d_door_light"]}},
                    {"action": "input_boolean.toggle", "target": {"entity_id": PRESENCE}},
                ],
            },
            {"id": "d", "alias": "D door light", "triggers": [{"trigger": "state", "entity_id": DOOR, "to": "on"}], "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}]},
        ],
        SIMULATED[:1],
        initial_states={
            PIR: {"state": "off"},
            BUTTON: {"state": "off"},
            DOOR: {"state": "off"},
            PRESENCE: {"state": "off"},
            "automation.d_door_light": {"state": "off", "attributes": {"id": "d", "friendly_name": "D door light"}},
        },
        events=[change(60, PIR, "on"), change(120, BUTTON, "on"), change(180, DOOR, "on")],
        traces="summary",
        # Kept low: without the rule the revived loop runs until this limit stops it.
        time_limit_seconds=30,
    ),
    # B runs A through `automation.trigger` on every change of the boolean A toggles: a loop that runs both away. (Two automations that only `automation.trigger` each other never do: the call keeps the caller running until the other's run ends, so `single` drops the re-entry, `queued` deadlocks and `parallel` stops at its `max`.)
    "trigger_loop": interacting(
        [
            {"id": "a", "alias": "A toggles", "mode": "queued", "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}], "actions": [{"action": "input_boolean.toggle", "target": {"entity_id": PRESENCE}}]},
            {"id": "b", "alias": "B runs A", "mode": "queued", "triggers": [{"trigger": "state", "entity_id": PRESENCE}], "actions": [{"action": "automation.trigger", "target": {"entity_id": "automation.a_toggles"}}]},
        ],
        SIMULATED[:1],
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": "off"}},
        events=[change(60, PIR, "on")],
        traces="summary",
        time_limit_seconds=30,
    ),
    "reload": interacting(
        [
            {
                "id": "a",
                "alias": "A reloads",
                "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
                "actions": [{"action": "input_boolean.reload"}, {"action": "input_boolean.turn_on", "target": {"entity_id": PRESENCE}}],
            }
        ],
        SIMULATED[:1],
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": "off"}},
        events=[change(60, PIR, "on")],
    ),
    "homeassistant_turn_on": interacting(
        [
            {
                "id": "a",
                "alias": "A generic",
                "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on", "id": "pir"}, {"trigger": "state", "entity_id": DOOR, "to": "on", "id": "door"}],
                "actions": [
                    {
                        "choose": [
                            {"conditions": [{"condition": "trigger", "id": "pir"}], "sequence": [{"action": "homeassistant.turn_on", "target": {"entity_id": [PRESENCE, "light.hall"]}}]},
                            {"conditions": [{"condition": "trigger", "id": "door"}], "sequence": [{"action": "homeassistant.turn_off", "target": {"entity_id": "light.hall"}}]},
                        ]
                    }
                ],
            },
            {"id": "c", "alias": "C porch", "triggers": [{"trigger": "state", "entity_id": PRESENCE, "to": "on"}], "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.porch"}}]},
        ],
        SIMULATED[:1],
        initial_states={PIR: {"state": "off"}, DOOR: {"state": "off"}, PRESENCE: {"state": "off"}},
        events=[change(60, PIR, "on"), change(120, DOOR, "on")],
    ),
    # `timer` has no `turn_off`: live, the generic handler skips the timer and the run goes on.
    "generic_without_service": interacting(
        [
            {
                "id": "a",
                "alias": "A all off",
                "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
                "actions": [{"action": "homeassistant.turn_off", "target": {"entity_id": [PRESENCE, TIMER]}}, {"action": "light.turn_on", "target": {"entity_id": LIGHT}}],
            }
        ],
        SIMULATED,
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": "on"}, TIMER: timer_state("idle")},
        events=[change(60, PIR, "on")],
    ),
    "turns_itself_off": interacting(
        [
            {
                "id": "a",
                "alias": "A once",
                "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
                "actions": [{"action": "light.turn_on", "target": {"entity_id": LIGHT}}, {"action": "automation.turn_off", "target": {"entity_id": "automation.a_once"}}],
            }
        ],
        [],
        initial_states={PIR: {"state": "off"}},
        events=[change(60, PIR, "on"), change(61, PIR, "off"), change(120, PIR, "on")],
    ),
    # min above max: Home Assistant's own schema refuses it.
    "helper_fails": interacting(
        [automation_a()],
        [{"entity_id": "input_number.level", "domain": "input_number", "config": {"name": "Level", "min": 10, "max": 0}}],
        initial_states={PIR: {"state": "off"}},
    ),
    "single_automation": scenario(automation_a(), interacting=True, simulated=SIMULATED),
    "simulated_alone": multi([automation_a(), AUTOMATION_B, AUTOMATION_C], simulated=SIMULATED),
    "simulated_on_timeline": interacting([automation_a(), AUTOMATION_B, AUTOMATION_C], SIMULATED, initial_states={PRESENCE: {"state": "off"}}, events=[change(60, PRESENCE, "on")]),
    "not_interacting": multi(
        [automation_a(), AUTOMATION_B, AUTOMATION_C],
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": "off"}, TIMER: timer_state("idle")},
        events=[change(60, PIR, "on")],
    ),
    # A person turns the boolean off from a dashboard at 02:00.
    "kept_boolean": abc_scenario(presence="on", events=[], simulated_inputs=[kept(120, PRESENCE, "off", {"friendly_name": "Evening presence"}, user_id="abc")]),
    # A person starts the timer at 03:00 for 5 minutes, not its configured 10.
    "kept_timer": abc_scenario(
        presence="on", events=[], simulated_inputs=[kept(180, TIMER, "active", {"duration": "0:05:00", "remaining": "0:05:00", "finishes_at": at(185).isoformat()})]
    ),
    # 40 was in range when it was set; today's max is 30.
    "kept_out_of_range": one_helper(
        LEVEL, "input_number", {"name": "Level", "min": 0, "max": 30, "step": 1}, {"state": "10.0", "attributes": {"min": 0, "max": 30}}, [kept(60, LEVEL, "40.0"), kept(120, LEVEL, "20.0")]
    ),
    # `party` was an option when it was chosen; it is gone today.
    "kept_removed_option": one_helper(
        MODE, "input_select", {"name": "House mode", "options": ["home", "away"]}, {"state": "home", "attributes": {"options": ["home", "away"]}}, [kept(60, MODE, "party"), kept(120, MODE, "away")]
    ),
    # 7 was within the maximum when it was set; today's is 5.
    "kept_past_maximum": one_helper(
        VISITS, "counter", {"name": "Visits", "initial": 0, "step": 1, "minimum": 0, "maximum": 5, "restore": True}, {"state": "3"}, [kept(60, VISITS, "7"), kept(120, VISITS, "4")]
    ),
    # No call sets a boolean `unavailable`; the window ends at 06:00, so the last one is outside it.
    "kept_skipped": abc_scenario(events=[], simulated_inputs=[kept(60, PRESENCE, "unavailable"), kept(120, PRESENCE, "on"), kept(360, PRESENCE, "off")]),
    # At 02:00 the PIR's recorded change, a person turning the boolean on, and a bus event, each starting a run of its own automation.
    "kept_same_instant": interacting(
        [
            on_change("pir", PIR),
            on_change("presence", PRESENCE),
            {"id": "button", "alias": "Button", "triggers": [{"trigger": "event", "event_type": "hall_button"}], "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.button"}}]},
        ],
        SIMULATED[:1],
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": "off"}},
        events=[change(120, PIR, "on")],
        simulated_inputs=[kept(120, PRESENCE, "on")],
        bus_events=[{"at": at(120).isoformat(), "event_type": "hall_button", "data": {}}],
    ),
    "kept_not_simulated": interacting([automation_a()], SIMULATED[:1], initial_states={PIR: {"state": "off"}}, simulated_inputs=[kept(60, TIMER, "idle")]),
    "script_chain": interacting(
        [
            {
                "id": "a",
                "alias": "A scripts",
                "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
                "actions": [
                    {"action": "script.turn_on", "target": {"entity_id": ["script.x", "script.y"]}},
                    {"action": "script.x"},
                    {"action": "script.turn_off", "target": {"entity_id": "script.z"}},
                ],
            },
            {"id": "b", "alias": "B scripts", "triggers": [{"trigger": "state", "entity_id": DOOR, "to": "on"}], "actions": [{"action": "script.y"}]},
        ],
        [],
        initial_states={PIR: {"state": "off"}, DOOR: {"state": "off"}},
        events=[change(60, PIR, "on"), change(61, PIR, "off"), change(120, PIR, "on"), change(180, DOOR, "on")],
    ),
}
# The same automations replayed independently: their script calls are only recorded, as always, and nothing is said about them.
CASES["script_not_interacting"] = {key: value for key, value in CASES["script_chain"].items() if key not in ("interacting", "simulated")}


@pytest.fixture(scope="module")
def results() -> dict[str, dict[str, Any]]:
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = dict(zip(CASES, pool.map(run_child, CASES.values()), strict=True))
    for name, (code, result, stderr) in outcomes.items():
        assert code == 0, f"{name}: exit {code}\n{stderr[-4000:]}"
        assert result is not None, f"{name}: no result\n{stderr[-4000:]}"
    return {name: result for name, (_, result, _) in outcomes.items()}


def test_chain_runs_through_real_helpers(results):
    result = results["chain"]
    assert result["error"] is None, result["error"]
    assert runs(result) == [(at(60), 0), (at(70), 1), (at(70), 2)]
    assert ("light", "turn_off") in {(call["domain"], call["service"]) for call in result["service_calls"] if call["automation"] == 2}
    assert states(result, TIMER) == ["idle", "active", "idle"]
    assert states(result, PRESENCE) == ["off", "on", "off"]
    assert all(call["executed"] for call in result["service_calls"] if call["domain"] in ("input_boolean", "timer"))
    assert not any(call["executed"] for call in result["service_calls"] if call["domain"] == "light")
    assert not any("nested" in call for call in result["service_calls"])


def test_edited_timer_duration_moves_the_downstream_runs(results):
    assert run_starts(results["longer_timer"]) == [at(60), at(75), at(75)]


def test_running_timer_at_window_start_resumes(results):
    result = results["running_timer"]
    assert result["error"] is None, result["error"]
    assert runs(result) == [(at(4), 1), (at(4), 2)]
    assert states(result, TIMER) == ["active", "idle"]
    assert states(result, PRESENCE) == ["on", "off"]


def test_paused_timer_at_window_start_keeps_remaining(results):
    result = results["paused_timer"]
    assert result["error"] is None, result["error"]
    assert runs(result) == [(at(60), 0), (at(63), 1), (at(63), 2)]
    assert states(result, TIMER) == ["paused", "active", "idle"]


def test_overdue_timer_at_window_start_finishes_at_start(results):
    result = results["overdue_timer"]
    assert result["error"] is None, result["error"]
    # Its `timer.finished` fires before the automations attach, so B misses it, as live automations do after a restart: they attach once Home Assistant has started.
    assert runs(result) == []
    assert states(result, TIMER) == ["idle"]
    assert states(result, PRESENCE) == ["on"]


def test_chain_automation_off_at_start_is_turned_on_by_another(results):
    result = results["off_at_start"]
    assert result["error"] is None, result["error"]
    # The door at 00:30 finds B still off; A turns it on at 01:00, and the door at 02:00 runs it.
    assert runs(result) == [(at(60), 0), (at(120), 1)]
    (turn_on,) = [call for call in result["service_calls"] if call["domain"] == "automation"]
    assert turn_on["executed"] is True
    assert not any(call["executed"] for call in result["service_calls"] if call["domain"] == "light")


def test_homeassistant_turn_off_on_a_chain_automation_turns_it_off(results):
    result = results["generic_turn_off"]
    assert result["error"] is None, result["error"]
    # B fires for the door at 00:30; A turns it off at 01:00, so the door at 02:00 finds it off.
    assert runs(result) == [(at(30), 1), (at(60), 0)]
    shape = [(f"{call['domain']}.{call['service']}", call["executed"], call.get("nested", False)) for call in result["service_calls"] if call["automation"] == 0]
    assert shape == [("homeassistant.turn_off", True, False), ("automation.turn_off", True, True)]


def test_ping_pong_between_chain_automations_is_a_runaway_loop(results):
    result = results["ping_pong"]
    assert result["error"] is None, result["error"]
    assert "runaway_loop" in codes(result)
    # Each is turned off at its own count, as the engine's docstring says.
    assert [(item["entity_id"], item["error"] and item["error"]["code"]) for item in result["automations"]] == [("automation.a_off", "runaway_loop"), ("automation.b_on", "runaway_loop")]


def test_a_runaway_automation_stays_off_when_another_turns_it_on(results):
    result = results["revived_runaway"]
    assert result["error"] is None, result["error"]
    assert "time_limit" not in codes(result)
    assert [item["error"] and item["error"]["code"] for item in result["automations"]] == ["runaway_loop", "runaway_loop", None, None]
    # After the loop at 01:00, only C and the D it triggers (02:00) and D for the door (03:00) run: A and B stayed off and unrun through C's calls and the toggle that would have restarted them.
    assert [(started, index) for started, index in runs(result) if started > at(60)] == [(at(120), 2), (at(120), 3), (at(180), 3)]
    calls = {(call["domain"], call["service"]): call["executed"] for call in result["service_calls"] if call["automation"] == 2}
    # A call naming only a runaway automation is not executed; one naming others too still is, for them.
    assert calls == {("automation", "toggle"): False, ("automation", "turn_on"): True, ("automation", "trigger"): True, ("input_boolean", "toggle"): True}


def test_a_runaway_automation_is_not_run_by_automation_trigger(results):
    result = results["trigger_loop"]
    assert result["error"] is None, result["error"]
    assert "time_limit" not in codes(result)
    assert [item["error"] and item["error"]["code"] for item in result["automations"]] == ["runaway_loop", "runaway_loop"]
    # A runs no more once it is turned off: B's later `automation.trigger` calls on it are recorded, not executed.
    assert [item["run_count"] for item in result["automations"]] == [MAX_RUNS_PER_INSTANT, MAX_RUNS_PER_INSTANT]
    executed = [call["executed"] for call in result["service_calls"] if call["domain"] == "automation"]
    assert executed[0] is True and executed[-1] is False


def test_reload_calls_are_never_executed(results):
    result = results["reload"]
    assert result["error"] is None, result["error"]
    executed = {(call["domain"], call["service"]): call["executed"] for call in result["service_calls"]}
    assert executed == {("input_boolean", "reload"): False, ("input_boolean", "turn_on"): True}
    # Still there after the reload, so the turn_on reached it.
    assert states(result, PRESENCE) == ["off", "on"]


def test_homeassistant_turn_on_executes_when_it_targets_a_simulated_entity(results):
    result = results["homeassistant_turn_on"]
    assert result["error"] is None, result["error"]
    shape = [(ts(call["at"]), call["automation"], f"{call['domain']}.{call['service']}", call["executed"], call.get("nested", False)) for call in result["service_calls"]]
    # Its handler's per-domain calls go through the same execute-or-record rule and are marked nested; the run C starts from the boolean's change is its own. The handler gathers its per-domain calls, and C's run starts from the first of them, so C's `light.turn_on` may be recorded before or after the handler's (2026.2.3 on Python 3.13 records it after, 2026.10 on Python 3.14 before): sorted by automation too.
    assert sorted(shape, key=lambda item: (item[0], item[2], item[1])) == [
        (at(60), 0, "homeassistant.turn_on", True, False),
        (at(60), 0, "input_boolean.turn_on", True, True),
        (at(60), 0, "light.turn_on", False, True),
        (at(60), 1, "light.turn_on", False, False),
        # Targeting no simulated entity, it is only recorded, as without `interacting`.
        (at(120), 0, "homeassistant.turn_off", False, False),
    ]
    assert states(result, PRESENCE) == ["off", "on"]


def test_a_nested_call_to_a_service_the_helper_lacks_is_only_recorded(results):
    result = results["generic_without_service"]
    assert result["error"] is None, result["error"]
    assert [(ts(run["started"]), run["outcome"]) for run in result["runs"]] == [(at(60), "fired")]
    shape = sorted((f"{call['domain']}.{call['service']}", call["executed"], call.get("nested", False)) for call in result["service_calls"])
    assert shape == [
        ("homeassistant.turn_off", True, False),
        ("input_boolean.turn_off", True, True),
        ("light.turn_on", False, False),
        ("timer.turn_off", False, True),
    ]
    assert states(result, PRESENCE) == ["on", "off"]


def test_an_automation_turning_itself_off_is_turned_off(results):
    result = results["turns_itself_off"]
    assert result["error"] is None, result["error"]
    assert runs(result) == [(at(60), 0)]
    assert "self_service_call" not in codes(result)


def test_a_helper_that_does_not_set_up_is_helper_failed(results):
    error = results["helper_fails"]["error"]
    assert error["code"] == "helper_failed"
    assert "input_number.level" in error["message"]


async def test_a_ui_helpers_registry_entry_gives_way_to_the_simulated_helper(hass: HomeAssistant):
    """A UI helper's registry entry (unique id = its storage id) holds the entity id; the simulated YAML helper must still come up under it, not as `<entity id>_2`."""
    er.async_get(hass).async_get_or_create("input_boolean", "input_boolean", "a1b2c3", suggested_object_id="evening_presence")
    built = abc_scenario()
    timeline = list(dict.fromkeys([*built["initial_states"], *(event["entity_id"] for event in built["events"])]))
    built["registry"] = history.async_registry_snapshot(hass, built["automations"][0], timeline)
    assert PRESENCE in [entry["entity_id"] for entry in built["registry"]["entities"]]
    code, result, stderr = await asyncio.get_running_loop().run_in_executor(None, run_child, built)
    assert code == 0, stderr[-4000:]
    assert result["error"] is None, result["error"]
    assert states(result, PRESENCE) == ["off", "on", "off"]
    assert runs(result) == [(at(60), 0), (at(70), 1), (at(70), 2)]


def test_interacting_without_automations_is_invalid_scenario(results):
    assert results["single_automation"]["error"]["code"] == "invalid_scenario"
    assert "interacting" in results["single_automation"]["error"]["message"]


def test_simulated_without_interacting_is_invalid_scenario(results):
    assert results["simulated_alone"]["error"]["code"] == "invalid_scenario"
    assert "simulated" in results["simulated_alone"]["error"]["message"]


def test_timeline_events_on_simulated_entities_are_invalid_scenario(results):
    error = results["simulated_on_timeline"]["error"]
    assert error["code"] == "invalid_scenario"
    assert PRESENCE in error["message"] and "simulated_inputs" in error["message"]


def test_without_interacting_calls_are_recorded_only(results):
    result = results["not_interacting"]
    assert result["error"] is None, result["error"]
    assert runs(result) == [(at(60), 0)]
    assert [call["executed"] for call in result["service_calls"]] == [False, False]
    assert result["helper_states"] == {}


def test_kept_manual_change_on_a_simulated_boolean_is_applied(results):
    result = results["kept_boolean"]
    assert result["error"] is None, result["error"]
    # Applied as the dashboard's call, recorded like any call to the helper, in the person's context.
    assert kept_calls(result) == [(at(120), "input_boolean.turn_off", {"entity_id": PRESENCE}, True, None, None, "abc")]
    assert states(result, PRESENCE) == ["on", "off"]
    assert runs(result) == [(at(120), 2)]
    # C's trigger sees the person in `trigger.to_state.context.user_id`, as a condition testing it would.
    assert trigger_to_state(result["runs"][0])["context"]["user_id"] == "abc"
    assert codes(result) == []


def test_kept_manual_timer_start_uses_recorded_finishes_at(results):
    result = results["kept_timer"]
    assert result["error"] is None, result["error"]
    assert kept_calls(result) == [(at(180), "timer.start", {"entity_id": TIMER, "duration": "00:05:00"}, True, None, None, None)]
    # B runs when the timer finishes 5 minutes later, though its config says 10, and C follows.
    assert runs(result) == [(at(185), 1), (at(185), 2)]
    assert states(result, TIMER) == ["idle", "active", "idle"]
    assert codes(result) == []


def test_out_of_range_input_number_value_is_skipped_with_a_warning(results):
    result = results["kept_out_of_range"]
    assert result["error"] is None, result["error"]
    ((when, message),) = skipped(result)
    assert when == at(60)
    assert LEVEL in message and "40" in message
    # The replay goes on: the later input applies and the automation follows it.
    assert states(result, LEVEL) == ["10.0", "20.0"]
    assert runs(result) == [(at(120), 0)]
    assert [(when, service, executed) for when, service, _, executed, *_ in kept_calls(result)] == [(at(60), "input_number.set_value", True), (at(120), "input_number.set_value", True)]


def test_removed_input_select_option_is_skipped_with_a_warning(results):
    result = results["kept_removed_option"]
    assert result["error"] is None, result["error"]
    ((when, message),) = skipped(result)
    assert when == at(60)
    assert MODE in message and "party" in message
    assert states(result, MODE) == ["home", "away"]
    assert runs(result) == [(at(120), 0)]


def test_counter_value_past_its_maximum_is_skipped_with_a_warning(results):
    result = results["kept_past_maximum"]
    assert result["error"] is None, result["error"]
    ((when, message),) = skipped(result)
    assert when == at(60)
    assert VISITS in message and "7" in message
    assert states(result, VISITS) == ["3", "4"]
    assert runs(result) == [(at(120), 0)]


def test_kept_input_that_no_call_produces_is_skipped_with_a_warning(results):
    result = results["kept_skipped"]
    assert result["error"] is None, result["error"]
    ((when, message),) = skipped(result)
    assert when == at(60)
    assert PRESENCE in message and "unavailable" in message
    assert states(result, PRESENCE) == ["off", "on"]
    assert [call[1] for call in kept_calls(result)] == ["input_boolean.turn_on"]


def test_kept_input_outside_the_window_is_not_applied(results):
    result = results["kept_skipped"]
    (warning,) = [warning for warning in result["warnings"] if warning["code"] == "event_outside_window"]
    assert "simulated_inputs[2]" in warning["message"] and PRESENCE in warning["message"]


def test_kept_input_comes_after_the_state_writes_and_before_the_bus_events_of_its_instant(results):
    result = results["kept_same_instant"]
    assert result["error"] is None, result["error"]
    # Runs in the order they started: the state write's, the kept input's, the bus event's.
    assert runs(result) == [(at(120), 0), (at(120), 1), (at(120), 2)]


def test_kept_input_on_an_entity_not_simulated_is_invalid_scenario(results):
    error = results["kept_not_simulated"]["error"]
    assert error["code"] == "invalid_scenario"
    assert "simulated_inputs[0]" in error["message"] and TIMER in error["message"]


def test_script_call_in_a_chain_warns_once_per_script(results):
    result = results["script_chain"]
    assert result["error"] is None, result["error"]
    assert runs(result) == [(at(60), 0), (at(120), 0), (at(180), 1)]
    warnings = [(ts(warning["at"]), warning["automation"], warning["message"]) for warning in result["warnings"] if warning["code"] == "chain_through_script"]
    # Once per script, for the first call naming it, whichever automation makes the next; stopping a script runs nothing, so `script.z` is not named.
    assert warnings == [
        (at(60), 0, "automations[0]: automation.a_scripts calls script.x: the replay records it and does not run it, so whatever it changes is not simulated"),
        (at(60), 0, "automations[0]: automation.a_scripts calls script.y: the replay records it and does not run it, so whatever it changes is not simulated"),
    ]
    assert not any(call["executed"] for call in result["service_calls"])


def test_script_calls_without_interacting_are_not_warned_about(results):
    result = results["script_not_interacting"]
    assert result["error"] is None, result["error"]
    assert runs(result) == [(at(60), 0), (at(120), 0), (at(180), 1)]
    assert "chain_through_script" not in codes(result)


async def area_call_result(hass: HomeAssistant, held: list[str]) -> dict[str, Any]:
    """A turns off, by area, the `hall` area, which holds `held` (registered entities); C follows the boolean going off."""
    area = ar.async_get(hass).async_create("Hall")
    ent_reg = er.async_get(hass)
    for entity_id in held:
        domain, object_id = entity_id.split(".")
        ent_reg.async_get_or_create(domain, "test", object_id, suggested_object_id=object_id)
        ent_reg.async_update_entity(entity_id, area_id=area.id)
    by_area = {
        "id": "a",
        "alias": "A hall off",
        "triggers": [{"trigger": "state", "entity_id": PIR, "to": "on"}],
        "actions": [{"action": "homeassistant.turn_off", "target": {"area_id": area.id}}],
    }
    built = interacting(
        [by_area, AUTOMATION_C],
        SIMULATED[:1],
        initial_states={PIR: {"state": "off"}, PRESENCE: {"state": "on", "attributes": {"friendly_name": "Evening presence"}}},
        events=[change(60, PIR, "on")],
    )
    built["registry"] = history.async_registry_snapshot(hass, built["automations"][0], [PIR, PRESENCE, *held])
    code, result, stderr = await asyncio.get_running_loop().run_in_executor(None, run_child, built)
    assert code == 0, stderr[-4000:]
    assert result["error"] is None, result["error"]
    return result


async def test_homeassistant_call_by_area_executes_for_simulated_boolean(hass: HomeAssistant):
    result = await area_call_result(hass, [PRESENCE, "light.hall_lamp"])
    assert states(result, PRESENCE) == ["on", "off"]
    assert runs(result) == [(at(60), 0), (at(60), 1)]
    (call,) = [call for call in result["service_calls"] if call["domain"] == "homeassistant"]
    assert call["executed"] is True


async def test_homeassistant_call_by_area_without_simulated_entities_is_recorded_only(hass: HomeAssistant):
    result = await area_call_result(hass, ["light.hall_lamp"])
    assert states(result, PRESENCE) == ["on"]
    assert runs(result) == [(at(60), 0)]
    (call,) = [call for call in result["service_calls"] if call["domain"] == "homeassistant"]
    assert call["executed"] is False
