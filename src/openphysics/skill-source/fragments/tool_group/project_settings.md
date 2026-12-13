---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.project_settings
display_name: "Project settings (read + write)"
tool_ids:
  - setting.get_config
  - setting.set_config
---

Read and write project settings — the research question and conventions, workflow knobs, capability toggles, and staffing; a staffing patch always lands pending the user's approval. Shapes, keys, and valid values: {{skill:config}}. Provider is the user's, set from the Settings panel.
