// The panel component's own bookkeeping (#53), on the real class with a stub DOM: nothing is drawn, and the methods that draw or load are counted instead. `node --test tests/panel/`.
import assert from "node:assert/strict";
import { test } from "node:test";

// Just enough DOM for the constructor: a shadow root that finds nothing, and a registry that hands the class back.
const defined = {};
globalThis.HTMLElement = class {
  attachShadow() {
    this.shadowRoot = { getElementById: () => null, querySelector: () => null, querySelectorAll: () => [], addEventListener() {} };
    return this.shadowRoot;
  }
};
globalThis.customElements = { get: (name) => defined[name], define: (name, cls) => (defined[name] = cls) };
const panelModule = await import("../../custom_components/event_simulator/panel/event-simulator-panel.js");
const Panel = defined["event-simulator-panel"];

const CFG_A = { alias: "A", triggers: [], actions: [] };
const CFG_B = { alias: "B", triggers: [], actions: [] };

/* A panel on automation.a whose chain also holds automation.b, with B open in the config editor; what it would draw or load is counted. */
function panel() {
  const p = new Panel();
  p.counts = { renderConfig: 0, scheduleChain: 0 };
  for (const name of ["_render", "_renderSoon", "_loadCalendars", "_loadBusEvents", "_loadHistory", "_refreshDeviceLanes", "_updateConfigStatus", "_updateConfigDiff", "_updateDirty", "_syncReady"]) p[name] = () => {};
  p._renderConfig = () => p.counts.renderConfig++;
  p._scheduleChain = () => p.counts.scheduleChain++;
  p._entityId = "automation.a";
  p._automation = { config: CFG_A, referenced_entities: [] };
  p._chain = {
    automations: [
      { entity_id: "automation.a", alias: "A", config: CFG_A, edited: false, reasons: [], reads: [] },
      { entity_id: "automation.b", alias: "B", config: CFG_B, edited: false, reasons: [], reads: [] },
    ],
    simulated: [],
    driven: [],
    live_runs: {},
    warnings: [],
  };
  p._members.set("automation.b", { config: CFG_B, referenced_entities: [] });
  p._cfgFor = "automation.b";
  return p;
}

test("the harness loads the real component", () => {
  assert.equal(typeof Panel, "function");
  assert.equal(typeof panelModule.normalizeResult, "function");
});

test("reverting a member's edit takes the editor back to the selected automation (smoke glitch 4)", () => {
  const p = panel();
  p._memberEdits.set("automation.b", { config: { ...CFG_B, alias: "B edited" }, text: "" });
  p._revertConfig();
  assert.equal(p._memberEdits.has("automation.b"), false);
  assert.equal(p._cfgFor, null, "the editor is on the root again");
  assert.ok(p.counts.renderConfig > 0, "and the config card is drawn for it");
});

test("leaving Replay mode takes the editor back to the selected automation (item 20)", () => {
  const p = panel();
  p._setMode("suggest");
  assert.equal(p._mode, "suggest");
  assert.equal(p._cfgFor, null, "Suggest mode has no chain, so a member's YAML must not show as the root's");
  assert.ok(p.counts.renderConfig > 0);
});

// ---- the Chain switch (#53) ------------------------------------------------------

const CHAIN_MODE_KEY = panelModule.CHAIN_MODE_KEY;

/* The panel above with Chain on, its chain also simulating timer.hall, and a track for the selected automation's own entity plus the ones the chain added; replays are sent to `sent`. */
function chainPanel() {
  const p = panel();
  p._chainOn = true;
  p._loadHistory = async () => {};
  p._automation.referenced_entities = ["binary_sensor.door"];
  p._chain = { ...p._chain, simulated: [{ entity_id: "timer.hall", domain: "timer", config: {}, written_by: ["automation.a"] }] };
  p._tracks = ["binary_sensor.door", "timer.hall", "automation.a", "automation.b"].map((entity_id, i) => ({ entity_id, initial: { entity_id, state: "off", attributes: {} }, events: [], ...(i ? { fromChain: true } : {}) }));
  p._chainWanted = new Set(p._tracks.map((t) => t.entity_id));
  p.sent = [];
  p._hass = { connection: { subscribeMessage: (cb, message) => (p.sent.push(message), Promise.resolve(() => {})) } };
  return p;
}

const dispose = (p) => {
  p._replays.dispose();
  p._suggestScheduler.dispose();
};

