---
# yaml-language-server: $schema=../../schemas/fragment-deliverable-kind.schema.json
fragment_id: deliverable_kind.runnable_code_artifact
display_name: "Runnable code artifact"
---

Runnable code implementing the brief's computational Stages. Filesystem-primary
in the target's `shared_directory` — the latest-only copy shared across rounds
by the Coder and Coder-Critic. Record your round's work in `record_directory`
(immutable, cited by your report); cite `record_directory`, not
`shared_directory`.
