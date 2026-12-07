"""WebSocket API consumed by the sidebar panel. Every command is admin-only."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import date, datetime, tzinfo
from functools import partial
import logging
import threading
from typing import Any

import astral
import astral.sun
import voluptuous as vol
import yaml

from homeassistant.components import websocket_api
from homeassistant.const import MAJOR_VERSION, MINOR_VERSION
from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv, entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.yaml import parse_yaml

from . import chain, device_triggers, history, runner
from .const import DOMAIN
from .history import (
    MAX_BUS_EVENTS,
    MAX_ENTITIES,
    MAX_EVENTS,
    MAX_SUGGEST_EVENTS,
    MAX_SUGGEST_WINDOW,
    SimulatorError,
    check_window,
)
from .packed import event_count, unpack_events
from .runner import SandboxError
from .sandbox.simulated import MAX_SIMULATED
from .store import (
    HELPERS_SCHEMA,
    LABEL_SCHEMA,
    MAX_EXCLUDED,
    MAX_LABELS,
    SCENARIO_FIELDS,
    TOLERANCE_SCHEMA,
    ScenarioStore,
)
from .suggest.evaluate import Fire
from .suggest.exact import apply_exact, fires_from_runs, mark_approximate, plan_validation
from .suggest.labels import Labels, Tolerance
from .suggest.search import SuggestOptions, SuggestResult, suggest
from .suggest.timeline import Timeline, to_ts

_LOGGER = logging.getLogger(__name__)

Handler = Callable[[HomeAssistant, websocket_api.ActiveConnection, dict[str, Any]], Awaitable[None]]


def _error_payload(err: Exception) -> dict[str, Any]:
    """The `error` object of a failed `simulate/subscribe` event, coded as `_wrap` codes a failed command."""
    if isinstance(err, SimulatorError):
        error = {"code": err.code, "message": str(err)}
        if isinstance(err, SandboxError):
            error["stderr_tail"] = err.stderr_tail
        return error
    _LOGGER.error("event_simulator websocket command failed", exc_info=err)
    return {"code": websocket_api.ERR_UNKNOWN_ERROR, "message": f"{type(err).__name__}: {err}"}


def _wrap(func: Handler) -> Handler:
    """Send SimulatorError as its own error code, anything else as unknown_error.

    A SandboxError also carries `stderr_tail` in the error payload; the frontend's `callWS` rejects with that whole payload, so the panel reads it as `e.stderr_tail`.
    """

    async def wrapper(hass, connection, msg):
        try:
            await func(hass, connection, msg)
        except SandboxError as err:
            # The panel shows `stderr_tail` (the child's last log lines) under the message.
            error = websocket_api.error_message(msg["id"], err.code, str(err))
            error["error"]["stderr_tail"] = err.stderr_tail
            connection.send_message(error)
        except SimulatorError as err:
            connection.send_error(msg["id"], err.code, str(err))
        except Exception as err:  # noqa: BLE001
            _LOGGER.exception("event_simulator websocket command failed")
            connection.send_error(
                msg["id"], websocket_api.ERR_UNKNOWN_ERROR, f"{type(err).__name__}: {err}"
            )

    wrapper.__name__ = func.__name__
    return wrapper


@callback
def async_register(hass: HomeAssistant) -> None:
    websocket_api.async_register_command(hass, ws_automations)
    websocket_api.async_register_command(hass, ws_automation)
    websocket_api.async_register_command(hass, ws_history)
    websocket_api.async_register_command(hass, ws_bus_events)
    websocket_api.async_register_command(hass, ws_device_lanes)
    websocket_api.async_register_command(hass, ws_chain)
    websocket_api.async_register_command(hass, ws_calendar_events)
    websocket_api.async_register_command(hass, ws_scenarios_list)
    websocket_api.async_register_command(hass, ws_scenarios_get)
    websocket_api.async_register_command(hass, ws_scenarios_save)
    websocket_api.async_register_command(hass, ws_scenarios_delete)
    websocket_api.async_register_command(hass, ws_simulate)
    websocket_api.async_register_command(hass, ws_simulate_subscribe)
    websocket_api.async_register_command(hass, ws_suggest_subscribe)


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/automations"})
@websocket_api.async_response
@_wrap
async def ws_automations(hass, connection, msg: dict[str, Any]) -> None:
    connection.send_result(msg["id"], history.async_list_automations(hass))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/automation", vol.Required("entity_id"): cv.entity_id}
)
@websocket_api.async_response
@_wrap
async def ws_automation(hass, connection, msg: dict[str, Any]) -> None:
    connection.send_result(msg["id"], history.async_get_automation(hass, msg["entity_id"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/device_lanes", vol.Required("automation"): vol.Any(dict, str)}
)
@websocket_api.async_response
@_wrap
async def ws_device_lanes(hass, connection, msg: dict[str, Any]) -> None:
    """The device lanes for an automation config, edited or not (`device_triggers.async_device_lanes`): one per device its integration-specific device triggers name, with the bus event each of the device's triggers is, and the device triggers that cannot replay."""
    config = msg["automation"]
    if isinstance(config, str):
        config = await hass.async_add_executor_job(parse_automation_yaml, config)
    connection.send_result(msg["id"], await device_triggers.async_device_lanes(hass, config))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/history",
        vol.Required("entity_ids"): [cv.entity_id],
        vol.Required("start"): cv.datetime,
        vol.Required("end"): cv.datetime,
        # Each initial state and event also carries `origin`: who wrote it (an automation run, a person, or nobody).
        vol.Optional("origins", default=False): cv.boolean,
    }
)
@websocket_api.async_response
@_wrap
async def ws_history(hass, connection, msg: dict[str, Any]) -> None:
    """The recorded timeline of the entities in the window, up to a Suggest window long (the panel shows Suggest mode's longer windows too); `simulate` still refuses a replay longer than `history.MAX_WINDOW`."""
    connection.send_result(
        msg["id"],
        await history.async_get_timeline(
            hass, msg["entity_ids"], msg["start"], msg["end"], max_window=MAX_SUGGEST_WINDOW, origins=msg["origins"]
        ),
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/bus_events",
        vol.Required("start"): cv.datetime,
        vol.Required("end"): cv.datetime,
        vol.Optional("event_types"): [cv.string],
        vol.Optional("origins", default=False): cv.boolean,
    }
)
@websocket_api.async_response
@_wrap
async def ws_bus_events(hass, connection, msg: dict[str, Any]) -> None:
    """The recorded bus events of the window (`history.async_get_bus_events`): what the panel's events lane shows, and a replay of an event-triggered automation fires."""
    connection.send_result(
        msg["id"],
        await history.async_get_bus_events(
            hass, msg["start"], msg["end"], event_types=msg.get("event_types"), origins=msg["origins"]
        ),
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/chain",
        vol.Required("entity_id"): cv.entity_id,
        vol.Required("start"): cv.datetime,
        vol.Required("end"): cv.datetime,
        # The panel's edited configs, by automation entity id: a config dict or YAML text.
        vol.Optional("configs", default=dict): {cv.entity_id: vol.Any(dict, str)},
        vol.Optional("exclude", default=list): vol.All([cv.entity_id], vol.Length(max=MAX_EXCLUDED)),
        # Automations added to the chain by hand, and whether it takes in the root's ancestors too.
        vol.Optional("include", default=list): vol.All([cv.entity_id], vol.Length(max=MAX_EXCLUDED)),
        vol.Optional("upstream", default=False): cv.boolean,
    }
)
@websocket_api.async_response
@_wrap
async def ws_chain(hass, connection, msg: dict[str, Any]) -> None:
    """The chain of automations an edit to `entity_id` sets off over the window, and what a replay of it simulates (`chain.async_get_chain`, up to `history.MAX_WINDOW` long).

    `include` adds automations to the chain by hand (an unknown one is `not_found`) and `upstream` takes in the automations that feed `entity_id`. A chain with more simulated helpers than the sandbox takes (`MAX_SIMULATED`) is refused with `too_many_simulated`, since the replay of it would be.
    """
    configs = {
        entity_id: await hass.async_add_executor_job(parse_automation_yaml, config) if isinstance(config, str) else config
        for entity_id, config in msg["configs"].items()
    }
    found = await chain.async_get_chain(
        hass,
        msg["entity_id"],
        dt_util.as_utc(msg["start"]),
        dt_util.as_utc(msg["end"]),
        configs=configs,
        exclude=msg["exclude"],
        include=msg["include"],
        upstream=msg["upstream"],
    )
    if (count := len(found["simulated"])) > MAX_SIMULATED:
        raise SimulatorError(
            "too_many_simulated",
            f"This chain has {count} simulated helpers; the sandbox takes at most {MAX_SIMULATED}. Drop some automations from the chain to shrink it",
        )
    connection.send_result(msg["id"], found)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/calendar_events",
        vol.Required("entity_ids"): vol.All([cv.entity_id], vol.Length(max=MAX_ENTITIES)),
        vol.Required("start"): cv.datetime,
        vol.Required("end"): cv.datetime,
    }
)
@websocket_api.async_response
@_wrap
async def ws_calendar_events(hass, connection, msg: dict[str, Any]) -> None:
    """The events of the calendars around the window (`history.async_get_calendar_events`): what the panel's calendar lane shows, and what a replay's calendar triggers fire on."""
    connection.send_result(
        msg["id"],
        await history.async_get_calendar_events(
            hass, msg["entity_ids"], msg["start"], msg["end"], context=connection.context(msg)
        ),
    )


