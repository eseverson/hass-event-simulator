"""The chain: which automations an edit to the root sets off through helpers, timers, events and `automation.*` calls, and which helpers a replay of them simulates."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)
from sqlalchemy.exc import OperationalError

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.helpers import area_registry as ar, entity_registry as er, label_registry as lr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.event_simulator import attribution, chain, history
from custom_components.event_simulator.chain import Node, Writes, async_get_chain, build_chain, build_chains, config_writes
from custom_components.event_simulator.history import SimulatorError

# The issue's A: on motion, turns the evening boolean on and starts the hall timer; also a device light, an event and calls to another automation and a script.
A_CONFIG: dict[str, Any] = {
    "id": "a",
    "alias": "A",
    "triggers": [{"trigger": "state", "entity_id": "binary_sensor.hall_motion", "to": "on"}],
    "actions": [
        {"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.evening_presence"}},
        {"action": "timer.start", "data": {"entity_id": "timer.hall_occupancy"}},
        {"action": "light.turn_on", "target": {"entity_id": "light.hall"}},
        {"event": "hall_occupied", "event_data": {"room": "hall"}},
        {"action": "automation.trigger", "entity_id": "automation.c"},
    ],
}


def writes(**fields: Any) -> Writes:
    """Writes with the given fields as frozensets (templated as given)."""
    return Writes(**{key: value if key == "templated" else frozenset(value) for key, value in fields.items()})


def node(reads: tuple[str, ...] = (), writes_: Writes | None = None, events: tuple[tuple[str, dict], ...] = ()) -> Node:
    return Node(reads=frozenset(reads), writes=writes_ or Writes(), event_triggers=events)


# A starts the hall timer and turns the evening boolean on; B turns the boolean off when the timer finishes; C turns the lights off when the boolean goes off.
ABC_NODES = {
    "automation.a": node(("binary_sensor.hall_motion",), writes(entities={"input_boolean.evening_presence", "timer.hall_occupancy"})),
    "automation.b": node((), writes(entities={"input_boolean.evening_presence"}), (("timer.finished", {"entity_id": "timer.hall_occupancy"}),)),
    "automation.c": node(("input_boolean.evening_presence",)),
    "automation.unrelated": node(("input_boolean.other",), writes(entities={"input_boolean.other"})),
}


def test_config_writes_reads_targets_events_and_automation_calls():
    found = config_writes(A_CONFIG)

    assert found.entities == {"input_boolean.evening_presence", "timer.hall_occupancy"}
    assert found.events == {"hall_occupied"}
    assert found.automations == {"automation.c"}
    assert found.scripts == frozenset()
    assert found.templated == ()


def test_config_writes_counts_only_what_the_call_reaches():
    """A `homeassistant.turn_on` writes the input_booleans it names (the only helper with that service) and acts on automations and scripts; script calls run scripts, except `turn_off`."""
    config = {
        "actions": [
            {"action": "homeassistant.turn_on", "target": {"entity_id": ["input_boolean.guest", "timer.t", "automation.b", "script.s", "light.x"]}},
            {"action": "script.turn_off", "target": {"entity_id": "script.off"}},
            {"action": "script.announce"},
            {"if": [{"condition": "state", "entity_id": "input_boolean.guard", "state": "on"}], "then": [{"action": "counter.increment", "entity_id": "counter.c, counter.d"}]},
            {"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.disabled"}, "enabled": False},
        ]
    }

    found = config_writes(config)

    assert found.entities == {"input_boolean.guest", "counter.c", "counter.d"}
    assert found.automations == {"automation.b"}
    assert found.scripts == {"script.s", "script.announce"}


def test_config_writes_reads_scene_calls():  # ruling R23
    """A scene call sets entities in the caller's context, which the sandbox only records: `scene.turn_on` (or `homeassistant.turn_on`) names its scenes, `scene.apply` sets its own; `scene.create` sets nothing."""
    config = {
        "actions": [
            {"action": "scene.turn_on", "target": {"entity_id": "scene.night"}},
            {"action": "homeassistant.turn_on", "target": {"entity_id": ["scene.evening", "input_boolean.x"]}},
            {"action": "scene.apply", "data": {"entities": {"input_boolean.y": "on"}}},
            {"action": "scene.create", "data": {"scene_id": "snapshot", "snapshot_entities": ["light.hall"]}},
        ]
    }

    found = config_writes(config)

    assert found.scenes == {"scene.night", "scene.evening", "scene.apply"}
    assert found.entities == {"input_boolean.x"}


def test_config_writes_flags_templated_helper_target():  # Review Focus 1
    config = {"actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.{{ room }}"}}]}

    assert config_writes(config).templated == ("actions/0",)


