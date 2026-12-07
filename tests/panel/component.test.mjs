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