def _store(hass: HomeAssistant) -> ScenarioStore:
    """The loaded config entry's scenario store (the integration is single-instance)."""
    if not (entries := hass.config_entries.async_loaded_entries(DOMAIN)):
        raise SimulatorError("not_loaded", "Event Simulator is not set up")
    return entries[0].runtime_data


@websocket_api.require_admin
@websocket_api.websocket_command({vol.Required("type"): f"{DOMAIN}/scenarios/list"})
@websocket_api.async_response
@_wrap
async def ws_scenarios_list(hass, connection, msg: dict[str, Any]) -> None:
    connection.send_result(msg["id"], _store(hass).summaries())


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/scenarios/get", vol.Required("scenario_id"): str}
)
@websocket_api.async_response
@_wrap
async def ws_scenarios_get(hass, connection, msg: dict[str, Any]) -> None:
    connection.send_result(msg["id"], _store(hass).get(msg["scenario_id"]))


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/scenarios/save",
        vol.Optional("scenario_id"): str,
        **SCENARIO_FIELDS,
    }
)
@websocket_api.async_response
@_wrap
async def ws_scenarios_save(hass, connection, msg: dict[str, Any]) -> None:
    connection.send_result(
        msg["id"], await _store(hass).async_save_scenario(msg, msg.get("scenario_id"))
    )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/scenarios/delete", vol.Required("scenario_id"): str}
)
@websocket_api.async_response
@_wrap
async def ws_scenarios_delete(hass, connection, msg: dict[str, Any]) -> None:
    await _store(hass).async_delete(msg["scenario_id"])
    connection.send_result(msg["id"])


