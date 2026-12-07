"""Simulated helpers: the `input_*`, `counter` and `timer` helpers a replay of interacting automations runs for real, described the way the sandbox child sets them up.

Standard library only: the live side builds the entries from the helpers' live states, and the sandbox child parses them and maps recorded manual changes to the service calls a dashboard would make.

An entry is `{entity_id, domain, config}`:

- `domain`: one of `SIMULATED_DOMAINS`.
- `entity_id`: the helper's own entity id, in that domain.
- `config`: the helper's YAML config, as `config_from_state` reads it off the live state. Never `initial` for an `input_*` helper, so it restores its recorded state; `counter` and `timer` carry `restore: True` for the same reason.

`parse_simulated` raises `ValueError` naming the offending `simulated[i]` field. `input_call` turns a recorded state into the service call that produces it, or `None` when no call can.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
import math
from datetime import datetime
from typing import Any

# The helper domains a replay runs for real.
SIMULATED_DOMAINS = ("input_boolean", "input_number", "input_select", "input_text", "input_datetime", "input_button", "counter", "timer")
# Most simulated helpers one scenario may carry.
MAX_SIMULATED = 50

# Per domain: the config keys read off the state attributes when present, and those that must be present.
_OPTIONAL = {
    "input_number": ("step", "mode", "unit_of_measurement"),
    "input_text": ("min", "max", "pattern", "mode"),
    "counter": ("initial", "step", "minimum", "maximum"),
}
_REQUIRED = {
    "input_number": ("min", "max"),
    "input_select": ("options",),
    "input_datetime": ("has_date", "has_time"),
    "timer": ("duration",),
}
_NONE_OK = ("minimum", "maximum")
_RESTORING = ("counter", "timer")
_UNSET_STATES = ("unknown", "unavailable")


@dataclass(slots=True)
class Simulated:
    """One simulated helper of the scenario."""

    entity_id: str
    domain: str
    object_id: str
    config: dict[str, Any]
    # Its own recorded state at the window start: restored as its last state, as after a restart.
    recorded: dict[str, Any] | None = None


def config_from_state(domain: str, attributes: Mapping[str, Any]) -> dict[str, Any]:
    """The helper's YAML config, from its live state attributes."""
    config: dict[str, Any] = {}
    if "friendly_name" in attributes:
        config["name"] = attributes["friendly_name"]
    if "icon" in attributes:
        config["icon"] = attributes["icon"]
    for key in _REQUIRED.get(domain, ()):
        if key not in attributes:
            raise ValueError(f"{domain} state has no {key} attribute")
        config[key] = attributes[key]
    for key in _OPTIONAL.get(domain, ()):
        # A `None` attribute means "not configured" (`input_text` always exposes `pattern`), which the config schema refuses; a counter's `minimum`/`maximum` take `None` as their default.
        if key in attributes and (attributes[key] is not None or key in _NONE_OK):
            config[key] = attributes[key]
    if domain in _RESTORING:
        config["restore"] = True
    return config


def parse_simulated(value: Any, valid_entity_id: Callable[[str], bool]) -> list[Simulated]:
    """The scenario's `simulated`, checked; `valid_entity_id` is Home Assistant's own check."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("simulated must be a list of {entity_id, domain, config}")
    if len(value) > MAX_SIMULATED:
        raise ValueError(f"simulated may have at most {MAX_SIMULATED} entries")
    entries: list[Simulated] = []
    seen: set[str] = set()
    for i, item in enumerate(value):
        if not isinstance(item, dict):
            raise ValueError(f"simulated[{i}] must be an object")
        domain = item.get("domain")
        if domain not in SIMULATED_DOMAINS:
            raise ValueError(f"simulated[{i}].domain must be one of {', '.join(SIMULATED_DOMAINS)}")
        entity_id = item.get("entity_id")
        if not isinstance(entity_id, str) or not valid_entity_id(entity_id) or not entity_id.startswith(f"{domain}."):
            raise ValueError(f"simulated[{i}].entity_id must be a valid {domain} entity id")
        if entity_id in seen:
            raise ValueError(f"simulated[{i}].entity_id {entity_id} is listed twice")
        seen.add(entity_id)
        config = item.get("config")
        if not isinstance(config, dict):
            raise ValueError(f"simulated[{i}].config must be an object")
        entries.append(Simulated(entity_id, domain, entity_id.split(".", 1)[1], config))
    return entries


def _duration(seconds: float) -> str:
    total = round(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def input_call(domain: str, state: str, attributes: Mapping[str, Any], at: datetime) -> tuple[str, dict[str, Any]] | None:
    """The service call a dashboard makes to produce this recorded state at `at`, or `None` when none can."""
    if state in _UNSET_STATES:
        return None
    match domain:
        case "input_boolean":
            return ("turn_on" if state == "on" else "turn_off", {})
        case "input_number":
            try:
                value = float(state)
            except ValueError:
                return None
            return ("set_value", {"value": value}) if math.isfinite(value) else None
        case "counter":
            try:
                return "set_value", {"value": int(float(state))}
            except (ValueError, OverflowError):
                return None
        case "input_text":
            return "set_value", {"value": state}
        case "input_select":
            return "select_option", {"option": state}
        case "input_datetime":
            has_date, has_time = attributes.get("has_date"), attributes.get("has_time")
            key = "datetime" if has_date and has_time else "date" if has_date else "time" if has_time else None
            return None if key is None else ("set_datetime", {key: state})
        case "input_button":
            return "press", {}
        case "timer":
            if state == "paused":
                return "pause", {}
            if state == "idle":
                return "cancel", {}
            if state != "active":
                return None
            try:
                remaining = (datetime.fromisoformat(attributes["finishes_at"]) - at).total_seconds()
            except (KeyError, TypeError, ValueError):
                return None
            return ("start", {"duration": _duration(remaining)}) if remaining > 0 else None
    return None
