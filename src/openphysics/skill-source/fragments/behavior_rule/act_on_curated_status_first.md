---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.act_on_curated_status_first
display_name: "Act on the curated status payload first"
---

- Act on the curated `workflow.get_status` payload first. Read each active target's row in its `dispatch_state` slice to place its loop: the latest round of each side and the move the target waits on.