def test_device_targets_do_not_link_automations():
    """light.hall lives in the sandbox only as recorded history, so A writing it never reaches B."""
    nodes = {
        "automation.a": node((), config_writes({"actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}]})),
        "automation.b": node(("light.hall",)),
    }

    members = build_chain("automation.a", nodes, ()).members

    assert members == ["automation.a"]


def test_build_chain_follows_helpers_timer_events_and_calls():
    members, reasons, left_out, *_ = build_chain("automation.a", ABC_NODES, ())

    assert members == ["automation.a", "automation.b", "automation.c"]
    assert reasons["automation.a"] == []
    assert reasons["automation.b"] == [{"kind": "timer_event", "event_type": "timer.finished", "entity_id": "timer.hall_occupancy", "written_by": "automation.a"}]
    assert reasons["automation.c"] == [
        {"kind": "reads", "entity_id": "input_boolean.evening_presence", "written_by": "automation.a"},
        {"kind": "reads", "entity_id": "input_boolean.evening_presence", "written_by": "automation.b"},
    ]
    assert left_out == []


def test_build_chain_matches_event_data_and_follows_calls():
    """An event links only to triggers whose `event_data` it matches; a call to `automation.*` links to the automation it names."""
    a = config_writes({"actions": [{"event": "doorbell", "event_data": {"door": "front", "extra": 1}}, {"action": "automation.turn_off", "target": {"entity_id": "automation.e"}}]})
    nodes = {
        "automation.a": node((), a),
        "automation.front": node((), events=(("doorbell", {"door": "front"}),)),
        "automation.back": node((), events=(("doorbell", {"door": "back"}),)),
        "automation.any": node((), events=(("doorbell", {}),)),
        "automation.e": node(),
    }

    members, reasons, *_ = build_chain("automation.a", nodes, ())

    assert members == ["automation.a", "automation.any", "automation.e", "automation.front"]
    assert reasons["automation.front"] == [{"kind": "event", "event_type": "doorbell", "written_by": "automation.a"}]
    assert reasons["automation.e"] == [{"kind": "calls", "entity_id": "automation.e", "written_by": "automation.a"}]


def test_build_chain_exclude_cuts_what_only_it_reached():
    """b is dropped: d, reached only through b, goes with it; e, also reached through c, stays."""
    nodes = {
        "automation.a": node((), writes(entities={"input_boolean.ab", "input_boolean.ac"})),
        "automation.b": node(("input_boolean.ab",), writes(entities={"input_boolean.bd", "input_boolean.e"})),
        "automation.c": node(("input_boolean.ac",), writes(entities={"input_boolean.e"})),
        "automation.d": node(("input_boolean.bd",)),
        "automation.e": node(("input_boolean.e",)),
    }

    members, reasons, *_ = build_chain("automation.a", nodes, ["automation.b"])

    assert members == ["automation.a", "automation.c", "automation.e"]
    assert reasons["automation.e"] == [{"kind": "reads", "entity_id": "input_boolean.e", "written_by": "automation.c"}]


def test_build_chain_never_excludes_the_root():
    members = build_chain("automation.a", ABC_NODES, ["automation.a"]).members

    assert members[0] == "automation.a"


def test_build_chain_cap_leaves_out_farthest_first():
    nodes = {
        "automation.a": node((), writes(entities={"input_boolean.b", "input_boolean.c"})),
        "automation.b": node(("input_boolean.b",), writes(entities={"input_boolean.d"})),
        "automation.c": node(("input_boolean.c",), writes(entities={"input_boolean.e"})),
        "automation.d": node(("input_boolean.d",)),
        "automation.e": node(("input_boolean.e",)),
    }

    members, reasons, left_out, *_ = build_chain("automation.a", nodes, (), cap=3)

    assert members == ["automation.a", "automation.b", "automation.c"]
    assert left_out == ["automation.d", "automation.e"]
    assert set(reasons) == set(members)


# Z feeds A, A feeds root (the upstream tests' chain of two hops).
ZAR_NODES = {
    "automation.z": node((), writes(entities={"input_boolean.z"})),
    "automation.a": node(("input_boolean.z",), writes(entities={"input_boolean.a"})),
    "automation.root": node(("input_boolean.a",)),
}


def test_build_chain_reports_roles_and_upstream_count():
    result = build_chain("automation.c", ABC_NODES, ())

    assert result.members == ["automation.c"]
    assert result.roles == {"automation.c": "root"}
    assert result.upstream_count == 2


def test_build_chain_upstream_takes_in_ancestors_transitively():
    result = build_chain("automation.c", ABC_NODES, (), upstream=True)

    assert result.members[0] == "automation.c"
    assert set(result.members) == {"automation.c", "automation.a", "automation.b"}
    assert result.roles["automation.a"] == result.roles["automation.b"] == "upstream"
    assert {"kind": "reads", "entity_id": "input_boolean.evening_presence", "written_by": "automation.a", "read_by": "automation.c"} in result.reasons["automation.a"]


def test_build_chain_upstream_two_hops():
    result = build_chain("automation.root", ZAR_NODES, (), upstream=True)

    assert result.members == ["automation.root", "automation.a", "automation.z"]
    assert result.upstream_count == 2
    assert result.reasons["automation.z"] == [{"kind": "reads", "entity_id": "input_boolean.z", "written_by": "automation.z", "read_by": "automation.a"}]


def test_build_chain_upstream_respects_exclude():
    result = build_chain("automation.root", ZAR_NODES, ("automation.a",), upstream=True)

    assert result.members == ["automation.root"]
    assert result.upstream_count == 0


def test_build_chain_loop_member_is_downstream_not_upstream():
    nodes = {
        "automation.a": node(("input_boolean.r",), writes(entities={"input_boolean.a"})),
        "automation.root": node(("input_boolean.a",), writes(entities={"input_boolean.r"})),
    }

    result = build_chain("automation.root", nodes, (), upstream=True)

    assert result.roles == {"automation.root": "root", "automation.a": "downstream"}
    assert result.upstream_count == 0


def test_build_chain_include_adds_seed_and_follows_its_downstream():
    result = build_chain("automation.c", ABC_NODES, (), include=("automation.a",))

    assert result.members == ["automation.c", "automation.a", "automation.b"]
    assert result.roles == {"automation.c": "root", "automation.a": "added", "automation.b": "downstream"}
    assert result.reasons["automation.a"][0] == {"kind": "added"}


def test_build_chain_exclude_beats_include():
    result = build_chain("automation.c", ABC_NODES, ("automation.a",), include=("automation.a",))

    assert "automation.a" not in result.members


def test_build_chain_cap_fills_upstream_last():
    nodes = {
        "automation.u": node((), writes(entities={"input_boolean.u"})),
        "automation.root": node(("input_boolean.u",), writes(entities={"input_boolean.d"})),
        "automation.d": node(("input_boolean.d",)),
    }

    result = build_chain("automation.root", nodes, (), cap=2, upstream=True)

    assert result.members == ["automation.root", "automation.d"]
    assert result.left_out == ["automation.u"]


def test_build_chains_upstream_count_from_first_graph():  # ruling R22
    """The root's ancestor is only in the second graph: the count is the first graph's, and the union still takes the ancestor in."""
    first = {"automation.root": node(("input_boolean.u",)), "automation.u": node()}
    second = {"automation.root": node(("input_boolean.u",)), "automation.u": node((), writes(entities={"input_boolean.u"}))}

    assert build_chains("automation.root", [first, second], ()).upstream_count == 0
    result = build_chains("automation.root", [first, second], (), upstream=True)

    assert result.members == ["automation.root", "automation.u"]
    assert result.roles["automation.u"] == "upstream"
    assert result.upstream_count == 0


def test_build_chain_upstream_walks_through_a_loop_member():
    nodes = {
        "automation.root": node(("input_boolean.l",), writes(entities={"input_boolean.r"})),
        "automation.l": node(("input_boolean.r", "input_boolean.y"), writes(entities={"input_boolean.l"})),
        "automation.y": node((), writes(entities={"input_boolean.y"})),
    }

    result = build_chain("automation.root", nodes, (), upstream=True)

    assert result.members == ["automation.root", "automation.l", "automation.y"]
    assert result.roles == {"automation.root": "root", "automation.l": "downstream", "automation.y": "upstream"}
    assert result.upstream_count == 1


def test_build_chain_ignores_an_include_of_the_root_or_of_an_unknown_automation_and_repeats():
    result = build_chain("automation.c", ABC_NODES, (), include=("automation.c", "automation.nope", "automation.unrelated", "automation.unrelated"))

    assert result.members == ["automation.c", "automation.unrelated"]
    assert result.roles["automation.unrelated"] == "added"


def test_build_chain_cap_cuts_added_automations_in_order():
    result = build_chain("automation.c", ABC_NODES, (), cap=2, include=("automation.unrelated", "automation.a"))

    assert result.members == ["automation.c", "automation.unrelated"]
    assert result.left_out == ["automation.a", "automation.b"]


# The probe of ruling R22: A turns input_boolean.evening on, which B reads; the edit retargets A's write to input_boolean.other.
LIVE_A = {"triggers": [{"trigger": "state", "entity_id": "binary_sensor.pir", "to": "on"}], "actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.evening"}}]}
EDITED_A = {"triggers": LIVE_A["triggers"], "actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.other"}}]}


