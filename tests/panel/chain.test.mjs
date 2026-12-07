// Interacting automations: what the chain replays and what the sandbox recreates. `node --test tests/panel/`.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  accuracyView,
  addOptions,
  adoptRecorded,
  buildChainScenario,
  buildScenario,
  busEventsMessage,
  calendarTriggerEntities,
  CHAIN_MODE_KEY,
  chainHint,
  chainMessage,
  chainTrackIds,
  chainTriggerConfig,
  deviceTriggerKey,
  droppedChanges,
  eventTriggerTypes,
  filterRecreatedBusEvents,
  isRecreated,
  isRecreatedBusEvent,
  liveReads,
  loneChain,
  memberOptions,
  messageSizeError,
  normalizeResult,
  parseTime,
  readChainPref,
  readUpstreamPref,
  reasonText,
  refusedMembers,
  resultRows,
  rootView,
  saveMessage,
  scenarioPayload,
  simulateSubscribeMessage,
  soloChain,
  splitSimulatedInputs,
  timelineEdited,
  trackBadge,
  warningLabel,
  writeAutoRunPref,
  UPSTREAM_KEY,
} from "../../custom_components/event_simulator/panel/event-simulator-panel.js";

const START = parseTime("2026-01-01T00:00:00Z");
const END = parseTime("2026-01-02T00:00:00Z");

const CFG_A = { alias: "A", triggers: [{ trigger: "state", entity_id: "binary_sensor.door" }], actions: [{ action: "timer.start", target: { entity_id: "timer.hall_occupancy" } }] };
const CFG_B = { alias: "B", triggers: [{ trigger: "event", event_type: "timer.finished" }], actions: [{ action: "light.turn_off", target: { entity_id: "light.hall" } }] };
const CFG_B_EDITED = { ...CFG_B, alias: "B edited" };
const CFG_C = { alias: "C", triggers: [{ trigger: "state", entity_id: "input_boolean.away" }], actions: [] };