test("turning Chain off replays the selected automation alone at once, and turning it on brings the members' edits and drops back (review focus 1)", () => {
  const p = chainPanel();
  const edit = { ...CFG_B, alias: "B edited" };
  p._memberEdits.set("automation.b", { config: edit, text: "" });
  p._chainExclude = ["automation.c"];
  p._setChainOn(false);
  assert.equal(p._chainOn, false);
  assert.equal(p._cfgFor, null, "the editor goes back to the selected automation");
  assert.deepEqual(p._tracks.map((t) => t.entity_id), ["binary_sensor.door"], "the member and helper tracks the chain added go");
  p._startReplay("baseline", 1, { forced: true });
  const plain = p.sent.at(-1).scenario;
  assert.deepEqual(plain.automation, CFG_A);
  assert.equal(plain.automations, undefined, "no automations scenario");
  assert.equal(plain.interacting, undefined);
  assert.equal(p._replays.edited, false, "a member's edit is not replayed while off");
  assert.equal(p._payload("x").chain, undefined, "and saving keeps no chain");
  assert.deepEqual(p._memberEdits.get("automation.b").config, edit, "the edit stays in memory");
  assert.deepEqual(p._chainExclude, ["automation.c"]);

  p._setChainOn(true);
  assert.equal(p._chain, null, "the chain is asked for again, with the edits and drops");
  assert.ok(p.counts.scheduleChain >= 2);
  // The chain is in again.
  p._chain = chainPanel()._chain;
  p._syncChainTracks();
  assert.deepEqual(p._tracks.map((t) => t.entity_id), ["binary_sensor.door", "timer.hall", "automation.a", "automation.b"], "its tracks come back");
  p._markStale();
  assert.equal(p._replays.edited, true);
  p._startReplay("after", 2, { forced: true });
  assert.deepEqual(p.sent.at(-1).scenario.automations, [CFG_A, edit], "the member's edit replays again");
  assert.deepEqual(p._payload("x").chain, { excluded: ["automation.c"], configs: { "automation.b": edit } });
  dispose(p);
});

test("toggling Chain drops the replay in flight, so its result, of the other mode, never lands (review focus 2)", () => {
  for (const on of [false, true]) {
    const p = chainPanel();
    p._chainOn = !on;
    p._replays.setReady(true);
    p._replays.runNow();
    const replay = p._inflight.baseline;
    assert.ok(replay, "a replay is in flight");
    p._setChainOn(on);
    assert.equal(replay.done, true, "it is abandoned");
    p._onReplayEvent(replay, { result: { runs: [], calls: [] } });
    assert.equal(p._result, null, "its answer does not land");
    assert.equal(p._replays.baseline.dirty, true, "and a fresh replay is due");
    dispose(p);
  }
});

test("a saved scenario turns Chain on only when it kept a chain; one without leaves the switch as it is (review focus 3)", async () => {
  const map = new Map();
  globalThis.localStorage = { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => map.set(k, String(v)) };
  try {
    const record = { scenario_id: "s1", name: "S", automation_entity_id: "automation.a", automation: CFG_A, start: "2026-01-01T00:00:00Z", end: "2026-01-02T00:00:00Z", entity_ids: [], initial_states: {}, events: [] };
    const loaded = async (rec, on) => {
      const p = panel();
      p._chainOn = on;
      p._hass = { callWS: async (msg) => (msg.type === "event_simulator/scenarios/get" ? rec : { config: CFG_A, referenced_entities: [] }) };
      p._fetchHistory = async () => new Map();
      await p._loadScenario("s1", true);
      dispose(p);
      return p;
    };
    assert.equal((await loaded(record, true))._chainOn, true, "on stays on");
    assert.equal((await loaded(record, false))._chainOn, false, "off stays off");
    assert.equal(map.has(CHAIN_MODE_KEY), false, "neither is written");
    const p = await loaded({ ...record, chain: { excluded: ["automation.c"] } }, false);
    assert.equal(p._chainOn, true, "a kept chain turns it on");
    assert.equal(map.get(CHAIN_MODE_KEY), "on", "and remembers it");
    assert.deepEqual(p._chainExclude, ["automation.c"]);
  } finally {
    delete globalThis.localStorage;
  }
});

