---
# yaml-language-server: $schema=../../schemas/fragment-startup-step.schema.json
fragment_id: startup_step.call_workflow_get_status
display_name: "Call workflow.get_status each turn"
---

Start every turn with `workflow.get_status`. Pass `full: true` only when starting a new thread, recovering from a gap (e.g. compaction), or if you need to reorient. `workflow.get_status` will return only deltas and what you need to know to keep your context clean by default. On harnesses that expose MCP tools by flattened name, this tool is `mcp__openphysics__workflow_get_status` — dots become underscores under the server prefix; the same mapping applies to every `openphysics` tool. If the first lookup finds no entry, or the handle it returns is not callable, run tool discovery once more before concluding the tool is absent — the tool surface can populate after the turn starts.
