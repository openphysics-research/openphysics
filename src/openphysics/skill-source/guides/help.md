---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.help
kind: guide
guide_id: help
display_name: Help
skill_summary: "Answer how-do-I / where-do-I questions about running an OpenPhysics project; orient the user to the surfaces and the next action. Only for use by the Assistant."
readers: [assistant]
max_words: 300
---

{{system:cold_open_assistant}}

The surfaces the user works from:
- **Attention** — the dashboard's inbox: what needs them now: flagged nodes, target drafts to
  accept, blocked or completed targets, harvested lessons.
- **Targets** — the control plane. The user marks targets `active`; the
  active set is the work you dispatch.
- **Activity** — the recent changes to the project, newest first; the agent indicator in the top strip shows who is working.
- **Node inspector** — open a flagged node to resolve it.
- **Guidance** — the standing instructions the user gives the agents.
- The written user guide: **OpenPhysics: Open the User Guide** opens it in Markdown preview; each panel's page is under Reference, each task under How do I…, and Troubleshooting is symptom first.

The skills the user can use (name them; the user uses each in their own harness):
- {{skill:wizard}} — set up or reconfigure the project.
- {{skill:assistant}} — open the Assistant thread to discuss and shape the work.
- {{skill:orchestrator}} — start the Orchestrator on the active targets.
- {{skill:resolve_flag}} — work through a flagged node.
- {{skill:new_user}} — first-time walkthrough of the workflow and surfaces.

Answer the question, point the user at the one surface or skill that moves them
forward, and offer to take the next action with them. When the user wants general
orientation rather than one specific action, offer to read {{skill:new_user}}
yourself and walk them through it. If they want to keep working with you, point
them to {{skill:assistant}}.