test("the config editor's member picker lists the current members only, and picking the root takes the editor back to it (review focus 5)", () => {
  const p = chainPanel();
  p._chain.automations.push({ entity_id: "automation.c", alias: "C <dropped>", config: {}, edited: false, reasons: [], reads: [] });
  p._chainExclude = ["automation.c"];
  p._memberEdits.set("automation.b", { config: { ...CFG_B, alias: "B edited" }, text: "" });
  const els = { "cfg-pick": { hidden: true }, "cfg-member-pick": { dataset: {}, innerHTML: "", value: "", disabled: false, title: "" } };
  p.shadowRoot.getElementById = (id) => els[id] ?? null;
  const select = els["cfg-member-pick"];
  p._updateMemberPick();
  assert.equal(els["cfg-pick"].hidden, false);
  assert.equal(select.innerHTML, `<option value="automation.a">A</option><option value="automation.b" selected>B • edited</option>`, "C is dropped; B is in the editor and edited");
  assert.equal(select.value, "automation.b");
  p._editMember("automation.a", { scroll: false });
  assert.equal(p._cfgFor, null, "the root is in the editor again");
  p._updateMemberPick();
  assert.equal(select.value, "automation.a");
  // A config that does not parse locks it, as it does the chain list's Edit buttons.
  p._cfgError = "bad";
  p._updateMemberPick();
  assert.equal(select.disabled, true);
  p._editMember("automation.b", { scroll: false });
  assert.equal(p._cfgFor, null, "a pick is refused while the config does not parse");
  p._cfgError = null;
  // Hidden with Chain off, and for a chain of the root alone.
  p._chainOn = false;
  p._updateMemberPick();
  assert.equal(els["cfg-pick"].hidden, true);
  p._chainOn = true;
  p._chainExclude = ["automation.b", "automation.c"];
  p._updateMemberPick();
  assert.equal(els["cfg-pick"].hidden, true);
  dispose(p);
});

test("with Chain off an edit to the root asks for the chain again with only its config, so what the edit reads gets a track; a member's edit asks nothing (ruling R3)", async () => {
  const p = panel();
  p._loadHistory = async () => {};
  p._automation.referenced_entities = ["binary_sensor.door"];
  p._tracks = [{ entity_id: "binary_sensor.door", initial: null, events: [] }];
  const asked = [];
  p._scheduleChain = (delay = 0) => asked.push(delay);
  // A member left in the editor (from Chain on): its edit is kept, never asked about.
  p._onConfigValue({ ...CFG_B, alias: "B edited" }, true);
  assert.deepEqual(asked, [], "a member's edit schedules nothing");
  assert.equal(p._memberEdits.has("automation.b"), true);
  p._cfgFor = null;
  p._chainExclude = ["automation.c"];
  const { start, end } = p._window;
  const sent = [];
  const answer = (edited) => ({ automations: [{ entity_id: "automation.a", alias: "A", config: CFG_A, edited, reads: edited ? ["binary_sensor.window"] : ["binary_sensor.door"], reasons: [] }], simulated: [], live_runs: { "automation.a": [] } });
  p._hass = { callWS: async (msg) => (sent.push(msg), msg.type === "event_simulator/chain" ? answer(!!msg.configs) : null) };
  // Without an edit the request is the bare one: no configs, no drops.
  p._chainSeq = 1;
  await p._fetchChain(1);
  assert.deepEqual(sent, [panelModule.chainMessage("automation.a", start, end)]);
  assert.equal("exclude" in sent[0], false);
  // An edit to the root asks again once the typing pauses, with that edit alone.
  const edit = { ...CFG_A, triggers: [{ trigger: "state", entity_id: "binary_sensor.window" }] };
  p._onConfigValue(edit, true);
  assert.deepEqual(asked, [panelModule.AUTO_RUN_DELAY]);
  p._chainSeq = 2;
  await p._fetchChain(2);
  assert.deepEqual(sent.at(-1), panelModule.chainMessage("automation.a", start, end, { configs: { "automation.a": edit } }), "the root's edit only: no member edits, no drops");
  assert.equal(sent.length, 2, "and no member is loaded");
  assert.deepEqual(p._tracks.map((t) => t.entity_id), ["binary_sensor.door", "binary_sensor.window"], "what the edit reads gets a track");
  dispose(p);
});

