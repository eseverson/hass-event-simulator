# Chain: add automations by hand, and include upstream ones

Status: implemented 2026-12-07 (8f853c2..0a22d11). Follows the interacting-automations design (`2026-12-06-interacting-automations-design.md`) and the Chain switch (`2026-12-07-chain-toggle-and-row-groups-design.md`). Tracked in Forgejo #53. Scripts are #65, not this.

## Intent

The chain grows only downstream from the selected automation, and the user can only shrink it (Drop). The user wants the other side: add any automation by hand, and optionally take in the automations that feed the selected one, so picking C in the issue's A → timer → B → C example can still simulate A and B (and an edit to A, made through the editor's member picker, reaches C).

## Goals

1. **Add automation.** In the Chain section, a picker of every automation not in the chain. An added automation is a member with the reason "added by you" and a Remove control (instead of Drop). The automations it sets off are followed downstream like the root's, so what reacts to the helpers it writes is simulated too.
2. **Upstream checkbox.** In the Chain section (so only with Chain on): "Include automations that feed this one (N)", off by default. N is always computed, so the user sees what turning it on adds. With it on, the chain also takes in the root's ancestors: automations with a link (the same link kinds as downstream: writes a helper it reads, fires an event it listens to, a timer event, an `automation.*` call) into the root, and their ancestors in turn (transitive: one step would miss A → B → C when C is picked).
3. **Order and cap.** Root first; then the downstream members (from the root and the added ones); then upstream members fill what is left of `MAX_AUTOMATIONS` (25), nearest first. Past the cap the rest is `left_out` with the existing `chain_truncated` warning.
4. **Upstream reasons.** An upstream member shows why it is in: "feeds <alias>: writes `input_boolean.evening_presence`" (the link out of it into a member), since links into it from other members usually do not exist.
5. **Drop and edit work everywhere.** Drop works on every member but the root and stops the search through it in both directions. Every member, upstream and added ones included, is editable from the editor's member picker; the union of live and edited graphs (ruling R22) applies to both directions.
6. **Saved and remembered.** A scenario saved with Chain on stores the added automations (`chain.included`) and the checkbox (`chain.upstream: true` when on). The browser remembers the checkbox like it remembers Chain (localStorage `event_simulator.chain_upstream`); a loaded scenario's own value wins.

## Non-goals

- Ancestors of added automations (upstream applies to the root only).
- Siblings: an upstream member's other downstream automations that do not lead to the root or a seed are not added; their inputs replay as recorded.
- Scripts (#65), device model, editing helper configs.
- Any engine change: the sandbox already replays any set of up to 25 automations.

## Anti-goals

- No change with both features unused: no added automations and the checkbox off gives exactly today's chain request and response (plus the new `upstream_count`).
- The root stays `automations[0]` (the panel's `rootView`, `soloChain` and the accuracy line rely on it).

## Approaches

1. **Seeds plus a backward search in `build_chain` (chosen).** `build_chain` takes extra seeds (`include`) for the downstream search and an `upstream` flag for a backward search from the root over reversed links. One function, one ordering rule, and Drop blocks both directions for free.
2. **Panel-side union of several chain requests** (one per added automation). Rejected: several round trips, duplicated simulated-helper lists to merge, and the cap and warnings can only be applied server-side.
3. **Upstream as suggestions only** (no checkbox, each an Add button). Rejected by the user in favor of a checkbox; manual Add still covers picking single ones.

## Interface (decided)

- `event_simulator/chain` gains `include: [entity_id]` (max `MAX_EXCLUDED`, an unknown automation is `not_found`) and `upstream: bool` (default false).
- The response gains `upstream_count` (how many ancestors the checkbox would add, before the cap, `exclude` applied) and each member gains `role`: `"root" | "downstream" | "added" | "upstream"`. Upstream members' `reasons` are the links out of them into members, each `{"kind", ..., "written_by": <the upstream member>, "read_by": <the member it feeds>}`; added members get `[{"kind": "added"}]` plus any links into them.
- Store `_CHAIN` gains `included` (entity ids, max `MAX_EXCLUDED`) and `upstream` (bool).
- `include` and `exclude` naming the same automation: exclude wins.

## Left to the builder

- The exact picker control (reuse the panel's existing automation picker markup) and where the checkbox sits in the Chain section.
- Wording of the "feeds" reason and the role badges, within the panel's existing chain-row style.
- Whether `upstream_count` reuses the backward search with `cap=len(nodes)` (expected) or a cheaper pass.
