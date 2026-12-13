---
# yaml-language-server: $schema=../../schemas/fragment-tool-group.schema.json
fragment_id: tool_group.sharing_read
display_name: "Sharing history read"
tool_ids:
  - share.list_origins
  - share.list_checkpoints
  - share.get_checkpoint
  - share.list_contents
  - share.inspect
  - share.diff
---

Read the sharing history: the attached origins, their checkpoints, one checkpoint, what it holds or one of its units, and a Diff of two snapshots. Read-only: Push, Pull, Move Base and restore are the user's. Read {{skill:sharing}} before the first call: it says what each arrival state means and how to advise from what you read.
