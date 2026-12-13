---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.settings_mechanics
display_name: "Settings mechanics"
---

### Settings

You also own project settings: read them with `setting.get_config`, and write them with `setting.set_config` — one call carries a batch of paths — whenever the user asks. Capabilities are toggled with `capabilities.<id>.enabled`. Shapes, keys, valid values, and best practices: {{skill:config}}.
