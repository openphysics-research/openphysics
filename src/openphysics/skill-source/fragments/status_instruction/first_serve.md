---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.first_serve
display_name: "Take the user's direction before dispatching on a new session"
render: on_entry
attaches_to: [dispatch_state]
standing_label: "new session awaiting the user's direction"
applies_when:
  state.first_serve: true
  state.stale_user_context: false
---

New session: present where the work stands and what would run next, then take the user's direction before writing any brief. Queued targets and relayed next actions are a prior thread's estimate of intent, not standing authorization; an instruction in the user's message is direction — follow it.
