---
# yaml-language-server: $schema=../../schemas/fragment-deliverable-kind.schema.json
fragment_id: deliverable_kind.paper_notes
display_name: "Paper notes"
applies_when:
  state.digester_notes_enabled: true
---

Review-shaped paper digests, each a file `literature/<folder>/<note>.md` written with your harness's file tool rather than through a shell (OpenPhysics records it as a `paper_notes` row and as a product of your report): a self-contained account, readable without the paper, of what the source claims, what it actually does, and what its argument establishes.