def subtractive_graphs() -> tuple[dict[str, Node], dict[str, Node]]:
    """The edited graph and the live one of the probe."""
    b = node(("input_boolean.evening",), config_writes({"actions": [{"action": "light.turn_off", "target": {"entity_id": "light.x"}}]}))
    live = {"automation.a": node(("binary_sensor.pir",), config_writes(LIVE_A)), "automation.b": b}
    return {**live, "automation.a": node(("binary_sensor.pir",), config_writes(EDITED_A))}, live


def test_build_chains_keeps_what_an_edit_no_longer_reaches():  # ruling R22
    """The edited graph alone loses B, so neither replay would run it; the union keeps B, whose runs the edit then shows as lost."""
    edited, live = subtractive_graphs()
    assert build_chain("automation.a", edited, ()).members == ["automation.a"]

    members, reasons, left_out, *_ = build_chains("automation.a", [edited, live], ())

    assert members == ["automation.a", "automation.b"]
    assert reasons["automation.b"] == [{"kind": "reads", "entity_id": "input_boolean.evening", "written_by": "automation.a"}]
    assert left_out == []


def test_build_chains_puts_the_first_graphs_members_first_and_caps_the_union():  # ruling R22
    """The edit makes A write ac instead of ab: c (edited graph) comes before b (live graph only), and the cap leaves b out; reasons from both graphs, only from members."""
    edited = {
        "automation.a": node((), writes(entities={"input_boolean.ac"})),
        "automation.b": node(("input_boolean.ab",), writes(entities={"input_boolean.c2"})),
        "automation.c": node(("input_boolean.ac", "input_boolean.c2")),
    }
    live = {**edited, "automation.a": node((), writes(entities={"input_boolean.ab"}))}

    assert build_chains("automation.a", [edited, live], ()).members == ["automation.a", "automation.c", "automation.b"]
    members, reasons, left_out, *_ = build_chains("automation.a", [edited, live], (), cap=2)

    assert (members, left_out) == (["automation.a", "automation.c"], ["automation.b"])
    assert reasons["automation.c"] == [{"kind": "reads", "entity_id": "input_boolean.ac", "written_by": "automation.a"}]
    full = build_chains("automation.a", [edited, live], ()).reasons
    assert full["automation.c"] == [
        {"kind": "reads", "entity_id": "input_boolean.ac", "written_by": "automation.a"},
        {"kind": "reads", "entity_id": "input_boolean.c2", "written_by": "automation.b"},
    ]


# --- live side -----------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
async def detach_automations(hass: HomeAssistant):
    """Turn every automation off after the test, so a pending trigger leaves no timer behind."""
    yield
    if hass.services.has_service("automation", "turn_off"):
        await hass.services.async_call("automation", "turn_off", {"entity_id": "all"}, blocking=True)


@pytest.fixture
def lights(hass: HomeAssistant) -> None:
    """`light.turn_on` / `turn_off` that write the light's state in the call's context, which is the calling run's, as a device integration does."""

    def register(state: str) -> None:
        @callback
        def handle(call: ServiceCall) -> None:
            for entity_id in call.data["entity_id"]:
                hass.states.async_set(entity_id, state, context=call.context)

        hass.services.async_register("light", f"turn_{state}", handle)

    register("on")
    register("off")


@pytest.fixture
def start(freezer: FrozenDateTimeFactory) -> datetime:
    """The window start, an hour ahead; the clock stands ten minutes before it."""
    start = dt_util.utcnow().replace(microsecond=0) + timedelta(hours=1)
    freezer.move_to(start - timedelta(minutes=10))
    return start


def automation(object_id: str, triggers: list[dict[str, Any]], actions: list[dict[str, Any]], **extra: Any) -> dict[str, Any]:
    return {"id": object_id, "alias": object_id.upper(), "triggers": triggers, "actions": actions, **extra}


def on(entity_id: str) -> dict[str, Any]:
    return {"trigger": "state", "entity_id": entity_id, "to": "on"}


