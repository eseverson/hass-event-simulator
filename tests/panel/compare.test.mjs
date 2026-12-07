// Comparing a chain's baseline and after replays: pairing runs, the diff, the accuracy check, stale helpers. `node --test tests/panel/`.
import assert from "node:assert/strict";
import { test } from "node:test";

import {
  accuracyCheck,
  diffReplays,
  helperDivergence,
  normalizeResult,
  pairRuns,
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
