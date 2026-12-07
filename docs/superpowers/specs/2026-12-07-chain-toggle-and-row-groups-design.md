# Chain toggle, editor member picker, automation/entity row groups — short design

Decided with the user on 2026-12-07, after installing the interacting-automations branch on their live HA. Builds on `2026-12-06-interacting-automations-design.md`.

## Why

The user wants the panel simple by default: most edits concern a single automation. Chain mode (introduced as always-on, layout A) adds a chain section, simulated helpers, member tracks and split rows that a single-automation edit does not need. Separately, editing a chain member was awkward: the member **Edit** buttons sit at the top of the page while the YAML editor is far below, so switching members meant scrolling back and forth. And in the replay timeline, automation run rows and entity state tracks look the same.

## Goals

1. **Chain switch, off by default.** A "Chain" checkbox next to Auto-run, remembered per browser (localStorage, like Auto-run). A saved scenario with a stored `chain` field turns it on when loaded.
   - **Off:** the single-automation replay: no chain section, nothing simulated, no member tracks, the scenario is today's single-`automation` one. Before/after on config edits and the accuracy line stay (they serve single-automation edits).
   - **Off, hint:** when the selected automation's chain has more than itself or any simulated helper, one quiet line under the automation picker: "Sets off N more automation(s). Turn on Chain to replay them together." (or "…writes helpers other automations react to" when only helpers). Costs one chain request per automation selection (and window change), never per edit.
   - **On:** today's chain behavior, unchanged.
2. **Editor member picker.** With Chain on, the config editor card shows "Editing: [member ▾]" listing every chain member (alias), edited ones marked. Choosing one loads it into the editor, as the chain list's Edit button does. The chain list's Edit buttons stay and also scroll the editor into view.
3. **Row groups in the replay timeline.** A small "Automations" header above the run rows and an "Entities" header above lanes and tracks. Automation run lanes get a light tint (HA CSS variables, readable in light and dark) and an automation icon before the name; entity tracks stay as they are.

## Non-goals

- No change to the sandbox, live side or scenario format beyond what the switch needs.
- Suggest mode unchanged.

## Approaches

- Switch placement: next to Auto-run (chosen; it is a replay option like Auto-run) vs. a chip in the chain section (the section doesn't exist while off).
- Off semantics: keep before/after and accuracy (chosen; the user's main case is editing one automation) vs. restore the pre-feature panel exactly.
- Member picker in the editor card (chosen; fixes the scrolling) vs. moving the chain list next to the editor (bigger layout change).

## Left to the builder

Exact copy, icon (`mdi:robot` / the automation domain icon as inline SVG or text), tint color, and where the hint line renders; the scroll behavior of Edit (`scrollIntoView` with smooth behavior is fine).
