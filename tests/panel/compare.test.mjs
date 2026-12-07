// Comparing a chain's baseline and after replays: pairing runs, the diff, the accuracy check, stale helpers. `node --test tests/panel/`.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  ACCURACY_TOLERANCE_MS,
  accuracyCheck,
  accuracyView,
  chainStale,
  changeSummary,
  diffReplays,
  helperDivergence,
  memberIndexed,
  memberRuns,
  normalizeResult,
  pairOf,
  pairRuns,
  resultRows,
  runLanes,
  staleEntities,
} from "../../custom_components/event_simulator/panel/event-simulator-panel.js";

const T0 = Date.parse("2026-10-04T00:00:00Z");
const iso = (ms) => new Date(T0 + ms).toISOString();
const run = (automation, atMs, extra = {}) => ({
  automation,
  started: iso(atMs),
  finished: iso(atMs + 100),
  outcome: "fired",
  trigger: { idx: 0, id: null, alias: null, platform: "state", description: "", entity_id: "light.a", from_state: "off", to_state: "on" },
  ...extra,
});
const call = (automation, atMs, extra = {}) => ({
  automation,
  at: iso(atMs),
  domain: "light",
  service: "turn_on",
  data: {},
  target: { entity_id: ["light.a"] },
  run: 0,
  executed: true,
  ...extra,
});
const norm = (runs, calls = [], helper_states = {}) => normalizeResult({ runs, service_calls: calls, helper_states });

test("normalizeResult keeps automation and executed, and null when absent", () => {
  const r = norm([run(2, 0), { started: iso(0), outcome: "fired" }], [call(1, 0), { at: iso(0), domain: "a", service: "b" }]);
  assert.deepEqual(r.runs.map((x) => x.automation), [2, null]);
  assert.deepEqual(r.calls.map((c) => c.automation), [1, null]);
  assert.deepEqual(r.calls.map((c) => c.executed), [true, null]);
});

test("pairRuns pairs within a second and not at 1.5 s", () => {
  const b = norm([run(0, 0)]).runs;
  const near = pairRuns(b, norm([run(0, 900)]).runs);
  assert.equal(near.length, 1);
  assert.ok(near[0].before && near[0].after);
  const far = pairRuns(b, norm([run(0, 1500)]).runs);
  assert.equal(far.length, 2);
  assert.ok(far.every((p) => !p.before || !p.after));
});

test("pairRuns never pairs different trigger.idx or automation", () => {
  const b = norm([run(0, 0)]).runs;
  assert.equal(pairRuns(b, norm([run(0, 0, { trigger: { idx: 1 } })]).runs).length, 2);
  assert.equal(pairRuns(b, norm([run(1, 0)]).runs).length, 2);
});

test("pairRuns pairs each run once, nearest first", () => {
  const b = norm([run(0, 0), run(0, 800)]).runs;
  const a = norm([run(0, 700)]).runs;
  const pairs = pairRuns(b, a);
  const hit = pairs.find((p) => p.before && p.after);
  assert.equal(hit.before.started, T0 + 800);
  assert.equal(pairs.length, 2);
});

test("diffReplays: same, and a run moved 5 minutes is lost plus added", () => {
  const same = diffReplays(norm([run(0, 0)], [call(0, 10)]), norm([run(0, 0)], [call(0, 10)]));
  assert.deepEqual(same.byAutomation[0].map((e) => e.change), ["same"]);
  const moved = diffReplays(norm([run(0, 0)]), norm([run(0, 300000)]));
  assert.deepEqual(moved.byAutomation[0].map((e) => e.change).sort(), ["added", "lost"]);
});

test("diffReplays: a changed outcome and changed call data", () => {
  const o = diffReplays(norm([run(0, 0)]), norm([run(0, 0, { outcome: "condition_failed" })]));
  assert.equal(o.byAutomation[0][0].change, "outcome");
  const c = diffReplays(
    norm([run(0, 0)], [call(0, 10, { data: { brightness: 10 } })]),
    norm([run(0, 0)], [call(0, 10, { data: { brightness: 200 } })]),
  );
  assert.equal(c.byAutomation[0][0].change, "calls");
});