# The longest automation YAML the simulate command parses, and how many nodes it may expand to (anchors and aliases count every time they are used).
MAX_YAML_CHARS = 256 * 1024
MAX_YAML_NODES = 100_000
# Tags a plain YAML document resolves to: the safe loader's own, plus the merge key.
_SAFE_TAGS = frozenset(tag for tag in yaml.SafeLoader.yaml_constructors if tag) | {
    "tag:yaml.org,2002:merge"
}
_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _aware_utc_iso(value: Any) -> str:
    """A datetime as an ISO UTC string; one without an offset is taken as local time, as `history` does."""
    return dt_util.as_utc(cv.datetime(value)).isoformat()


# The sandbox's `traces` modes (sandbox/engine.py TRACE_MODES; the engine is child-only, so not imported here).
TRACE_MODES = ("full", "summary", "none")
# Automations one replay takes (sandbox/engine.py MAX_AUTOMATIONS) and kept helper inputs it takes (MAX_SIMULATED_INPUTS); the engine is child-only, so neither is imported here.
MAX_AUTOMATIONS = 25
MAX_SIMULATED_INPUTS = 10_000


def _one_automation_key(scenario: dict[str, Any]) -> dict[str, Any]:
    """Exactly one of `automation` (a single replay) and `automations` (a chain)."""
    if ("automation" in scenario) == ("automations" in scenario):
        raise vol.Invalid("a scenario takes exactly one of automation and automations")
    return scenario


# Only what the live side needs is checked here; the child validates the rest and answers with a structured error.
_SIMULATE_FIELDS = vol.Schema(
    {
        vol.Required("start"): _aware_utc_iso,
        vol.Required("end"): _aware_utc_iso,
        vol.Optional("automation"): vol.Any(dict, str),
        vol.Optional("automations"): vol.All([vol.Any(dict, str)], vol.Length(max=MAX_AUTOMATIONS)),
        # Interacting replay (#53, with `automations`): the chain's helpers run as Home Assistant's own integrations (`simulated`: `[{entity_id, domain, config}]`, `chain` command), the kept recorded changes of them are `simulated_inputs`. The child checks the items.
        vol.Optional("interacting"): bool,
        vol.Optional("simulated"): vol.All(list, vol.Length(max=MAX_SIMULATED)),
        vol.Optional("simulated_inputs"): vol.All(list, vol.Length(max=MAX_SIMULATED_INPUTS)),
        vol.Optional("core"): dict,
        vol.Optional("services"): dict,
        vol.Optional("initial_states", default=dict): dict,
        # A plain list, or packed (packed.py) to fit the websocket's 4 MiB message limit; unpacked in the executor (`_scenario_events`).
        vol.Optional("events", default=list): vol.Any(list, dict),
        # Recorded bus events fired at their times (`event_simulator/bus_events`), for event triggers.
        vol.Optional("bus_events"): vol.All(list, vol.Length(max=MAX_BUS_EVENTS)),
        # Calendar events by calendar (`event_simulator/calendar_events`), for calendar triggers; the child checks each event.
        vol.Optional("calendars"): dict,
        # Trend / Derivative helpers the sandbox sets up before the automation (`[{domain, entity_id, options, title?}]`, see sandbox/helpers.py); their states come back as `helper_states`. The child checks the options.
        vol.Optional("helpers"): HELPERS_SCHEMA,
        # How much each run carries (the engine's TRACE_MODES): the panel needs `full`; a long validation can ask for `summary` or `none` to stay under the output cap.
        vol.Optional("traces"): vol.In(TRACE_MODES),
    },
    extra=vol.ALLOW_EXTRA,
)
SIMULATE_SCENARIO = vol.All(_SIMULATE_FIELDS, _one_automation_key)


