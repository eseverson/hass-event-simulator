"""Attribution: which automation run (or person) made each recorded state change and bus event (`origins=True` on the timeline and the bus events)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import ANY

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockUser, async_fire_time_changed
from pytest_homeassistant_custom_component.components.recorder.common import (
    async_wait_recording_done,
)

from homeassistant.core import Context, HomeAssistant, callback
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from custom_components.event_simulator import attribution, history

USER_ID = "0123abcd" * 4
TURN_ON_X = {"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.x"}}


def on(entity_id: str) -> dict[str, Any]:
    """A state trigger on `entity_id` turning on."""
    return {"trigger": "state", "entity_id": entity_id, "to": "on"}


def automation(object_id: str, triggers: list[dict[str, Any]], actions: list[dict[str, Any]]) -> dict[str, Any]:
    return {"id": object_id, "alias": object_id, "triggers": triggers, "actions": actions}


def event_for(timeline: dict[str, Any], entity_id: str, state: str) -> dict[str, Any]:
    """The first recorded change of `entity_id` to `state`."""
    return next(event for event in timeline["events"] if event["entity_id"] == entity_id and event["state"] == state)


@pytest.fixture(autouse=True)
async def detach_automations(hass: HomeAssistant):
    """Turn every automation off after the test, so a pending trigger leaves no timer behind."""
    yield
    if hass.services.has_service("automation", "turn_off"):
        await hass.services.async_call("automation", "turn_off", {"entity_id": "all"}, blocking=True)


@pytest.fixture
def start(freezer: FrozenDateTimeFactory) -> datetime:
    """The window start, an hour ahead; the clock stands ten minutes before it."""
    start = dt_util.utcnow().replace(microsecond=0) + timedelta(hours=1)
    freezer.move_to(start - timedelta(minutes=10))
    return start


async def setup(hass: HomeAssistant, automations: list[dict[str, Any]], timer: bool = False) -> None:
    """input_boolean.trigger / x / never (and timer.t, 5 s) plus the automations, all before the window."""
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": {"trigger": {}, "x": {}, "never": {}}})
    if timer:
        assert await async_setup_component(hass, "timer", {"timer": {"t": {"duration": 5}}})
    assert await async_setup_component(hass, "automation", {"automation": automations})
    await hass.async_block_till_done()


async def turn_on(hass: HomeAssistant, entity_id: str, context: Context | None = None) -> None:
    await hass.services.async_call("input_boolean", "turn_on", {"entity_id": entity_id}, blocking=True, context=context)
    await hass.async_block_till_done()


async def recorded(freezer: FrozenDateTimeFactory, hass: HomeAssistant, start: datetime, entity_ids: list[str], **kwargs: Any) -> dict[str, Any]:
    """The hour-long window's timeline, read after the clock has left it."""
    end = start + timedelta(hours=1)
    freezer.move_to(end + timedelta(minutes=1))
    await async_wait_recording_done(hass)
    return await history.async_get_timeline(hass, entity_ids, start, end, **kwargs)