test("accuracyCheck counts dropped and condition-failed baseline runs as not started", () => {
  const members = ["automation.a"];
  const base = norm([run(0, 0), run(0, 60000, { outcome: "dropped" }), run(0, 120000, { outcome: "condition_failed" })]);
  const live = { "automation.a": [iso(2000), iso(60000)] };
  const r = accuracyCheck(live, base, members);
  assert.equal(r.matched, 1);
  assert.deepEqual(r.missing, [{ entity_id: "automation.a", at: T0 + 60000 }]);
  assert.deepEqual(r.extra, []);
  const e = accuracyCheck({}, base, members);
  assert.equal(e.extra.length, 1);
  assert.equal(e.matched, 0);
});

test("helperDivergence is empty for identical tracks and spans a difference", () => {
  const rec = { initial: { state: "off" }, events: [{ at: iso(1000), state: "on" }] };
  const sim = [{ at: iso(0), state: "off" }, { at: iso(1000), state: "on" }];
  assert.deepEqual(helperDivergence(rec, sim, T0, T0 + 5000), []);
  const late = [{ at: iso(0), state: "off" }, { at: iso(3000), state: "on" }];
  assert.deepEqual(helperDivergence(rec, late, T0, T0 + 5000), [{ from: T0 + 1000, to: T0 + 3000 }]);
  assert.deepEqual(helperDivergence(rec, [], T0, T0 + 5000).length, 1);
});

test("staleEntities ignores a driven entity no member reads", () => {
  const before = norm([], [call(0, 0, { domain: "input_boolean", service: "turn_on", target: { entity_id: "input_boolean.x" } })]);
  const after = norm([], []);
  assert.deepEqual(staleEntities(["input_boolean.x"], before, after, new Set()), []);
  assert.deepEqual(staleEntities(["input_boolean.x"], before, after, new Set(["input_boolean.x"])), ["input_boolean.x"]);
  assert.deepEqual(staleEntities(["input_boolean.x"], before, before, ["input_boolean.x"]), []);
});

// ---- what the panel shows of the comparison --------------------------------------

const MEMBERS = [
  { entity_id: "automation.a", alias: "A" },
  { entity_id: "automation.b", alias: "B" },
];
const CHAIN = {
  automations: [
    { ...MEMBERS[0], reads: ["binary_sensor.door"] },
    { ...MEMBERS[1], reads: ["input_boolean.evening", "light.hall"] },
  ],
  simulated: [{ entity_id: "input_boolean.evening", domain: "input_boolean", config: {} }],
  driven: [{ entity_id: "light.hall", written_by: ["automation.b"] }, { entity_id: "light.porch", written_by: ["automation.b"] }],
};

test("memberIndexed gives a plain replay's runs and calls the root's index, and leaves a chain's alone", () => {
  const plain = { automations: [MEMBERS[0]], simulated: [] };
  const raw = normalizeResult({ runs: [{ started: iso(0), outcome: "fired" }], service_calls: [{ at: iso(0), domain: "light", service: "turn_on", run: 0 }] });
  const out = memberIndexed(raw, plain);
  assert.deepEqual([out.runs[0].automation, out.calls[0].automation], [0, 0]);
  assert.equal(raw.runs[0].automation, null, "the result itself is not changed");
  // A chain's kept inputs are recorded with no automation: they belong to no member.
  const chained = norm([run(0, 0)], [call(null, 0, { run: null })]);
  assert.equal(memberIndexed(chained, CHAIN), chained);
  assert.equal(memberIndexed(raw, { automations: [MEMBERS[0]], simulated: CHAIN.simulated }).runs[0].automation, null);
  assert.equal(memberIndexed(null, plain), null);
});

test("resultRows: one row per member in chain order, with its own runs and calls", () => {
  const before = norm([run(1, 0), run(0, 1000)], [call(0, 1000, { run: 1 }), call(null, 2000, { run: null })]);
  const rows = resultRows(MEMBERS, before);
  assert.deepEqual(rows.map((r) => [r.index, r.entity_id, r.alias]), [[0, "automation.a", "A"], [1, "automation.b", "B"]]);
  assert.deepEqual(rows[0].before.runs.map((r) => r.started), [T0 + 1000]);
  assert.equal(rows[0].before.calls.length, 1, "a call of no member (a kept input) is in no row");
  assert.deepEqual(rows[1].before.runs.map((r) => r.started), [T0]);
  assert.equal(rows[1].before.calls.length, 0);
  assert.equal(rows[0].after, null);
  assert.equal(rows[0].pairs, null);
  assert.equal(resultRows([{ entity_id: "automation.x" }], before)[0].alias, "automation.x");
});