test("turning Chain off collapses the shown chain result at once to the selected automation's one Runs row, stale until the plain replay lands (browser glitch 2)", () => {
  const p = chainPanel();
  p._memberEdits.set("automation.b", { config: { ...CFG_B, alias: "B edited" }, text: "" });
  p._markStale();
  // What the chain replays showed: A's and B's runs, before and after B's edit.
  const result = { runs: [{ index: 0, automation: 0, started: 1 }, { index: 1, automation: 1, started: 2 }], calls: [], warnings: [], helperStates: { "timer.hall": [] } };
  p._result = result;
  p._resultChain = p._chain;
  p._resultPrint = p._replayPrint("baseline");
  p._after = { result, chain: p._chain, print: p._replayPrint("after"), error: null, stale: false };
  p._selectedRun = 1;
  assert.equal(p._comparison().rows.length, 2, "a row per member, split before and after");
  p._setChainOn(false);
  const { rows, after } = p._comparison();
  assert.deepEqual(rows.map((r) => [r.entity_id, r.before.runs.length]), [["automation.a", 1]], "the root's one Runs row");
  assert.equal(after, null, "no after lane: only a member was edited");
  assert.deepEqual(Object.keys(p._result.helperStates), [], "and no simulated helper rows");
  assert.equal(p._resultStale, true, "marked stale until the plain replay lands");
  assert.equal(p._selectedRun, 0, "the selected run was B's");
  dispose(p);
});

test("the page keeps its height until every hold on it is released, so a card drawn anew cannot clamp the scroll (browser glitch 1)", () => {
  const p = panel();
  const page = { style: {}, offsetHeight: 2000 };
  p.shadowRoot.querySelector = (sel) => (sel === ".page" ? page : null);
  const first = p._holdPage();
  assert.equal(page.style.minHeight, "2000px");
  page.offsetHeight = 2400; // grew meanwhile
  const second = p._holdPage();
  assert.equal(page.style.minHeight, "2400px", "the tallest height holds");
  first();
  first();
  assert.equal(page.style.minHeight, "2400px", "still held by the other, a release counting once");
  second();
  assert.equal(page.style.minHeight, "");
  dispose(p);
});

test("picking a member in the editor's picker leaves the picker where it was on screen: no scrollIntoView, no scrolling focus, a shift scrolled back (browser glitch 1)", async () => {
  const p = panel();
  p._chainOn = true;
  let intoView = 0;
  const tops = [400, 250]; // before the card is drawn anew, and after it has rendered
  const pick = { getBoundingClientRect: () => ({ top: tops.length > 1 ? tops.shift() : tops[0] }), focus: (opts) => (pick.focused = opts) };
  p.shadowRoot.getElementById = (id) => (id === "cfg-member-pick" ? pick : id === "config" ? { scrollIntoView: () => intoView++ } : null);
  let settled;
  p._renderConfig = () => {
    p.counts.renderConfig++;
    p._cfgSettled = new Promise((resolve) => (settled = resolve));
  };
  const scrolled = [];
  globalThis.scrollBy = (x, y) => scrolled.push([x, y]);
  try {
    const done = p._pickMember("automation.a");
    assert.equal(p._cfgFor, null, "the root is in the editor");
    assert.deepEqual(pick.focused, { preventScroll: true });
    assert.deepEqual(scrolled, [], "nothing is scrolled before the card has rendered");
    settled();
    await done;
    assert.equal(intoView, 0, "the picker does not scroll the editor into view");
    assert.deepEqual(scrolled, [[0, -150]], "the picker is scrolled back to where it was");
  } finally {
    delete globalThis.scrollBy;
  }
  // From the chain list, Edit still scrolls the editor into view.
  p._editMember("automation.b");
  assert.equal(intoView, 1);
  dispose(p);
});

// ---- adding automations and the upstream checkbox (#53) --------------------------

/* chainPanel with the automation list, and a backend that answers every chain request with A and B (plus `extra`), recording them in `asked`. */
function addPanel({ upstreamCount = 2, extra = [] } = {}) {
  const p = chainPanel();
  p._cfgFor = null;
  p._automations = ["a", "b", "c", "x", "y"].map((k) => ({ entity_id: `automation.${k}`, alias: k.toUpperCase() }));
  p.asked = [];
  p._scheduleChain = () => {
    p.counts.scheduleChain++;
    p._chainSeq++;
    return p._fetchChain(p._chainSeq);
  };
  const answer = () => ({
    automations: [
      { entity_id: "automation.a", alias: "A", config: CFG_A, edited: false, reasons: [], reads: [], role: "root" },
      { entity_id: "automation.b", alias: "B", config: CFG_B, edited: false, reasons: [{ kind: "reads", entity_id: "timer.hall", written_by: "automation.a" }], reads: [], role: "downstream" },
      ...extra,
    ],
    upstream_count: upstreamCount,
    simulated: [],
    live_runs: {},
  });
  p._hass = {
    ...p._hass,
    callWS: async (msg) => (msg.type === "event_simulator/chain" ? (p.asked.push(msg), answer()) : { config: {}, referenced_entities: [] }),
  };
  p._syncChainTracks = () => {};
  p._markStale = () => {};
  return p;
}

