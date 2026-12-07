// Interacting automations: what the chain replays and what the sandbox recreates. `node --test tests/panel/`.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  buildChainScenario,
  buildScenario,
  chainMessage,
  filterRecreatedBusEvents,
  isRecreated,
  parseTime,
  splitSimulatedInputs,
} from "../../custom_components/event_simulator/panel/event-simulator-panel.js";

const START = parseTime("2026-01-01T00:00:00Z");
const END = parseTime("2026-01-02T00:00:00Z");

const CFG_A = { alias: "A", triggers: [{ trigger: "state", entity_id: "binary_sensor.door" }], actions: [{ action: "timer.start", target: { entity_id: "timer.hall_occupancy" } }] };
const CFG_B = { alias: "B", triggers: [{ trigger: "event", event_type: "timer.finished" }], actions: [{ action: "light.turn_off", target: { entity_id: "light.hall" } }] };
const CFG_B_EDITED = { ...CFG_B, alias: "B edited" };
const CFG_C = { alias: "C", triggers: [{ trigger: "state", entity_id: "input_boolean.away" }], actions: [] };

const chain = {
  automations: [
    { entity_id: "automation.a", alias: "A", config: CFG_A, edited: false, reasons: [] },
    { entity_id: "automation.b", alias: "B", config: CFG_B, edited: false, reasons: [{ kind: "timer_event", entity_id: "timer.hall_occupancy", written_by: "automation.a" }] },
    { entity_id: "automation.c", alias: "C", config: CFG_C, edited: false, reasons: [] },
  ],
  simulated: [
    { entity_id: "timer.hall_occupancy", domain: "timer", config: { duration: "0:05:00" }, written_by: ["automation.a"] },
    { entity_id: "input_boolean.away", domain: "input_boolean", config: {}, written_by: [] },
  ],
  driven: [],
  live_runs: {},
  warnings: [],
};

const auto = (entity_id, run_started, own_trigger = true, called_by = null) => ({ kind: "automation", entity_id, run_started, own_trigger, called_by });
const IN = "2026-01-01T10:00:00Z";
const BEFORE = "2025-12-31T10:00:00Z";

test("isRecreated: a member's own-trigger run inside the window is recreated", () => {
  assert.equal(isRecreated(auto("automation.a", IN), "timer.hall_occupancy", chain, START), true);
});

test("isRecreated: a run before the window is not", () => {
  assert.equal(isRecreated(auto("automation.a", BEFORE), "timer.hall_occupancy", chain, START), false);
});

test("isRecreated: a member called from outside (own_trigger false) is not", () => {
  assert.equal(isRecreated(auto("automation.a", IN, false, "automation.outside"), "x.y", chain, START), false);
  assert.equal(isRecreated(auto("automation.a", IN, false, null), "x.y", chain, START), false);
});

test("isRecreated: a member called by a member is recreated", () => {
  assert.equal(isRecreated(auto("automation.b", IN, false, "automation.a"), "x.y", chain, START), true);
});

test("isRecreated: a non-member is never recreated, even when a member called it", () => {
  assert.equal(isRecreated(auto("automation.out", IN, true, null), "x.y", chain, START), false);
  assert.equal(isRecreated(auto("automation.out", IN, false, "automation.a"), "x.y", chain, START), false);
});

test("isRecreated: a user is not", () => {
  assert.equal(isRecreated({ kind: "user", user_id: "abc" }, "input_boolean.away", chain, START), false);
});

test("isRecreated: none on a simulated timer going idle is recreated; on an input_boolean it is not", () => {
  assert.equal(isRecreated({ kind: "none" }, "timer.hall_occupancy", chain, START, "idle"), true);
  assert.equal(isRecreated({ kind: "none" }, "timer.hall_occupancy", chain, START, "active"), false);
  assert.equal(isRecreated({ kind: "none" }, "input_boolean.away", chain, START, "off"), false);
  assert.equal(isRecreated({ kind: "none" }, "timer.other", chain, START, "idle"), false);
  assert.equal(isRecreated(undefined, "timer.hall_occupancy", chain, START, "idle"), false);
});

const tracks = () => [
  { entity_id: "binary_sensor.door", initial: { at: "2025-12-31T23:00:00Z", state: "off" }, events: [{ at: IN, state: "on", origin: { kind: "none" } }] },
  {
    entity_id: "timer.hall_occupancy",
    initial: { at: "2025-12-31T23:00:00Z", state: "idle", attributes: { duration: "0:05:00" } },
    events: [
      { at: "2026-01-01T10:00:01Z", state: "active", attributes: {}, origin: auto("automation.a", IN) },
      { at: "2026-01-01T10:05:01Z", state: "idle", attributes: {}, origin: { kind: "none" } },
      { at: "2026-01-01T11:00:00Z", state: "active", attributes: { x: 1 }, origin: { kind: "user", user_id: "u1" } },
      { at: "2026-01-01T12:00:00Z", state: "paused", attributes: {}, origin: auto("automation.out", IN) },
    ],
  },
  {
    entity_id: "automation.b",
    initial: { at: "2025-12-31T23:00:00Z", state: "on" },
    events: [
      { at: "2026-01-01T10:05:02Z", state: "on", origin: auto("automation.a", IN) },
      { at: "2026-01-01T13:00:00Z", state: "off", origin: { kind: "user", user_id: "u1" } },
    ],
  },
];