test("resultRows with an after replay: each row pairs its runs, edited timer moving B from 10 to 15 minutes", () => {
  const before = norm([run(0, 0), run(1, 600000)]);
  const after = norm([run(0, 0), run(1, 900000)]);
  const rows = resultRows(MEMBERS, before, after);
  assert.deepEqual(rows[0].pairs.map((p) => p.change), ["same"]);
  assert.deepEqual(rows[1].pairs.map((p) => p.change), ["lost", "added"]);
  assert.deepEqual(rows[1].after.runs.map((r) => r.started), [T0 + 900000]);
  assert.deepEqual(resultRows(MEMBERS, before, norm([run(0, 0)]))[1].pairs.map((p) => p.change), ["lost"]);
  assert.deepEqual(resultRows(MEMBERS, before, norm([]))[1].after, { runs: [], calls: [] });
});

test("changeSummary says what changed in a row, or that nothing did", () => {
  assert.equal(changeSummary([]), "no change");
  assert.equal(changeSummary([{ change: "same" }]), "no change");
  assert.equal(
    changeSummary([{ change: "lost" }, { change: "lost" }, { change: "added" }, { change: "outcome" }, { change: "calls" }, { change: "same" }]),
    "2 lost, 1 added, 1 with another outcome, 1 with other service calls",
  );
});

test("pairOf finds a run's pair on either side, and the run alone when it has no partner", () => {
  const before = norm([run(0, 0), run(1, 600000)]);
  const after = norm([run(0, 200), run(1, 900000)]);
  const pairs = Object.values(diffReplays(before, after).byAutomation).flat();
  const p = pairOf(pairs, "after", after.runs[0]);
  assert.equal(p.before, before.runs[0]);
  assert.equal(p.change, "same");
  assert.equal(pairOf(pairs, "before", before.runs[1]).after, null);
  assert.equal(pairOf(pairs, "before", before.runs[1]).change, "lost");
  assert.equal(pairOf(pairs, "after", { index: 99 }), null);
  assert.equal(pairOf(null, "after", after.runs[0]), null);
});

test("accuracyView: the baseline matches what happened", () => {
  const base = norm([run(0, 0), run(1, 600000)], [], { "input_boolean.evening": [{ at: iso(0), state: "off" }, { at: iso(1000), state: "on" }] });
  const helpers = [{ entity_id: "input_boolean.evening", recorded: { initial: { state: "off" }, events: [{ at: iso(1200), state: "on" }] } }];
  const live = { "automation.a": [iso(300)], "automation.b": [iso(601000)] };
  const v = accuracyView({ members: MEMBERS, liveRuns: live, baseline: base, helpers, start: T0, end: T0 + 3600e3 });
  assert.equal(v.ok, true);
  assert.equal(v.matched, 2);
  assert.equal(v.live, 2);
  assert.equal(v.text, "Baseline matches what happened: 2 of 2 runs, and the simulated helper follows its recorded history.");
  assert.deepEqual([v.missing, v.extra, v.helpers], [[], [], []]);
  const solo = accuracyView({ members: [MEMBERS[0]], liveRuns: { "automation.a": [iso(300)] }, baseline: memberIndexed(normalizeResult({ runs: [{ started: iso(0), outcome: "fired" }] }), { automations: [MEMBERS[0]], simulated: [] }), start: T0, end: T0 + 3600e3 });
  assert.equal(solo.text, "Baseline matches what happened: 1 of 1 run.");
});

