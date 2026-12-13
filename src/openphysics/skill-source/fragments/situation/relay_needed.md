---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.relay_needed
display_name: "Context the next session will need"
---

**Context the next session will need.** The reading the next session would need now lives in this conversation alone: a pivot the user has confirmed, a commitment settled or deferred for reasons said only here, a decision left waiting on the user. Or `workflow.get_status` reports the thread's composition changed and it should wind down. Or the user says they are stopping for now. Write the relay — {{skill:relay}}. Not after every exchange: a relay that would repeat the last one adds nothing. The user decides when a session ends; suggest a fresh thread only when the thread is winding down.
