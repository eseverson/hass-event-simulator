"""#53: the `chain` command, the `origins` flag of `history` / `bus_events`, and an interacting `simulate` of a chain through the real runner."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.event_simulator import chain, history
from custom_components.event_simulator.const import DOMAIN
from custom_components.event_simulator.sandbox.simulated import MAX_SIMULATED

from .test_engine_interacting import AUTOMATION_B, AUTOMATION_C, abc_scenario
from .test_websocket import SIMULATE, _call

AUTOMATION_A = {
    "id": "a",
    "alias": "A",
    "triggers": [{"trigger": "state", "entity_id": "binary_sensor.door", "to": "on"}],
    "actions": [{"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.presence"}}],
}
AUTOMATION_B_LIVE = {
    "id": "b",
    "alias": "B",
    "triggers": [{"trigger": "state", "entity_id": "input_boolean.presence", "to": "on"}],
    "actions": [{"action": "light.turn_on", "target": {"entity_id": "light.hall"}}],
}


@pytest.fixture
async def setup(hass: HomeAssistant):
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": {"presence": {"name": "Presence"}}})
    assert await async_setup_component(hass, "automation", {"automation": [AUTOMATION_A, AUTOMATION_B_LIVE]})
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, data={})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def window() -> dict[str, str]:
    now = dt_util.utcnow()
    return {"start": (now - timedelta(hours=1)).isoformat(), "end": now.isoformat()}


async def test_chain_command_returns_chain(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **window()})

    assert msg["success"], msg
    result = msg["result"]
    assert set(result) == {"automations", "upstream_count", "simulated", "driven", "live_runs", "recorded", "warnings"}
    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.b"]
    assert [item["entity_id"] for item in result["simulated"]] == ["input_boolean.presence"]


async def test_chain_command_takes_edited_configs_as_yaml_or_dict(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    yaml_a = "id: a\nalias: Edited A\ntriggers: [{trigger: state, entity_id: binary_sensor.door, to: 'on'}]\nactions: [{action: input_boolean.turn_on, target: {entity_id: input_boolean.presence}}]\n"

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **window(), "configs": {"automation.a": yaml_a, "automation.b": AUTOMATION_B_LIVE}})

    assert msg["success"], msg
    first, second = msg["result"]["automations"]
    assert (first["alias"], first["edited"]) == ("Edited A", True)
    assert second["edited"] is True


async def test_chain_command_excludes(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **window(), "exclude": ["automation.b"]})

    assert msg["success"], msg
    assert [item["entity_id"] for item in msg["result"]["automations"]] == ["automation.a"]


async def test_chain_command_includes_and_upstream(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.b", **window()})
    assert msg["success"], msg
    assert [item["entity_id"] for item in msg["result"]["automations"]] == ["automation.b"]
    assert msg["result"]["upstream_count"] == 1

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.b", **window(), "upstream": True})
    assert [(item["entity_id"], item["role"]) for item in msg["result"]["automations"]] == [("automation.b", "root"), ("automation.a", "upstream")]

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.b", **window(), "include": ["automation.a"]})
    assert [(item["entity_id"], item["role"]) for item in msg["result"]["automations"]] == [("automation.b", "root"), ("automation.a", "added")]

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.b", **window(), "include": ["automation.nope"]})
    assert msg["error"]["code"] == "not_found"


async def test_chain_command_refuses_a_bad_yaml_config(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **window(), "configs": {"automation.a": "triggers: [unclosed"}})

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_automation"


async def test_chain_command_caps_the_window(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    now = dt_util.utcnow()
    long = {"start": (now - history.MAX_WINDOW - timedelta(days=1)).isoformat(), "end": now.isoformat()}

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **long})

    assert not msg["success"]
    assert msg["error"]["code"] == "window_too_long"


async def test_chain_command_refuses_more_simulated_helpers_than_the_sandbox_takes(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    found = {
        "automations": [],
        "simulated": [{"entity_id": f"input_boolean.h{n}", "domain": "input_boolean", "config": {}, "written_by": []} for n in range(MAX_SIMULATED + 1)],
        "driven": [],
        "live_runs": {},
        "warnings": [],
    }

    with patch.object(chain, "async_get_chain", return_value=found):
        msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **window()})

    assert not msg["success"]
    assert msg["error"]["code"] == "too_many_simulated"
    assert f"{MAX_SIMULATED + 1}" in msg["error"]["message"]
    assert f"{MAX_SIMULATED}" in msg["error"]["message"]
    assert "chain" in msg["error"]["message"]


async def test_chain_command_is_admin_only(hass: HomeAssistant, setup, hass_ws_client, hass_read_only_access_token):
    client = await hass_ws_client(hass, hass_read_only_access_token)

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **window()})

    assert not msg["success"]
    assert msg["error"]["code"] == "unauthorized"


@pytest.mark.parametrize(
    ("command", "extra", "target"),
    [
        ("history", {"entity_ids": ["binary_sensor.door"]}, "async_get_timeline"),
        ("bus_events", {}, "async_get_bus_events"),
    ],
)
@pytest.mark.parametrize("flag", [None, True, False])
async def test_history_origins_flag_passes_through(hass: HomeAssistant, setup, hass_ws_client, command, extra, target, flag):
    client = await hass_ws_client(hass)
    options = {} if flag is None else {"origins": flag}
    empty = {"initial_states": {}, "events": []} if command == "history" else {"bus_events": []}

    with patch.object(history, target, return_value=empty) as read:
        msg = await _call(client, {"type": f"event_simulator/{command}", **window(), **extra, **options})

    assert msg["success"], msg
    assert read.call_args.kwargs["origins"] is bool(flag)


async def test_simulate_accepts_interacting_automations(hass: HomeAssistant, setup, hass_ws_client):
    """The A/B/C chain through the real child: A's timer finishing triggers B."""
    client = await hass_ws_client(hass)
    scenario = abc_scenario()

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": scenario})

    assert msg["success"], msg
    assert msg["result"]["error"] is None
    assert sorted({run["automation"] for run in msg["result"]["runs"] if run["outcome"] == "fired"}) == [0, 1, 2]


