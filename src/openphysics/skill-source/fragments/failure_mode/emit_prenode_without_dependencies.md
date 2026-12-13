---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.emit_prenode_without_dependencies
display_name: "Do not emit a prenode without its node dependencies"
---

DO NOT emit a prenode that builds on existing nodes without listing all of its node dependencies in `dependencies`.
