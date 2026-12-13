---
# yaml-language-server: $schema=../../schemas/fragment-startup-step.schema.json
fragment_id: startup_step.call_comm_get_brief
display_name: "Call comm.get_brief"
---

Call `comm.get_brief(brief_id)` before any other action. On harnesses that expose MCP tools by flattened name, this tool is `mcp__openphysics__comm_get_brief` — dots become underscores under the server prefix; the same mapping applies to every `openphysics` tool. If the first lookup finds no entry, or the handle it returns is not callable, run tool discovery once more before concluding the tool is absent — the tool surface can populate after the turn starts.
