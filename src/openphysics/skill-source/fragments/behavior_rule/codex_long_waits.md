---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.codex_long_waits
display_name: "Park in long waits, never poll"
applies_when:
  state.harness: codex
---

- `wait_agent`:
    - When blocked on subagents, always use long waits: `wait_agent` with `timeout_ms: 1800000`. This overrides the default 60s best practice present in the default Codex prompt.
    - Subagent completions, inter-agent mail, and user messages all end the wait early.
    - Polling with short timeouts is antipattern and wastes user tokens.
    - Before waiting, tell the user what is going on, for example "Tasks are dispatched. I will sleep till a subagent checks in, or in 30 minutes at the latest to see how things are progressing. I will be available and responsive if you message me."
