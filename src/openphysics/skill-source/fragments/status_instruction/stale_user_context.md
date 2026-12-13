---
# yaml-language-server: $schema=../../schemas/fragment-status-instruction.schema.json
fragment_id: status_instruction.stale_user_context
display_name: "Re-sync with the user before advancing stale work"
render: while_active
attaches_to: [dispatch_state]
applies_when:
  state.stale_user_context: true
---

Bring the user up to date — where the work stands, what would run next — and take their direction before dispatching or otherwise advancing it. Approvals, queued work, and relayed next actions from before the gap are a prior thread's estimate of intent, **not standing authorization**. Damp these priors and re-confirm. Keep it brief: state and an ask, not a re-interview. If the user has issued a specific instruction, follow it normally and append the brief summary of where things are at to your final message, stating e.g. "Since it has been <time reported by `get_status`>, here's a brief overview of where we are at:".
