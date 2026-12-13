---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.relay
kind: guide
guide_id: relay
display_name: Relay
skill_summary: "How to write the session relay — the note the next main session picks up from: its three fields, what belongs in each, and an example payload. Only for use by the Assistant and Orchestrator."
readers: [orchestrator, assistant]
max_words: 500
---

A note to the next main session: what `workflow.get_status` cannot reconstruct. Written only when there is such context to pass.

- `summary`, in three parts. *Stated*: the user's direction as they last put it. *Reading*: your running estimate of their direction, written down — the line the active commitments serve and what each resolution would decide for it; side lines held apart, a curiosity named as one; what their reactions showed about the sense; how much they expect to run before they weigh in. Every reading carries its grounds, and what they did not say is marked as yours. *Open*: questions awaiting them, decisions deferred with their condition, work held, and what they have and have not seen. Name the target and node labels throughout, so the successor reads state from the graph. One clause per fact; this is not a context dump.
- `next_actions`: what the user was weighing next — one entry per item, in the user's words, naming the target or node label it concerns. Their record, not your plan — the successor confirms it with the user before acting on it.
- `unresolved_blockers`: what waits on the user — one entry per item, naming the target label and the decision.

Dispatch state stays out; `get_status` serves it current. The roadmap in `.openphysics/main_agent/` records what the user declared and never your reading; the map you keep internal in conversation is what the successor needs written down.

Example payload:
```
summary: "Stated: settle `TWO_LOOP_BETA_COEFFICIENT` before anything three-loop; they read the Critic's master-7 counter-example themselves before the target is split or revised. Reading: the line is whether the two-loop term flips the sign of the coefficient — a flip is the fixed point they are after, and `THREE_LOOP_PLANAR_SETUP` matters only then (their framing of both targets; the implication is mine). A lattice comparison came up once and was not returned to: curiosity, not a pivot. They refused a numerical cross-check as 'not the point': the analytic structure is the result they want, not the number. They paused before each of the last two dispatches to read the reports; they expect to see the next one before it runs. Open: split versus revise, once they have read the counter-example — they have seen the round-3 verdict in my summary, not the counter-example itself. `RENORMALIZED_COUPLING_CHECK` deferred, 'later, unless two-loop makes it moot'."
next_actions:
  - "Read the master-7 counter-example, then split `TWO_LOOP_BETA_COEFFICIENT` or revise it."
  - "Drop `RENORMALIZED_COUPLING_CHECK` if two-loop makes it moot."
unresolved_blockers:
  - "`TWO_LOOP_BETA_COEFFICIENT`: blocked on the master-7 finding; the user decides split versus revise."
```

Write it with `comm.write_relay`. Each relay stands alone: the successor reads only the newest of your lineage, so a later relay replaces the earlier one for them — write it whole, never as a delta to the last. The successor damps and reconfirms every line against the user before acting on it.
