"""The shared definitions of simulated helpers: config from live state, entry parsing, and the call a recorded state maps to."""

from __future__ import annotations

from datetime import UTC, datetime

from homeassistant.core import valid_entity_id
import pytest

from custom_components.event_simulator.sandbox.simulated import (
    MAX_SIMULATED,
    SIMULATED_DOMAINS,
    config_from_state,
    input_call,
    parse_simulated,
)


def test_config_from_state_timer_restores_and_keeps_duration():
    assert config_from_state("timer", {"friendly_name": "Hall", "duration": "0:10:00", "remaining": "0:10:00", "editable": True}) == {
        "name": "Hall",
        "duration": "0:10:00",
        "restore": True,
    }


def test_config_from_state_input_number_never_sets_initial():
    config = config_from_state("input_number", {"min": 0, "max": 30, "step": 0.5, "mode": "slider", "unit_of_measurement": "°C", "initial": 20})
    assert config == {"min": 0, "max": 30, "step": 0.5, "mode": "slider", "unit_of_measurement": "°C"}


def test_config_from_state_input_datetime_requires_has_date_and_has_time():
    with pytest.raises(ValueError, match="has_date"):
        config_from_state("input_datetime", {"has_time": True})


def test_config_from_state_counter_restores():
    assert config_from_state("counter", {"initial": 1, "step": 2, "icon": "mdi:x"}) == {"icon": "mdi:x", "initial": 1, "step": 2, "restore": True}


def test_config_from_state_input_text_skips_unset_pattern():
    attributes = {"friendly_name": "Note", "min": 0, "max": 100, "pattern": None, "mode": "text", "editable": True}
    assert config_from_state("input_text", attributes) == {"name": "Note", "min": 0, "max": 100, "mode": "text"}


def test_config_from_state_input_text_keeps_pattern():
    assert config_from_state("input_text", {"pattern": "[a-z]+"}) == {"pattern": "[a-z]+"}


def test_config_from_state_input_number_skips_unset_unit():
    assert config_from_state("input_number", {"min": 0, "max": 5, "unit_of_measurement": None}) == {"min": 0, "max": 5}


def test_config_from_state_counter_keeps_unset_limits():
    assert config_from_state("counter", {"minimum": None, "maximum": None, "initial": 0}) == {"minimum": None, "maximum": None, "initial": 0, "restore": True}


def test_config_from_state_input_select_keeps_options():
    assert config_from_state("input_select", {"options": ["Home", "Away"], "editable": True}) == {"options": ["Home", "Away"]}


def test_config_from_state_input_boolean_is_name_and_icon_only():
    assert config_from_state("input_boolean", {"friendly_name": "Guest", "icon": "mdi:account", "editable": True}) == {"name": "Guest", "icon": "mdi:account"}


def test_config_from_state_input_select_requires_options():
    with pytest.raises(ValueError, match="options"):
        config_from_state("input_select", {})


def test_parse_simulated_refuses_entity_outside_its_domain():
    with pytest.raises(ValueError, match=r"simulated\[0\]\.entity_id"):
        parse_simulated([{"entity_id": "light.x", "domain": "input_boolean", "config": {}}], valid_entity_id)


def test_parse_simulated_parses_entries():
    [entry] = parse_simulated([{"entity_id": "timer.hall", "domain": "timer", "config": {"duration": "0:10:00"}}], valid_entity_id)
    assert (entry.entity_id, entry.domain, entry.object_id, entry.config, entry.recorded) == ("timer.hall", "timer", "hall", {"duration": "0:10:00"}, None)


@pytest.mark.parametrize(
    ("value", "field"),
    [
        ("x", "simulated"),
        ([{"entity_id": "input_boolean.a", "domain": "light", "config": {}}], r"simulated\[0\]\.domain"),
        ([{"entity_id": "input_boolean.a", "domain": "input_boolean", "config": []}], r"simulated\[0\]\.config"),
        ([{"entity_id": "input_boolean.a", "domain": "input_boolean", "config": {}}] * 2, r"simulated\[1\]\.entity_id"),
        ([{"entity_id": f"input_boolean.a{i}", "domain": "input_boolean", "config": {}} for i in range(MAX_SIMULATED + 1)], "simulated"),
    ],
)
def test_parse_simulated_refuses(value, field):
    with pytest.raises(ValueError, match=field):
        parse_simulated(value, valid_entity_id)


def test_simulated_domains():
    assert SIMULATED_DOMAINS == ("input_boolean", "input_number", "input_select", "input_text", "input_datetime", "input_button", "counter", "timer")


def test_input_call_timer_active_starts_for_remaining_time():
    at = datetime(2026, 10, 4, 1, 0, tzinfo=UTC)
    assert input_call("timer", "active", {"finishes_at": "2026-10-04T01:07:30+00:00"}, at) == ("start", {"duration": "00:07:30"})


def test_input_call_timer_duration_of_a_day_or_more_counts_total_hours():
    at = datetime(2026, 10, 4, 1, 0, tzinfo=UTC)
    assert input_call("timer", "active", {"finishes_at": "2026-10-05T03:00:00+00:00"}, at) == ("start", {"duration": "26:00:00"})


@pytest.mark.parametrize("attributes", [{}, {"finishes_at": "nope"}, {"finishes_at": "2026-10-04T00:59:00+00:00"}])
def test_input_call_timer_active_without_future_finish_is_none(attributes):
    assert input_call("timer", "active", attributes, datetime(2026, 10, 4, 1, 0, tzinfo=UTC)) is None


@pytest.mark.parametrize(
    ("domain", "state", "attributes", "expected"),
    [
        ("input_boolean", "on", {}, ("turn_on", {})),
        ("input_boolean", "off", {}, ("turn_off", {})),
        ("input_number", "21.5", {}, ("set_value", {"value": 21.5})),
        ("input_text", "hi", {}, ("set_value", {"value": "hi"})),
        ("counter", "3", {}, ("set_value", {"value": 3})),
        ("input_select", "Away", {}, ("select_option", {"option": "Away"})),
        ("input_datetime", "07:30:00", {"has_date": False, "has_time": True}, ("set_datetime", {"time": "07:30:00"})),
        ("input_datetime", "2026-10-04", {"has_date": True, "has_time": False}, ("set_datetime", {"date": "2026-10-04"})),
        ("input_datetime", "2026-10-04 07:30:00", {"has_date": True, "has_time": True}, ("set_datetime", {"datetime": "2026-10-04 07:30:00"})),
        ("input_button", "2026-10-04T01:00:00+00:00", {}, ("press", {})),
        ("timer", "idle", {}, ("cancel", {})),
        ("timer", "paused", {}, ("pause", {})),
        ("input_number", "unknown", {}, None),
        ("input_number", "unavailable", {}, None),
        ("input_number", "abc", {}, None),
        ("counter", "abc", {}, None),
        ("input_number", "inf", {}, None),
        ("input_number", "nan", {}, None),
        ("counter", "inf", {}, None),
        ("counter", "nan", {}, None),
    ],
)
def test_input_call(domain, state, attributes, expected):
    assert input_call(domain, state, attributes, datetime(2026, 10, 4, 1, 0, tzinfo=UTC)) == expected