const chain = {
  automations: [
    { entity_id: "automation.a", alias: "A", config: CFG_A, edited: false, reasons: [], reads: ["binary_sensor.door"], fires: ["my_event"], calls: ["automation.b"] },
    { entity_id: "automation.b", alias: "B", config: CFG_B, edited: false, reasons: [{ kind: "timer_event", entity_id: "timer.hall_occupancy", written_by: "automation.a" }], reads: ["sun.sun", "timer.hall_occupancy"], fires: [], calls: [] },
    { entity_id: "automation.c", alias: "C", config: CFG_C, edited: false, reasons: [], reads: ["input_boolean.away", "light.hall"], fires: [], calls: [] },
  ],
  simulated: [
    { entity_id: "timer.hall_occupancy", domain: "timer", config: { duration: "0:05:00" }, written_by: ["automation.a"] },
    { entity_id: "input_boolean.away", domain: "input_boolean", config: {}, written_by: ["automation.b"] },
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
  assert.equal(isRecreated(auto("automation.b", IN, false, "automation.a"), "input_boolean.away", chain, START), true);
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

// ---- what the panel shows for a chain (Task 10) ----------------------------------

test("trackBadge: simulated helpers, stale entities, and everything else replayed", () => {
  assert.equal(trackBadge("timer.hall_occupancy", chain), "simulated");
  assert.equal(trackBadge("binary_sensor.door", chain), "replayed");
  assert.equal(trackBadge("light.hall", chain, new Set(["light.hall"])), "stale");
  assert.equal(trackBadge("light.hall", chain, ["light.hall"]), "stale");
  assert.equal(trackBadge("timer.hall_occupancy", chain, ["timer.hall_occupancy"]), "simulated", "a simulated helper is never stale");
  assert.equal(trackBadge("automation.b", chain), "replayed", "a member's own entity is no simulated helper");
  assert.equal(trackBadge("binary_sensor.door", null), "replayed");
});

test("buildChainScenario forwards the helpers a suggestion needs", () => {
  const helpers = [{ domain: "trend", entityId: "binary_sensor.rising", options: { sample_duration: 600 } }];
  const solo = loneChain("automation.a", CFG_A, "A");
  const args = { start: START, end: END, tracks: tracks(), busEvents: [], calendars: {}, lanes: null };
  assert.deepEqual(buildChainScenario({ chain: solo, configs: {}, helpers, ...args }), buildScenario({ automation: CFG_A, helpers, ...args }));
  assert.deepEqual(buildChainScenario({ chain: solo, configs: {}, helpers, ...args }).helpers, [{ domain: "trend", options: { sample_duration: 600 }, entity_id: "binary_sensor.rising" }]);
  const scenario = buildChainScenario({ chain, configs: {}, helpers, ...args });
  assert.deepEqual(scenario.helpers, [{ domain: "trend", options: { sample_duration: 600 }, entity_id: "binary_sensor.rising" }]);
  assert.equal("helpers" in buildChainScenario({ chain, configs: {}, ...args }), false);
});

test("buildChainScenario leaves recreated events out of the lanes too", () => {
  const lane = (type, events) => ({ id: `event:${type}`, kind: "event", event_type: type, events });
  const lanes = [
    lane("timer.finished", [
      { at: IN, event_type: "timer.finished", data: { entity_id: "timer.hall_occupancy" }, origin: { kind: "none" } },
      { at: IN, event_type: "timer.finished", data: { entity_id: "timer.other" }, origin: { kind: "none" } },
    ]),
    lane("my_event", [
      { at: IN, event_type: "my_event", data: {}, origin: auto("automation.a", IN) },
      { at: "2026-01-01T11:00:00Z", event_type: "my_event", data: { by: "hand" }, edited: true },
    ]),
  ];
  const scenario = buildChainScenario({ chain, configs: {}, start: START, end: END, tracks: tracks(), lanes });
  assert.deepEqual(scenario.bus_events.map((e) => [e.event_type, e.data.entity_id ?? e.data.by]), [["timer.finished", "timer.other"], ["my_event", "hand"]]);
});

test("isRecreatedBusEvent: what filterRecreatedBusEvents leaves out", () => {
  assert.equal(isRecreatedBusEvent({ event_type: "timer.finished", data: { entity_id: "timer.hall_occupancy" } }, chain, START), true);
  assert.equal(isRecreatedBusEvent({ event_type: "my_event", data: {}, origin: auto("automation.a", IN) }, chain, START), true);
  assert.equal(isRecreatedBusEvent({ event_type: "my_event", data: {}, origin: auto("automation.out", IN) }, chain, START), false);
  assert.equal(isRecreatedBusEvent({ event_type: "timer.finished", data: { entity_id: "timer.hall_occupancy" } }, null, START), false);
});

test("loneChain is the selected automation alone, which replays exactly as buildScenario", () => {
  const solo = loneChain("automation.a", CFG_A, "A");
  assert.deepEqual(solo, {
    automations: [{ entity_id: "automation.a", alias: "A", config: CFG_A, edited: false, reasons: [] }],
    simulated: [],
    driven: [],
    live_runs: {},
    warnings: [],
  });
  const args = { start: START, end: END, tracks: tracks(), busEvents: [], calendars: {}, lanes: null };
  assert.deepEqual(buildChainScenario({ chain: solo, configs: {}, ...args }), buildScenario({ automation: CFG_A, ...args }));
});

test("reasonText says why a member is in the chain, naming the writer by its alias", () => {
  const named = { automations: [{ entity_id: "automation.a", alias: "Hall motion" }] };
  assert.equal(reasonText({ kind: "reads", entity_id: "input_boolean.evening_presence", written_by: "automation.a" }, named), "reads input_boolean.evening_presence, which Hall motion writes");
  assert.equal(reasonText({ kind: "event", event_type: "hall_clear", written_by: "automation.a" }, named), "listens for hall_clear events, which Hall motion fires");
  assert.equal(
    reasonText({ kind: "timer_event", event_type: "timer.finished", entity_id: "timer.hall_occupancy", written_by: "automation.a" }, named),
    "listens for timer.finished of timer.hall_occupancy, a timer Hall motion runs"
  );
  assert.equal(reasonText({ kind: "calls", entity_id: "automation.b", written_by: "automation.a" }, named), "Hall motion turns it on or off, or triggers it");
  assert.equal(reasonText({ kind: "reads", entity_id: "input_boolean.x", written_by: "automation.gone" }, named), "reads input_boolean.x, which automation.gone writes");
  assert.equal(reasonText({ kind: "something_new", written_by: "automation.a" }, named), "is linked to Hall motion");
});

test("chainTrackIds: the selected automation's entities, then the simulated helpers, the members' own, then the other members' reads, each once, cut at the limit", () => {
  const all = chainTrackIds(["binary_sensor.door", "timer.hall_occupancy"], chain, 50);
  const members = ["automation.a", "automation.b", "automation.c"];
  assert.deepEqual(all.ids, ["binary_sensor.door", "timer.hall_occupancy", "input_boolean.away", ...members, "sun.sun", "light.hall"]);
  assert.equal(all.total, 8);
  const cut = chainTrackIds(["binary_sensor.door", "timer.hall_occupancy"], chain, 3);
  assert.deepEqual(cut.ids, ["binary_sensor.door", "timer.hall_occupancy", "input_boolean.away"]);
  assert.equal(cut.total, 8);
  assert.deepEqual(chainTrackIds(["x.y"], null, 50), { ids: ["x.y"], total: 1 });
  assert.deepEqual(chainTrackIds([], chain, 50).ids, ["timer.hall_occupancy", "input_boolean.away", ...members, "sun.sun", "light.hall"]);
  const alone = { ...chain, automations: [{ ...chain.automations[0], reads: ["binary_sensor.door"] }], simulated: [] };
  assert.deepEqual(chainTrackIds(["binary_sensor.door", "light.porch"], alone, 50).ids, ["binary_sensor.door", "light.porch"], "a chain of one keeps the root's own entities, action targets included");
  const noReads = { automations: [{ entity_id: "automation.a" }, { entity_id: "automation.b" }], simulated: [] };
  assert.deepEqual(chainTrackIds([], noReads, 50).ids, ["automation.a", "automation.b"], "an answer without reads adds only the members' own entities");
});

test("droppedChanges: the indexes of the changes the sandbox recreates, on simulated and member tracks only", () => {
  const [door, timer, automationB] = tracks();
  assert.deepEqual([...droppedChanges(timer, chain, START)], [0, 1]);
  assert.deepEqual([...droppedChanges(automationB, chain, START)], [0]);
  assert.deepEqual([...droppedChanges({ ...door, events: [{ at: IN, state: "on", origin: auto("automation.a", IN) }] }, chain, START)], [], "a replayed entity keeps every change");
  assert.deepEqual([...droppedChanges(timer, null, START)], []);
});

test("refusedMembers: the members a replay reports loaded: false, by their place in the chain", () => {
  const raw = {
    runs: [],
    automations: [
      { index: 0, entity_id: "automation.event_simulator_replay_0", loaded: true, error: null, run_count: 2 },
      { index: 1, entity_id: "automation.whatever", loaded: false, error: { code: "invalid_automation", message: "bad trigger" }, run_count: 0 },
      { index: 2, entity_id: "automation.c", loaded: true, error: { code: "runaway_loop", message: "stopped" }, run_count: 9 },
    ],
  };
  assert.deepEqual(refusedMembers(raw, chain), [{ index: 1, entity_id: "automation.b", alias: "B", error: { code: "invalid_automation", message: "bad trigger" } }]);
  assert.deepEqual(refusedMembers({ runs: [] }, chain), []);
  assert.deepEqual(refusedMembers(null, chain), []);
  assert.deepEqual(refusedMembers({ automations: [{ index: 7, loaded: false }] }, chain), [], "an index the chain does not have names nobody");
});

test("chainTriggerConfig: one member is its own config; several are the union of their triggers and actions", () => {
  assert.equal(chainTriggerConfig([CFG_A]), CFG_A);
  assert.equal(chainTriggerConfig([]), null);
  const device = { trigger: "device", domain: "zha", device_id: "d1", type: "remote_button_short_press", subtype: "on" };
  const cal = { alias: "Cal", triggers: [{ trigger: "calendar", entity_id: "calendar.work", event: "start" }, device], actions: [] };
  const waits = { alias: "W", trigger: { platform: "event", event_type: "hall_clear" }, action: [{ wait_for_trigger: [{ ...device, device_id: "d2" }] }] };
  const union = chainTriggerConfig([CFG_A, CFG_B, cal, waits]);
  assert.deepEqual([...eventTriggerTypes(union)].sort(), ["hall_clear", "timer.finished"]);
  assert.deepEqual([...calendarTriggerEntities(union)], ["calendar.work"]);
  assert.match(deviceTriggerKey(union), /"d1"/);
  assert.match(deviceTriggerKey(union), /"d2"/, "device triggers inside actions count, as in one config");
});

test("the subscribe request carries the replay's role when given", () => {
  const scenario = { start: "a", end: "b", automation: {}, events: [] };
  assert.equal(simulateSubscribeMessage(scenario, "baseline").role, "baseline");
  assert.equal("role" in simulateSubscribeMessage(scenario), false);
});

test("the bus_events request asks for origins when told to", () => {
  assert.equal(busEventsMessage(START, END, null, { origins: true }).origins, true);
  assert.equal("origins" in busEventsMessage(START, END, ["zha_event"]), false);
});

test("adoptRecorded matches saved changes to recorded ones whatever their origin", () => {
  const at = "2026-01-01T10:00:00Z";
  const recorded = { initial: null, events: [{ at, entity_id: "input_boolean.away", state: "on", attributes: {}, origin: { kind: "user", user_id: "u1" } }] };
  const saved = { initial: null, events: [{ at, entity_id: "input_boolean.away", state: "on", attributes: {} }] };
  const adopted = adoptRecorded(saved, recorded);
  assert.equal(adopted.events[0], recorded.events[0], "a scenario saved before origins still reads as unedited");
  assert.equal(timelineEdited(adopted, recorded), false);
  const initial = { state: "off", attributes: {}, last_changed: "2025-12-31T23:00:00+00:00" };
  const withInitial = adoptRecorded({ ...saved, initial }, { ...recorded, initial: { ...initial, origin: { kind: "none" } } });
  assert.equal(withInitial.initial.origin.kind, "none", "the initial state too");
});

test("chain warnings have headings of their own", () => {
  assert.equal(warningLabel("templated_target"), "Helper targets written as templates");
  assert.equal(warningLabel("chain_through_script"), "The chain is not followed through scripts");
  assert.equal(warningLabel("simulated_input_skipped"), "Recorded changes of simulated helpers that were skipped");
});

test("a saved scenario keeps who made a change only where a chain can make it itself", () => {
  const user = { kind: "user", user_id: "u1" };
  const tracksWithOrigins = [
    { entity_id: "sensor.power", initial: null, events: [{ at: IN, entity_id: "sensor.power", state: "300", attributes: {}, origin: { kind: "none" } }] },
    { entity_id: "input_boolean.away", initial: null, events: [{ at: IN, entity_id: "input_boolean.away", state: "on", attributes: {}, origin: user }] },
    { entity_id: "timer.hall_occupancy", initial: null, events: [{ at: IN, entity_id: "timer.hall_occupancy", state: "idle", attributes: {}, origin: { kind: "none" } }] },
    { entity_id: "automation.b", initial: null, events: [{ at: IN, entity_id: "automation.b", state: "off", attributes: {}, origin: auto("automation.a", IN) }] },
  ];
  const payload = scenarioPayload({ name: "x", entityId: "automation.a", automation: CFG_A, start: START, end: END, tracks: tracksWithOrigins });
  const origins = Object.fromEntries(payload.events.map((e) => [e.entity_id, e.origin ?? null]));
  assert.deepEqual(origins, { "sensor.power": null, "input_boolean.away": user, "timer.hall_occupancy": { kind: "none" }, "automation.b": auto("automation.a", IN) });
  assert.equal(tracksWithOrigins[0].events[0].origin.kind, "none", "the tracks keep theirs");
});

test("a week of a chatty sensor with origins still fits one save message", () => {
  const events = [];
  for (let i = 0; i < 50000; i++) {
    const at = new Date(START + i * 12e3).toISOString();
    events.push({ at, entity_id: "sensor.house_power", state: (300 + (i % 997) / 10).toFixed(1), attributes: { unit_of_measurement: "W" }, last_changed: at, last_updated: at, origin: auto("automation.out", at) });
  }
  const payload = scenarioPayload({ name: "week", entityId: "automation.a", automation: CFG_A, start: START, end: START + 7 * 864e5, tracks: [{ entity_id: "sensor.house_power", initial: null, events }] });
  assert.equal(messageSizeError(saveMessage(payload, null)), null);
});

test("lane events go out without their origin, saved or replayed (the store takes only at, event_type, data, edited)", () => {
  const lane = (type, events) => ({ id: `event:${type}`, kind: "event", event_type: type, events, recorded: { initial: null, events } });
  const lanes = [
    lane("zha_event", [
      { at: IN, event_type: "zha_event", data: { command: "on" }, origin: { kind: "none" } },
      { at: "2026-01-01T11:00:00Z", event_type: "zha_event", data: { command: "off" }, origin: { kind: "user", user_id: "u1" }, edited: true },
    ]),
  ];
  const noOrigin = (events) => events.every((e) => !("origin" in e));
  const payload = scenarioPayload({ name: "x", entityId: "automation.a", automation: CFG_A, start: START, end: END, tracks: [], lanes });
  assert.equal(payload.bus_events.length, 2);
  assert.ok(noOrigin(payload.bus_events), "saved");
  assert.equal(payload.bus_events[1].edited, true, "the edited mark stays in a save");
  const plain = buildScenario({ automation: CFG_A, start: START, end: END, tracks: [], lanes });
  assert.equal(plain.bus_events.length, 2);
  assert.ok(noOrigin(plain.bus_events), "replayed alone");
  const chained = buildChainScenario({ chain, configs: {}, start: START, end: END, tracks: tracks(), lanes });
  assert.equal(chained.bus_events.length, 2);
  assert.ok(noOrigin(chained.bus_events), "replayed with a chain");
  const recorded = [{ at: IN, event_type: "timer.finished", data: { entity_id: "timer.other" }, origin: { kind: "none" } }];
  assert.ok(noOrigin(buildChainScenario({ chain, configs: {}, start: START, end: END, tracks: tracks(), busEvents: recorded }).bus_events), "and without lanes");
  assert.ok(noOrigin(buildScenario({ automation: CFG_B, start: START, end: END, tracks: [], busEvents: recorded }).bus_events));
  assert.equal(lanes[0].events[0].origin.kind, "none", "the lanes keep theirs");
});

test("chainTriggerConfig takes equal configs once: an unedited member's live and replayed config are one", () => {
  assert.equal(chainTriggerConfig([CFG_A, { ...CFG_A }]), CFG_A);
  const union = chainTriggerConfig([CFG_A, CFG_B, { ...CFG_B }]);
  assert.equal(union.triggers.length, 2);
});

test("liveReads remembers each member's reads from chains where it was unedited", () => {
  const live = liveReads({}, chain);
  assert.deepEqual(live, { "automation.a": ["binary_sensor.door"], "automation.b": ["sun.sun", "timer.hall_occupancy"], "automation.c": ["input_boolean.away", "light.hall"] });
  // An edit's chain says what the edit reads; the member's live reads stay as they were.
  const edited = { ...chain, automations: chain.automations.map((a, i) => (i === 1 ? { ...a, config: CFG_B_EDITED, edited: true, reads: ["timer.hall_occupancy"] } : a)) };
  assert.deepEqual(liveReads(live, edited)["automation.b"], ["sun.sun", "timer.hall_occupancy"]);
  assert.equal("automation.b" in liveReads({}, edited), false, "a member first seen edited has no live reads yet");
  assert.deepEqual(liveReads(null, null), {});
});

test("chainTrackIds: an edited member keeps its live reads and adds the edit's, never its action targets", () => {
  const live = liveReads({}, chain);
  const before = chainTrackIds(["binary_sensor.door", "timer.hall_occupancy"], chain, 50, live).ids;
  // B edited where only its actions changed (light.kitchen is a target, not a read): the same tracks.
  const actions = { ...chain, automations: chain.automations.map((a, i) => (i === 1 ? { ...a, edited: true } : a)) };
  assert.deepEqual(chainTrackIds(["binary_sensor.door", "timer.hall_occupancy"], actions, 50, live).ids, before);
  // B edited to drop a read and add one: the baseline still reads sun.sun, the edit reads binary_sensor.motion.
  const reads = { ...chain, automations: chain.automations.map((a, i) => (i === 1 ? { ...a, edited: true, reads: ["binary_sensor.motion", "timer.hall_occupancy"] } : a)) };
  const ids = chainTrackIds(["binary_sensor.door", "timer.hall_occupancy"], reads, 50, live).ids;
  assert.deepEqual(ids.filter((id) => !before.includes(id)), ["binary_sensor.motion"]);
  assert.ok(before.every((id) => ids.includes(id)), "nothing the baseline reads goes");
  // The root's own edit adds what it now reads; its own entities come first as before.
  const root = { ...chain, automations: chain.automations.map((a, i) => (i === 0 ? { ...a, edited: true, reads: ["binary_sensor.door", "sensor.lux"] } : a)) };
  assert.deepEqual(chainTrackIds(["binary_sensor.door"], root, 50, live).ids.slice(0, 2), ["binary_sensor.door", "sensor.lux"]);
});

test("an edit that cuts a link keeps the member it cut off in both replays, whose runs show as lost (ruling R22)", () => {
  // A is edited to write input_boolean.other instead of input_boolean.evening, which B reads: the chain keeps B (from the live graph).
  const liveA = { alias: "A", triggers: [{ trigger: "state", entity_id: "binary_sensor.pir", to: "on" }], actions: [{ action: "input_boolean.turn_on", target: { entity_id: "input_boolean.evening" } }] };
  const editedA = { ...liveA, actions: [{ action: "input_boolean.turn_on", target: { entity_id: "input_boolean.other" } }] };
  const cfgB = { alias: "B", triggers: [{ trigger: "state", entity_id: "input_boolean.evening", to: "on" }], actions: [{ action: "light.turn_on", target: { entity_id: "light.x" } }] };
  const cut = {
    automations: [
      { entity_id: "automation.a", alias: "A", config: editedA, edited: true, reasons: [], reads: ["binary_sensor.pir"] },
      { entity_id: "automation.b", alias: "B", config: cfgB, edited: false, reasons: [{ kind: "reads", entity_id: "input_boolean.evening", written_by: "automation.a" }], reads: ["input_boolean.evening"] },
    ],
    simulated: [
      { entity_id: "input_boolean.evening", domain: "input_boolean", config: {}, written_by: ["automation.a"] },
      { entity_id: "input_boolean.other", domain: "input_boolean", config: {}, written_by: ["automation.a"] },
    ],
    driven: [],
    live_runs: {},
    warnings: [],
  };
  const args = { chain: cut, start: START, end: END, tracks: [], busEvents: [], calendars: {}, lanes: null };
  const baseline = buildChainScenario({ ...args, configs: { "automation.a": liveA, "automation.b": cfgB } });
  const after = buildChainScenario({ ...args, configs: { "automation.a": editedA, "automation.b": cfgB } });
  assert.deepEqual(baseline.automations, [liveA, cfgB]);
  assert.deepEqual(after.automations, [editedA, cfgB], "B keeps its place, so runs compare by member (ruling R2)");
  const runOf = (automation, at) => ({ automation, started: at, finished: at, outcome: "fired", trigger: { idx: 0 } });
  const before = normalizeResult({ runs: [runOf(0, IN), runOf(1, IN)], service_calls: [] });
  const edited = normalizeResult({ runs: [runOf(0, IN)], service_calls: [] });
  const rows = resultRows(cut.automations, before, edited);
  assert.deepEqual(rows.map((r) => r.pairs.map((p) => p.change)), [["same"], ["lost"]]);
});

test("a member's write through a script is kept, since the sandbox only records script calls (ruling R23, the reviewer's probe)", () => {
  // A writes input_select.mode only through script.goodnight; B writes it directly, so it is simulated, written by B alone.
  const probe = {
    automations: [{ entity_id: "automation.a" }, { entity_id: "automation.b" }],
    simulated: [{ entity_id: "input_select.mode", domain: "input_select", config: {}, written_by: ["automation.b"] }],
  };
  const night = { at: "2026-01-01T22:00:00Z", state: "Night", attributes: {}, origin: auto("automation.a", "2026-01-01T22:00:00Z") };
  const track = { entity_id: "input_select.mode", initial: { state: "Home", attributes: {} }, events: [night] };
  const out = splitSimulatedInputs([track], probe, START);
  assert.deepEqual(out.inputs, [{ at: night.at, entity_id: "input_select.mode", state: "Night", attributes: {} }]);
  assert.deepEqual(out.dropped, {});
  // B's own write is recreated.
  const byB = { ...night, origin: auto("automation.b", night.at) };
  assert.deepEqual(splitSimulatedInputs([{ ...track, events: [byB] }], probe, START).dropped["input_select.mode"], [byB]);
});

test("a member's on/off is recreated only when the run's own automation calls it, or is it (ruling R23)", () => {
  const calls = {
    automations: [
      { entity_id: "automation.a", calls: ["automation.b"] },
      { entity_id: "automation.b", calls: [] },
      { entity_id: "automation.c", calls: [] },
    ],
    simulated: [],
  };
  assert.equal(isRecreated(auto("automation.a", IN), "automation.b", calls, START), true, "A turns B off itself");
  assert.equal(isRecreated(auto("automation.c", IN), "automation.b", calls, START), false, "C turns B off through a script");
  assert.equal(isRecreated(auto("automation.b", IN), "automation.b", calls, START), true, "B's own run updates its own state");
});

test("a bus event a member's run fired is recreated only when that member fires its type itself (ruling R23)", () => {
  const fires = {
    automations: [
      { entity_id: "automation.a", fires: ["hall_clear"] },
      { entity_id: "automation.b", fires: [] },
    ],
    simulated: [],
  };
  assert.equal(isRecreatedBusEvent({ event_type: "hall_clear", data: {}, origin: auto("automation.a", IN) }, fires, START), true);
  assert.equal(isRecreatedBusEvent({ event_type: "hall_clear", data: {}, origin: auto("automation.b", IN) }, fires, START), false, "B fires it through a script");
  assert.equal(isRecreatedBusEvent({ event_type: "other", data: {}, origin: auto("automation.a", IN) }, fires, START), false);
});

test("scene calls of a chain have a heading of their own (ruling R23)", () => {
  assert.equal(warningLabel("chain_through_scene"), "The chain is not followed through scenes");
});

test("chainTrackIds loads every member's own entity after the simulated helpers, so its on/off restores and replays (ruling R24, the reviewer's probe)", () => {
  const probe = {
    automations: [
      { entity_id: "automation.a", reads: ["binary_sensor.pir"], edited: false },
      { entity_id: "automation.b", reads: [], edited: false },
      { entity_id: "automation.c", reads: ["input_boolean.evening"], edited: false },
    ],
    simulated: [{ entity_id: "input_boolean.evening" }, { entity_id: "timer.hall" }],
  };
  const { ids } = chainTrackIds(["binary_sensor.pir", "input_boolean.evening", "timer.hall"], probe, 50);
  assert.deepEqual(ids, ["binary_sensor.pir", "input_boolean.evening", "timer.hall", "automation.a", "automation.b", "automation.c"]);
  const cut = chainTrackIds(["binary_sensor.pir"], probe, 4).ids;
  assert.deepEqual(cut, ["binary_sensor.pir", "input_boolean.evening", "timer.hall", "automation.a"], "the helpers come before the members' own entities");
  // A plain replay (one automation, nothing simulated) loads only its own entities, as before chains.
  const alone = { automations: [probe.automations[0]], simulated: [] };
  assert.deepEqual(chainTrackIds(["binary_sensor.pir"], alone, 50).ids, ["binary_sensor.pir"]);
  // A chain of one that simulates its own helpers replays its own on/off too.
  const own = { automations: [probe.automations[0]], simulated: [{ entity_id: "timer.hall" }] };
  assert.deepEqual(chainTrackIds(["binary_sensor.pir"], own, 50).ids, ["binary_sensor.pir", "timer.hall", "automation.a"]);
});

// ---- the Chain switch: off by default, a hint while off, the editor's member picker -------------

const memoryStorage = () => {
  const map = new Map();
  return { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => map.set(k, String(v)) };
};

test("the Chain preference is off until switched on, and survives storage that throws", () => {
  const storage = memoryStorage();
  assert.equal(CHAIN_MODE_KEY, "event_simulator.chain");
  assert.equal(readChainPref(storage), false, "off by default");
  writeAutoRunPref(true, storage, CHAIN_MODE_KEY);
  assert.equal(readChainPref(storage), true);
  writeAutoRunPref(false, storage, CHAIN_MODE_KEY);
  assert.equal(readChainPref(storage), false);
  assert.equal(readChainPref({ getItem: () => { throw new Error("blocked"); } }), false);
  assert.equal(readChainPref(undefined), false);
});

test("chainHint says nothing for no chain, or one of the automation alone that writes no helpers", () => {
  assert.equal(chainHint(null), null);
  assert.equal(chainHint(undefined), null);
  assert.equal(chainHint(loneChain("automation.a", {})), null);
  assert.equal(chainHint({ automations: [{ entity_id: "automation.a" }] }), null, "simulated missing counts as none");
});

test("chainHint counts the other automations, singular and plural, and names helpers when there are only those", () => {
  const a = { entity_id: "automation.a" };
  const b = { entity_id: "automation.b" };
  const c = { entity_id: "automation.c" };
  assert.equal(chainHint({ automations: [a, b], simulated: [] }), "Sets off 1 more automation. Turn on Chain to replay them together.");
  assert.equal(chainHint({ automations: [a, b, c], simulated: [{ entity_id: "timer.hall" }] }), "Sets off 2 more automations. Turn on Chain to replay them together.");
  assert.equal(chainHint({ automations: [a], simulated: [{ entity_id: "timer.hall" }] }), "Writes helpers. Turn on Chain to simulate them.");
});

test("memberOptions lists the members in chain order, the one in the editor selected and the edited ones marked", () => {
  const chain = {
    automations: [
      { entity_id: "automation.a", alias: "Hall motion" },
      { entity_id: "automation.b", alias: "Hall clear" },
      { entity_id: "automation.c" },
    ],
  };
  const edits = new Map([["automation.c", { config: {} }]]);
  assert.deepEqual(memberOptions(chain, edits, null), [
    { entity_id: "automation.a", alias: "Hall motion", edited: false, selected: true },
    { entity_id: "automation.b", alias: "Hall clear", edited: false, selected: false },
    { entity_id: "automation.c", alias: "automation.c", edited: true, selected: false },
  ], "with nothing picked the root is in the editor; a member without an alias goes by its entity id");
  const rootEdited = new Map([...edits, ["automation.a", { config: {} }]]);
  const picked = memberOptions(chain, rootEdited, "automation.b");
  assert.deepEqual(picked.map((o) => [o.entity_id, o.selected, o.edited]), [
    ["automation.a", false, true],
    ["automation.b", true, false],
    ["automation.c", false, true],
  ], "the root's edit is passed in under its own key");
  assert.deepEqual(memberOptions(null, new Map(), null), []);
});

test("memberOptions leaves out the members dropped from the chain, which the chain may still list until it is asked again", () => {
  const chain = { automations: [{ entity_id: "automation.a" }, { entity_id: "automation.b" }, { entity_id: "automation.c" }] };
  const options = memberOptions(chain, new Map(), null, ["automation.b"]);
  assert.deepEqual(options.map((o) => o.entity_id), ["automation.a", "automation.c"]);
  assert.deepEqual(memberOptions(chain, new Map(), null, ["automation.a"]).map((o) => o.entity_id), ["automation.a", "automation.b", "automation.c"], "the root is never dropped");
});

test("soloChain is the chain's root alone, a plain replay that keeps what the chain says of its live runs", () => {
  const config = { alias: "A edited", triggers: [{ trigger: "state", entity_id: "binary_sensor.door" }], actions: [] };
  const chain = {
    automations: [
      { entity_id: "automation.a", alias: "Hall motion", config: { alias: "A" }, edited: true, reads: ["binary_sensor.door", "sensor.lux"], reasons: [] },
      { entity_id: "automation.b", alias: "Hall clear", config: {}, reasons: [{ kind: "reads" }] },
    ],
    simulated: [{ entity_id: "timer.hall", domain: "timer", config: {} }],
    driven: [{ entity_id: "light.hall" }],
    live_runs: { "automation.a": ["2026-01-01T08:00:00+00:00"], "automation.b": ["2026-01-01T08:05:00+00:00"] },
    recorded: true,
    warnings: [{ code: "chain_through_script" }],
  };
  const solo = soloChain(chain, "automation.a", config);
  assert.deepEqual(solo, {
    automations: [{ entity_id: "automation.a", alias: "Hall motion", config, edited: true, reads: ["binary_sensor.door", "sensor.lux"], reasons: [] }],
    simulated: [],
    driven: [],
    live_runs: { "automation.a": ["2026-01-01T08:00:00+00:00"] },
    recorded: true,
    warnings: [],
  });
  // No `automations` scenario: exactly the single-automation one.
  const tracks = [{ entity_id: "binary_sensor.door", initial: { state: "off" }, events: [{ at: "2026-01-01T08:00:00Z", state: "on" }] }];
  assert.deepEqual(buildChainScenario({ chain: solo, configs: { "automation.a": config }, start: START, end: END, tracks }), buildScenario({ automation: config, start: START, end: END, tracks }));
  // An edit to the root keeps what it reads (ruling R3), and nothing of the other members or helpers.
  assert.deepEqual(chainTrackIds(["binary_sensor.door"], solo, 50).ids, ["binary_sensor.door", "sensor.lux"]);
  const unedited = soloChain({ ...chain, automations: [{ ...chain.automations[0], edited: false }, chain.automations[1]] }, "automation.a", config);
  assert.deepEqual(unedited.automations[0], { entity_id: "automation.a", alias: "Hall motion", config, edited: false, reasons: [] });
  // The accuracy line stays: the root's live runs against the replay's.
  const baseline = { runs: [{ index: 0, automation: 0, outcomeLabel: "fired", started: parseTime("2026-01-01T08:00:01Z") }], calls: [], helperStates: {} };
  const view = accuracyView({ members: solo.automations, liveRuns: solo.live_runs, recorded: solo.recorded, baseline, start: START, end: END });
  assert.equal(view.ok, true);
  assert.equal(view.text, "Baseline matches what happened: 1 of 1 run.");
});

test("soloChain without a chain of this root (none yet, another one, an old backend's) is loneChain", () => {
  assert.deepEqual(soloChain(null, "automation.a", { alias: "A" }), loneChain("automation.a", { alias: "A" }));
  assert.deepEqual(soloChain({ automations: [{ entity_id: "automation.z" }] }, "automation.a", {}), loneChain("automation.a", {}));
  const bare = soloChain({ automations: [{ entity_id: "automation.a" }] }, "automation.a", {});
  assert.deepEqual(bare, loneChain("automation.a", {}), "no live runs or recorded flag to keep");
});

test("rootView cuts a chain replay's result to its root at once when Chain goes off: its runs and calls, and the chain its root alone", () => {
  const chain = {
    automations: [
      { entity_id: "automation.a", alias: "Hall motion", config: { alias: "A" }, edited: false, reasons: [] },
      { entity_id: "automation.b", alias: "Hall clear", config: { alias: "B" }, reasons: [] },
    ],
    simulated: [{ entity_id: "timer.hall" }],
    driven: [{ entity_id: "light.hall" }],
    live_runs: { "automation.a": ["2026-01-01T08:00:00+00:00"], "automation.b": [] },
    recorded: true,
    warnings: [],
  };
  const result = {
    runs: [{ index: 0, automation: 0 }, { index: 1, automation: 1 }, { index: 2, automation: 0 }],
    calls: [{ t: 1, automation: 0 }, { t: 2, automation: 1 }, { t: 3, automation: null }],
    warnings: [{ code: "w" }],
    helperStates: { "timer.hall": [{ at: "x", state: "active" }], "binary_sensor.trend": [{ at: "x", state: "on" }] },
  };
  const view = rootView(result, chain);
  assert.deepEqual(view.result.runs.map((r) => r.index), [0, 2]);
  assert.deepEqual(view.result.calls.map((c) => c.t), [1], "a kept input's call belongs to no member");
  assert.deepEqual(Object.keys(view.result.helperStates), ["binary_sensor.trend"], "the chain's simulated helpers go; a suggestion's helper stays");
  assert.deepEqual(view.result.warnings, result.warnings);
  assert.deepEqual(view.chain, soloChain(chain, "automation.a", { alias: "A" }));
  assert.deepEqual(resultRows(view.chain.automations, view.result).map((r) => [r.entity_id, r.before.runs.length]), [["automation.a", 2]], "one Runs row");
  // A plain replay's result is already the root's.
  const lone = loneChain("automation.a", {});
  assert.equal(rootView(result, lone).result, result);
  assert.equal(rootView(result, lone).chain, lone);
  assert.deepEqual(rootView(null, chain), { result: null, chain });
});

// ---- adding automations and the upstream checkbox (#53) ------------------------

test("chainMessage carries include only when something is added, and upstream only when on", () => {
  const plain = chainMessage("automation.a", START, END, { include: [], upstream: false });
  assert.equal("include" in plain, false);
  assert.equal("upstream" in plain, false);
  const msg = chainMessage("automation.a", START, END, { include: ["automation.x"], upstream: true, exclude: ["automation.c"] });
  assert.deepEqual(msg.include, ["automation.x"]);
  assert.equal(msg.upstream, true);
  assert.deepEqual(msg.exclude, ["automation.c"]);
});

test("the upstream checkbox's preference is off until switched on, and survives storage that throws", () => {
  const storage = memoryStorage();
  assert.equal(UPSTREAM_KEY, "event_simulator.chain_upstream");
  assert.equal(readUpstreamPref(storage), false, "off by default");
  writeAutoRunPref(true, storage, UPSTREAM_KEY);
  assert.equal(readUpstreamPref(storage), true);
  writeAutoRunPref(false, storage, UPSTREAM_KEY);
  assert.equal(readUpstreamPref(storage), false);
  assert.equal(readUpstreamPref({ getItem: () => { throw new Error("blocked"); } }), false);
  assert.equal(readUpstreamPref(undefined), false);
});

test("reasonText: an added member is added by you, an upstream one feeds the member it links into", () => {
  const named = { automations: [{ entity_id: "automation.c", alias: "Hall light" }, { entity_id: "automation.a", alias: "Presence" }] };
  assert.equal(reasonText({ kind: "added" }, named), "added by you");
  assert.equal(reasonText({ kind: "reads", entity_id: "input_boolean.evening_presence", written_by: "automation.a", read_by: "automation.c" }, named), "feeds Hall light: writes input_boolean.evening_presence");
  assert.equal(reasonText({ kind: "event", event_type: "hall_clear", written_by: "automation.a", read_by: "automation.c" }, named), "feeds Hall light: fires hall_clear events");
  assert.equal(
    reasonText({ kind: "timer_event", event_type: "timer.finished", entity_id: "timer.hall", written_by: "automation.a", read_by: "automation.c" }, named),
    "feeds Hall light: runs timer.hall, whose timer.finished it listens for"
  );
  assert.equal(reasonText({ kind: "calls", entity_id: "automation.c", written_by: "automation.a", read_by: "automation.c" }, named), "feeds Hall light: turns it on or off, or triggers it");
  assert.equal(reasonText({ kind: "reads", entity_id: "input_boolean.x", written_by: "automation.a", read_by: "automation.gone" }, named), "feeds automation.gone: writes input_boolean.x", "a member without an alias goes by its entity id");
});

test("addOptions: every automation not in the chain, dropped ones included, sorted by alias then entity id", () => {
  const chain = { automations: [{ entity_id: "automation.a", alias: "Hall motion" }, { entity_id: "automation.b", alias: "Hall clear" }] };
  const automations = [
    { entity_id: "automation.z", alias: "Zebra" },
    { entity_id: "automation.a", alias: "Hall motion" },
    { entity_id: "automation.d", alias: "Alarm" },
    { entity_id: "automation.c", alias: "Alarm" },
    { entity_id: "automation.b", alias: "Hall clear" },
    { entity_id: "automation.e", alias: "Evening" },
  ];
  assert.deepEqual(addOptions(automations, chain, ["automation.e"]), [
    { entity_id: "automation.c", alias: "Alarm" },
    { entity_id: "automation.d", alias: "Alarm" },
    { entity_id: "automation.e", alias: "Evening" },
    { entity_id: "automation.z", alias: "Zebra" },
  ]);
  assert.deepEqual(addOptions([{ entity_id: "automation.q" }], null, []), [{ entity_id: "automation.q", alias: "automation.q" }], "no chain yet: everything; no alias: the entity id");
  assert.deepEqual(addOptions(null, chain, []), []);
});
