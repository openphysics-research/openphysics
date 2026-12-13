---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.troubleshooting
kind: guide
guide_id: troubleshooting
display_name: Troubleshooting
skill_summary: "Use if the OpenPhysics system has hit a technical or mechanical issue and the user has asked you to troubleshoot. Contains information on source code and process layout. Do not use for physics or mathematical problem. Only for use by the Assistant and Orchestrator."
readers: [orchestrator, assistant]
max_words: 400
---

# Three processes

- The **daemon** (the extension calls it the engine in user-facing prose) is one long-lived process per project: it serves the extension, watches transcripts, reconciles targets, and runs readiness. The **MCP server** is a separate process (per agent vs per session vs global depends on your harness); it reads and writes the project database directly, in-process — a tool reply is rarely evidence about the daemon. The **extension** is the VS Code host: it starts the daemon (restarts on failed heartbeat checkin) and renders its state.
- `.openphysics/logs/openphysics.jsonl` is the shared log; each row's `process` field names which of the three wrote it.

# Before theorizing

- Check that the extension and backend versions match: `daemon_heartbeat` rows in the log carry `backend_version` and `frontend_version` (the extension's).
- `workflow.get_readiness` is the diagnostic surface: every capability, provider, and skill check with its remedy. Read it first; a failing row is usually the answer.
- Diagnose a failing capability from its `workflow.get_readiness` row and the host command that row names, not by writing settings.
- A target sitting `inflight` under its Critic's complete closing report, with Critic review on, is the completion review gate refusing — `dispatch_state` carries `completion refused: <reason>`. Unapproved open prenodes clear by a critic round recording fresh verdicts, or by the Author deleting the ones it does not stand by.
- A subagent that died without a report may still have committed its work — check `git log` on the files it touched before re-dispatching.
- Check that the dispatch you meant to make happened before reading a quiet loop as a fault.
- "since your last workflow.get_status" measures exactly that; calls to other tools do not move it.
- A surface serving older state than another points at a stale projection or a daemon still running a replaced install, not a stalled daemon. Restart it — the extension's *OpenPhysics: Restart Engine* command (UI: Settings>Diagnostics>Restart Engine), or `openphysics daemon stop` and a fresh start — and read the surface again before concluding anything.

# Reading state directly

- Read `.openphysics/` — the database, the logs, the state files — when the tools do not answer the question. Never write to them: OpenPhysics keeps assumptions about their contents that an edit silently breaks. Changes go through the tools.
- Grep the log for what no tool surfaces: `completion_refused`, `dependency_cycle_detected`, `graph_viewer_error`, `transcript_parse_failed`, `git_auto_commit_failed`.
- The backend's source is installed at `{{system:backend_install_dir}}`; read it when a message or a behaviour needs its origin.
