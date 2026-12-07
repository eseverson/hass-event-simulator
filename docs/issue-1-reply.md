# Draft reply to GitHub issue #1

For the repo owner to review and post. Not posted.

---

Thanks for the detailed request, and for the kind words about the sandbox. This is in now, on the `feat/interacting-automations` branch: the panel replays an automation together with the automations it sets off, and the helpers they write run for real in the sandbox.

**How to use it.** Pick the automation that starts your chain (A in your example). A **Chain** section under the picker lists the automations downstream of it and why each is there, B because it listens to `timer.finished` of the timer A starts and C because it reads the boolean A sets. Helpers the chain writes (`timer`, `input_*`, `counter`) are simulated by Home Assistant's own code in the sandbox, so the timer's finish comes from the virtual clock. To test a change to A's timer, edit A's YAML: the panel replays before and after on the same timeline and marks the runs that were added, lost or changed in B and C. There is a README section, "Chains of automations", with the details.

**Where it differs from your proposal:**

- **The chain is found, not picked.** Instead of selecting a set by hand, you pick one automation and the tool follows what it writes into what reads it. You can drop members from the chain. This keeps you from having to know which automations talk to each other, and a hand-picked set can leave one out without telling you.
- **No per-scenario domain list.** The tool decides what is simulated: the helpers the chain writes, and the chain's automation entities. Devices (`light`, `notify`, ...) are still only recorded. Fewer settings to get wrong, and every link in the chain is something the sandbox really runs.
- **Recorded history is dropped where the sandbox recreates it, not by `user_id`.** An automation's own changes to a simulated helper are dropped; the changes a person made, other automations outside the chain made, or integrations like HomeKit made stay as inputs, with their user. Dropping by `user_id` alone would lose the changes from automations and integrations that come from outside the chain, which the sandbox cannot recreate.
- **Before and after, with an accuracy check.** An edit is shown as a comparison, and when the timeline is unedited the baseline is checked against what actually happened, so you can see whether the replay can be trusted before reading the comparison.

**Deferred.** Scripts are not followed: a call to one is recorded and a warning names it. There is no device model (a light a chain turns off is only marked stale in the comparison when it matters). Automations upstream of the one you pick are not added, and members and overrides can't be added by hand. Limits are 25 automations and 50 simulated helpers per chain.

If you try it on your real automations and the accuracy line disagrees with what you saw, I'd like to hear what differed.