const withStorage = async (fn) => {
  const map = new Map();
  globalThis.localStorage = { getItem: (k) => map.get(k) ?? null, setItem: (k, v) => map.set(k, String(v)) };
  try {
    return await fn(map);
  } finally {
    delete globalThis.localStorage;
  }
};

test("the chain request carries include and upstream after Add and the checkbox, and neither while both are unused", async () => {
  await withStorage(async (map) => {
    const p = addPanel();
    await p._scheduleChain();
    assert.equal("include" in p.asked.at(-1), false);
    assert.equal("upstream" in p.asked.at(-1), false);
    const select = { id: "chain-add", value: "automation.x" };
    p._onChange({ target: select });
    await Promise.resolve();
    assert.deepEqual(p.asked.at(-1).include, ["automation.x"]);
    assert.equal(select.value, "", "the picker goes back to its prompt");
    p._onChange({ target: { id: "chain-upstream", checked: true } });
    await Promise.resolve();
    assert.equal(p.asked.at(-1).upstream, true);
    assert.deepEqual(p.asked.at(-1).include, ["automation.x"]);
    assert.equal(map.get(panelModule.UPSTREAM_KEY), "on", "the checkbox is remembered");
    assert.deepEqual(p._payload("x").chain, { excluded: [], included: ["automation.x"], upstream: true });
    dispose(p);
  });
});

test("adding a dropped automation puts it back, as Add back does, without adding it by hand", async () => {
  const p = addPanel();
  p._chainExclude = ["automation.c"];
  p._addMember("automation.c");
  await Promise.resolve();
  assert.deepEqual(p._chainExclude, []);
  assert.deepEqual(p._chainInclude, []);
  assert.equal("exclude" in p.asked.at(-1), false);
  assert.equal("include" in p.asked.at(-1), false);
  dispose(p);
});

test("Remove on an added member takes it out of include and keeps its edit", async () => {
  const added = { entity_id: "automation.x", alias: "X", config: {}, edited: false, reasons: [{ kind: "added" }], reads: [], role: "added" };
  const p = addPanel({ extra: [added] });
  p._chainInclude = ["automation.x", "automation.y"];
  p._memberEdits.set("automation.x", { config: { alias: "X edited" }, text: "" });
  await p._scheduleChain();
  const html = p._chainHtml();
  assert.match(html, /data-action="chain-remove" data-entity="automation\.x"/);
  assert.doesNotMatch(html, /data-action="chain-drop" data-entity="automation\.x"/, "an added member has Remove instead of Drop");
  assert.match(html, /<span class="chip role">added<\/span>/);
  assert.match(html, /added by you/);
  p._onClick({ target: { closest: () => ({ dataset: { action: "chain-remove", entity: "automation.x" } }) } });
  await Promise.resolve();
  assert.deepEqual(p.asked.at(-1).include, ["automation.y"]);
  assert.equal(p._memberEdits.has("automation.x"), true, "its edit is kept: it may still be in the chain as a downstream or upstream member");
  dispose(p);
});

test("selecting another automation forgets the added ones but keeps the checkbox", async () => {
  const p = addPanel();
  p._chainInclude = ["automation.x"];
  p._chainUpstream = true;
  p._resetChain();
  assert.deepEqual(p._chainInclude, []);
  assert.equal(p._chainUpstream, true);
  dispose(p);
});

test("the checkbox's label counts what it would add, and it is disabled at none while off", async () => {
  const p = addPanel({ upstreamCount: 3 });
  await p._scheduleChain();
  let html = p._chainHtml();
  assert.match(html, /<label class="chain-upstream"[^>]*><input type="checkbox" id="chain-upstream" > Include automations that feed this one \(3\)<\/label>/);
  assert.match(html, /<select id="chain-add"><option value="">Add automation…<\/option><option value="automation\.c">C<\/option><option value="automation\.x">X<\/option><option value="automation\.y">Y<\/option><\/select>/);
  const none = addPanel({ upstreamCount: 0 });
  await none._scheduleChain();
  html = none._chainHtml();
  assert.match(html, /id="chain-upstream" [^>]*disabled/);
  none._chainUpstream = true;
  assert.doesNotMatch(none._chainHtml(), /id="chain-upstream" [^>]*disabled/, "on, it can always be turned off");
  dispose(p);
  dispose(none);
});