@websocket_api.require_admin
@websocket_api.websocket_command(
    {vol.Required("type"): f"{DOMAIN}/simulate", vol.Required("scenario"): SIMULATE_SCENARIO}
)
@websocket_api.async_response
@_wrap
async def ws_simulate(hass, connection, msg: dict[str, Any]) -> None:
    """Replay a scenario in the sandbox and send its result (see `async_simulate`).

    The replay is registered as a subscription of its message id, so the connection closing (or an `unsubscribe_events` for that id) cancels it and kills the child instead of leaving it to run out its timeout.
    """
    cancel = asyncio.current_task().cancel
    connection.subscriptions[msg["id"]] = cancel
    try:
        result = await async_simulate(hass, msg["scenario"])
    finally:
        if connection.subscriptions.get(msg["id"]) is cancel:
            del connection.subscriptions[msg["id"]]
    connection.send_result(msg["id"], result)


class _Replay:
    """A `simulate/subscribe` replay in flight; calling it (unsubscribe, connection close) cancels it."""

    def __init__(self, task: asyncio.Task[None], role: str | None = None) -> None:
        self.task = task
        # What a newer replay on the connection must share to supersede this one (None: a replay sent with no role).
        self.role = role

    def __call__(self) -> None:
        self.task.cancel()


def _supersede(
    connection: websocket_api.ActiveConnection, kind: type[_Replay], message: str, role: str | None = None
) -> None:
    """Cancel every unfinished subscription of exactly `kind` and `role` on the connection and tell each it was `superseded` (newest wins). No role is a role of its own."""
    for sub_id, sub in list(connection.subscriptions.items()):
        # A finished one has answered already and waits for the client's unsubscribe.
        if type(sub) is kind and sub.role == role and not sub.task.done():
            del connection.subscriptions[sub_id]
            sub()
            connection.send_message(
                websocket_api.event_message(
                    sub_id, {"error": {"code": "superseded", "message": message}}
                )
            )


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/simulate/subscribe",
        vol.Required("scenario"): SIMULATE_SCENARIO,
        # The panel replays a chain without the edit (`baseline`) and with it (`after`) at once; only a replay of the same role supersedes. None: as before roles existed.
        vol.Optional("role"): vol.In(("baseline", "after")),
    }
)
@callback
def ws_simulate_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Replay a scenario as a cancellable subscription: what the panel's auto-run uses.

    Acknowledged at once; the outcome follows as one event, `{"result": ...}` or `{"error": {code, message[, stderr_tail]}}`. The subscription stays registered (inert) until the client unsubscribes, so the client's usual unsubscribe succeeds. Unsubscribing or closing the connection kills the child. Latest wins: a newer replay on the same connection with the same `role` (or with none) supersedes (and kills) the one in flight, which gets a `superseded` error event, so a burst of edits holds at most one of the `runner.MAX_CONCURRENT` slots per connection.
    """
    msg_id = msg["id"]
    connection.send_result(msg_id)
    role = msg.get("role")
    _supersede(connection, _Replay, "A newer replay replaced this one", role)

    async def replay() -> None:
        try:
            event: dict[str, Any] = {"result": await async_simulate(hass, msg["scenario"])}
        except Exception as err:  # noqa: BLE001
            event = {"error": _error_payload(err)}
        if connection.subscriptions.get(msg_id) is handle:  # not unsubscribed or superseded meanwhile
            connection.send_message(websocket_api.event_message(msg_id, event))

    handle = _Replay(
        hass.async_create_background_task(
            replay(), f"{DOMAIN}.simulate:{msg_id}", eager_start=False
        ),
        role,
    )
    connection.subscriptions[msg_id] = handle


# Most suggestions one request may ask for: they are validated together in one sandbox child, which takes at most this many automations (sandbox/engine.py MAX_AUTOMATIONS; the engine is child-only, so not imported here).
MAX_SUGGESTIONS = 25
MAX_SUGGEST_CONDITIONS = 4

# What the panel sends in `options`: the match tolerance (seconds before / after an anchor), and optionally the search's size.
SUGGEST_OPTIONS = vol.Schema(
    {
        vol.Optional("tolerance_before"): TOLERANCE_SCHEMA,
        vol.Optional("tolerance_after"): TOLERANCE_SCHEMA,
        vol.Optional("max_conditions"): vol.All(
            vol.Coerce(int), vol.Range(min=0, max=MAX_SUGGEST_CONDITIONS)
        ),
        vol.Optional("top_k"): vol.All(vol.Coerce(int), vol.Range(min=1, max=MAX_SUGGESTIONS)),
    }
)


class _Suggesting(_Replay):
    """A `suggest/subscribe` in flight. Cancelling it also raises `stop`, which the miner polls in its executor thread (a thread cannot be cancelled from outside)."""

    def __init__(self, task: asyncio.Task[None], stop: threading.Event) -> None:
        super().__init__(task)
        self.stop = stop

    def __call__(self) -> None:
        self.stop.set()
        super().__call__()


@websocket_api.require_admin
@websocket_api.websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/suggest/subscribe",
        vol.Required("entity_ids"): vol.All([cv.entity_id], vol.Length(min=1, max=MAX_ENTITIES)),
        vol.Required("start"): cv.datetime,
        vol.Required("end"): cv.datetime,
        vol.Required("labels"): vol.All([LABEL_SCHEMA], vol.Length(max=MAX_LABELS)),
        vol.Optional("options", default=dict): SUGGEST_OPTIONS,
    }
)
@callback
def ws_suggest_subscribe(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Suggest automations from labeled history, as a cancellable subscription (see `async_suggest`).

    Acknowledged at once; then progress events `{stage: "loading" | "mining" | "validating", ...counts}`, and one final event: the result `{suggestions, hints, evaluated, kind_counts[, warning]}` (each suggestion with `kinds`, `trigger_kinds`, `variants` and `helpers`, suggest/search.py) or `{error: {code, message}}`. Newest wins per connection, as with `simulate/subscribe`: a newer suggest supersedes the one in flight (`superseded` error event), and unsubscribing or closing the connection stops the miner at its next check and kills the validation child.

    Every field but `options` is required. The panel does not probe for the command (an empty request is logged as an error on every panel load); a backend without it answers `unknown_command` to the first real request.
    """
    msg_id = msg["id"]
    connection.send_result(msg_id)
    _supersede(connection, _Suggesting, "A newer suggestion request replaced this one")
    stop = threading.Event()

    def send(payload: dict[str, Any]) -> None:
        if connection.subscriptions.get(msg_id) is handle:  # not unsubscribed or superseded meanwhile
            connection.send_message(websocket_api.event_message(msg_id, payload))

    async def run() -> None:
        try:
            payload = await async_suggest(hass, msg, send, stop, context=connection.context(msg))
        except Exception as err:  # noqa: BLE001
            payload = {"error": _error_payload(err)}
        send(payload)

    handle = _Suggesting(
        hass.async_create_background_task(run(), f"{DOMAIN}.suggest:{msg_id}", eager_start=False),
        stop,
    )
    connection.subscriptions[msg_id] = handle


