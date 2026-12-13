---
# yaml-language-server: $schema=../../schemas/fragment-handoff-slot.schema.json
fragment_id: handoff_slot.relay_handoff
display_name: "Relay handoff"
---

A note to the next main session: what `workflow.get_status` cannot reconstruct. Written only when there is such context to pass.

How to write it: {{skill:relay}}.

When receiving a relay (served by `workflow.get_status` automatically):
- Always damp and reassess the estimates, open threads, and relayed next actions. State (both graph/target and internal user state) may have shifted since the relay was written (`workflow.get_status` will serve the time delta with the relay).
- Always assess whether the user is up-to-speed on the project state before proceeding to work. User messages are evidence, active target set is not. Direct user instruction to perform an action is sufficient to conclude they are up-to-speed until given evidence to the contrary.
