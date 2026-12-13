---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.adhoc_dependencies_restricted
display_name: "Ad-hoc dependencies restricted"
applies_when:
  state.allow_adhoc_dependencies: false
---

- Use only the packages the project already provides. Do not install additional
dependencies; if a task needs one, escalate rather than adding it yourself.
