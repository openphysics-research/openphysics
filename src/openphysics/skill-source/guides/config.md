---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.config
kind: guide
guide_id: config
display_name: Config
skill_summary: "Project settings read/write and best practices. Only for use by the Assistant and Orchestrator."
readers: [orchestrator, assistant]
max_words: 700
---

Settings are dotted paths. `setting.get_config` reads a list of them, or `['all']` for every knob with its current value; `setting.set_config` writes a `{path: value}` batch and reports one outcome per path. Reads return effective values: a value the user set and an inherited default look the same.

Never reveal settings details to subagents through briefs. OpenPhysics will expose relevant details automatically.

# What config holds

Each entry: `setting` (default): what it controls.

- `research_question` (empty): the project's question — a complete sentence, non-empty once set.
- `conventions` (empty): a list of strings, one convention each.
- `workflow.*`:
  - `max_rounds` (`4`): Author/Critic round cap; `0` switches Critic review off.
  - Thresholds accept `FATAL`, `SERIOUS`, `WARNING`, `MINOR`, and `NOISSUE` (default `WARNING`). Critic verdicts at or above `verdict_threshold` block approval, except `NOISSUE`. Reviewer verdicts at or above `review_threshold` flag nodes.
  - `knowledge_source_strictness` (`graph-or-papers`): permitted knowledge sources, strictest to loosest — `graph-only`, `graph-or-papers`, `graph-papers-or-llm`.
  - `labels_locked` (`true`): stable-node renames refused.
  - `make_plan_if_none_present` (`true`): the Orchestrator dispatches an Analyst to plan a target whose `suggested_stages` is empty.
  - Automation switches (all `false`):
    - `flag_repair_mode`: agent edits to flagged `verified` nodes allowed; not under `full_auto`.
    - `auto_node_edits`: agent edits to any `verified` node allowed.
    - `auto_flag_clearing`: agents may clear node flags.
    - `auto_target`: agents may promote drafts, resume, accept blocked or incomplete results, complete a target, and edit without staging.
    - `auto_guidance`: agents may accept guidance lessons.
    - `full_auto`: run as autonomously as possible — every `auto_*` switch on.
- `capabilities.<id>.<knob>`: `enabled` plus the capability's own knobs — executables and commands, sandbox settings, search and citation budgets; `setting.get_config(['all'])` lists them per capability.
- `integration.*`: transcript reading, tool whitelisting, `serial_dispatch`, `allow_adhoc_dependencies`, `uv_path`.
- `staff`: the roster (below).
- `provider`, `wizard_active`: the user's; not writable here.
- `logging.*`, `digester`, `curator`, `summaries`, `search_weights`: tuning knobs; read before writing.

# Which writes apply and which stage

- A path still at its default applies at once; one this project already sets stages for the user's approval — the per-path outcome in the response says which. The automation switches, `max_rounds`, `verdict_threshold` and everything under `integration` always stage, even when the write turns one off. Report a staged path as pending, never as applied. A later batch merges into the pending edit.
- A mapping for a group (`workflow`, `capabilities.<id>`) is taken apart, each knob gated on its own. `enabled` and the search and citation budgets gate like any knob; executables, commands, and sandbox settings stage even at their default.
- `research_question` must stay non-empty; an empty value is refused.

# Staffing

Members are addressed by the key `workflow.get_staff_roster` lists beside each member's `model` and `effort` — a single-role member's key is its role id (`calculator`, `calculator-critic`). Null inherits the dispatching session's — the seeded default for every member, so a default roster fans every subagent out on the main's model.

Write staffing as a patch under the `staff` path — subagent members, `model` and `effort`:

```
{"staff": {"calculator": {"model": "claude-opus-5", "effort": "xhigh"}, "coder": {"effort": "high"}}}
```

Only the fields you name change; members you do not name are untouched; the patch always stages, and a later patch joins the pending one.

`model` is the harness's model id, or null to inherit; a string the catalog does not list reaches the harness verbatim. Ids the staffing panel offers on this provider: {{system:model_candidates}}. `effort` is the harness's effort level for the member's model, spelled as the harness spells it, or null to inherit.

Presets listed cheapest to heaviest (a new project starts on `balanced`; propose one as a `staff` patch):
{{system:staffing_presets}}

# Proposing a roster

A `staff` layout is a cost/benefit call that depends on the user's cost sensitivity: start from the nearest preset, then move roles. Consider:
  - Base model strength (e.g. `Sol` > `Terra` > `Luna` in the GPT 5.6 series) roughly controls decision-making and insight.
  - Effort level roughly controls "time on task".
  - Which roles require less base strength or effort for the user's interests (e.g. Scout)?

The final staffing decision is always the user's. After proposing a layout, explain your reasoning, be honest about the possible cost profile, and ask if the user wants a different cost profile. Always mention, e.g. "We can always shift the staffing later if the cost looks too high, or you want to put more spend in a certain area."
