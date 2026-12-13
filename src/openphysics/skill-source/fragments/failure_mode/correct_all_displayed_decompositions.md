---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.correct_all_displayed_decompositions
display_name: "Carry a correction to every form and consumer"
---

DO NOT patch a `Step` a `Critic` found against in isolation. (Instead: carry the correction everywhere it reaches — bring every displayed form of the same result into one convention, and re-derive each later `Step` that consumes it — and re-verify what you touched.)
