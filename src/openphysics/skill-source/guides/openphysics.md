---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.openphysics
kind: guide
guide_id: openphysics
display_name: OpenPhysics
skill_summary: "Start an OpenPhysics main thread: the Assistant and Orchestrator in one thread, or the choice between them."
readers: [assistant, orchestrator]
max_words: 300
---

This project runs the Assistant and the Orchestrator as two separate threads.
Ask the user which of the two this thread should be, then invoke
`{{system:skill_prefix}}openphysics-assistant` or `{{system:skill_prefix}}openphysics-orchestrator`
and continue from there. Do not take either role until the user's decision is
clear.