test("accuracyView: a run count off, a run at another time and a diverging helper are each named", () => {
  const base = norm([run(0, 0), run(1, 600000), run(1, 1200000)], [], { "input_boolean.evening": [{ at: iso(0), state: "off" }] });
  const helpers = [{ entity_id: "input_boolean.evening", recorded: { initial: { state: "off" }, events: [{ at: iso(1000), state: "on" }] } }];
  const live = { "automation.a": [iso(60000)], "automation.b": [iso(600000), iso(1800000), iso(2400000)] };
  const v = accuracyView({ members: MEMBERS, liveRuns: live, baseline: base, helpers, start: T0, end: T0 + 3600e3 });
  assert.equal(v.ok, false);
  assert.equal(v.text, "Baseline differs from what happened: A fired at other times (1 of 1 run); B fired 3× live, 2× in the replay; input_boolean.evening differs from its recorded history.");
  assert.deepEqual(v.missing.map((m) => [m.alias, m.at - T0]), [["A", 60000], ["B", 1800000], ["B", 2400000]]);
  assert.deepEqual(v.extra.map((m) => [m.alias, m.at - T0]), [["A", 0], ["B", 1200000]]);
  assert.deepEqual(v.helpers, [{ entity_id: "input_boolean.evening", spans: [{ from: T0 + 1000, to: T0 + 3600e3 }] }]);
});

test("accuracyView: a helper a moment off is timing, not a difference; several diverging helpers are counted", () => {
  const states = { "input_boolean.x": [{ at: iso(0), state: "off" }, { at: iso(ACCURACY_TOLERANCE_MS - 1000), state: "on" }], "input_boolean.y": [{ at: iso(0), state: "off" }], "input_boolean.z": [{ at: iso(0), state: "off" }] };
  const rec = (at) => ({ initial: { state: "off" }, events: [{ at: iso(at), state: "on" }] });
  const base = norm([], [], states);
  const one = accuracyView({ members: [MEMBERS[0]], liveRuns: { "automation.a": [] }, baseline: base, helpers: [{ entity_id: "input_boolean.x", recorded: rec(0) }], start: T0, end: T0 + 3600e3 });
  assert.equal(one.ok, true);
  assert.equal(one.text, "Baseline matches what happened: 0 of 0 runs, and the simulated helper follows its recorded history.");
  const many = accuracyView({ members: [MEMBERS[0]], liveRuns: { "automation.a": [] }, baseline: base, helpers: ["y", "z"].map((k) => ({ entity_id: `input_boolean.${k}`, recorded: rec(0) })), start: T0, end: T0 + 3600e3 });
  assert.equal(many.text, "Baseline differs from what happened: 2 simulated helpers differ from their recorded history.");
  // A helper the replay reported no states for is not judged.
  const none = accuracyView({ members: [MEMBERS[0]], liveRuns: { "automation.a": [] }, baseline: base, helpers: [{ entity_id: "input_boolean.w", recorded: rec(0) }], start: T0, end: T0 + 3600e3 });
  assert.equal(none.text, "Baseline matches what happened: 0 of 0 runs.");
});

test("accuracyView is null when the chain says nothing of what happened live", () => {
  const base = norm([run(0, 0)]);
  const args = { members: MEMBERS, baseline: base, start: T0, end: T0 + 3600e3 };
  assert.equal(accuracyView({ ...args, liveRuns: {} }), null, "a lone chain (a suggestion, a failed chain request)");
  assert.equal(accuracyView({ ...args, liveRuns: { "automation.a": [] } }), null, "a member without its live runs");
  assert.equal(accuracyView({ ...args, liveRuns: null }), null);
  assert.equal(accuracyView({ ...args, baseline: null, liveRuns: { "automation.a": [], "automation.b": [] } }), null);
});

test("chainStale: driven entities a member reads whose calls changed, only with an after replay", () => {
  const off = (t) => call(1, t, { domain: "light", service: "turn_off", target: { entity_id: "light.hall" }, run: 0 });
  const porch = (t) => call(1, t, { domain: "light", service: "turn_on", target: { entity_id: "light.porch" }, run: 0 });
  const before = norm([run(1, 600000)], [off(600000), porch(600000)]);
  const after = norm([run(1, 900000)], [off(900000), porch(900000)]);
  assert.deepEqual([...chainStale(CHAIN, before, after)], ["light.hall"], "light.porch changed too, but no member reads it");
  assert.deepEqual([...chainStale(CHAIN, before, before)], []);
  assert.deepEqual([...chainStale(CHAIN, before, null)], []);
  assert.deepEqual([...chainStale(null, before, after)], []);
});