async def async_suggest(
    hass: HomeAssistant,
    msg: dict[str, Any],
    progress: Callable[[dict[str, Any]], None],
    stop: threading.Event,
    *,
    context: Context | None = None,
) -> dict[str, Any]:
    """Load the window's history, mine suggestions from it in the executor, validate the top ones exactly in one sandbox child, and return the result dict. `context` is the websocket caller's, for the calendars' `calendar.get_events` calls.

    Validation failing (the child crashed, timed out, refused the scenario) is not an error: the miner's own result comes back with every suggestion `exact: false` and a `warning`.
    """
    start, end = dt_util.as_utc(msg["start"]), dt_util.as_utc(msg["end"])
    check_window(start, end, MAX_SUGGEST_WINDOW)
    entity_ids = list(dict.fromkeys(msg["entity_ids"]))
    progress({"stage": "loading", "entities": len(entity_ids)})
    timeline = await history.async_get_timeline(
        hass,
        entity_ids,
        start,
        end,
        max_window=MAX_SUGGEST_WINDOW,
        max_events=MAX_SUGGEST_EVENTS,
    )
    # Every recorded bus event of the window but Home Assistant's own, for event triggers (#35).
    timeline["bus_events"] = (await history.async_get_bus_events(hass, start, end))["bus_events"]
    # The events of the tracked calendars, for calendar triggers (#37): the calendar's own, plus those its recorded states name.
    timeline["calendars"] = (
        await history.async_get_calendar_events(hass, entity_ids, start, end, timeline=timeline, context=context)
    )["calendars"]
    progress(
        {
            "stage": "mining",
            "events": len(timeline["events"]),
            "bus_events": len(timeline["bus_events"]),
            "labels": len(msg["labels"]),
        }
    )
    # The entities that exist: a helper a suggestion needs (#42) never takes one's id.
    taken = frozenset({*hass.states.async_entity_ids(), *er.async_get(hass).entities})
    result = await hass.async_add_executor_job(
        partial(
            _mine,
            timeline,
            start,
            end,
            msg["labels"],
            msg["options"],
            dt_util.get_default_time_zone(),
            async_sun_events(hass),
            stop.is_set,
            taken,
        )
    )
    if result.suggestions:
        result = await _async_validate(hass, result, timeline, start, end, progress)
    return await hass.async_add_executor_job(result.as_dict)


@callback
def async_sun_events(hass: HomeAssistant) -> Callable[[date], dict[str, datetime | None]]:
    """The miner's `sun_events(date)`: what `homeassistant.helpers.sun.get_astral_event_date` returns for sunrise and sunset at this instance's location (None when the sun does not rise or set that day). The location is looked up here, on the event loop; the returned function is pure astral math, safe in the executor."""
    # The observer `homeassistant.helpers.sun.get_astral_observer` builds (2026.9+; earlier releases use `get_astral_location`, which 2026.9 deprecates), with the same astral calls.
    observer = astral.Observer(hass.config.latitude, hass.config.longitude, hass.config.elevation)

    def sun_events(day: date) -> dict[str, datetime | None]:
        events: dict[str, datetime | None] = {}
        for event in ("sunrise", "sunset"):
            try:
                events[event] = getattr(astral.sun, event)(observer, day)
            except ValueError:
                events[event] = None
        return events

    return sun_events