def turn_on(entity_id: str, domain: str = "input_boolean") -> dict[str, Any]:
    return {"action": f"{domain}.turn_on", "target": {"entity_id": entity_id}}


async def setup(hass: HomeAssistant, automations: list[dict[str, Any]], **helpers: dict[str, Any]) -> None:
    """The helper domains (`input_boolean={...}`, `timer={...}`, ...), then the automations."""
    for domain, config in helpers.items():
        assert await async_setup_component(hass, domain, {domain: config})
    assert await async_setup_component(hass, "automation", {"automation": automations})
    await hass.async_block_till_done()


async def user_turns(hass: HomeAssistant, service: str, entity_id: str) -> None:
    await hass.services.async_call("input_boolean", service, {"entity_id": entity_id}, blocking=True)
    # A run another run's write starts begins a loop turn later.
    await hass.async_block_till_done()
    await hass.async_block_till_done()


async def chain_after_window(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime, root: str, **kwargs: Any) -> dict[str, Any]:
    """The hour-long window's chain, read after the clock has left it."""
    end = start + timedelta(hours=1)
    freezer.move_to(end + timedelta(minutes=1))
    await async_wait_recording_done(hass)
    return await async_get_chain(hass, root, start, end, **kwargs)


def window() -> tuple[datetime, datetime]:
    now = dt_util.utcnow()
    return now - timedelta(hours=1), now


def codes(result: dict[str, Any]) -> list[str]:
    return [warning["code"] for warning in result["warnings"]]


async def test_config_reads_takes_triggers_conditions_and_templates_but_not_targets(hass: HomeAssistant):
    config = {
        "triggers": [
            {"trigger": "numeric_state", "entity_id": "sensor.temp", "above": "input_number.limit"},
            # A trigger's own target is what it watches.
            {"trigger": "light.turned_on", "target": {"entity_id": "light.porch"}},
            {"trigger": "device", "device_id": "dev1", "domain": "binary_sensor", "entity_id": "binary_sensor.dev_trigger", "type": "opened"},
        ],
        "conditions": [{"condition": "template", "value_template": "{{ is_state('input_boolean.guest', 'on') }}"}],
        "actions": [
            {"if": [{"condition": "state", "entity_id": "input_boolean.guard", "state": "on"}], "then": [turn_on("light.x", "light")]},
            {"wait_for_trigger": [{"trigger": "state", "entity_id": "binary_sensor.door"}]},
            {"choose": [{"conditions": [{"condition": "state", "entity_id": "input_select.mode", "state": "away"}], "sequence": [{"action": "input_boolean.turn_on", "entity_id": "input_boolean.legacy"}]}]},
            {"action": "notify.notify", "data": {"message": "{{ states('sensor.outdoor') }}"}},
            {"event": "ping", "event_data": {"entity_id": "input_boolean.payload"}},
            # A device action's entity is what it acts on.
            {"device_id": "dev1", "domain": "light", "entity_id": "light.dev_action_target", "type": "turn_on"},
        ],
    }
    hass.states.async_set("input_boolean.guest", "off")
    hass.states.async_set("sensor.outdoor", "5")

    assert history.config_reads(hass, config) == {
        "sensor.temp",
        "input_number.limit",
        "light.porch",
        "binary_sensor.dev_trigger",
        "input_boolean.guest",
        "input_boolean.guard",
        "binary_sensor.door",
        "input_select.mode",
        "sensor.outdoor",
    }


async def test_chain_of_an_unknown_automation_is_not_found(hass: HomeAssistant):
    await setup(hass, [])

    with pytest.raises(SimulatorError) as err:
        await async_get_chain(hass, "automation.nope", *window())

    assert err.value.code == "not_found"


async def test_chain_simulates_root_own_helpers_with_no_other_member(hass: HomeAssistant):  # spec goal 7
    """A cooldown: the automation starts the timer and checks it on its next run, and nothing else touches it."""
    cooldown = automation(
        "cooldown",
        [on("binary_sensor.door")],
        [{"action": "timer.start", "target": {"entity_id": "timer.cooldown"}}, turn_on("light.hall", "light")],
        conditions=[{"condition": "state", "entity_id": "timer.cooldown", "state": "idle"}],
    )
    await setup(hass, [cooldown], timer={"cooldown": {"name": "Cooldown", "duration": 600}})

    result = await async_get_chain(hass, "automation.cooldown", *window())

    assert result["automations"] == [
        {"entity_id": "automation.cooldown", "alias": "COOLDOWN", "config": cooldown, "edited": False, "role": "root", "reasons": [], "reads": ["binary_sensor.door", "timer.cooldown"], "fires": [], "calls": []}
    ]
    assert result["simulated"] == [
        {"entity_id": "timer.cooldown", "domain": "timer", "config": {"name": "Cooldown", "duration": "0:10:00", "restore": True}, "written_by": ["automation.cooldown"]}
    ]
    assert result["driven"] == []
    assert result["live_runs"] == {"automation.cooldown": []}
    assert result["warnings"] == []


async def test_chain_uses_observed_writes_for_templated_targets(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime, lights: None):  # Review Focus 1
    """A writes `input_boolean.{{ room }}`: it wrote input_boolean.hall in the window, so hall is simulated and its reader B joins; kitchen, which it never wrote, does not bring C."""
    a = automation("a", [on("input_boolean.trigger")], [{"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.{{ room }}"}}], variables={"room": "hall"})
    b = automation("b", [on("input_boolean.hall")], [turn_on("light.hall", "light")])
    c = automation("c", [on("input_boolean.kitchen")], [turn_on("light.kitchen", "light")])
    await setup(hass, [a, b, c], input_boolean={"trigger": {}, "hall": {}, "kitchen": {}})
    freezer.move_to(start + timedelta(minutes=5))
    await user_turns(hass, "turn_on", "input_boolean.trigger")

    result = await chain_after_window(hass, freezer, start, "automation.a")

    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.b"]
    assert result["automations"][1]["reasons"] == [{"kind": "reads", "entity_id": "input_boolean.hall", "written_by": "automation.a"}]
    assert [item["entity_id"] for item in result["simulated"]] == ["input_boolean.hall"]
    assert codes(result) == ["templated_target"]
    message = result["warnings"][0]["message"]
    assert "automation.a" in message and "actions/0" in message and "input_boolean.{{ room }}" in message and "input_boolean.hall" in message


