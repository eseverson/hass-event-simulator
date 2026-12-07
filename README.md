# Event Simulator for Home Assistant

[![Release](https://img.shields.io/github/v/release/eseverson/hass-event-simulator?style=flat-square)](https://github.com/eseverson/hass-event-simulator/releases)
[![License](https://img.shields.io/github/license/eseverson/hass-event-simulator?style=flat-square)](LICENSE)
[![HACS](https://img.shields.io/badge/HACS-Default-41BDF5.svg?style=flat-square)](https://hacs.xyz)
[![Validate](https://img.shields.io/github/actions/workflow/status/eseverson/hass-event-simulator/validate.yml?branch=main&label=validate&style=flat-square)](https://github.com/eseverson/hass-event-simulator/actions/workflows/validate.yml)
[![Tests](https://img.shields.io/github/actions/workflow/status/eseverson/hass-event-simulator/test.yml?branch=main&label=tests&style=flat-square)](https://github.com/eseverson/hass-event-simulator/actions/workflows/test.yml)

Replay recorded history against one automation, in a sandbox, and see what it would have done.

> **Event Simulator is not affiliated with, endorsed, recommended, or supported by the Home Assistant project.**
>
> This custom integration is provided as-is, without any warranty. A replay is a model of what your automation does, not a guarantee: it runs Home Assistant's own trigger, condition and script code, but against recorded states, on a virtual clock, with every service call faked.

Testing an automation usually means waiting for the real event, or flipping devices by hand and reading traces afterwards. This lets you pick an automation, pull the recorded history of the entities it depends on onto a timeline, change that timeline, and replay it. For each window you get:

- whether the automation fired, and when;
- which trigger started each run;
- which condition stopped a run that did not get through, or whether the run was dropped by its `mode`;
- which service calls it would have made, with their data and target.

Nothing it does touches the live instance: the replay runs in a separate process, and its service calls are recorded, not made.

![The Event Simulator panel](docs/panel.png)

## Install

Search for **Event Simulator** in **Settings → Marketplace** on Home Assistant 2026.11 and newer, or in HACS on older versions, and install it.

If it doesn't show up yet, add this repository as a custom repository with category **Integration** (on 2026.11 and newer, custom repositories need a GitHub connection), or copy `custom_components/event_simulator/` into your config directory yourself.

Then:

1. Restart Home Assistant.
2. Settings → Devices & services → Add integration → **Event Simulator**.

The **Event Simulator** panel appears in the sidebar for admin users. It needs Home Assistant 2026.2.3 or newer and the recorder, which is where the history comes from; there is nothing else to install and no network access is needed.

## Using it

**Choose an automation.** The panel lists every automation entity. Picking one loads its config and gives a track to each entity its triggers, conditions and templates reference.

**Choose a window.** The default is the last 24 hours; presets and the start/end fields set any window up to 7 days. Each track is filled from the recorder: the state at the window start, then every recorded change inside it. Numeric entities draw as a line, everything else as state segments; `unavailable` and `unknown` are hatched, and replayed as the real states they are.

**Pan and zoom.** Every track shares one time axis. Pan with the scroll bar under the axis (drag its thumb, or click beside it to page), the horizontal wheel or Shift + wheel; zoom with the − / + / **Fit** buttons, Ctrl/⌘ + wheel, or the wheel over the axis. Dragging on the timeline itself never pans.

**Edit the timeline** for a what-if. Two drags, told apart by where they start:

- **Drag a track** (anywhere on it but a change mark) to shift that entity's whole history in time, so its changes line up differently against the other tracks'. The offset shows while you drag (`+3 min 20 s`) and stays on the track as a chip afterwards, with **Unshift** to put it back. The state in effect at the window start moves with it: shifted earlier, the last change pushed before the start becomes the initial state. Changes shifted outside the window are left out of the replay but kept, and come back when you shift the track back. Hold Shift to shift the track even when the drag starts on a mark.
- **Drag a change mark** to move just that change (it snaps, and never passes its neighbors). On a touch screen only the selected change has a handle: tap a change, then drag its handle; a swipe anywhere else on the track shifts the whole track.

Click a mark (or anywhere on a track) to edit the state and attributes in effect there, add changes, or delete them. Add a track for any other entity by its id, or remove one. Every edit, a track shift included, is marked, undoable and saved with a scenario; **Undo**, **Reset** per track and **Reset all** take you back to the recorded history.

**Button presses and other events.** A press of a button or remote is an event on Home Assistant's bus (`zha_event`, `tag_scanned`, ...), not a state, so it gets a lane of its own instead of a track. An automation with a device trigger from ZHA gets a lane per device: every recorded press of that device in the window, named as the automation editor names them ("First button" pressed, double clicked, ...), with the presses its triggers listen for drawn bold and the others dimmed. The lane leaves out what the device sends that no trigger of it is (a periodic report, say). An automation with an event trigger gets a lane per event type, with the events its `event_data` matches drawn bold. Lanes edit like tracks: drag a mark to move that press, drag the lane (or Shift + drag) to shift all of it, click a mark to change its time, its kind (a double press into a short one) or, on an event lane, its data as JSON, or delete it, and click twice on the lane to add one (on a device lane you pick which press; it copies the data of the nearest recorded press of that kind). Lane edits are undoable, reset per lane or with **Reset all**, and saved with a scenario. Device triggers replay through the integration's own trigger code, which needs what that integration knows about the device: ZHA is supported; a device trigger from another integration (Hue, deCONZ, MQTT, ...) is listed above the lanes as one that can't be replayed yet.

**Edit the automation config** in the YAML editor under the timeline to try a different trigger, condition or action. The edit only changes what the simulator runs. It is never saved to Home Assistant, and **Revert to saved automation** puts the real config back. As you type, lines that differ from the saved automation are marked in the editor (a bar beside added and changed lines, a red marker where lines were removed), and a summary under it opens a compact diff. The saved config is dumped the same way the editor shows it, and a config that parses to the saved one marks nothing, so reordered keys or added comments alone are not flagged. `!include`, `!secret` and other custom YAML tags are refused.

**Results follow your edits.** With **Auto-run** on (the default), the panel replays the window by itself whenever what it depends on changes: picking an automation, changing the window, adding or removing a track, any timeline edit (on drop for a drag), undo and reset, an automation config edit once it parses, loading a scenario. It waits for half a second of quiet first, so a burst of edits replays once, and for any history still loading; the last results stay on screen, dimmed, until the new ones arrive, and a newer replay abandons (and stops) the one in flight. After a replay of a large timeline took more than 3 seconds, it waits about that long instead. Turn Auto-run off (the choice is remembered in this browser) to replay only on **Run now**, which also re-runs on demand when nothing changed.

Runs land on a results row under the shared time axis, each with its own marker shape and color: fired, stopped by a condition, aborted inside the actions, cancelled (by a `restart` re-trigger), dropped by the automation's `mode` (the legend says which: `single`, `max_runs`, or recursive), still running after the overrun, or errored. On Home Assistant 2026.9 and newer, a trigger that looked at a change and decided not to fire (a non-numeric reading for a threshold, say) shows as **not triggered**, with the reason in the run details. The legend above the row counts each. Selecting a run shows when it started and how long it took, the trigger, each condition's result, the step that stopped it, any error, and the service calls it recorded. Warnings from the replay (an event outside the window, a call to a service your instance does not have, a run still going when the replay ended) are listed with the results.

**Suggest mode (labeling).** Switch the mode from **Replay** to **Suggest** to label history instead of replaying it. Suggest mode keeps the same timeline, tracks and window, and the window can be longer, up to 30 days, because patterns need repetition (a replay is still limited to 7 days). You don't need an automation: add the entities to learn from as tracks, or pick an automation to add the entities it references. To label a period, drag across the **Labels** row or the time axis (on a touch screen, long-press first, then drag). Then say what the period is:

- **Should fire** at its start, at its end, at both (the classic on/off pair), or **while** (conditions should hold throughout). Should-fire periods are drawn green, with a tick at each anchor.
- **Must not fire**: any fire inside it is a failure. These periods are drawn red and hatched.

The panel remembers the kind you picked last and offers it first next time. Labels also show faintly across every track. Click a period to change its kind or anchor, or to type its exact start and end. Drag its edges to resize it, or its body to move it. **Delete** removes the selected period, and **Undo** brings it back. Overlapping periods of the same kind merge into one. A should-fire period cannot overlap a must-not-fire one. **Tolerance** sets how far a fire may land from an anchor and still count: 2 minutes before to 10 minutes after by default. Labels and tolerance are saved with a scenario.

**Suggestions.** With at least one should-fire period, the panel asks for suggestions by itself after each change to the labels, tracks, window or tolerance and after loading a scenario (**Auto-suggest**, debounced like Auto-run, newest request wins; turn it off to ask only on **Suggest now**). The status line shows each stage: loading history, searching for triggers and conditions, checking the best ones in Home Assistant's sandbox. Each suggestion is a card, best first:

- a sentence saying what it does, then how it did on your labels: anchors hit (each missed anchor is a link that jumps the timeline there), fires inside must-not periods in red (also links), and fires in unlabeled time;
- **checked in HA's sandbox** when those numbers come from replaying it in Home Assistant itself, **estimated** when they come from the fast search only;
- its triggers and conditions as YAML, the full automation under **Full automation YAML**, and **Copy YAML**;
- **Open in simulator**, which switches to Replay on the same window and tracks with the suggestion loaded as the automation config (as an edit of the automation the tracks came from, if any). Its action is a placeholder `logbook.log`: replace it with yours. The labels stay on their row as an overlay.

**Filtering by kind.** Chips above the cards filter them by the kind of trigger: State, Attribute, Threshold, Any change, Rising/falling (trend), Time of day, Weekday, Sun, Calendar, Event, Entity time and Combined (OR). Each chip shows how many cards have that kind. Pick several to see the cards that have any of them, or **All** to see every card. Tick **match conditions too** to also filter on the kinds of the conditions (Sun also matches a door trigger with a sunset condition). Your pick is remembered in this browser. If a card is filtered out, the Fires row moves to the first card still shown, and the Hints row keeps only the hints of the shown cards.

**Variants.** Near-duplicates of a card (the same trigger with another threshold or `for:`, or the same helper with another gradient or window) are folded under it as **N similar variants**. Each variant lists only what differs from the card (helper options included), with thresholds and durations highlighted, and shows its own hits and fires. Pick one to see its YAML, stats and fires on the card. **Open in simulator** then opens that variant.

**Helpers.** When the labeled moments follow how fast a sensor rises or falls rather than how high it is (a shower against a humid day, an open window against the evening cooling), the suggestion triggers on a helper: a Trend binary sensor turning on ("rises by more than 10 % within 15 min") or a Derivative sensor crossing a rate. The card says **Needs a helper:** and shows the helper's options as a table, with its YAML; its entity id never takes one that exists already. The helper must be created in Home Assistant (Settings → Devices & services → Helpers) before the automation works. The sandbox sets the helper up when it checks the suggestion, so its numbers are exact. **Open in simulator** passes the helper into the replay, the helper's states show on a row of their own, and a saved scenario keeps the helper.

The selected suggestion's fires show on a **Fires** row: green on an anchor, red inside a must-not period, grey in unlabeled time, a dashed ring where an anchor was missed. A **Hints** row marks where the top suggestions fire outside your labels (circles) and where the labeled change happens again elsewhere (diamonds), larger and more solid the more alike they look. Click one for **Yes, this too** (labels a should-fire period there with your usual anchor) or **No, not here** (labels a must-not-fire period around it); either asks for suggestions again.

**Save** the setup as a named scenario to come back to it: the automation config (edited or not) and the automation it came from, the window, the tracked entities and the timeline, edits included. Scenarios are kept in `.storage/event_simulator.scenarios`, up to 100 of them. Loading one puts it back on screen as saved; it does not re-read the recorder, so a scenario still replays after the history behind it has been purged.

## Chains of automations

Real setups spread one behavior over several automations that talk through helpers: A turns on an `input_boolean` and starts a timer, B reacts when the timer finishes, C reacts to the boolean. Replaying A alone against recorded history answers the wrong question, because the recorded timer and boolean came from the old A. So the panel replays the automation you pick together with the automations it sets off.

**The Chain switch.** Chains are behind the **Chain** checkbox next to Auto-run, off by default (the panel remembers it per browser). With it off, the automation you pick replays alone, and a quiet line under the picker says when it sets off other automations or writes helpers. A scenario saved with it on turns it on when loaded; one saved with it off leaves it as it is.

**The chain.** Under the automation picker, the **Chain** section lists the automations downstream of the one you picked, each with the reason it is in ("reads `input_boolean.evening_presence`, which `automation.a` writes"). An automation is added when something the one before it writes is something it reads or listens to: a helper, an event type it has an `event` trigger on (a timer's `timer.finished` included), or an `automation.trigger`, `turn_on`, `turn_off` or `toggle` call on it. A light or switch one automation sets and another reads never links them, because nothing in the sandbox would carry that state. **Drop** replays without an automation (what it changed then replays as recorded; **Add back** undoes it), and **Edit** opens its YAML in the editor for a what-if. Automations that feed the one you picked are not added unless you ask for them (below): what they wrote replays from the recorder.

**Adding automations, and the ones upstream.** **Add automation** at the bottom of the Chain section adds any other automation by hand. It is marked **added**, its reason reads "added by you", the automations it sets off follow it into the chain like the picked one's, and **Remove** (in place of Drop) takes it out again; adding a dropped automation puts it back. The checkbox beside it, **Include automations that feed this one (N)**, also takes in the automations upstream of the one you picked: those that write a helper it reads, fire an event it listens for, run a timer it waits on, or call it, and the ones that feed those in turn. N says how many that is, so you can see what it would add before turning it on. Each upstream automation is marked **upstream** and says which member it feeds and how ("feeds Hall light: writes `input_boolean.evening_presence`"); Drop and Edit work on it as on any other, so an edit to an automation two steps up reaches the one you picked. The checkbox is off by default and remembered per browser, and a scenario saved with it on turns it on when loaded. Automations downstream come first: upstream ones fill what is left of the 25-automation cap, nearest first.

**What is simulated and what is replayed.** A helper (`input_boolean`, `input_number`, `input_select`, `input_text`, `input_datetime`, `input_button`, `counter`, `timer`) that an automation in the chain writes is simulated: it runs in the sandbox as Home Assistant's own integration, set up from the settings on its live state, and starts the window in the state the recorder had. The chain's automations are simulated too, so one's `automation.turn_off` of another takes effect. Everything else replays from the recorder as before, and calls to devices (`light.turn_on`, `notify.*`) are still only recorded. Simulated tracks are marked **simulated** and draw the sandbox's states over the recorded ones, faint beneath. Other tracks are marked **replayed**. Each chain automation also gets a track of its own enabled state, so one that was off at the window start stays off, and turning it on or off by hand replays. Even an automation that has no one downstream simulates the helpers it writes itself (a cooldown timer, an "already notified" boolean, a counter), since their recorded history came from the old config.

**Recorded history of a simulated helper.** Only changes the sandbox recreates are dropped (shown dashed): those a chain automation's run that the sandbox starts itself made with its own call, and a timer's own finish. Everything else is kept as an input and made as the dashboard call it was, with the same user: changes by a person, by automations outside the chain, by integrations that call with no user, by runs of a chain automation the sandbox does not start (a run from before the window, or one started from Home Assistant's own **Run actions** button in the automation editor), and by a chain automation's script or scene, which the sandbox only records. Recorded events the sandbox now fires itself, such as `timer.finished`, are dropped by the same rule, so B does not see the finish twice. This is how the chain tells a change the automations made from one they did not.

**Before and after.** Once you edit any automation in the chain, the panel replays twice on the same timeline: the **before**, with the automations as they are in Home Assistant, and the **after**, with your edits. Each automation gets a results row split into a before and an after lane. Runs only one side has, and runs whose outcome or service calls differ, are marked; selecting a run shows the other side's paired run next to it. A run pairs when its automation, trigger and start time (within a second) agree. Simulated helper tracks that diverge show both. With no edit, only the baseline runs.

**Accuracy line.** While the timeline is unedited, the baseline is checked against what happened: each chain automation's recorded runs against the baseline's, and each simulated helper's recorded track against its simulated one. Only recorded runs a replay starts too count: those started by the automation's own trigger, or by another such run's call. A run started from **Run actions** or by an `automation.trigger` from outside the chain is left out, and so is what it called. The line above the results reads "Baseline matches what happened: 14 of 14 runs", or says where it differs ("B fired 3× live, 2× in the replay"), with the unmatched runs under it. A mismatch means the before/after comparison rests on a baseline that does not reproduce your instance, so read it with that in mind. With an edited timeline it says the check is off, and so it does when the recorder no longer has the window (a saved scenario older than the recorder's `keep_days`).

**Stale tracks.** A device or other entity the chain's automations change, but which is not simulated, keeps the recorded history of the old behavior. When the after replay's calls to it differ from the baseline's and a chain automation reads it, its track is marked **stale**: its recorded states came from the automations you are changing, so what reads them may not match the edit. There is no device model: it is only a mark.

A saved scenario keeps the root, the dropped and added automations, the upstream checkbox and every edited config of the chain.

**Limits of chains:**

- **Scripts and scenes are not followed.** A `script.*` or `scene.*` call is recorded, not run, so a helper or automation that only a script or scene touches is not simulated. A `chain_through_script` or `chain_through_scene` warning names the script or scene and the automation calling it. What a chain automation changed through one is kept from the recorder, since the replay does not make it again.
- **Devices only get marked stale.** A `light.turn_on` still does not turn the light on.
- **Up to 25 automations and 50 simulated helpers.** Past 25, the chain is cut, upstream automations first (`chain_truncated` names what was left out); past 50 helpers, the request is refused and you drop automations to bring it under.
- **A timer running at the window start** resumes with its remaining time. One that had already run out then goes idle at the start without anything reacting, as after a restart.
- **A timer whose duration was overridden** (a `timer.start` with its own `duration`) can't show its configured duration while it is running. When the window start can't tell, the replay uses the current run's duration and a `helper_config_uncertain` warning names the timer.
- **A helper whose settings changed** since the window start (a new `max`, other `options`) is replayed with its settings now, with a `helper_config_changed` warning.
- **A templated target** (`entity_id: "{{ ... }}"`) is resolved from the helpers of that domain whose recorded changes in the window the automation made, and a `templated_target` warning names it.
- **Loops** are cut by the runs-per-instant limit and the replay's wall-clock limit.
- **Upstream stops at the automation you picked.** Added automations bring what they set off, not what feeds them, and an upstream automation's other downstream automations that lead nowhere in the chain are not added.
- **No per-scenario overrides of what is simulated**, and no editing a helper's settings in the panel.
- Suggest mode is unchanged.

## How Suggest mode searches

Suggest mode is a deterministic search: no ML models, no randomness, and every suggestion is explainable from the stats on its card. See the [Suggest design spec](docs/superpowers/specs/2026-10-05-suggestions-design.md) for details. It generates candidate triggers around the labeled anchors from state transitions, numeric thresholds, how fast a numeric sensor rises or falls (through a Trend or Derivative helper, offered only where it explains the labels better than any threshold does), time of day, sun events, calendar events and recorded bus events (a ZHA remote's `zha_event`, a `tag_scanned`, a phone's notification action: the event type plus the `event_data` keys that single out the labeled ones). When no single trigger hits every anchor, it joins up to 3 into an OR, possibly on different entities or of different kinds, each only when it hits the missed anchors more often than chance would. It then adds conditions greedily to remove unwanted fires. A fire in unlabeled time counts against a candidate only inside the labeled stretch (from the first label to the last); beyond it, it is only a hint to label. The top candidates are checked by replaying them in the sandbox so their stats are exact; one that fires thousands of times (a trigger on any change of a chatty sensor) is checked only while the replay stays short, and the rest keep the search's estimate and say so.

**Limits:**

- **No actions.** Only triggers and conditions are generated; the action is a placeholder `logbook.log` that you replace.
- **No template triggers.** Labels that follow one sensor rising above another get a note saying that needs a template trigger.
- **Trigger platforms:** `state`, `numeric_state` (also on a Trend or Derivative helper), `time` (a clock time, or the time an input_datetime or timestamp sensor holds plus an offset), `sun`, `calendar` (with an offset, optionally only for events of some names; a calendar's events are its own plus those its recorded states name) and `event` (event types the recorder stores, except Home Assistant's own bookkeeping such as `automation_triggered`, `call_service` or `*_registry_updated`; the panel shows them on an **Events** row, and up to 20,000 a window are read, the busiest types left out first).
- **Condition platforms:** `state`, `numeric_state`, `time` (after/before, weekday), `sun` (before/after).
- **Window:** up to 30 days (7 for a replay), because patterns need repetition.
- **Entities:** the same 50-track limit as a replay.

## How it works

Each replay starts a child process with the same Python interpreter Home Assistant runs on, importing the same `homeassistant` package, so triggers, conditions, templates and script steps behave as they do live, version for version. The child boots a throwaway Home Assistant in a temporary config directory with no recorder, HTTP server, frontend or network-facing integrations, sets up only the automation under test, and deletes the directory when it is done. It gets a minimal environment, so tokens and credentials in the live process's environment do not reach it. It copies the live instance's time zone, location, elevation and unit system, any Labs preview features you have turned on, and a slice of the entity, device, area, floor and label registries — the entries the automation and its tracks can see — so `area_entities()`, `device_attr()` and similar templates, and device triggers of entity-domain integrations such as `binary_sensor` and `light`, resolve as they do live.

Time in the child is virtual. Its event loop never sleeps: when nothing is ready to run it jumps straight to the next timer or timeline change, so a `for:` of an hour, a `delay`, a `time` trigger and a `sun` condition all see the time they would have seen, and a day replays in seconds. The initial states keep their recorded `last_changed`, so a `for:` early in the window counts from when the state really changed.

The replay attaches the automation at the window start, writes each timeline change at its time, and intercepts every service call at Home Assistant's service registry: the call is recorded with its time, data, target and the run that made it, answered with success, and never executed. The window is half-open, so a run triggered exactly at the end is discarded. Runs still in progress at the end (in a `delay`, a `wait_for_trigger`, a queue) get up to an hour of virtual time to finish; one still going after that is reported as unfinished. Results come from Home Assistant's own automation traces, and the full trace of each run is in the panel.

## Limitations

**Device actions have no effect.** A recorded `light.turn_on` does not turn the light on in the replay, so anything later in the run that waits on the result — a `wait_template` on that light's state, a condition on it — sees the timeline, not the call. A `script.turn_on` is recorded, not run. If the result matters, add the change it would have caused to the timeline yourself.

**Chains stop at devices and scripts.** The automation you pick replays together with the automations it sets off through helpers, timers, events and `automation.*` calls (see [Chains of automations](#chains-of-automations)). A call to anything else, a `script.turn_on` or `scene.turn_on` included, is recorded, not run.

**Only state changes, recorded events and time drive a replay.** The timeline holds state changes, and an automation with `event` triggers also gets the recorded events of the types it listens to, fired at their times (shown on a lane per event type; a tag scan is the `tag_scanned` event). A `calendar` trigger fires on the events of its calendar around the window (shown on a row of their own): the calendar's own events, plus any its recorded states name that it no longer returns; when the calendar cannot answer, the events its recorded states name stand in, which can miss an event that overlapped another. Events the recorder does not store (it skips none by default, but `recorder: exclude: event_types` can) and triggers that wait for something else — a webhook, an MQTT message — have nothing to fire on, and a `homeassistant: start` trigger does not fire because the automation is attached after the sandbox has started.

**Some trigger and condition platforms cannot run.** Custom integrations are never loaded in the sandbox, so a trigger or condition from one is refused. Device triggers replay for ZHA and for entity domains (`binary_sensor`, `light`, `sensor`, ...); a device trigger from another integration (Hue, deCONZ, MQTT, ...) is refused, as are device conditions and actions specific to an integration, because they need that integration's runtime state, not just its code. The error names each one by its place in the config. Whether custom platforms should ever be loaded is an open question.

**History is what the recorder kept.** Entities excluded from the recorder have no history to load, and nothing older than the recorder's `purge_keep_days` is available. Attributes an integration keeps out of the recorder (an input_datetime's `has_date`, a light's `supported_color_modes`, ...) are filled in from the entity's current state, so a replay sees today's value for them.

**Clock caveats.** Home Assistant reads the time through a few functions the sandbox patches. Code that calls `datetime.now()` directly — some third-party libraries do — sees real time, as do context ids, log timestamps and anything measured with `time.monotonic` in a worker thread. Work handed to Home Assistant's executor takes zero virtual time. None of this affects Home Assistant's own trigger, condition and script paths.

**Size limits:**

| Limit | Value |
| --- | --- |
| Window | 7 days (Suggest mode: 30 days) |
| Tracked entities | 50 |
| Timeline changes | 50,000 (Suggest mode reads up to 200,000) |
| One request to Home Assistant (replays and saves send the timeline packed, so a week of a sensor reporting every 15 s fits) | 4 MB |
| Registry slice sent to the sandbox | 500 entities, 250 devices (the rest is dropped with a warning) |
| Edited automation YAML | 256 KiB, 100,000 nodes |
| Overrun after the window for runs in progress | 1 hour |
| Wall-clock time for one replay | 300 seconds |
| Replays at once | 2 (more wait their turn); one per panel, a newer replay stops the one in flight |
| Saved scenarios | 100, names up to 100 characters, 500,000 timeline changes in all |

## Development

```
uv venv --python 3.13 .venv && . .venv/bin/activate
uv pip install -r tests/requirements.txt
uv pip install "home-assistant-frontend==<version from homeassistant/components/frontend/manifest.json>"
pytest
node --test tests/panel/*.test.mjs
```

```
custom_components/event_simulator/
  __init__.py       entry setup, panel registration
  history.py        automations, recorded timelines, core config and registry snapshot
  runner.py         spawns the sandbox child: timeout, kill, crash surfacing
  store.py          saved scenarios (.storage/event_simulator.scenarios)
  websocket.py      event_simulator/* commands used by the panel
  config_flow.py    single-instance config entry
  packed.py         the packed timeline format replays and saves send
  device_triggers/  live half of device-trigger replay: reads an integration's trigger data (ZHA)
  sandbox/
    __main__.py     child entry point: scenario JSON on stdin, result JSON on stdout
    engine.py       boots the throwaway Home Assistant and replays the scenario
    vclock.py       virtual-time asyncio event loop and the clock patch
    device_triggers.py  seeds the device-trigger data the live side read
    calendars.py    stub calendars for calendar triggers
    helpers.py      Trend and Derivative helpers a suggestion needs
  suggest/          the Suggest mode miner (pure Python, no Home Assistant imports)
  panel/            the sidebar panel (plain web component, no build step)
```

The scenario and result formats are in [`docs/superpowers/specs/2026-10-05-event-simulator-design.md`](docs/superpowers/specs/2026-10-05-event-simulator-design.md); the replay's timeline (boot lead, seeding, end-of-window handling) is in `sandbox/engine.py`'s module docstring and the clock patch in `sandbox/vclock.py`'s.

Engine tests run scenarios through the real child process; the panel's pure functions are tested with `node --test` without a browser.

## License

[MIT](LICENSE).
