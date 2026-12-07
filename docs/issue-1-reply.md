# Draft reply to GitHub issue #1

For the repo owner to review and post. Not posted.

---

Thanks for the detailed write-up. This is now on the `feat/interacting-automations` branch.

Tick **Chain** next to Auto-run and pick an automation. The panel finds the automations it sets off through helpers, timers, events and `automation.*` calls, and replays them together. The helpers they write (`timer`, `input_*`, `counter`) run as Home Assistant's own integrations in the sandbox, so B reacts to the simulated `timer.finished`, not the recorded one. Edit any automation in the chain and you get a before/after comparison on the same timeline. With no edits, the replay is checked against what actually happened, so you know whether to trust it.

A few differences from your proposal:

- **The chain is found for you.** You can drop automations, add any automation by hand, and tick "Include automations that feed this one" to pull in upstream ones (so picking C still simulates A and B).
- **No per-scenario domain list.** Helpers the chain writes are simulated; devices are still only recorded.
- **Recorded history is dropped where the sandbox recreates it**, based on which automation run made each change, rather than on `user_id`. Changes from people, integrations, and automations outside the chain stay as inputs.

Not done yet: scripts (calls are recorded with a warning; next on the list), and the simple device model. The README's "Chains of automations" section has the details.

If you try it on your setup and the accuracy check disagrees with what you saw, I'd like to hear about it.
