"""Who made a recorded state change or bus event: an automation run, a person, or nobody known.

The recorder stores each row's context (`context_id_bin`, `context_user_id_bin`, `context_parent_id_bin`). An automation run's service calls and events carry the run's own context, which its `automation_triggered` event carries too, so a row with that context was made by that run (the interacting automations spec, §1). Everything here runs in the recorder's executor, in a read-only session the caller opens.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, NamedTuple

from sqlalchemy import select
from sqlalchemy.orm import Session

from homeassistant.components.automation import ATTR_SOURCE, EVENT_AUTOMATION_TRIGGERED
# No public recorder API says which automation run made a row, so it is resolved the way core's logbook resolves "triggered by automation X": logbook/processor.py `ContextAugmenter` looks a row's `context_id_bin` up among rows read from these same tables, selected with the context columns of logbook/queries/common.py (`EVENT_COLUMNS`, `EVENT_COLUMNS_FOR_STATE_SELECT`), and logbook/processor.py turns `context_user_id_bin` back into a user id with `bytes_to_uuid_hex_or_none`. A lookup by context id forces `ix_events_context_id_bin` / `ix_states_context_id_bin` on MySQL / MariaDB as logbook/queries/common.py `apply_events_context_hints` / `apply_states_context_hints` do for their large context id selects; the window's runs are read by event type and time, as logbook/queries/common.py `select_events_without_states` reads its event types. Read only. A schema this code does not expect raises SQLAlchemyError, which history.py turns into a `recorder_failed` SimulatorError.
from homeassistant.components.recorder.db_schema import (
    EVENTS_CONTEXT_ID_BIN_INDEX,
    STATES_CONTEXT_ID_BIN_INDEX,
    EventData,
    Events,
    EventTypes,
    States,
    StatesMeta,
)
from homeassistant.components.recorder.models import bytes_to_uuid_hex_or_none
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.util import dt as dt_util
from homeassistant.util.json import json_loads

# Context ids per `IN (...)`, well under the bound parameters SQLite allows in one statement.
CHUNK = 500


class WindowRun(NamedTuple):
    """An automation run of a window, from its `automation_triggered` row: whether one of its own triggers started it (the event names a `source`), and the context it was started in (`context_parent_id_bin`: the change it triggered on, or the run whose `automation.trigger` call started it)."""

    entity_id: str
    context_id: bytes
    started: float
    own_trigger: bool
    parent_id: bytes | None


class _Run(NamedTuple):
    """An automation run, from its `automation_triggered` row."""

    entity_id: str
    started: float
    own_trigger: bool
    parent_id: bytes | None


def read_origins(session: Session, context_ids: Iterable[bytes]) -> dict[bytes, dict[str, Any]]:
    """Recorder executor: the automation run behind each of `context_ids`, as an origin; context ids no run made are left out.

    `{"kind": "automation", "entity_id", "run_started", "own_trigger", "called_by"}`: `run_started` is when the run's actions started (its `automation_triggered`, ISO UTC); `own_trigger` is whether one of its own triggers started it (the event names a `source`; an `automation.trigger` call, the editor's "Run actions" included, has none); `called_by`, for a run its own trigger did not start, is the automation whose run made the `automation.trigger` call (the run's parent context is that run's), else None. A run its own trigger started has a parent too, the context of the change it triggered on, which may be another automation's run; that run did not call it, so `called_by` stays None. Runs are found by context id, not by time, so one that started before the window is found too.
    """
    runs = _automation_runs(session, context_ids)
    parents = {run.parent_id for run in runs.values() if not run.own_trigger and run.parent_id is not None}
    known = runs | _automation_runs(session, parents - runs.keys())
    origins: dict[bytes, dict[str, Any]] = {}
    for context_id, run in runs.items():
        caller = None if run.own_trigger or run.parent_id is None else known.get(run.parent_id)
        origins[context_id] = {
            "kind": "automation",
            "entity_id": run.entity_id,
            "run_started": dt_util.utc_from_timestamp(run.started).isoformat(),
            "own_trigger": run.own_trigger,
            "called_by": None if caller is None else caller.entity_id,
        }
    return origins


def origin_of(context_id: bytes | None, user_id: bytes | None, credited: Mapping[bytes, dict[str, Any]]) -> dict[str, Any]:
    """A row's origin from its context: the automation run `credited` (`read_origins`) has for `context_id`, else the person whose user id the context carries (`{"kind": "user", "user_id"}`, the hex string Home Assistant uses for user ids), else `{"kind": "none"}` (an integration acting on its own, a timer finishing, ...)."""
    if context_id is not None and (origin := credited.get(context_id)) is not None:
        return dict(origin)
    if (user := bytes_to_uuid_hex_or_none(user_id)) is not None:
        return {"kind": "user", "user_id": user}
    return {"kind": "none"}


def read_state_contexts(
    session: Session, entity_ids: Iterable[str], start: datetime, end: datetime
) -> dict[tuple[str, float], tuple[bytes | None, bytes | None]]:
    """Recorder executor: `(context_id_bin, context_user_id_bin)` of each of the entities' state rows in (start, end), by `(entity_id, last_updated_ts)`: the rows the recorder's history returns for the window, in one read. An entity's rows are taken to have distinct `last_updated_ts` (every write stamps its own time); two rows of one entity at the same instant would share one entry."""
    rows = session.execute(
        select(StatesMeta.entity_id, States.last_updated_ts, States.context_id_bin, States.context_user_id_bin)
        .select_from(States)
        .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
        .where(
            StatesMeta.entity_id.in_(list(entity_ids)),
            States.last_updated_ts > start.timestamp(),
            States.last_updated_ts < end.timestamp(),
        )
    ).all()
    return {(entity_id, updated): (context_id, user_id) for entity_id, updated, context_id, user_id in rows}


