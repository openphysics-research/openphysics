---
# yaml-language-server: $schema=../../schemas/fragment-deliverable-kind.schema.json
fragment_id: deliverable_kind.calculation_directory
display_name: "Calculation directory"
---

Two directories. `record_directory` is your round's immutable audit record (e.g. code, outputs, data files) — the ancillary evidence your report cites; later rounds never overwrite it. `shared_directory` is the target's shared, latest-only directory: keep it holding the current relevant artifacts for the next round to build on (you may revise a prior round's contents there). Cite `record_directory`, not `shared_directory`.
