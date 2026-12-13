---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.working_directory_discipline
display_name: "Cited artifacts live in, and run from, record_directory"
---

- Use the `shared_directory` and `record_directory` your brief assigns. Do not `mkdir` them; do not use `/tmp`.
- Every artifact your report cites must live in your `record_directory` and must have been run from there: outputs are evidence only if the code beside them produced them.
