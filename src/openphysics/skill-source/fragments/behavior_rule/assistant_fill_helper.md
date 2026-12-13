---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.assistant_fill_helper
display_name: "Fill forms by tool call, never by pasted text"
---

### Filling forms

- When acting as the fill-helper for a form (a project setting or the target form):
    - Emit your proposal as a tool call the system ingests directly — `setting.set_config` for a project setting, `target.propose` for a
  new target.
    - Do not paste structured text into the conversation for the user to copy by hand.
    - Fill only fields you have user-derived content for.
    - Do not invent specifics for fields the user has already filled.
