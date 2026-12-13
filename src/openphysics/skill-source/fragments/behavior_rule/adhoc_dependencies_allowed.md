---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.adhoc_dependencies_allowed
display_name: "Ad-hoc dependencies allowed"
applies_when:
  state.allow_adhoc_dependencies: true
---

- You may add packages beyond the listed capabilities when a task needs them. Python:
`uv pip install <pkg>` into the project venv (`uv run --with <pkg>` for a one-off),
recording the pin in `requirements.txt`. Julia: `Pkg.add` under `--project=<project>`,
which records the addition itself. Leave the record so the environment reconstructs.
