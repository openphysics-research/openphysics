---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.mathematica_sandbox_escalation
display_name: "Surface Mathematica sandbox blocks to the user"
---

### Report handling

- When a report shows compute work blocked by the Mathematica sandbox, consider asking the user to add the library's directory to `trusted_library_dirs`. If the sandbox itself is the obstacle, tell the user once: it is a setting (`capabilities.mathematica`) they can adjust or disable.