# From 2026.12 the calendar trigger adds its offset as elapsed time instead of to the local wall time (`components/calendar/trigger.py::_add_elapsed_time`); the miner's evaluator follows the Home Assistant the sandbox runs, which is this one.
CALENDAR_OFFSET_ELAPSED = (MAJOR_VERSION, MINOR_VERSION) >= (2026, 12)


def _mine(
    data: dict[str, Any],
    start: datetime,
    end: datetime,
    raw_labels: list[dict[str, Any]],
    options: dict[str, Any],
    time_zone: str | tzinfo,
    sun_events: Callable[[date], dict[str, datetime | None]],
    should_stop: Callable[[], bool],
    taken: frozenset[str] = frozenset(),
) -> SuggestResult:
    """Executor: the miner over the loaded timeline (labels outside the window are left out)."""
    timeline = Timeline.from_scenario(
        data["initial_states"],
        data["events"],
        start,
        end,
        bus_events=data.get("bus_events"),
        calendars=data.get("calendars"),
        time_zone=time_zone,
    )
    tolerance = Tolerance(
        **{
            edge: options[f"tolerance_{edge}"]
            for edge in ("before", "after")
            if f"tolerance_{edge}" in options
        }
    )
    lo, hi = start.timestamp(), end.timestamp()
    in_window = [label for label in raw_labels if to_ts(label["end"]) > lo and to_ts(label["start"]) < hi]
    return suggest(
        timeline,
        Labels.from_dicts(in_window, tolerance),
        time_zone=time_zone,
        sun_events=sun_events,
        options=SuggestOptions.from_dict(options),
        should_stop=should_stop,
        taken=taken,
        calendar_offset_elapsed=CALENDAR_OFFSET_ELAPSED,
    )


# Wall-clock budget for one validation child (it stops itself at `runner.TIME_LIMIT_SHARE` of it, and the suggestions then keep the miner's estimate). `exact.MAX_VALIDATION_RUNS` keeps a validation to a few seconds; this only bounds one that runs long anyway, so it never holds a sandbox slot for minutes.
VALIDATION_TIMEOUT = 60.0


async def _async_validate(
    hass: HomeAssistant,
    result: SuggestResult,
    timeline: dict[str, Any],
    start: datetime,
    end: datetime,
    progress: Callable[[dict[str, Any]], None],
) -> SuggestResult:
    """Replay the top suggestions in one sandbox child and re-score them on what Home Assistant did (suggest/exact.py).

    Only the suggestions whose runs fit `exact.MAX_VALIDATION_RUNS` (and whose helpers fit the sandbox's cap) are replayed (`plan_validation`); the rest keep the miner's estimate, with a `validation_capped` warning. The Trend and Derivative helpers the replayed suggestions need (#42) are set up in the child (`helpers`), so they compute from their source's history as they would live. They replay without their actions: a run's fire is decided by its trigger and conditions, and the placeholder action only costs time. Only the entities the replayed suggestions reference are sent, with their initial states, only the bus events of the types their event triggers listen to, and only the events of the calendars their calendar triggers read; core config, registry snapshot and services come from this instance as for `simulate`. `traces: none` keeps a month of runs small. The replay is a background one (`runner.MAX_BACKGROUND`), so it never takes the last sandbox slot from the panel's replays; while it waits for one, `progress` gets `{stage: "queued"}`.
    """
    chosen, skipped_runs = await hass.async_add_executor_job(plan_validation, result)
    unchecked = sorted(set(range(len(result.suggestions))) - set(chosen))
    capped = None
    if unchecked:
        capped = {
            "code": "validation_capped",
            "message": (
                f"{len(unchecked)} of {len(result.suggestions)} suggestions fire too often to check in the sandbox quickly "
                f"(about {skipped_runs} runs over the window) and keep the miner's estimate"
            ),
        }
    if not chosen:
        return mark_approximate(result, capped)
    progress({"stage": "validating", "candidates": len(chosen)})
    replayed = [result.suggestions[n] for n in chosen]
    configs = [{**suggestion.config, "actions": []} for suggestion in replayed]
    entity_ids = sorted(set().union(*(s.candidate.entity_ids for s in replayed)))
    event_types = set().union(*(s.candidate.event_types for s in replayed))
    calendars = set().union(*(s.candidate.calendars for s in replayed))
    # A Suggest window of state changes is filtered in the executor.
    read = await hass.async_add_executor_job(_validation_timeline, timeline, set(entity_ids), event_types, calendars)
    scenario = {
        "version": 1,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "automations": configs,
        **read,
        # Each helper once: cards needing the same helper share its entity (search.helper_names).
        "helpers": list({helper["entity_id"]: helper for s in replayed for helper in s.helpers}.values()),
        "core": history.async_core_config(hass),
        "registry": history.async_registry_snapshot(hass, {"automations": configs}, entity_ids),
        "services": {
            domain: sorted(services) for domain, services in hass.services.async_services().items()
        },
        "traces": "none",
    }
    try:
        replay = await runner.async_run_scenario(
            hass,
            scenario,
            timeout=VALIDATION_TIMEOUT,
            background=True,
            on_queued=lambda: progress({"stage": "queued"}),
        )
    except SimulatorError as err:
        return _approximate(result, str(err))
    return await hass.async_add_executor_job(
        partial(_apply_replay, result, replay, chosen, unchecked, end, capped)
    )


