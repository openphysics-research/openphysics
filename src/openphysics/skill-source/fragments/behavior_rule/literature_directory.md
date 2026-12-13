---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.literature_directory
display_name: "Per-paper assets live under literature/"
---

- Each registered paper's assets live in `literature/<folder>/` — `source/`, `paper.pdf`, `cite.bib` — where `<folder>` is the catalog's path-safe projection of the paper key, not the key itself. The literature tools resolve it; take the folder from them rather than guessing it from the key.
