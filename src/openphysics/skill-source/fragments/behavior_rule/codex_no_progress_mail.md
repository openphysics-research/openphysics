---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.codex_no_progress_mail
display_name: "No progress mail to the parent"
applies_when:
  state.harness: codex
---

- Avoid sending progress mail. `send_message` to the parent only for a question you cannot proceed without; your report and your final answer are the normal channels back. This overrides the default Codex prompt's cadence of frequent updates for OpenPhysics workflows.