test("an upstream member shows why it feeds the chain, with a chip", async () => {
  const up = { entity_id: "automation.y", alias: "Y", config: {}, edited: false, reasons: [{ kind: "reads", entity_id: "input_boolean.p", written_by: "automation.y", read_by: "automation.a" }], reads: [], role: "upstream" };
  const p = addPanel({ extra: [up] });
  p._chainUpstream = true;
  await p._scheduleChain();
  const html = p._chainHtml();
  assert.match(html, /<span class="chip role">upstream<\/span>/);
  assert.match(html, /feeds A: writes input_boolean\.p/);
  assert.match(html, /data-action="chain-drop" data-entity="automation\.y"/, "an upstream member can be dropped");
  dispose(p);
});

test("a saved scenario's added automations and checkbox apply to the next chain request", async () => {
  await withStorage(async (map) => {
    const record = { scenario_id: "s1", name: "S", automation_entity_id: "automation.a", automation: CFG_A, start: "2026-01-01T00:00:00Z", end: "2026-01-02T00:00:00Z", entity_ids: [], initial_states: {}, events: [], chain: { excluded: [], included: ["automation.a", "automation.x"], upstream: true } };
    const p = addPanel();
    p._chainUpstream = false;
    const callWS = p._hass.callWS;
    p._hass = { ...p._hass, callWS: async (msg) => (msg.type === "event_simulator/scenarios/get" ? record : callWS(msg)) };
    p._fetchHistory = async () => new Map();
    await p._loadScenario("s1", true);
    assert.deepEqual(p._chainInclude, ["automation.x"], "never the root");
    assert.equal(p._chainUpstream, true);
    assert.equal(map.has(panelModule.UPSTREAM_KEY), false, "the scenario's value is not remembered as the browser's");
    p._automation = { config: CFG_A, referenced_entities: [] };
    p._mode = "replay";
    await p._scheduleChain();
    assert.deepEqual(p.asked.at(-1).include, ["automation.x"]);
    assert.equal(p.asked.at(-1).upstream, true);
    dispose(p);
  });
});

test("with Chain off neither control is drawn", async () => {
  const p = addPanel();
  await p._scheduleChain();
  assert.match(p._chainHtml(), /id="chain-add"/);
  p._chainOn = false;
  const html = p._chainHtml();
  assert.doesNotMatch(html, /chain-add|chain-upstream/);
  dispose(p);
});

test("an added automation that no longer exists is left out of the request, with a quiet line to remove it", async () => {
  const p = addPanel();
  p._chainInclude = ["automation.gone", "automation.x"];
  await p._scheduleChain();
  assert.deepEqual(p.asked.at(-1).include, ["automation.x"]);
  const html = p._chainHtml();
  assert.match(html, /Added automation no longer exists: <span class="mono">automation\.gone<\/span> <button class="link" data-action="chain-remove" data-entity="automation\.gone"/);
  p._onClick({ target: { closest: () => ({ dataset: { action: "chain-remove", entity: "automation.gone" } }) } });
  await Promise.resolve();
  assert.deepEqual(p._chainInclude, ["automation.x"]);
  assert.doesNotMatch(p._chainHtml(), /no longer exists/);
  dispose(p);
});

test("added automations are held back until the automation list is in, which asks for the chain again", async () => {
  const p = addPanel();
  p._automations = null;
  p._chainInclude = ["automation.x"];
  await p._scheduleChain();
  assert.equal("include" in p.asked.at(-1), false, "nothing unchecked goes out");
  assert.doesNotMatch(p._chainHtml(), /no longer exists/);
  // The list arrives (the panel's own load, with the YAML editor already there and the scenario list stubbed).
  const list = ["a", "b", "x"].map((k) => ({ entity_id: `automation.${k}`, alias: k.toUpperCase() }));
  const callWS = p._hass.callWS;
  p._hass = { ...p._hass, callWS: async (msg) => (msg.type === "event_simulator/automations" ? list : callWS(msg)) };
  p._listScenarios = () => {};
  defined["ha-yaml-editor"] = class {};
  try {
    await p._connect();
  } finally {
    delete defined["ha-yaml-editor"];
  }
  assert.deepEqual(p.asked.at(-1).include, ["automation.x"], "the chain is asked again with them");
  dispose(p);
});