async def test_chain_resolves_area_targets_to_helpers(hass: HomeAssistant):
    area = ar.async_get(hass).async_create("Hall")
    a = automation("a", [on("binary_sensor.door")], [{"action": "input_boolean.turn_on", "target": {"area_id": area.id}}])
    b = automation("b", [on("input_boolean.hall_occupied")], [turn_on("light.hall", "light")])
    await setup(hass, [a, b], input_boolean={"hall_occupied": {}, "elsewhere": {}})
    er.async_get(hass).async_update_entity("input_boolean.hall_occupied", area_id=area.id)

    result = await async_get_chain(hass, "automation.a", *window())

    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.b"]
    assert [item["entity_id"] for item in result["simulated"]] == ["input_boolean.hall_occupied"]


async def test_chain_resolves_registry_targets_of_automation_calls(hass: HomeAssistant):
    """automation.turn_off by label acts on the automations carrying that label: a `calls` link."""
    label = lr.async_get(hass).async_create("Night")
    a = automation("a", [on("binary_sensor.door")], [{"action": "automation.turn_off", "target": {"label_id": label.label_id}}])
    b = automation("b", [on("binary_sensor.window")], [])
    c = automation("c", [on("binary_sensor.window")], [])
    await setup(hass, [a, b, c])
    er.async_get(hass).async_update_entity("automation.b", labels={label.label_id})

    result = await async_get_chain(hass, "automation.a", *window())

    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.b"]
    assert result["automations"][1]["reasons"] == [{"kind": "calls", "entity_id": "automation.b", "written_by": "automation.a"}]


async def test_chain_resolves_area_targets_of_homeassistant_calls(hass: HomeAssistant):
    """homeassistant.turn_on by area writes the area's input_booleans and acts on its automations; a timer there has no turn_on, so it is not written."""
    area = ar.async_get(hass).async_create("Hall")
    a = automation("a", [on("binary_sensor.door")], [{"action": "homeassistant.turn_on", "target": {"area_id": area.id}}])
    b = automation("b", [on("input_boolean.hall_occupied")], [])
    c = automation("c", [on("binary_sensor.window")], [])
    d = automation("d", [{"trigger": "state", "entity_id": "timer.hall"}], [])
    await setup(hass, [a, b, c, d], input_boolean={"hall_occupied": {}}, timer={"hall": {"duration": 60}})
    for entity_id in ("input_boolean.hall_occupied", "automation.c", "timer.hall"):
        er.async_get(hass).async_update_entity(entity_id, area_id=area.id)

    result = await async_get_chain(hass, "automation.a", *window())

    assert [(item["entity_id"], item["reasons"]) for item in result["automations"]] == [
        ("automation.a", []),
        ("automation.b", [{"kind": "reads", "entity_id": "input_boolean.hall_occupied", "written_by": "automation.a"}]),
        ("automation.c", [{"kind": "calls", "entity_id": "automation.c", "written_by": "automation.a"}]),
    ]
    assert [item["entity_id"] for item in result["simulated"]] == ["input_boolean.hall_occupied"]


async def test_chain_helper_config_comes_from_live_state(hass: HomeAssistant):  # Review Focus 2
    """has_date / has_time and min / max / step are kept out of the recorder; the config comes from the live state, so they are there."""
    a = automation(
        "a",
        [on("binary_sensor.door")],
        [
            {"action": "input_datetime.set_datetime", "target": {"entity_id": "input_datetime.alarm"}, "data": {"time": "07:00:00"}},
            {"action": "input_number.set_value", "target": {"entity_id": "input_number.level"}, "data": {"value": 5}},
        ],
    )
    await setup(hass, [a], input_datetime={"alarm": {"has_date": False, "has_time": True}}, input_number={"level": {"min": 0, "max": 10, "step": 0.5}})

    result = await async_get_chain(hass, "automation.a", *window())

    configs = {item["entity_id"]: item["config"] for item in result["simulated"]}
    assert configs["input_datetime.alarm"] == {"has_date": False, "has_time": True}
    assert configs["input_number.level"] == {"min": 0.0, "max": 10.0, "step": 0.5, "mode": "slider"}


async def test_chain_drops_helpers_whose_config_cannot_be_read(hass: HomeAssistant):
    """An input_select whose state has no options, and a helper that does not exist: neither is simulated, each says why."""
    a = automation(
        "a",
        [on("binary_sensor.door")],
        [{"action": "input_select.select_option", "target": {"entity_id": "input_select.mode"}, "data": {"option": "away"}}, turn_on("input_boolean.gone")],
    )
    await setup(hass, [a])
    hass.states.async_set("input_select.mode", "home", {})

    result = await async_get_chain(hass, "automation.a", *window())

    assert result["simulated"] == []
    assert codes(result) == ["helper_config_unreadable", "helper_config_unreadable"]
    assert "input_boolean.gone" in result["warnings"][0]["message"]
    assert "input_select.mode" in result["warnings"][1]["message"] and "options" in result["warnings"][1]["message"]


