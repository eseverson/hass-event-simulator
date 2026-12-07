"""The chain: the automations an edit to one automation sets off, and the helpers a replay of them runs for real (the interacting automations spec, §2).

Automations link only through what the sandbox simulates: helper entities (`SIMULATED_DOMAINS`), event types, and `automation.*` calls. A device entity an automation writes (`light.hall`) never links two automations; when the chain's runs changed it in the window it is `driven`, a candidate for a stale track. `config_writes` and `build_chain` are pure; `async_get_chain` adds what only the live instance knows: the configs, the registries, the helpers' live states, and the recorder's record of what the window's automation runs wrote.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import partial
from typing import Any, NamedTuple

from sqlalchemy.exc import SQLAlchemyError

from homeassistant.components.automation import DATA_COMPONENT
from homeassistant.components.recorder import get_instance
from homeassistant.core import HomeAssistant, valid_entity_id
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers.recorder import session_scope
from homeassistant.helpers.template import is_template_string
from homeassistant.util import dt as dt_util

from .attribution import WindowRun, read_context_writes, read_window_runs
from .history import (
    _PAYLOAD_KEYS,
    MAX_ENTITIES,
    SimulatorError,
    _alias,
    _recorder_failed,
    async_get_timeline,
    check_window,
    config_reads,
)
from .sandbox.simulated import SIMULATED_DOMAINS, config_from_state

# Most automations in one chain: what one interacting replay takes (sandbox/engine.py MAX_AUTOMATIONS; the engine is child-only, so not imported here).
MAX_AUTOMATIONS = 25
# `automation.*` services that act on the automations they name.
_AUTOMATION_SERVICES = frozenset({"trigger", "turn_on", "turn_off", "toggle"})
# `homeassistant.*` services whose handler calls each named entity's own domain.
_GENERIC_SERVICES = frozenset({"turn_on", "turn_off", "toggle"})
# The only helper domain with `turn_on` / `turn_off` / `toggle`: live Home Assistant skips the other helpers a `homeassistant.*` call names, and so does the sandbox.
_GENERIC_HELPERS = frozenset({"input_boolean"})
# Target keys that name registry items rather than entities.
_REGISTRY_KEYS = ("area_id", "device_id", "floor_id", "label_id")
# How long before the window a run may have started and still count for what it wrote inside the window (a `delay`, a `wait_for_trigger`): its writes there are the chain's, though it is no live run of the window.
RUN_LOOKBACK = timedelta(hours=24)
# A window one microsecond long: its start states, without reading the window's changes.
_INSTANT = timedelta(microseconds=1)


@dataclass(frozen=True)
class Writes:
    """What an automation's own actions write, as far as its config says.

    `entities`: the helper entities (`SIMULATED_DOMAINS`) its calls name. `events`: the event types its `event:` actions fire. `automations`: the automations its `automation.*` calls (and `homeassistant.turn_on` / `turn_off` / `toggle`) act on. `scripts`: the scripts its calls run. `scenes`: the scenes its calls turn on (`scene.turn_on`, `homeassistant.turn_on`), and `scene.apply` when it calls that; a scene sets its entities in the caller's context, but the sandbox only records scene calls. `templated`: slash paths (`actions/0`, `actions/1/then/0`) of its helper-domain calls whose target is a template, which only the recorder can resolve. `fired`: each `event:` action's type and data (`None` when the data is a template), to match against `event_data` filters; without an entry an event type matches every filter.
    """

    entities: frozenset[str] = frozenset()
    events: frozenset[str] = frozenset()
    automations: frozenset[str] = frozenset()
    scripts: frozenset[str] = frozenset()
    scenes: frozenset[str] = frozenset()
    templated: tuple[str, ...] = ()
    fired: tuple[tuple[str, Any], ...] = field(default=(), hash=False)


@dataclass(frozen=True)
class Node:
    """One automation in the graph: the entities it reads (`history.config_reads`), what it writes, and its event triggers as `(event_type, event_data filter)`."""

    reads: frozenset[str]
    writes: Writes
    event_triggers: tuple[tuple[str, dict[str, Any]], ...] = field(default=(), hash=False)


class ChainResult(NamedTuple):
    """What `build_chain` finds: the `members` (root first), each one's `reasons`, `left_out` past the cap, each member's `roles` and how many ancestors of the root there are (`upstream_count`)."""

    members: list[str]
    reasons: dict[str, list[dict[str, Any]]]
    left_out: list[str]
    roles: dict[str, str]
    upstream_count: int


@dataclass(slots=True)
class _Call:
    """A service-call action: its slash path, service, and what its target names (entity ids lower-cased; the target's templates as written)."""

    path: str
    domain: str
    service: str
    entity_ids: list[str]
    registry: dict[str, set[str]]
    templates: list[str]


def config_writes(config: Mapping[str, Any]) -> Writes:
    """What the config's own actions write (see `Writes`). A target named by area, device, floor or label is not resolved here (`async_get_chain` does it through the registries), and calls to other domains (a light, a scene, a notification) write nothing that links automations."""
    entities: set[str] = set()
    events: set[str] = set()
    automations: set[str] = set()
    scripts: set[str] = set()
    scenes: set[str] = set()
    templated: list[str] = []
    fired: list[tuple[str, Any]] = []
    for path, node in _actions(config):
        if isinstance(event_type := node.get("event"), str) and not is_template_string(event_type):
            events.add(event_type)
            data = node.get("event_data", {})
            fired.append((event_type, None if "event_data_template" in node or not isinstance(data, dict) else data))
        if (call := _call(path, node)) is None:
            continue
        found_entities, found_automations = _split_written(call, call.entity_ids)
        entities |= found_entities
        automations |= found_automations
        if call.domain in SIMULATED_DOMAINS and call.templates:
            templated.append(path)
        if (call.domain == "homeassistant" and call.service in _GENERIC_SERVICES and call.service != "turn_off") or (
            call.domain == "script" and call.service in ("turn_on", "toggle")
        ):
            scripts |= {entity_id for entity_id in call.entity_ids if _domain(entity_id) == "script"}
        elif call.domain == "script" and call.service not in ("turn_off", "reload"):
            scripts.add(f"script.{call.service}")
        if call.domain in ("scene", "homeassistant") and call.service == "turn_on":
            scenes |= {entity_id for entity_id in call.entity_ids if _domain(entity_id) == "scene"}
        elif call.domain == "scene" and call.service == "apply":
            scenes.add("scene.apply")
    return Writes(
        entities=frozenset(entities),
        events=frozenset(events),
        automations=frozenset(automations),
        scripts=frozenset(scripts),
        scenes=frozenset(scenes),
        templated=tuple(templated),
        fired=tuple(fired),
    )


def build_chain(
    root: str,
    nodes: Mapping[str, Node],
    exclude: Collection[str],
    cap: int = MAX_AUTOMATIONS,
    *,
    include: Collection[str] = (),
    upstream: bool = False,
) -> ChainResult:
    """The chain from `root` (one of `nodes`): `ChainResult(members, reasons, left_out, roles, upstream_count)`.

    A links to B when A writes an entity B reads (`reads`), fires an event type B has an event trigger on whose `event_data` it can match (`event`), writes a timer B has a `timer.*` event trigger on, for that timer or for any (`timer_event`), or calls `automation.*` on B (`calls`). Members are found breadth-first from the root and the `include`d automations (added by hand, in the given order, right after the root; one that is not in `nodes` or is in `exclude` is ignored), an automation's links in entity id order, never through `exclude` (the root is never excluded, and `exclude` beats `include`). With `upstream`, the root's ancestors follow (the automations with a link into the root, and theirs in turn, nearest first, never through `exclude`; a downstream member the walk reaches is passed through, so its ancestors count, but it is not itself upstream); `upstream_count` is how many upstream members there are, with `upstream` or not. Past `cap` the rest is `left_out`, upstream members first. `roles` says why each member is in: `root`, `added`, `downstream` or `upstream`. A member's reasons are the links into it from the other members that are not upstream, in member order: `{"kind", "entity_id" | "event_type", "written_by"}` (a `timer_event` has both); the root has none, an added one starts with `{"kind": "added"}`, and an upstream member's are its links out into members, each with `"read_by"`: the member it feeds.
    """
    readers: dict[str, list[str]] = {}
    listeners: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for entity_id, item in sorted(nodes.items()):
        for read in item.reads:
            readers.setdefault(read, []).append(entity_id)
        for event_type, wanted in item.event_triggers:
            listeners.setdefault(event_type, []).append((entity_id, wanted))
    timer_listeners = [(event_type, listener) for event_type in sorted(listeners) if event_type.startswith("timer.") for listener in listeners[event_type]]

    def links(source: str) -> list[tuple[str, dict[str, Any]]]:
        writes = nodes[source].writes
        found: list[tuple[str, dict[str, Any]]] = []
        for entity_id in sorted(writes.entities):
            found += [(target, {"kind": "reads", "entity_id": entity_id, "written_by": source}) for target in readers.get(entity_id, ())]
        for event_type in sorted(writes.events):
            data = [data for fired_type, data in writes.fired if fired_type == event_type] or [None]
            found += [
                (target, {"kind": "event", "event_type": event_type, "written_by": source})
                for target, wanted in listeners.get(event_type, ())
                if any(item is None or _matches(item, wanted) for item in data)
            ]
        for timer in sorted(entity_id for entity_id in writes.entities if entity_id.startswith("timer.")):
            found += [
                (target, {"kind": "timer_event", "event_type": event_type, "entity_id": timer, "written_by": source})
                for event_type, (target, wanted) in timer_listeners
                if _names_timer(wanted, timer)
            ]
        found += [(target, {"kind": "calls", "entity_id": target, "written_by": source}) for target in sorted(writes.automations) if target in nodes]
        return [(target, reason) for target, reason in found if target != source]

    out = {source: links(source) for source in nodes}
    # Excluded automations count as already seen, so the search never enters them; the root is in the chain whatever `exclude` says.
    added = [entity_id for entity_id in dict.fromkeys(include) if entity_id != root and entity_id not in exclude and entity_id in nodes]
    seen = {root, *exclude, *added}
    order = [root, *added]
    queue = deque(order)
    while queue:
        source = queue.popleft()
        for target in sorted({target for target, _ in out[source]} - seen):
            seen.add(target)
            order.append(target)
            queue.append(target)
    downstream = len(order)
    # The root's ancestors over the reversed links, nearest first. The walk goes through a downstream member it reaches (a loop member is an ancestor too, and so are its own ancestors) but records it as no upstream member and counts it; `exclude` blocks it fully.
    downstream_members = set(order)
    incoming: dict[str, list[str]] = {}
    for source, found in out.items():
        for target in {target for target, _ in found}:
            incoming.setdefault(target, []).append(source)
    ancestors: list[str] = []
    walked = {root, *exclude}
    queue = deque([root])
    while queue:
        for source in sorted(incoming.get(queue.popleft(), ())):
            if source not in walked:
                walked.add(source)
                if source not in downstream_members:
                    ancestors.append(source)
                queue.append(source)
    if upstream:
        order += ancestors
    members, left_out = order[:cap], order[cap:]
    roles = {member: "downstream" for member in members[:downstream]} | {member: "upstream" for member in members[downstream:]}
    roles[root] = "root"
    roles |= {member: "added" for member in added if member in roles}
    reasons: dict[str, list[dict[str, Any]]] = {member: [{"kind": "added"}] if roles[member] == "added" else [] for member in members}
    for source in members:
        for target, reason in out[source]:
            if roles[source] == "upstream":
                feeds = {**reason, "read_by": target}
                if target in reasons and feeds not in reasons[source]:
                    reasons[source].append(feeds)
            elif target in reasons and target != root and roles[target] != "upstream" and reason not in reasons[target]:
                reasons[target].append(reason)
    return ChainResult(members, reasons, left_out, roles, len(ancestors))


def build_chains(
    root: str,
    graphs: Sequence[Mapping[str, Node]],
    exclude: Collection[str],
    cap: int = MAX_AUTOMATIONS,
    *,
    include: Collection[str] = (),
    upstream: bool = False,
) -> ChainResult:
    """The chain from `root` over several graphs of the same automations, as `build_chain` gives it for one.

    Ruling R22: `async_get_chain` passes the graph of the edited configs and that of the live ones, so an edit that cuts a link (A no longer writes what B reads) keeps B in the chain: both replays run it, and its runs show as lost; the same holds for upstream members. Members are those of the first graph's chain, then those only a later graph's chain reaches, each graph's in its own order, with the upstream ones after the rest; past `cap` the rest is `left_out`. A member's reasons are the links into it (out of it, for an upstream member) from the other members in any graph, the first graph's first. A member's role is that of the first graph that has it (one upstream in one graph and downstream in another keeps the first graph's role and its place in the order, with reasons from both graphs), and `upstream_count` that of the first graph that has the root. A graph without the root is skipped.
    """
    order: list[str] = []
    found: list[dict[str, list[dict[str, Any]]]] = []
    roles: dict[str, str] = {}
    upstream_count: int | None = None
    for nodes in graphs:
        if root not in nodes:
            continue
        result = build_chain(root, nodes, exclude, cap=len(nodes), include=include, upstream=upstream)
        order += [member for member in result.members if member not in order]
        roles |= {member: role for member, role in result.roles.items() if member not in roles}
        if upstream_count is None:
            upstream_count = result.upstream_count
        found.append(result.reasons)
    order = [member for member in order if roles[member] != "upstream"] + [member for member in order if roles[member] == "upstream"]
    members, left_out = order[:cap], order[cap:]
    kept = set(members)
    out: dict[str, list[dict[str, Any]]] = {member: [] for member in members}
    for reasons in found:
        for member in members:
            out[member] += [
                reason
                for reason in reasons.get(member, ())
                if reason.get("written_by", member) in kept and reason.get("read_by", member) in kept and reason not in out[member]
            ]
    return ChainResult(members, out, left_out, {member: roles[member] for member in members}, upstream_count or 0)


async def async_get_chain(
    hass: HomeAssistant,
    root: str,
    start: datetime,
    end: datetime,
    configs: Mapping[str, dict[str, Any]] | None = None,
    exclude: Collection[str] = (),
    include: Collection[str] = (),
    upstream: bool = False,
) -> dict[str, Any]:
    """The chain an edit to `root` sets off over [start, end), and what a replay of it simulates (spec §2): `{automations, upstream_count, simulated, driven, live_runs, recorded, warnings}`; each automation also gives what it `reads`, `fires` and `calls` (rulings R20, R23), and `recorded` says whether the recorder still holds the window (ruling R26, `_holds`). `include` adds automations by hand (each follows its own downstream, one that does not exist is `not_found`), `upstream` takes in the root's ancestors, and `upstream_count` says how many there are; each automation's `role` is `root`, `added`, `downstream` or `upstream`.

    `configs` (`{entity_id: config}`, the panel's edited configs) stand in for the live configs when reading what each automation reads and writes; one with no live automation takes part as well. With edits the chain is the union of the edited configs' chain and the live configs' (ruling R22, `build_chains`), and a helper either config of a member writes is simulated. What the recorder says the window's runs wrote is always of the live automations: it resolves templated helper targets (`templated_target`), and gives `driven` (the entities other than simulated helpers and the chain's own automations that the chain's runs changed) and `live_runs` (each member's `automation_triggered` times of the runs a replay starts too, `_live_runs`). Writes are counted from runs whose actions started in the window or up to `RUN_LOOKBACK` before it, and only where they fall in the window; `live_runs` holds only the runs that started in it. A simulated helper's `config` is rebuilt from its live state (`config_from_state`); one that has no live state, or whose state lacks a required setting, is left out with `helper_config_unreadable`, one whose settings differ from its window-start state gets `helper_config_changed`, and a running timer whose configured duration cannot be read gets `helper_config_uncertain` (see `_async_simulated`).
    """
    start, end = dt_util.as_utc(start), dt_util.as_utc(end)
    check_window(start, end)
    # The automation entities and their configs as written (`raw_config`), read as core's automation integration reads them itself (`websocket_config` and `_automations_with_x` in homeassistant/components/automation/__init__.py), as history.py `async_get_automation` does. Read only.
    component = hass.data.get(DATA_COMPONENT)
    live = {entity.entity_id: entity for entity in component.entities} if component is not None else {}
    live_configs = {entity_id: entity.raw_config or {} for entity_id, entity in live.items()}
    edited = dict(configs or {})
    used = live_configs | edited
    if root not in used:
        raise SimulatorError("not_found", f"No automation {root}")
    for entity_id in include:
        if entity_id not in used:
            raise SimulatorError("not_found", f"No automation {entity_id}")

    calls = {entity_id: list(_calls(config)) for entity_id, config in used.items()}
    # The live configs of the edited automations, for the live graph (ruling R22).
    live_calls = {entity_id: list(_calls(live_configs[entity_id])) for entity_id in edited if entity_id in live_configs}
    templated = {entity_id: _templated(found) for entity_id, found in calls.items()}
    live_templated = {entity_id: _templated(found) for entity_id, found in live_calls.items()}
    wanted = {entity_id for found in (templated, live_templated) for entity_id, items in found.items() if items}
    runs, written = await get_instance(hass).async_add_executor_job(partial(_read_runs, hass, start, end, wanted))
    runs_of: dict[str, list[tuple[bytes, float]]] = {}
    for run in runs:
        runs_of.setdefault(run.entity_id, []).append((run.context_id, run.started))

    def recorded_writes(entity_id: str) -> set[str]:
        return set().union(*(written.get(context_id, ()) for context_id, _ in runs_of.get(entity_id, ())))

    def node_of(entity_id: str, config: Mapping[str, Any], found_calls: list[_Call], found_templated: list[_Call]) -> Node:
        writes = config_writes(config)
        entities, automations = set(writes.entities), set(writes.automations)
        for call in found_calls:
            if call.registry:
                found_entities, found_automations = _split_written(call, _registry_entities(hass, call.registry))
                entities |= found_entities
                automations |= found_automations
        if domains := {call.domain for call in found_templated}:
            entities |= {found for found in recorded_writes(entity_id) if _domain(found) in domains}
        if entities != writes.entities or automations != writes.automations:
            writes = replace(writes, entities=frozenset(entities), automations=frozenset(automations))
        return Node(frozenset(config_reads(hass, config)), writes, _event_triggers(config))

    nodes = {entity_id: node_of(entity_id, config, calls[entity_id], templated[entity_id]) for entity_id, config in used.items()}
    # Ruling R22: with edits, the live graph too, so an edit that cuts a link keeps what it cut off (both replays run it, and the edit shows its runs as lost). The edits' graph first: its members come first.
    graphs = [nodes]
    if edited:
        graphs.append(
            {
                entity_id: node_of(entity_id, config, live_calls[entity_id], live_templated[entity_id]) if entity_id in live_calls else nodes[entity_id]
                for entity_id, config in live_configs.items()
            }
        )
    members, reasons, left_out, roles, upstream_count = build_chains(root, graphs, exclude, MAX_AUTOMATIONS, include=include, upstream=upstream)

    def merged(member: str, part: Callable[[Writes], frozenset[str]]) -> frozenset[str]:
        """What the member writes (`part` of its writes) in either config."""
        return frozenset().union(*(part(graph[member].writes) for graph in graphs if member in graph))

    unread = [context_id for member in members if member not in wanted for context_id, _ in runs_of.get(member, ())]
    if unread:
        written |= await get_instance(hass).async_add_executor_job(partial(_read_writes, hass, unread, start, end))

    warnings: list[dict[str, str]] = []
    for member in members:
        seen: set[tuple[str, tuple[str, ...]]] = set()
        for call in [*templated.get(member, ()), *live_templated.get(member, ())]:
            if (call.path, tuple(call.templates)) in seen:
                continue
            seen.add((call.path, tuple(call.templates)))
            observed = sorted(found for found in recorded_writes(member) if _domain(found) == call.domain)
            warnings.append(
                _warning(
                    "templated_target",
                    f"{member} {call.path}: the target {', '.join(call.templates)} is a template, so the {call.domain} helpers it writes are taken from what it wrote in the window: {', '.join(observed) or 'none'}",
                )
            )
    for member in members:
        for script in sorted(merged(member, lambda writes: writes.scripts)):
            warnings.append(
                _warning("chain_through_script", f"{member} calls {script}: the chain is not followed through scripts, so whatever {script} changes is not simulated")
            )
        for scene in sorted(merged(member, lambda writes: writes.scenes)):
            warnings.append(
                _warning("chain_through_scene", f"{member} calls {scene}: the chain is not followed through scenes, so whatever {scene} sets is not simulated")
            )
    if left_out:
        warnings.append(_warning("chain_truncated", f"The chain holds at most {MAX_AUTOMATIONS} automations; left out: {', '.join(left_out)}"))

    simulated, helper_warnings = await _async_simulated(hass, members, {member: merged(member, lambda writes: writes.entities) for member in members}, start)
    warnings += helper_warnings
    simulated_ids = {item["entity_id"] for item in simulated}
    driven: dict[str, list[str]] = {}
    for member in members:
        for entity_id in sorted(recorded_writes(member) - simulated_ids - set(members)):
            driven.setdefault(entity_id, []).append(member)
    return {
        "upstream_count": upstream_count,
        "automations": [
            {
                "entity_id": member,
                "alias": _member_alias(live.get(member), used[member], member),
                "config": used[member],
                "edited": member in edited,
                "role": roles[member],
                "reasons": reasons[member],
                "reads": sorted(nodes[member].reads),
                # Ruling R23: what the member fires and calls itself, in either config, so the panel recreates a recorded bus event or on/off of a member only where the sandbox makes it again (a script or scene the member runs would have made it in the member's context too).
                "fires": sorted(merged(member, lambda writes: writes.events)),
                "calls": sorted(merged(member, lambda writes: writes.automations)),
            }
            for member in members
        ],
        "simulated": simulated,
        "driven": [{"entity_id": entity_id, "written_by": writers} for entity_id, writers in sorted(driven.items())],
        "live_runs": _live_runs(runs, members, start),
        "recorded": _holds(hass, start),
        "warnings": warnings,
    }


async def _async_simulated(hass: HomeAssistant, members: list[str], entities: Mapping[str, Collection[str]], start: datetime) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """The helpers the members write (`entities`, by member: in either config, ruling R22), each with its config from its live state and the members that write it, in entity id order; and the warnings about them.

    A timer that is not idle shows the duration of its current run, which `timer.start` can set, rather than its configured one (ruling R14): its `duration` then comes from its window-start state when that was idle, and otherwise stays the live one with a `helper_config_uncertain` warning.
    """
    writers: dict[str, list[str]] = {}
    for member in members:
        for entity_id in sorted(entities[member]):
            writers.setdefault(entity_id, []).append(member)
    simulated: list[dict[str, Any]] = []
    warnings: list[dict[str, str]] = []
    for entity_id in sorted(writers):
        domain = _domain(entity_id)
        if (state := hass.states.get(entity_id)) is None:
            warnings.append(_warning("helper_config_unreadable", f"{entity_id} is not simulated: it does not exist, so its recorded history is replayed"))
            continue
        try:
            config = config_from_state(domain, state.attributes)
        except ValueError as err:
            warnings.append(_warning("helper_config_unreadable", f"{entity_id} is not simulated: {err}, so its recorded history is replayed"))
            continue
        simulated.append({"entity_id": entity_id, "domain": domain, "config": config, "written_by": writers[entity_id]})

    ids = [item["entity_id"] for item in simulated]
    at_start: dict[str, dict[str, Any]] = {}
    for at in range(0, len(ids), MAX_ENTITIES):
        at_start |= (await async_get_timeline(hass, ids[at : at + MAX_ENTITIES], start, start + _INSTANT))["initial_states"]
    for item in simulated:
        recorded = at_start.get(item["entity_id"])
        if (state := hass.states.get(item["entity_id"])) is None:
            continue
        if item["domain"] == "timer" and state.state != "idle":
            if recorded is not None and recorded["state"] == "idle" and "duration" in recorded["attributes"]:
                item["config"]["duration"] = recorded["attributes"]["duration"]
            else:
                warnings.append(
                    _warning(
                        "helper_config_uncertain",
                        f"{item['entity_id']} is {state.state}, so its configured duration could not be read; the replay uses {item['config']['duration']}, the duration of its current run",
                    )
                )
        if recorded is None:
            continue
        before = _settings(item["domain"], recorded["state"], recorded["attributes"])
        now = _settings(item["domain"], state.state, state.attributes)
        if before is None or now is None:
            continue
        if changed := [f"{key} was {before[key]} at the window start and is {value} now" for key, value in now.items() if key in before and before[key] != value]:
            warnings.append(_warning("helper_config_changed", f"{item['entity_id']}: {'; '.join(changed)}. The replay uses its settings as they are now"))
    return simulated, warnings


def _holds(hass: HomeAssistant, start: datetime) -> bool:
    """Whether the recorder still has states from the window start on (ruling R26): a saved scenario outlives the recorder's `keep_days`, and with the window purged `live_runs` is empty, which is no fault of the replay.

    The recorder keeps the time of its oldest state row (`StatesManager.oldest_ts`, loaded at startup and after each purge); core's history integration asks it the same question, `homeassistant/components/history/helpers.py` `has_states_before`, before it answers from the database. Read only.
    """
    oldest = get_instance(hass).states_manager.oldest_ts
    return oldest is not None and start.timestamp() >= oldest


def _live_runs(runs: list[WindowRun], members: list[str], start: datetime) -> dict[str, list[str]]:
    """Each member's runs that started in the window and that a replay starts too (ruling R25), ISO UTC: one its own trigger started, or one a call from such a run started (its parent context is that run's). A run started from outside the chain (the editor's Run actions, an `automation.trigger` by a person or another automation) is left out, and so is what it called: the sandbox starts neither, so the accuracy check would count them as missing."""
    chained = set(members)
    inside = [run for run in runs if run.entity_id in chained and run.started >= start.timestamp()]
    kept: set[bytes] = set()
    # Runs are oldest first, but a call and the run it starts share their time, so repeat until nothing more is kept.
    grown = True
    while grown:
        grown = False
        for run in inside:
            if run.context_id not in kept and (run.own_trigger or run.parent_id in kept):
                kept.add(run.context_id)
                grown = True
    return {member: [dt_util.utc_from_timestamp(run.started).isoformat() for run in inside if run.entity_id == member and run.context_id in kept] for member in members}


def _settings(domain: str, state: str, attributes: Mapping[str, Any]) -> dict[str, Any] | None:
    """A helper's settings as its state shows them, without its name and icon; `None` when the state lacks one it needs. A timer's `duration` counts only while it is idle: running, it shows the duration of the current run, which `timer.start` can set."""
    try:
        settings = config_from_state(domain, attributes)
    except ValueError:
        return None
    settings.pop("name", None)
    settings.pop("icon", None)
    if domain == "timer" and state != "idle":
        settings.pop("duration", None)
    return settings


def _read_runs(hass: HomeAssistant, start: datetime, end: datetime, wanted: Collection[str]) -> tuple[list[WindowRun], dict[bytes, set[str]]]:
    """Recorder executor: the automation runs that started in the window or up to `RUN_LOOKBACK` before it (`read_window_runs`), and what the runs of the `wanted` automations wrote in the window."""
    try:
        with session_scope(hass=hass, read_only=True) as session:
            runs = read_window_runs(session, start - RUN_LOOKBACK, end)
            written = read_context_writes(session, [run.context_id for run in runs if run.entity_id in wanted], start, end)
    except SQLAlchemyError as err:
        raise _recorder_failed(err) from err
    return runs, written


def _read_writes(hass: HomeAssistant, context_ids: list[bytes], start: datetime, end: datetime) -> dict[bytes, set[str]]:
    """Recorder executor: what the runs with these contexts wrote in the window (`read_context_writes`)."""
    try:
        with session_scope(hass=hass, read_only=True) as session:
            return read_context_writes(session, context_ids, start, end)
    except SQLAlchemyError as err:
        raise _recorder_failed(err) from err


def _member_alias(entity: Any, config: Mapping[str, Any], entity_id: str) -> str:
    """The name to show: a name set in the entity's settings, else the (possibly edited) config's alias, else what Home Assistant shows."""
    if entity is not None and (entry := entity.registry_entry) is not None and entry.name:
        return str(entry.name)
    if alias := config.get("alias"):
        return str(alias)
    return _alias(entity) if entity is not None else entity_id


def _registry_entities(hass: HomeAssistant, refs: Mapping[str, Collection[str]]) -> set[str]:
    """The entities a target's `area_id` / `device_id` / `floor_id` / `label_id` reach, as Home Assistant's service helper resolves them (homeassistant/helpers/target.py `async_extract_referenced_entity_ids`): a floor's areas; a label's entities, devices and areas; a device's entities; an area's entities and those of its devices that have no area of their own. Entities reached through a device or area are left out when hidden or a config / diagnostic entity, those carrying a label when hidden."""
    ent_reg, dev_reg, area_reg = er.async_get(hass), dr.async_get(hass), ar.async_get(hass)
    areas = set(refs.get("area_id", ()))
    devices = set(refs.get("device_id", ()))
    labeled: list[er.RegistryEntry] = []
    for floor_id in refs.get("floor_id", ()):
        areas |= {area.id for area in ar.async_entries_for_floor(area_reg, floor_id)}
    for label_id in refs.get("label_id", ()):
        labeled += er.async_entries_for_label(ent_reg, label_id)
        devices |= {device.id for device in dr.async_entries_for_label(dev_reg, label_id)}
        areas |= {area.id for area in ar.async_entries_for_label(area_reg, label_id)}
    reached: list[er.RegistryEntry] = []
    for area_id in areas:
        reached += er.async_entries_for_area(ent_reg, area_id)
        for device in dr.async_entries_for_area(dev_reg, area_id):
            reached += [entry for entry in er.async_entries_for_device(ent_reg, device.id) if not entry.area_id]
    for device_id in devices:
        reached += er.async_entries_for_device(ent_reg, device_id)
    return {entry.entity_id for entry in labeled if entry.hidden_by is None} | {
        entry.entity_id for entry in reached if entry.hidden_by is None and entry.entity_category is None
    }


def _actions(config: Mapping[str, Any]) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every action of the config, nested ones included, with its slash path; disabled ones (`enabled: false`) and payloads are skipped."""
    for key in ("actions", "action"):
        if key in config:
            yield from _walk(config[key], key)


def _event_triggers(config: Mapping[str, Any]) -> tuple[tuple[str, dict[str, Any]], ...]:
    """The config's event triggers, `wait_for_trigger` ones included, as `(event_type, event_data filter)`; a templated event type could be anything and is left out."""
    found: list[tuple[str, dict[str, Any]]] = []
    for _, node in _walk(config, ""):
        if node.get("trigger", node.get("platform")) != "event" or "condition" in node:
            continue
        wanted = node.get("event_data")
        types = node.get("event_type")
        for event_type in types if isinstance(types, list) else [types]:
            if isinstance(event_type, str) and not is_template_string(event_type):
                found.append((event_type, wanted if isinstance(wanted, dict) else {}))
    return tuple(found)


def _walk(node: Any, path: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every enabled mapping under `node` with its slash path, skipping payloads (`history._PAYLOAD_KEYS`)."""
    if isinstance(node, dict):
        if node.get("enabled") is False:
            return
        yield path, node
        for key, value in node.items():
            if key not in _PAYLOAD_KEYS:
                yield from _walk(value, f"{path}/{key}" if path else str(key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _walk(value, f"{path}/{index}")


def _templated(calls: Iterable[_Call]) -> list[_Call]:
    """The helper-domain calls whose target is a template: what they write only the recorder can say."""
    return [call for call in calls if call.domain in SIMULATED_DOMAINS and call.templates]


def _calls(config: Mapping[str, Any]) -> Iterator[_Call]:
    for path, node in _actions(config):
        if (call := _call(path, node)) is not None:
            yield call


def _call(path: str, node: dict[str, Any]) -> _Call | None:
    """The action as a service call, or `None` when it is not one (or its service is a template)."""
    name = next((node[key] for key in ("action", "service") if isinstance(node.get(key), str)), None)
    if name is None or is_template_string(name) or "." not in name:
        return None
    domain, service = name.strip().lower().split(".", 1)
    call = _Call(path, domain, service, [], {}, [])
    for source in (node, node.get("target"), node.get("data"), node.get("data_template")):
        if isinstance(source, str) and is_template_string(source):
            call.templates.append(source)
            continue
        if not isinstance(source, dict):
            continue
        for key in ("entity_id", *_REGISTRY_KEYS):
            value = source.get(key)
            if isinstance(value, str) and is_template_string(value):
                call.templates.append(value)
                continue
            if isinstance(value, str):
                items = value.split(",") if key == "entity_id" else [value]
            else:
                items = value if isinstance(value, list) else []
            for item in items:
                if not isinstance(item, str):
                    continue
                if is_template_string(item):
                    call.templates.append(item)
                elif key == "entity_id":
                    if valid_entity_id(entity_id := item.strip().lower()):
                        call.entity_ids.append(entity_id)
                else:
                    call.registry.setdefault(key, set()).add(item.strip())
    return call


def _split_written(call: _Call, entity_ids: Iterable[str]) -> tuple[set[str], set[str]]:
    """Of the entities the call names (or its area / device / floor / label target reaches), the helpers it writes and the automations it acts on: a helper call writes the helpers of its own domain, an `automation.*` call acts on automations, and a `homeassistant.turn_on` / `turn_off` / `toggle` writes input_booleans and acts on automations."""
    if call.domain in SIMULATED_DOMAINS:
        domains = frozenset({call.domain})
    elif call.domain == "automation" and call.service in _AUTOMATION_SERVICES:
        domains = frozenset({"automation"})
    elif call.domain == "homeassistant" and call.service in _GENERIC_SERVICES:
        domains = _GENERIC_HELPERS | {"automation"}
    else:
        return set(), set()
    written = {entity_id for entity_id in entity_ids if _domain(entity_id) in domains}
    automations = {entity_id for entity_id in written if _domain(entity_id) == "automation"}
    return written - automations, automations


def _matches(data: Any, wanted: Any) -> bool:
    """Whether fired event data passes an event trigger's `event_data` filter as the trigger checks it (each key present and equal, mappings key by key); a template on either side could render to anything, so it passes."""
    if _is_template(data) or _is_template(wanted):
        return True
    if isinstance(wanted, dict):
        return isinstance(data, dict) and all(key in data and _matches(data[key], value) for key, value in wanted.items())
    return bool(data == wanted)


def _names_timer(wanted: Mapping[str, Any], timer: str) -> bool:
    """Whether a `timer.*` event trigger's `event_data` filter lets events of `timer` through: it names that timer, or none."""
    named = wanted.get("entity_id")
    if named is None or _is_template(named):
        return True
    return timer in [item.strip().lower() for item in (named if isinstance(named, list) else [named]) if isinstance(item, str)]


def _is_template(value: Any) -> bool:
    return isinstance(value, str) and is_template_string(value)


def _domain(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def _warning(code: str, message: str) -> dict[str, str]:
    return {"code": code, "message": message}