def _validation_timeline(
    timeline: dict[str, Any], wanted: set[str], event_types: set[str], calendars: set[str]
) -> dict[str, Any]:
    """Executor: the scenario's `initial_states`, `events`, `bus_events` and `calendars`, only what the replayed suggestions read."""
    return {
        "initial_states": {
            entity_id: state
            for entity_id, state in timeline["initial_states"].items()
            if entity_id in wanted
        },
        "events": [event for event in timeline["events"] if event["entity_id"] in wanted],
        "bus_events": [
            event for event in timeline.get("bus_events") or () if event["event_type"] in event_types
        ],
        "calendars": {
            entity_id: events
            for entity_id, events in (timeline.get("calendars") or {}).items()
            if entity_id in calendars
        },
    }


def _approximate(result: SuggestResult, message: str) -> SuggestResult:
    """The miner's result, every suggestion `exact: false`, because the validation replay failed."""
    _LOGGER.warning("Suggestions could not be validated in the sandbox: %s", message)
    return mark_approximate(
        result,
        {
            "code": "validation_failed",
            "message": f"The suggestions could not be checked in the sandbox, so their stats are the miner's estimate: {message}",
        },
    )


def _apply_replay(
    result: SuggestResult,
    replay: dict[str, Any],
    chosen: list[int],
    unchecked: list[int],
    end: datetime,
    capped: dict[str, str] | None,
) -> SuggestResult:
    """Executor: `result` re-scored on the validation replay of the suggestions `chosen` (automation `i` of the replay is suggestion `chosen[i]`). A month of runs is too much work to do on the event loop."""
    if isinstance(error := replay.get("error"), dict):
        return _approximate(result, str(error.get("message") or error.get("code") or "the sandbox refused the scenario"))
    if cut := _cut_short(replay, end):
        # The window was not replayed to its end: every suggestion's fires after that point are missing.
        return _approximate(result, cut)
    loaded = {
        item.get("index"): item for item in replay.get("automations") or [] if isinstance(item, dict)
    }
    fires = fires_from_runs(replay.get("runs") or [], len(chosen))
    exact: list[list[Fire] | None] = [None] * len(result.suggestions)
    refused: list[int] = []
    for i, n in enumerate(chosen):
        # One that loaded but was stopped mid-replay (`runaway_loop`, `time_limit`) has only its fires up to there: not exact.
        if (item := loaded.get(i) or {}).get("loaded") and not item.get("error"):
            exact[n] = fires[i]
        else:
            refused.append(i)
    if len(refused) == len(chosen) and not unchecked:
        reason = ((loaded.get(0) or {}).get("error") or {}).get("message")
        return _approximate(
            result, "the sandbox could not run any of them" + (f" ({reason})" if reason else "")
        )
    warning = capped
    if refused:
        reason = ((loaded.get(refused[0]) or {}).get("error") or {}).get("message") or "not loaded"
        message = f"{len(refused)} of {len(result.suggestions)} suggestions could not be checked in the sandbox and keep the miner's estimate ({reason})"
        if capped is not None:
            message += f"; {capped['message']}"
        warning = {"code": "partly_validated", "message": message}
    return apply_exact(result, exact, warning=warning, unchecked=unchecked)


def _cut_short(replay: dict[str, Any], end: datetime) -> str | None:
    """Why the replay stopped before the window's end (its `time_limit` warning), or None when it replayed it all. A time limit reached only while runs in flight after `end` were waited for leaves every fire in the window."""
    for warning in replay.get("warnings") or []:
        if not isinstance(warning, dict) or warning.get("code") != "time_limit":
            continue
        at = dt_util.parse_datetime(str(warning.get("at") or ""))
        if at is None or at < end:
            when = f" at {at.isoformat()}" if at is not None else ""
            return f"the replay reached its time limit{when}, before the end of the window"
    return None