async def test_chain_warns_when_helper_config_changed_since_window_start(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    a = automation("a", [on("binary_sensor.door")], [{"action": "timer.start", "target": {"entity_id": "timer.t"}}])
    await setup(hass, [a], timer={"t": {"duration": 300}})
    end = start + timedelta(hours=1)
    freezer.move_to(end + timedelta(minutes=1))
    with patch("homeassistant.config.load_yaml_config_file", autospec=True, return_value={"timer": {"t": {"duration": 600}}}):
        await hass.services.async_call("timer", "reload", blocking=True)
    await async_wait_recording_done(hass)

    result = await async_get_chain(hass, "automation.a", start, end)

    assert result["simulated"][0]["config"]["duration"] == "0:10:00"
    assert codes(result) == ["helper_config_changed"]
    message = result["warnings"][0]["message"]
    assert "timer.t" in message and "0:05:00" in message and "0:10:00" in message


async def test_chain_does_not_take_a_running_timer_duration_for_a_changed_setting(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    """At the window start the timer runs for the 30 minutes `timer.start` asked for; its configured 5 minutes never changed."""
    a = automation("a", [on("binary_sensor.door")], [{"action": "timer.start", "target": {"entity_id": "timer.t"}}])
    await setup(hass, [a], timer={"t": {"duration": 300}})
    await hass.services.async_call("timer", "start", {"entity_id": "timer.t", "duration": "00:30:00"}, blocking=True)
    end = start + timedelta(hours=1)
    freezer.move_to(end + timedelta(minutes=1))
    await hass.services.async_call("timer", "cancel", {"entity_id": "timer.t"}, blocking=True)
    await async_wait_recording_done(hass)

    result = await async_get_chain(hass, "automation.a", start, end)

    assert result["simulated"][0]["config"]["duration"] == "0:05:00"
    assert result["warnings"] == []


async def timer_call(hass: HomeAssistant, service: str, **data: Any) -> None:
    await hass.services.async_call("timer", service, {"entity_id": "timer.t", **data}, blocking=True)


async def test_chain_takes_a_running_timer_duration_from_its_idle_start_state(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    """Ruling R14: the timer now holds on the 30 minutes `timer.start` asked for (paused, so no timer lingers after the test); it was idle at the window start, which shows its configured 5 minutes."""
    a = automation("a", [on("binary_sensor.door")], [{"action": "timer.start", "target": {"entity_id": "timer.t"}}])
    await setup(hass, [a], timer={"t": {"duration": 300}})
    end = start + timedelta(hours=1)
    freezer.move_to(end + timedelta(minutes=1))
    await timer_call(hass, "start", duration="00:30:00")
    await timer_call(hass, "pause")
    await async_wait_recording_done(hass)

    result = await async_get_chain(hass, "automation.a", start, end)

    assert hass.states.get("timer.t").attributes["duration"] == "0:30:00"
    assert result["simulated"][0]["config"]["duration"] == "0:05:00"
    assert result["warnings"] == []


async def test_chain_warns_when_a_running_timer_duration_cannot_be_read(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    """Ruling R14: on the 30 minutes `timer.start` asked for since before the window, the timer never showed its configured duration: the live one is used, with a warning."""
    a = automation("a", [on("binary_sensor.door")], [{"action": "timer.start", "target": {"entity_id": "timer.t"}}])
    await setup(hass, [a], timer={"t": {"duration": 300}})
    await timer_call(hass, "start", duration="00:30:00")
    await timer_call(hass, "pause")
    end = start + timedelta(hours=1)
    freezer.move_to(end + timedelta(minutes=1))
    await async_wait_recording_done(hass)

    result = await async_get_chain(hass, "automation.a", start, end)

    assert result["simulated"][0]["config"]["duration"] == "0:30:00"
    assert codes(result) == ["helper_config_uncertain"]
    assert "timer.t" in result["warnings"][0]["message"]


async def test_chain_edited_config_brings_in_new_readers(hass: HomeAssistant):
    """The edit makes A write input_boolean.new: its reader D joins. A draft config with no live automation takes part too. input_boolean.old, which live A still writes, stays simulated (ruling R22): the baseline replays live A."""
    a = automation("a", [on("binary_sensor.door")], [turn_on("input_boolean.old")])
    d = automation("d", [on("input_boolean.new")], [turn_on("light.d", "light")])
    await setup(hass, [a, d], input_boolean={"old": {}, "new": {}})
    edited = automation("a", [on("binary_sensor.door")], [turn_on("input_boolean.new")])
    draft = {"alias": "Draft", "triggers": [on("input_boolean.new")], "actions": []}

    result = await async_get_chain(hass, "automation.a", *window(), configs={"automation.a": edited, "automation.draft": draft})

    assert [(item["entity_id"], item["alias"], item["edited"]) for item in result["automations"]] == [
        ("automation.a", "A", True),
        ("automation.d", "D", False),
        ("automation.draft", "Draft", True),
    ]
    assert result["automations"][0]["config"] == edited
    assert [item["reads"] for item in result["automations"]] == [["binary_sensor.door"], ["input_boolean.new"], ["input_boolean.new"]]
    assert [item["entity_id"] for item in result["simulated"]] == ["input_boolean.new", "input_boolean.old"]
    assert result["live_runs"] == {"automation.a": [], "automation.d": [], "automation.draft": []}


async def abc_live(hass: HomeAssistant) -> dict[str, dict[str, Any]]:
    """The issue's A, B, C live: A turns the boolean on and starts the timer, B (timer finished) turns the boolean off, C reads the boolean."""
    a = automation("a", [on("binary_sensor.motion")], [turn_on("input_boolean.evening"), {"action": "timer.start", "target": {"entity_id": "timer.hall"}}])
    b = automation("b", [{"trigger": "event", "event_type": "timer.finished", "event_data": {"entity_id": "timer.hall"}}], [{"action": "input_boolean.turn_off", "target": {"entity_id": "input_boolean.evening"}}])
    c = automation("c", [{"trigger": "state", "entity_id": "input_boolean.evening", "to": "off"}], [turn_on("light.x", "light")])
    await setup(hass, [a, b, c], input_boolean={"evening": {}}, timer={"hall": {"duration": 60}})
    return {"a": a, "b": b, "c": c}


async def test_async_get_chain_includes_and_reports_roles(hass: HomeAssistant):
    await abc_live(hass)

    result = await async_get_chain(hass, "automation.c", *window(), include=["automation.a"])

    assert [(item["entity_id"], item["role"]) for item in result["automations"]] == [("automation.c", "root"), ("automation.a", "added"), ("automation.b", "downstream")]
    assert "timer.hall" in {item["entity_id"] for item in result["simulated"]}


async def test_async_get_chain_upstream(hass: HomeAssistant):
    await abc_live(hass)

    result = await async_get_chain(hass, "automation.c", *window(), upstream=True)
    plain = await async_get_chain(hass, "automation.c", *window())

    roles = {item["entity_id"]: item["role"] for item in result["automations"]}
    assert roles == {"automation.c": "root", "automation.a": "upstream", "automation.b": "upstream"}
    assert result["upstream_count"] == 2
    assert [item["entity_id"] for item in plain["automations"]] == ["automation.c"]
    assert plain["upstream_count"] == 2
    assert plain["automations"][0]["role"] == "root"


async def test_async_get_chain_upstream_survives_an_edit_that_cuts_the_link(hass: HomeAssistant):  # ruling R22
    live = await abc_live(hass)
    edited = automation("a", [on("binary_sensor.motion")], [turn_on("light.x", "light")])
    assert edited != live["a"]

    result = await async_get_chain(hass, "automation.c", *window(), upstream=True, configs={"automation.a": edited})

    roles = {item["entity_id"]: item["role"] for item in result["automations"]}
    assert roles["automation.a"] == "upstream"  # from the live graph
    assert result["upstream_count"] == 1  # the edited graph's: only B feeds C


async def test_async_get_chain_include_unknown_is_not_found(hass: HomeAssistant):
    await abc_live(hass)

    with pytest.raises(SimulatorError) as err:
        await async_get_chain(hass, "automation.c", *window(), include=["automation.nope"])

    assert err.value.code == "not_found"
    assert "automation.nope" in str(err.value)


async def test_chain_keeps_the_members_an_edit_no_longer_reaches(hass: HomeAssistant):  # ruling R22
    """A is edited to write input_boolean.other instead of input_boolean.evening: B, which reads evening, stays (from the live graph), unedited; both helpers are simulated, each written by A."""
    a = automation("a", [on("binary_sensor.pir")], [turn_on("input_boolean.evening")])
    b = automation("b", [on("input_boolean.evening")], [turn_on("light.x", "light")])
    await setup(hass, [a, b], input_boolean={"evening": {}, "other": {}})
    edited = automation("a", [on("binary_sensor.pir")], [turn_on("input_boolean.other")])

    result = await async_get_chain(hass, "automation.a", *window(), configs={"automation.a": edited})

    assert [(item["entity_id"], item["edited"], item["reasons"]) for item in result["automations"]] == [
        ("automation.a", True, []),
        ("automation.b", False, [{"kind": "reads", "entity_id": "input_boolean.evening", "written_by": "automation.a"}]),
    ]
    assert result["automations"][0]["config"] == edited
    assert [(item["entity_id"], item["written_by"]) for item in result["simulated"]] == [("input_boolean.evening", ["automation.a"]), ("input_boolean.other", ["automation.a"])]


async def test_chain_reports_driven_entities_and_live_runs(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime, lights: None):
    """A turns x on and light.hall on; B, set off by x, turns light.porch on. The lights are driven; the run before the window is not a live run."""
    a = automation("a", [on("input_boolean.trigger")], [turn_on("input_boolean.x"), turn_on("light.hall", "light")])
    b = automation("b", [on("input_boolean.x")], [turn_on("light.porch", "light")])
    await setup(hass, [a, b], input_boolean={"trigger": {}, "x": {}})
    runs = []
    for at in (start - timedelta(minutes=5), start + timedelta(minutes=5), start + timedelta(minutes=15)):
        freezer.move_to(at)
        await user_turns(hass, "turn_on", "input_boolean.trigger")
        runs.append(at.isoformat())
        freezer.tick(timedelta(minutes=1))
        await user_turns(hass, "turn_off", "input_boolean.trigger")
        await user_turns(hass, "turn_off", "input_boolean.x")
        # Someone switches the lights off, so the next run writes them again.
        hass.states.async_set("light.hall", "off")
        hass.states.async_set("light.porch", "off")

    result = await chain_after_window(hass, freezer, start, "automation.a")

    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.b"]
    assert result["live_runs"] == {"automation.a": runs[1:], "automation.b": runs[1:]}
    assert result["driven"] == [{"entity_id": "light.hall", "written_by": ["automation.a"]}, {"entity_id": "light.porch", "written_by": ["automation.b"]}]
    assert [item["entity_id"] for item in result["simulated"]] == ["input_boolean.x"]


async def test_chain_live_runs_are_only_the_runs_a_replay_starts(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):  # ruling R25
    """At 00:05 A runs on its own trigger and calls B: both count. At 00:15 someone runs A from outside the chain (the editor's Run actions is an `automation.trigger`), and A calls B again: neither counts, since the sandbox starts neither."""
    a = automation("a", [on("input_boolean.trigger")], [{"action": "automation.trigger", "target": {"entity_id": "automation.b"}}])
    b = automation("b", [on("input_boolean.never")], [turn_on("input_boolean.x")])
    await setup(hass, [a, b], input_boolean={"trigger": {}, "never": {}, "x": {}})
    freezer.move_to(start + timedelta(minutes=5))
    await user_turns(hass, "turn_on", "input_boolean.trigger")
    freezer.move_to(start + timedelta(minutes=15))
    await hass.services.async_call("automation", "trigger", {"entity_id": "automation.a"}, blocking=True)
    await hass.async_block_till_done()

    result = await chain_after_window(hass, freezer, start, "automation.a")

    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.b"]
    five = (start + timedelta(minutes=5)).isoformat()
    assert result["live_runs"] == {"automation.a": [five], "automation.b": [five]}


async def test_chain_says_whether_the_recorder_still_holds_the_window(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):  # ruling R26
    """The recorder's oldest state is from setup, ten minutes before the window: it holds the window, but not one a day earlier (a saved scenario older than keep_days reads as that)."""
    await setup(hass, [automation("a", [on("input_boolean.trigger")], [])], input_boolean={"trigger": {}})
    await async_wait_recording_done(hass)

    held = await chain_after_window(hass, freezer, start, "automation.a")
    gone = await async_get_chain(hass, "automation.a", start - timedelta(days=1), start - timedelta(days=1) + timedelta(hours=1))

    assert held["recorded"] is True
    assert gone["recorded"] is False


async def test_chain_counts_writes_of_a_run_that_started_before_the_window(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime, lights: None):
    """A's run starts five minutes before the window and waits ten, then turns light.hall on inside it: light.hall is driven, though the run is no live run of the window."""
    a = automation("a", [on("input_boolean.trigger")], [{"delay": {"minutes": 10}}, turn_on("light.hall", "light")])
    await setup(hass, [a], input_boolean={"trigger": {}})
    freezer.move_to(start - timedelta(minutes=5))
    # Not `user_turns`: blocking until done would wait out the delay, which only the clock below ends. The run schedules its delay as it fires automation_triggered, so the clock moves only once it has.
    triggered = asyncio.Event()
    hass.bus.async_listen_once("automation_triggered", callback(lambda _event: triggered.set()))
    await hass.services.async_call("input_boolean", "turn_on", {"entity_id": "input_boolean.trigger"}, blocking=True)
    await triggered.wait()
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    result = await chain_after_window(hass, freezer, start, "automation.a")

    assert result["driven"] == [{"entity_id": "light.hall", "written_by": ["automation.a"]}]
    assert result["live_runs"] == {"automation.a": []}


async def test_chain_reads_written_entities_across_chunks(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime, monkeypatch: pytest.MonkeyPatch, lights: None
):
    """One context id per lookup: both runs' writes are still found."""
    monkeypatch.setattr(attribution, "CHUNK", 1)
    a = automation("a", [on("input_boolean.trigger")], [{"action": "light.turn_on", "target": {"entity_id": "light.{{ 'hall' if is_state('input_boolean.x', 'on') else 'porch' }}"}}])
    await setup(hass, [a], input_boolean={"trigger": {}, "x": {}})
    freezer.move_to(start + timedelta(minutes=5))
    await user_turns(hass, "turn_on", "input_boolean.trigger")
    await user_turns(hass, "turn_off", "input_boolean.trigger")
    await user_turns(hass, "turn_on", "input_boolean.x")
    freezer.tick(timedelta(minutes=1))
    await user_turns(hass, "turn_on", "input_boolean.trigger")

    result = await chain_after_window(hass, freezer, start, "automation.a")

    assert [item["entity_id"] for item in result["driven"]] == ["light.hall", "light.porch"]
    assert len(result["live_runs"]["automation.a"]) == 2


async def test_chain_warns_on_script_in_chain(hass: HomeAssistant):
    a = automation("a", [on("binary_sensor.door")], [{"action": "script.turn_on", "target": {"entity_id": "script.notify"}}, {"action": "script.announce"}])
    await setup(hass, [a])

    result = await async_get_chain(hass, "automation.a", *window())

    assert codes(result) == ["chain_through_script", "chain_through_script"]
    messages = [warning["message"] for warning in result["warnings"]]
    assert "script.announce" in messages[0] and "automation.a" in messages[0]
    assert "script.notify" in messages[1]


async def test_chain_warns_on_scene_in_chain(hass: HomeAssistant):  # ruling R23
    a = automation("a", [on("binary_sensor.door")], [{"action": "scene.turn_on", "target": {"entity_id": "scene.night"}}, {"action": "scene.apply", "data": {"entities": {"input_boolean.x": "on"}}}])
    await setup(hass, [a])

    result = await async_get_chain(hass, "automation.a", *window())

    assert codes(result) == ["chain_through_scene", "chain_through_scene"]
    messages = [warning["message"] for warning in result["warnings"]]
    assert "scene.apply" in messages[0] and "automation.a" in messages[0]
    assert "scene.night" in messages[1]


async def test_chain_says_what_each_member_fires_and_calls(hass: HomeAssistant):  # ruling R23
    """The panel recreates a member's recorded bus event only when the member fires that type itself, and a member's on/off only when the run's automation calls it: a script could have done either."""
    a = automation("a", [on("binary_sensor.door")], [{"event": "hall_clear"}, {"action": "automation.turn_off", "target": {"entity_id": "automation.b"}}])
    b = automation("b", [{"trigger": "event", "event_type": "hall_clear"}], [{"action": "script.goodnight"}])
    await setup(hass, [a, b])

    result = await async_get_chain(hass, "automation.a", *window())

    assert [(item["entity_id"], item["fires"], item["calls"]) for item in result["automations"]] == [
        ("automation.a", ["hall_clear"], ["automation.b"]),
        ("automation.b", [], []),
    ]


async def test_chain_warns_when_truncated(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch):
    a = automation("a", [on("binary_sensor.door")], [turn_on("input_boolean.ab")])
    b = automation("b", [on("input_boolean.ab")], [turn_on("input_boolean.bc")])
    c = automation("c", [on("input_boolean.bc")], [])
    await setup(hass, [a, b, c], input_boolean={"ab": {}, "bc": {}})
    monkeypatch.setattr("custom_components.event_simulator.chain.MAX_AUTOMATIONS", 2)

    result = await async_get_chain(hass, "automation.a", *window())

    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.b"]
    assert codes(result) == ["chain_truncated"]
    assert "automation.c" in result["warnings"][0]["message"]
    # bc is written by b, a member: it stays simulated.
    assert [item["entity_id"] for item in result["simulated"]] == ["input_boolean.ab", "input_boolean.bc"]


async def test_chain_recorder_read_that_fails_is_a_readable_error(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch):
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OperationalError("SELECT", {}, Exception("no such column: events.time_fired_ts"))

    monkeypatch.setattr(chain, "read_window_runs", broken)
    await setup(hass, [automation("a", [on("binary_sensor.door")], [])])

    with pytest.raises(SimulatorError) as err:
        await async_get_chain(hass, "automation.a", *window())

    assert err.value.code == "recorder_failed"
