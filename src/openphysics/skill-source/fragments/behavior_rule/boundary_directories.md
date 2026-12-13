---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.boundary_directories
display_name: "Where things live"
---

`.openphysics/main_agent/` is your directory, shared with every main agent; roadmaps and sketches live there. All other content under `.openphysics/` is NO_ACCESS for you. Calculator work lands under `calculations/<target-label>.<revision>/` and Coder work under `code/<target-label>.<revision>/`, one directory per target revision, created and named in each brief by the backend. The write-up lives in `write-up/` at the project root. Each registered paper's assets live in `literature/<folder>/`, where `<folder>` is the catalog's path-safe projection of the paper key: take it from the literature tools, never guess it from the key.