async def async_simulate(hass: HomeAssistant, scenario: dict[str, Any]) -> dict[str, Any]:
    """Replay a scenario (validated by SIMULATE_SCENARIO) in the sandbox and return its result.

    `scenario.automation` may be a config dict or YAML text; `scenario.automations` (a chain, #53) a list of them, whose registry snapshot and device triggers cover every one. `core` (time zone, location, units, Labs preview features), `registry` (the registry entries the automation can see), `device_triggers` (what its integration-specific device triggers read, `device_triggers.async_export`) and `services` default to this instance's own, so the panel need not send them. A refusal from the child (invalid scenario or automation) raises SimulatorError with the child's code.
    """
    scenario = dict(scenario)
    check_window(dt_util.parse_datetime(scenario["start"]), dt_util.parse_datetime(scenario["end"]))
    if (count := event_count(scenario["events"])) > MAX_EVENTS:
        raise SimulatorError(
            "too_many_events", f"{count} events in the scenario; the limit is {MAX_EVENTS}"
        )
    scenario["events"], event_ids = await hass.async_add_executor_job(_scenario_events, scenario["events"])
    # Kept recorded changes of the chain's helpers name entities too. Only strings count: the child refuses an item whose entity_id is anything else (`invalid_scenario`).
    input_ids = [entity_id for item in scenario.get("simulated_inputs") or () if isinstance(item, dict) and isinstance(entity_id := item.get("entity_id"), str)]
    entity_ids = set(scenario["initial_states"]) | set(event_ids) | set(input_ids)
    if (count := len(entity_ids)) > MAX_ENTITIES:
        raise SimulatorError(
            "too_many_entities", f"{count} entities in the scenario; the limit is {MAX_ENTITIES}"
        )
    if "automations" in scenario:
        scenario["automations"] = [
            await hass.async_add_executor_job(parse_automation_yaml, item) if isinstance(item, str) else item
            for item in scenario["automations"]
        ]
        # What the registry snapshot and the device triggers read: every automation of the chain, as Suggest mode's validation does.
        read_config = {"automations": scenario["automations"]}
    else:
        if isinstance(scenario["automation"], str):
            scenario["automation"] = await hass.async_add_executor_job(
                parse_automation_yaml, scenario["automation"]
            )
        read_config = scenario["automation"]
    scenario.setdefault("core", history.async_core_config(hass))
    if "device_triggers" not in scenario:
        # What integration-specific device triggers (zha, ...) read live, for the sandbox to seed (#48).
        scenario["device_triggers"] = await device_triggers.async_export(hass, read_config)
    if "registry" not in scenario:
        timeline_ids = [
            entity_id
            for entity_id in dict.fromkeys([*scenario["initial_states"], *event_ids, *input_ids])
            if isinstance(entity_id, str)
        ]
        scenario["registry"] = history.async_registry_snapshot(hass, read_config, timeline_ids)
    scenario.setdefault(
        "services",
        {domain: sorted(services) for domain, services in hass.services.async_services().items()},
    )

    result = await runner.async_run_scenario(hass, scenario, timeout=runner.DEFAULT_TIMEOUT)
    if isinstance(error := result.get("error"), dict):
        raise SimulatorError(
            str(error.get("code") or "sandbox_failed"), str(error.get("message") or "")
        )
    return result


def _scenario_events(events: list[Any] | dict[str, Any]) -> tuple[list[Any], list[Any]]:
    """Executor: a scenario's events, unpacked when packed, and the entity ids they name, in order of first appearance."""
    if isinstance(events, dict):
        try:
            events = unpack_events(events)
        except vol.Invalid as err:
            raise SimulatorError("invalid_format", f"The packed events are malformed: {err}") from err
    return events, list(dict.fromkeys(event.get("entity_id") for event in events if isinstance(event, dict)))


def parse_automation_yaml(text: str) -> dict[str, Any]:
    """An automation config from YAML text, refusing anything that reaches outside the text.

    HA's loader resolves `!include` (reads a file), `!secret`, `!env_var` and friends, so the text is composed first and any non-standard tag is refused before it is loaded; anchors are fine, but every use of one counts toward MAX_YAML_NODES, so an alias bomb is refused too.
    """
    if len(text) > MAX_YAML_CHARS:
        raise SimulatorError(
            "too_large",
            f"The automation YAML is {len(text)} characters; the limit is {MAX_YAML_CHARS}",
        )
    try:
        root = yaml.compose(text, Loader=_SAFE_LOADER)
    except yaml.YAMLError as err:
        raise SimulatorError(
            "invalid_automation", f"The automation YAML does not parse: {err}"
        ) from err
    visited = 0
    stack = [root] if root is not None else []
    while stack:
        node = stack.pop()
        visited += 1
        if visited > MAX_YAML_NODES:
            raise SimulatorError(
                "invalid_automation",
                "The automation YAML is too large once its aliases are expanded",
            )
        if node.tag not in _SAFE_TAGS:
            raise SimulatorError(
                "invalid_automation",
                f"The automation YAML uses {node.tag}, which the simulator does not resolve; paste the value itself",
            )
        if isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)
        elif isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                stack.extend((key, value))
    try:
        config = parse_yaml(text)
    except HomeAssistantError as err:
        raise SimulatorError(
            "invalid_automation", f"The automation YAML does not parse: {err}"
        ) from err
    if not isinstance(config, dict):
        raise SimulatorError(
            "invalid_automation",
            "The automation YAML must be a mapping (triggers, conditions, actions)",
        )
    return config