test("splitSimulatedInputs: simulated tracks leave, kept events become inputs, recreated ones are dropped", () => {
  const split = splitSimulatedInputs(tracks(), chain, START);
  assert.deepEqual(split.tracks.map((t) => t.entity_id), ["binary_sensor.door", "automation.b"]);
  assert.deepEqual(split.inputs, [
    { at: "2026-01-01T11:00:00Z", entity_id: "timer.hall_occupancy", state: "active", attributes: { x: 1 }, user_id: "u1" },
    { at: "2026-01-01T12:00:00Z", entity_id: "timer.hall_occupancy", state: "paused", attributes: {} },
  ]);
  assert.deepEqual(split.dropped["timer.hall_occupancy"].map((e) => e.at), ["2026-01-01T10:00:01Z", "2026-01-01T10:05:01Z"]);
  assert.deepEqual(split.dropped["automation.b"].map((e) => e.at), ["2026-01-01T10:05:02Z"]);
  assert.deepEqual(split.tracks[1].events.map((e) => e.at), ["2026-01-01T13:00:00Z"]);
});

test("splitSimulatedInputs leaves the other tracks untouched", () => {
  const input = tracks();
  const split = splitSimulatedInputs(input, chain, START);
  assert.equal(split.tracks[0], input[0]);
  assert.equal(input[2].events.length, 2, "the input is not mutated");
});

test("filterRecreatedBusEvents drops every timer.* of a simulated timer and recreated origins only", () => {
  const events = [
    { at: IN, event_type: "timer.started", data: { entity_id: "timer.hall_occupancy" }, origin: { kind: "none" } },
    { at: IN, event_type: "timer.finished", data: { entity_id: "timer.hall_occupancy" }, origin: { kind: "none" } },
    { at: IN, event_type: "timer.finished", data: { entity_id: "timer.other" }, origin: { kind: "none" } },
    { at: IN, event_type: "my_event", data: {}, origin: auto("automation.a", IN) },
    { at: IN, event_type: "my_event", data: {}, origin: auto("automation.out", IN) },
    { at: IN, event_type: "zha_event", data: {}, origin: { kind: "user", user_id: "u" } },
  ];
  const kept = filterRecreatedBusEvents(events, chain, START);
  assert.deepEqual(kept.map((e) => [e.event_type, e.data.entity_id ?? null]), [["timer.finished", "timer.other"], ["my_event", null], ["zha_event", null]]);
});

test("chainMessage", () => {
  assert.deepEqual(chainMessage("automation.a", START, END, {}), {
    type: "event_simulator/chain",
    entity_id: "automation.a",
    start: "2026-01-01T00:00:00.000Z",
    end: "2026-01-02T00:00:00.000Z",
  });
  const msg = chainMessage("automation.a", START, END, { configs: { "automation.b": CFG_B_EDITED }, exclude: ["automation.c"] });
  assert.deepEqual(msg.configs, { "automation.b": CFG_B_EDITED });
  assert.deepEqual(msg.exclude, ["automation.c"]);
});

test("buildChainScenario for A/B/C", () => {
  const scenario = buildChainScenario({ chain, configs: { "automation.b": CFG_B_EDITED }, start: START, end: END, tracks: tracks() });
  assert.equal("automation" in scenario, false);
  assert.deepEqual(scenario.automations, [CFG_A, CFG_B_EDITED, CFG_C]);
  assert.equal(scenario.interacting, true);
  assert.deepEqual(scenario.simulated, [
    { entity_id: "timer.hall_occupancy", domain: "timer", config: { duration: "0:05:00" } },
    { entity_id: "input_boolean.away", domain: "input_boolean", config: {} },
  ]);
  assert.equal(scenario.simulated_inputs.length, 2);
  assert.equal(scenario.events.some((e) => e.entity_id === "timer.hall_occupancy"), false);
  assert.deepEqual(scenario.initial_states["timer.hall_occupancy"], tracks()[1].initial, "the helper's window-start state stays");
  assert.deepEqual(Object.keys(scenario.initial_states).sort(), ["automation.b", "binary_sensor.door", "timer.hall_occupancy"]);
});

test("buildChainScenario: bus events of every member's event triggers, recreated ones removed", () => {
  const busEvents = [
    { at: IN, event_type: "timer.finished", data: { entity_id: "timer.other" }, origin: { kind: "none" } },
    { at: IN, event_type: "timer.finished", data: { entity_id: "timer.hall_occupancy" }, origin: { kind: "none" } },
    { at: IN, event_type: "unwatched", data: {}, origin: { kind: "none" } },
  ];
  const scenario = buildChainScenario({ chain, configs: {}, start: START, end: END, tracks: tracks(), busEvents });
  assert.deepEqual(scenario.bus_events.map((e) => e.data.entity_id), ["timer.other"]);
});

test("buildChainScenario: a chain of one is exactly buildScenario", () => {
  const solo = { automations: [chain.automations[0]], simulated: [], driven: [], live_runs: {}, warnings: [] };
  const args = { start: START, end: END, tracks: tracks(), busEvents: [], calendars: {}, lanes: null };
  assert.deepEqual(buildChainScenario({ chain: solo, configs: {}, ...args }), buildScenario({ automation: CFG_A, ...args }));
  assert.deepEqual(buildChainScenario({ chain: solo, configs: { "automation.a": CFG_B }, ...args }), buildScenario({ automation: CFG_B, ...args }));
});