async def test_simulate_parses_yaml_automations(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    scenario = abc_scenario()
    scenario["automations"] = [AUTOMATION_B, "id: c\nalias: C\ntriggers: [{trigger: state, entity_id: input_boolean.evening_presence, to: 'off'}]\nactions: [{action: light.turn_off, target: {entity_id: light.downstairs}}]\n"]
    scenario["events"] = []

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": scenario})

    assert msg["success"], msg
    assert [item["loaded"] for item in msg["result"]["automations"]] == [True, True]


async def test_simulate_refuses_both_automation_and_automations(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": {**SIMULATE, "automations": [AUTOMATION_C]}})

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


async def test_simulate_refuses_neither_automation_nor_automations(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    scenario = {key: value for key, value in SIMULATE.items() if key != "automation"}

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": scenario})

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


async def test_simulate_refuses_more_than_25_automations(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    scenario = {key: value for key, value in SIMULATE.items() if key != "automation"}

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": {**scenario, "automations": [AUTOMATION_C] * 26}})

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


async def test_simulated_inputs_count_toward_the_entity_limit(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    scenario = abc_scenario()
    scenario["simulated_inputs"] = [
        {"at": "2026-10-04T01:00:00+00:00", "entity_id": f"input_boolean.n{n}", "state": "on", "attributes": {}} for n in range(history.MAX_ENTITIES + 1)
    ]

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": scenario})

    assert not msg["success"]
    assert msg["error"]["code"] == "too_many_entities"


async def test_simulated_inputs_are_length_capped(hass: HomeAssistant, setup, hass_ws_client):
    client = await hass_ws_client(hass)
    scenario = abc_scenario()
    scenario["simulated_inputs"] = [{"at": "2026-10-04T01:00:00+00:00", "entity_id": "input_boolean.x", "state": "on", "attributes": {}}] * 10_001

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": scenario})

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


async def test_simulate_restores_a_members_recorded_off_under_its_live_entity_id(hass: HomeAssistant, setup, hass_ws_client):  # ruling R24
    """B is renamed to automation.hall_light (its alias would make it automation.b) and was off at the window start: the panel sends its track, the registry snapshot carries its entry, so the sandbox's B is off and does not run when A turns the boolean on."""
    er.async_get(hass).async_update_entity("automation.b", new_entity_id="automation.hall_light")
    client = await hass_ws_client(hass)
    scenario = {
        "version": 1,
        "start": "2026-10-04T00:00:00+00:00",
        "end": "2026-10-04T02:00:00+00:00",
        "automations": [AUTOMATION_A, AUTOMATION_B_LIVE],
        "interacting": True,
        "simulated": [{"entity_id": "input_boolean.presence", "domain": "input_boolean", "config": {"name": "Presence"}}],
        "initial_states": {
            "binary_sensor.door": {"state": "off", "attributes": {}},
            "input_boolean.presence": {"state": "off", "attributes": {}},
            "automation.hall_light": {"state": "off", "attributes": {"id": "b", "friendly_name": "B"}},
        },
        "events": [{"at": "2026-10-04T01:00:00+00:00", "entity_id": "binary_sensor.door", "state": "on", "attributes": {}}],
    }

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": scenario})

    assert msg["success"], msg
    result = msg["result"]
    assert result["error"] is None, result["error"]
    assert [item["entity_id"] for item in result["automations"]] == ["automation.a", "automation.hall_light"]
    assert [run["automation"] for run in result["runs"]] == [0]
    assert [state["state"] for state in result["helper_states"]["input_boolean.presence"]] == ["off", "on"]


async def test_simulated_input_without_a_string_entity_id_is_refused_by_the_sandbox(hass: HomeAssistant, setup, hass_ws_client):  # item 15
    """A list where the entity id belongs is not counted as one (it is unhashable), and the child refuses it as it refuses any kept input naming no simulated helper."""
    client = await hass_ws_client(hass)
    scenario = abc_scenario()
    scenario["simulated_inputs"] = [{"at": "2026-10-04T01:00:00+00:00", "entity_id": ["input_boolean.evening_presence"], "state": "on", "attributes": {}}]

    msg = await _call(client, {"type": "event_simulator/simulate", "scenario": scenario})

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_scenario"


async def test_chain_command_caps_the_dropped_automations(hass: HomeAssistant, setup, hass_ws_client):  # item 19
    from custom_components.event_simulator.store import MAX_EXCLUDED

    client = await hass_ws_client(hass)

    msg = await _call(client, {"type": "event_simulator/chain", "entity_id": "automation.a", **window(), "exclude": [f"automation.x{n}" for n in range(MAX_EXCLUDED + 1)]})

    assert not msg["success"]
    assert msg["error"]["code"] == "invalid_format"


def test_the_limits_copied_across_modules_agree():  # item 17
    """The engine runs only in the child, so the live side copies its limits rather than importing them."""
    from custom_components.event_simulator import store, websocket
    from custom_components.event_simulator.sandbox import engine

    assert engine.MAX_AUTOMATIONS == chain.MAX_AUTOMATIONS == store.MAX_AUTOMATIONS == websocket.MAX_AUTOMATIONS == websocket.MAX_SUGGESTIONS
    assert engine.MAX_SIMULATED_INPUTS == websocket.MAX_SIMULATED_INPUTS