test("accuracyView is off when the recorder no longer holds the window (ruling R26)", () => {
  const members = [{ entity_id: "automation.a", alias: "A" }];
  const baseline = norm([run(0, 0)]);
  const view = accuracyView({ members, liveRuns: { "automation.a": [] }, recorded: false, baseline, start: T0, end: T0 + 3600e3 });
  assert.equal(view.off, "recorder");
  assert.equal(view.text, "Accuracy check off: the recorder no longer has this window");
  assert.equal(accuracyView({ members, liveRuns: { "automation.a": [iso(0)] }, recorded: true, baseline, start: T0, end: T0 + 3600e3 }).ok, true);
  assert.equal(accuracyView({ members, liveRuns: { "automation.a": [iso(0)] }, baseline, start: T0, end: T0 + 3600e3 }).ok, true, "a chain that does not say is taken as held");
});

test("normalizeResult keeps nested calls under the executed homeassistant.* call that made them, out of the counts (item 22)", () => {
  const ctx = (id) => ({ id, parent_id: null, user_id: null });
  const raw = [
    call(0, 0, { domain: "homeassistant", service: "turn_on", target: { entity_id: ["input_boolean.p", "light.hall"] }, context: ctx("A") }),
    // C's run, set off by the boolean, may record before the handler's second call (item 23).
    call(1, 0, { run: 0, context: ctx("C") }),
    call(0, 0, { domain: "input_boolean", target: null, data: { entity_id: ["input_boolean.p"] }, nested: true, context: ctx("A") }),
    call(0, 0, { executed: false, target: null, data: { entity_id: ["light.hall"] }, nested: true, context: ctx("A") }),
  ];
  const r = norm([run(0, 0), run(1, 0)], raw);
  assert.deepEqual(r.calls.map((c) => [c.automation, `${c.domain}.${c.service}`, c.nested]), [[0, "homeassistant.turn_on", false], [1, "light.turn_on", false]]);
  assert.deepEqual(r.calls[0].children.map((c) => [`${c.domain}.${c.service}`, c.executed, c.nested]), [["input_boolean.turn_on", true, true], ["light.turn_on", false, true]]);
  assert.deepEqual(r.calls[1].children, []);
  assert.equal(resultRows([{ entity_id: "automation.a" }, { entity_id: "automation.c" }], r)[0].before.calls.length, 1, "a row counts the homeassistant.* call once");
  // A nested call whose parent is not in the result is left out rather than counted.
  assert.equal(norm([], [raw[2]]).calls.length, 0);
});

test("runLanes puts each lane's label in a band of its own, clear of the run marks (smoke glitch 1)", () => {
  const one = runLanes(false, 38);
  assert.deepEqual(one.lanes.map((l) => [l.side, l.y, l.labelY]), [["before", 0, null]]);
  assert.equal(one.height, 38);
  const two = runLanes(true, 38);
  assert.deepEqual(two.lanes.map((l) => l.side), ["before", "after"]);
  // A run mark is drawn around y + 12 and reaches 9 px either way (the selection circle); a label's baseline sits above that.
  for (const lane of two.lanes) assert.ok(lane.labelY + 2 <= lane.y + 12 - 9, `the ${lane.side} label clears its marks`);
  assert.ok(two.lanes[1].y - two.lanes[1].labelY < 38, "each label sits over its own lane");
  assert.equal(two.height, 2 * (38 + two.band));
  assert.equal(two.sideAt(two.lanes[1].top - 1), "before");
  assert.equal(two.sideAt(two.lanes[1].top), "after");
  assert.equal(one.sideAt(37), "before");
});

test("memberRuns: a run's place counts among its own automation's runs (smoke glitch 2)", () => {
  const runs = norm([run(0, 0), run(1, 1000), run(0, 2000), run(1, 3000)]).runs;
  const firstOfB = runs[1];
  assert.deepEqual(memberRuns(runs, firstOfB).map((r) => r.started), [T0 + 1000, T0 + 3000], "B's first run is run 1 of 2, not 2 of 4");
  assert.deepEqual(memberRuns(runs, runs[0]).map((r) => r.index), [0, 2]);
  assert.deepEqual(memberRuns(runs, null), []);
});
