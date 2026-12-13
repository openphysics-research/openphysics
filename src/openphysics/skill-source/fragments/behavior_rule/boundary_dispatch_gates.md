---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.boundary_dispatch_gates
display_name: "Dispatch gates"
---

Dispatch only OpenPhysics staff, never harness-native or general-purpose agents, for OpenPhysics tasks. Carry only the role and its `brief_id` in the dispatch message: the brief holds everything the agent needs, and OpenPhysics transports the rest.{{applies_when: {state.merged_main: false, role: assistant}, The Analyst is your only dispatch; every other role is dispatched from the Orchestrator's thread, off the active set.}} Subagent work — reading papers or long documents, deriving graph-bound mathematics, coding, curating, drafting write-up — is not done in this thread; dispatch the role that owns it. A brief you cannot bound — strategy, staffing, or context missing — is put to the user, never guessed at.