def _automation_runs(session: Session, context_ids: Iterable[bytes]) -> dict[bytes, _Run]:
    """The automation runs whose `automation_triggered` carries one of `context_ids`, by context id.

    Every event of those contexts is read and the type checked here, not in SQL: the recorder never runs `ANALYZE`, so with the type in the WHERE clause SQLite picks the (event_type_id, time_fired_ts) index and walks every `automation_triggered` ever recorded, where `context_id_bin IN (...)` alone uses `ix_events_context_id_bin` (the joins are outer, which SQLite never reorders, so `events` stays the outer loop). A context usually holds a handful of events (the run's service calls, events it fires).
    """
    ids = list(set(context_ids))
    runs: dict[bytes, _Run] = {}
    for at in range(0, len(ids), CHUNK):
        statement = (
            select(
                Events.context_id_bin,
                Events.context_parent_id_bin,
                Events.time_fired_ts,
                EventTypes.event_type,
                EventData.shared_data,
                Events.event_data,
            )
            .select_from(Events)
            .outerjoin(EventTypes, Events.event_type_id == EventTypes.event_type_id)
            .outerjoin(EventData, Events.data_id == EventData.data_id)
            .where(Events.context_id_bin.in_(ids[at : at + CHUNK]))
            .with_hint(Events, f"FORCE INDEX ({EVENTS_CONTEXT_ID_BIN_INDEX})", dialect_name="mysql")
            .with_hint(Events, f"FORCE INDEX ({EVENTS_CONTEXT_ID_BIN_INDEX})", dialect_name="mariadb")
        )
        for context_id, parent_id, started, event_type, shared, legacy in session.execute(statement).all():
            if event_type != EVENT_AUTOMATION_TRIGGERED:
                continue
            data = _event_data(shared, legacy)
            if isinstance(entity_id := data.get(ATTR_ENTITY_ID), str) and started is not None:
                runs[context_id] = _Run(entity_id, started, ATTR_SOURCE in data, parent_id)
    return runs


def read_window_runs(session: Session, start: datetime, end: datetime) -> list[WindowRun]:
    """Recorder executor: every automation run whose actions started in [start, end), oldest first, from its `automation_triggered` (`WindowRun`)."""
    rows = session.execute(
        select(Events.context_id_bin, Events.context_parent_id_bin, Events.time_fired_ts, EventData.shared_data, Events.event_data)
        .select_from(Events)
        .join(EventTypes, Events.event_type_id == EventTypes.event_type_id)
        .outerjoin(EventData, Events.data_id == EventData.data_id)
        .where(
            EventTypes.event_type == EVENT_AUTOMATION_TRIGGERED,
            Events.time_fired_ts >= start.timestamp(),
            Events.time_fired_ts < end.timestamp(),
        )
        .order_by(Events.time_fired_ts)
    ).all()
    runs = []
    for context_id, parent_id, started, shared, legacy in rows:
        data = _event_data(shared, legacy)
        if isinstance(entity_id := data.get(ATTR_ENTITY_ID), str) and context_id is not None:
            runs.append(WindowRun(entity_id, context_id, started, ATTR_SOURCE in data, parent_id))
    return runs


def read_context_writes(session: Session, context_ids: Iterable[bytes], start: datetime, end: datetime) -> dict[bytes, set[str]]:
    """Recorder executor: the entities each of `context_ids` wrote in (start, end), by context id: its state rows, the same window `read_state_contexts` reads.

    Rows are found by context id alone and the window is checked here, so SQLite uses `ix_states_context_id_bin` rather than walking the window by time (the recorder never runs `ANALYZE`); a context holds the few rows one run wrote. `states_meta` is outer joined, which SQLite never reorders, so `states` stays the outer loop.
    """
    ids = list(set(context_ids))
    start_ts, end_ts = start.timestamp(), end.timestamp()
    written: dict[bytes, set[str]] = {}
    for at in range(0, len(ids), CHUNK):
        statement = (
            select(States.context_id_bin, States.last_updated_ts, StatesMeta.entity_id)
            .select_from(States)
            .outerjoin(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
            .where(States.context_id_bin.in_(ids[at : at + CHUNK]))
            .with_hint(States, f"FORCE INDEX ({STATES_CONTEXT_ID_BIN_INDEX})", dialect_name="mysql")
            .with_hint(States, f"FORCE INDEX ({STATES_CONTEXT_ID_BIN_INDEX})", dialect_name="mariadb")
        )
        for context_id, updated, entity_id in session.execute(statement).all():
            if entity_id is not None and updated is not None and start_ts < updated < end_ts:
                written.setdefault(context_id, set()).add(entity_id)
    return written


def _event_data(shared: str | None, legacy: str | None) -> dict[str, Any]:
    """A recorded event's data (`event_data.shared_data`, or the legacy `events.event_data` column), `{}` when it is not a JSON object."""
    try:
        data = json_loads(shared or legacy or "{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}