async def test_change_by_an_automation_run_is_credited_to_it(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    await setup(hass, [automation("a", [on("input_boolean.trigger")], [TURN_ON_X])])
    freezer.move_to(start + timedelta(minutes=5))
    await turn_on(hass, "input_boolean.trigger")

    timeline = await recorded(freezer, hass, start, ["input_boolean.x"], origins=True)

    origin = event_for(timeline, "input_boolean.x", "on")["origin"]
    assert origin == {"kind": "automation", "entity_id": "automation.a", "run_started": ANY, "own_trigger": True, "called_by": None}
    assert dt_util.parse_datetime(origin["run_started"]) == start + timedelta(minutes=5)


async def test_change_with_a_user_context_is_credited_to_the_user(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    """Both a change in the window and the start state: the user id comes back as the hex Home Assistant uses."""
    MockUser(id=USER_ID, is_owner=True).add_to_hass(hass)
    await setup(hass, [])
    user = Context(user_id=USER_ID)
    await turn_on(hass, "input_boolean.x", user)
    freezer.move_to(start + timedelta(minutes=5))
    await hass.services.async_call("input_boolean", "turn_off", {"entity_id": "input_boolean.x"}, blocking=True, context=user)

    timeline = await recorded(freezer, hass, start, ["input_boolean.x"], origins=True)

    assert event_for(timeline, "input_boolean.x", "off")["origin"] == {"kind": "user", "user_id": USER_ID}
    assert timeline["initial_states"]["input_boolean.x"]["origin"] == {"kind": "user", "user_id": USER_ID}


async def test_timer_finish_is_credited_to_nobody(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    """The timer goes `active` in automation.a's run; its finish writes `idle` with a fresh context."""
    start_timer = {"action": "timer.start", "target": {"entity_id": "timer.t"}}
    await setup(hass, [automation("a", [on("input_boolean.trigger")], [start_timer])], timer=True)
    freezer.move_to(start + timedelta(minutes=5))
    await turn_on(hass, "input_boolean.trigger")
    freezer.tick(timedelta(seconds=6))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    timeline = await recorded(freezer, hass, start, ["timer.t"], origins=True)

    assert event_for(timeline, "timer.t", "active")["origin"]["entity_id"] == "automation.a"
    assert event_for(timeline, "timer.t", "idle")["origin"] == {"kind": "none"}


async def test_run_started_before_the_window_is_found(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    """automation_triggered is read by context id, not by time: the run started five minutes before the window and wrote x inside it."""
    delay = {"delay": {"minutes": 10}}
    await setup(hass, [automation("a", [on("input_boolean.trigger")], [delay, TURN_ON_X])])
    freezer.move_to(start - timedelta(minutes=5))
    # Not `turn_on`: blocking until done would wait out the delay, which only the clock below ends. The run schedules its delay as it fires automation_triggered, so the clock moves only once it has.
    triggered = asyncio.Event()
    hass.bus.async_listen_once("automation_triggered", callback(lambda _event: triggered.set()))
    await hass.services.async_call("input_boolean", "turn_on", {"entity_id": "input_boolean.trigger"}, blocking=True)
    await triggered.wait()
    freezer.tick(timedelta(minutes=10))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()

    timeline = await recorded(freezer, hass, start, ["input_boolean.x"], origins=True)

    origin = event_for(timeline, "input_boolean.x", "on")["origin"]
    assert origin == {"kind": "automation", "entity_id": "automation.a", "run_started": ANY, "own_trigger": True, "called_by": None}
    assert dt_util.parse_datetime(origin["run_started"]) == start - timedelta(minutes=5)


async def test_automation_trigger_service_run_is_not_own_trigger(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    trigger_a = {"action": "automation.trigger", "target": {"entity_id": "automation.a"}}
    await setup(
        hass,
        [
            automation("a", [on("input_boolean.never")], [TURN_ON_X]),
            automation("b", [on("input_boolean.trigger")], [trigger_a]),
        ],
    )
    freezer.move_to(start + timedelta(minutes=5))
    await turn_on(hass, "input_boolean.trigger")

    timeline = await recorded(freezer, hass, start, ["input_boolean.x"], origins=True)

    origin = event_for(timeline, "input_boolean.x", "on")["origin"]
    assert origin == {"kind": "automation", "entity_id": "automation.a", "run_started": ANY, "own_trigger": False, "called_by": "automation.b"}


async def test_runs_and_callers_are_found_across_chunks(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime, monkeypatch: pytest.MonkeyPatch
):
    """One context id per lookup: a's and b's runs come from different chunks, and b's run, already found as a run, is a's caller."""
    monkeypatch.setattr(attribution, "CHUNK", 1)
    trigger_a = {"action": "automation.trigger", "target": {"entity_id": "automation.a"}}
    await setup(
        hass,
        [
            automation("a", [on("input_boolean.never")], [TURN_ON_X]),
            automation("b", [on("input_boolean.trigger")], [trigger_a]),
        ],
    )
    freezer.move_to(start + timedelta(minutes=5))
    await turn_on(hass, "input_boolean.trigger")

    # automation.b's own state row (its `last_triggered`) carries b's run context.
    timeline = await recorded(freezer, hass, start, ["input_boolean.x", "automation.b"], origins=True)

    assert {event["origin"]["entity_id"] for event in timeline["events"] if event["entity_id"] == "automation.b"} == {"automation.b"}
    origin = event_for(timeline, "input_boolean.x", "on")["origin"]
    assert origin == {"kind": "automation", "entity_id": "automation.a", "run_started": ANY, "own_trigger": False, "called_by": "automation.b"}


async def test_run_started_by_its_own_trigger_on_another_runs_write_is_not_called_by_it(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime
):
    """b writes the state a triggers on, so a's run has b's context as its parent too; `called_by` is only for a run started by `automation.trigger` (spec §1), or a's writes would look made by b's run when b is in the chain and a is not."""
    turn_on_trigger = {"action": "input_boolean.turn_on", "target": {"entity_id": "input_boolean.trigger"}}
    await setup(
        hass,
        [
            automation("a", [on("input_boolean.trigger")], [TURN_ON_X]),
            automation("b", [on("input_boolean.never")], [turn_on_trigger]),
        ],
    )
    freezer.move_to(start + timedelta(minutes=5))
    await turn_on(hass, "input_boolean.never")
    # a's run starts from b's write a loop turn after b's run is done.
    await hass.async_block_till_done()

    timeline = await recorded(freezer, hass, start, ["input_boolean.trigger", "input_boolean.x"], origins=True)

    assert event_for(timeline, "input_boolean.trigger", "on")["origin"]["entity_id"] == "automation.b"
    origin = event_for(timeline, "input_boolean.x", "on")["origin"]
    assert origin == {"kind": "automation", "entity_id": "automation.a", "run_started": ANY, "own_trigger": True, "called_by": None}


async def test_bus_event_origin(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    await setup(hass, [automation("a", [on("input_boolean.trigger")], [{"event": "my_event", "event_data": {"k": 1}}])])
    freezer.move_to(start + timedelta(minutes=5))
    await turn_on(hass, "input_boolean.trigger")
    hass.bus.async_fire("my_event", {"k": 2}, context=Context(user_id=USER_ID))
    hass.bus.async_fire("my_event", {"k": 3})
    end = start + timedelta(hours=1)
    freezer.move_to(end + timedelta(minutes=1))
    await async_wait_recording_done(hass)

    found = await history.async_get_bus_events(hass, start, end, origins=True)

    assert [(event["data"], event["origin"]) for event in found["bus_events"]] == [
        ({"k": 1}, {"kind": "automation", "entity_id": "automation.a", "run_started": ANY, "own_trigger": True, "called_by": None}),
        ({"k": 2}, {"kind": "user", "user_id": USER_ID}),
        ({"k": 3}, {"kind": "none"}),
    ]


async def test_origins_off_by_default(hass: HomeAssistant, freezer: FrozenDateTimeFactory, start: datetime):
    await setup(hass, [automation("a", [on("input_boolean.trigger")], [TURN_ON_X, {"event": "my_event"}])])
    freezer.move_to(start + timedelta(minutes=5))
    await turn_on(hass, "input_boolean.trigger")

    timeline = await recorded(freezer, hass, start, ["input_boolean.x"])
    found = await history.async_get_bus_events(hass, start, start + timedelta(hours=1))

    assert "origin" not in timeline["events"][0]
    assert "origin" not in timeline["initial_states"]["input_boolean.x"]
    assert "origin" not in found["bus_events"][0]
