# Settings

Every setting the Settings panel shows, and what each one changes. Open the panel from the side panel's **Settings** (under **Configure**), or run **OpenPhysics: Open Settings** from the Command Palette. It opens as a tab in the editor area.

The project's research question and conventions are on the [Project](project.md) page.

A few project settings are not in the panel; you reach them on the command line with `openphysics settings patch`: `integration.serial_dispatch` (shown instead in the Resolve Subagent Attribution panel), `integration.uv_path`, `summaries.subgraph_description_display_cap`, `summaries.context_description_display_cap`, the two Cartography settings (`capabilities.cartography.enabled` and `capabilities.cartography.suggest_when_unclustered_count_exceeds`), and the Literature search and citation budgets.

## How the panel works

A left rail lists the groups; picking one shows its settings on the right. A search box above the rail finds a setting by name across every group.

Each row shows the value in force, with a small badge saying where that value comes from: **·default** (OpenPhysics' built-in default), **·user** (your machine-wide default), or **·project** (set for this project). There is no scope switch — the badge always names the layer that is actually applied.

- Editing a row changes it **for this project**; the badge flips to **·project**.
- The **⟲** button clears a project value, so the row falls back to your user or default layer.
- A row's **expand** opens its layer stack — **default → user → project** — where you can set or clear the user-global layer as well. Your project value wins over your user value, which wins over the default.

Machine-wide defaults live in `~/.openphysics/config.json`; a project's own values live in that project's private `.openphysics/config.json`.

For settings with a layer badge, `openphysics settings get-resolved` lists the paths and the layer in force. For example, **Max critic rounds** is `workflow.max_rounds`. Use the provider switch and staffing controls below for those changes.

<!-- The defaults tables below are hand-written from DEFAULT_CONFIG (project.py) and checked by review. -->

## Staffing

Your provider, how the two main agents run, and your agent team.

| Setting | What it changes | Default |
| --- | --- | --- |
| **Provider** | Which provider this project uses: `claude_code`, `codex`, or `opencode`. | `claude_code` |
| **Agent-orchestration mode** | Whether the *Assistant* and *Orchestrator* run as two parallel threads (**Split**) or one merged thread (**Joint**). | Joint |

**Agent-orchestration mode** is the setup wizard's **Assistant / Orchestrator** choice.

Editing **Provider** here runs the same switch as **OpenPhysics: Set Provider** and `openphysics settings provider`: it runs the new provider's setup, restores or seeds its staffing, and recomposes its files. The new provider's setup first retires the OpenPhysics files and configuration entries the other providers left in the project. What it retires and what it leaves are listed in [Switch provider](../how-to/switch-provider.md).

Below these two rows is the roster: each subagent's model and effort. Covered in [Staffing](staffing.md). On Claude Code and Codex a new project's roster starts on the **Balanced** staffing preset, applied once while the roster is still untouched. A provider switch restores the roster you last used under the provider you are switching to; the first time you switch to one, it starts on that provider's default preset, or at **inherit** where it has none.

## Workflow

How the research loop runs.

| Setting | What it changes | Default |
| --- | --- | --- |
| **Max critic rounds** | How many author→*Critic* rounds a target may run before the loop stops and reports the target blocked. `0` switches *Critic* review off. | `4` |
| **Verdict threshold** | *Critic* verdicts at least this severe block a result from passing review; a `NOISSUE` verdict never blocks. | `WARNING` |
| **Review threshold** | *Reviewer* verdicts at least this severe flag the node; milder verdicts record the local review pass. | `WARNING` |
| **Knowledge-source strictness** | Which sources a *Calculator* may build on. | `graph-or-papers` |
| **Make a plan if none present** | Whether a new target starts with the make-a-plan step; each target can override it. | On |
| **Lock stable-label renames** | When on, a node's stable label cannot be renamed. | On |
| **Flag repair mode** | Agents may edit a flagged verified node while repairing it. The first substantive edit demotes it to provisional; any own flag stays, and inheritance follows the current dependencies. | Off |
| **Digester notes** | Whether the *Digester* writes notes from a paper. | On |
| **Digester emits prenodes** | Whether the *Digester* may turn a paper's mathematical content into draft results. | On |

At **Max critic rounds** `0` no *Critic* round is called for: a target completes only when it is marked completed, and the draft results of its current revision are curated without a *Critic*'s approval. A draft whose earlier verdict still applies and does not pass is not curated.

**Verdict threshold** governs the *Critic*'s loop on draft results; **Review threshold** governs the *Reviewer*'s separate pass on nodes already in the graph. Both allow `FATAL`, `SERIOUS`, `WARNING`, `MINOR`, `NOISSUE`. **Knowledge-source strictness** allows `graph-only` (graph nodes only), `graph-or-papers` (graph plus paper contents), and `graph-papers-or-llm` (graph, papers, and the model's own knowledge). **Make a plan if none present** is the default a new target's own **Make a plan if the target has none** checkbox is created with; that checkbox, on the target's card, is what governs the target from then on.

## Capabilities

The toolchains agents may use — Mathematica, Maple, LaTeX, Python, Julia, Git, and Literature — each with its own enable switch and settings. This group opens a card per capability; a **Re-scan environment** action at the top re-checks what is installed. Everything in it is covered in [Capabilities](capabilities.md).

## Integration

How OpenPhysics works with your AI provider — the actions it takes outside its own files. The setup wizard asks for the first two as consent. These are user-global by default, so setting them on the user layer applies them across projects.

| Setting | What it changes | Default |
| --- | --- | --- |
| **Read provider transcripts** | Lets OpenPhysics read your provider's session transcripts to attribute graph changes to the agent turns that made them. | On |
| **Auto-approve OpenPhysics tools** | Pre-approves OpenPhysics' tools with your provider at setup, so the agent is not prompted on every graph interaction. | On |
| **Don't ask again for new projects** | Skips the wizard's Integration consent questions on new projects; the two switches above then apply as set. | Off |
| **Allow ad-hoc dependencies** | Lets subagents install packages beyond the listed capabilities into the project venv. When off, the agent is told to use only the provided packages and ask if it needs more. | On |

## Automation

What the agents do on their own initiative.

| Setting | What it changes | Default |
| --- | --- | --- |
| **Curation: suggest when prenodes awaiting curation exceed** | Counts the draft results of completed targets that the *Curator* may promote: those a *Critic* approved and, with *Critic* review off, those of the target's current revision that carry no verdict still in force; past this many, the *Orchestrator* is prompted to run the *Curator*, which promotes them. | `10` |

### Autonomy

Four switches, each delegating a decision that is otherwise yours, and one umbrella over all four. All are off by default.

| Setting | What it delegates | Default |
| --- | --- | --- |
| **Auto-target** | Agents may ready and activate draft targets, resume a blocked or completed target, accept a blocked result or an incomplete report's remainder, mark a target completed, and edit a target without your accept. | Off |
| **Auto-enable project guidance** | Lessons the agents record take effect at once instead of waiting for your approval. | Off |
| **Allow agent node edits** | Agents may edit nodes directly, not just propose edits, even verified nodes without a flag. Each substantive edit demotes the node to provisional for review. Agents may also delete verified nodes and repair-delete nodes with dependents: a repair delete removes the dependency from each dependent and gives an own flag to each graph result that depended on it directly and lacks one. | Off |
| **Allow agent flag-clearing** | Agents may clear own flags. You can always clear a node's own flag; an inherited flag is addressed at its source. | Off |
| **Full auto** | Turns on all four switches above for as long as it is on; each keeps its own value underneath, so turning this off restores them. | Off |

What each switch means for what an agent may do is covered in [Control and autonomy](../understanding/control-and-autonomy.md).

When you turn on **Allow agent flag-clearing**, the confirmation asks *Allow agents to clear flags?* Its detail reads *Across this project, enabling agent flag clearing clears each own flag whose current concern has a passing review. Nodes may promote where their remaining flags and dependencies allow.* Choose **Enable and sweep** to go ahead. Turning on **Full auto** also prompts for the sweep when it enables flag clearing.

**Flag repair mode** sits under **Workflow** rather than here, and **Full auto** does not turn it on. It is a scope, not a delegation: it opens the flagged node a briefed agent was sent to repair, and nothing else.

## Readiness

OpenPhysics continuously checks that your project is set up and that each capability is present. The **Readiness** group lists every check under its status — **Blocking**, **Unknown**, **Warning**, **Ready**, the most severe first. Each check shows its message, its remedy where it has one, and a button for the setup action that fixes it where there is one. **Re-scan environment** at the head of the group checks again.

You also meet a check in these places:

- A capability's availability shows on its card under **Capabilities** (enabled, not detected, and so on).
- When any check is blocking — something essential is missing — the status-bar item at the bottom of the VS Code window turns into a warning reading *OpenPhysics: «check» needs attention*. Clicking it opens the **Readiness** group.
- The Dashboard's **Attention** section raises a tier-1 item for every blocking check, on every provider: *«check» needs attention*, carrying the check's own message and a **Resolve** action that opens the **Readiness** group on that check. The item appears once the engine has run its first readiness pass, a few seconds after it starts, and it clears on the next pass after you fix the cause.
- The attribution hook has its own item: when the hook is registered but has not been seen firing — on Codex, also when it is registered but not yet approved — the item carries a **Recheck** action, which reads the check again once you have approved the hooks in your provider. The **Resolve Subagent Attribution** panel opens from the *Subagent work can't be told apart* item and from the Command Palette.
- `openphysics dashboard readiness` prints the list on the command line.
- **OpenPhysics: Show Provider Status** prints the provider's capabilities to the Output channel.

The common rows checked for every project are **Project** (the project is set up), **Provider settings** (every staffed role's model and effort are ones your provider can honor, and each skill bundle's visibility request is one it supports), **Skills** (your provider's integration files are current), and one or more rows per capability: its executable, and for a computer-algebra system also its kernel, libraries, and sandbox; for Literature, each service's reachability.

Three more rows are assembled the same way for every provider. Each appears only when there is something to report:

- **Attribution hook approval** — your provider has not yet approved OpenPhysics' hooks.
- **Attribution hook firing** — the hook is registered but has not been seen firing. Once a session has run and the hook has fired, this row confirms a working hook instead.
- **MCP tool list out of date** — a capability was enabled, disabled, or changed availability since your provider's session started; restart the session to refresh its tool list.

Setup actions run from a check's button in the **Readiness** group, from **OpenPhysics: Run Provider Setup Action** — a pick list of the current provider's actions by their own names — and automatically at project setup and at a provider switch. An action that needs confirmation runs once you press **Run** in the dialog that names it and says what it does.

## Diagnostics

Operational logging for the engine, plus three actions at the top: **Refresh** re-polls the engine and refreshes open panels; **Restart engine** restarts the background engine for this project, a debugging aid; and **Stop engine** stops the background engine for this project and leaves it stopped until you start or restart it. The group also shows the engine's local address.

| Setting | What it changes | Default |
| --- | --- | --- |
| **Log profile** | The logging profile: `diagnostic` or `verbose`. | `diagnostic` |
| **Max log file (MB)** | Size a log file reaches before it rotates. | `10` |
| **Archives kept** | How many rotated log files are kept. | `5` |
| **Lock timeout (ms)** | How long a log write waits for the file lock. | `250` |
| **stderr cooldown (s)** | Minimum seconds between repeated stderr notices. | `30` |

## Advanced

Caps on the lists agents see in their tool responses. These shape what an agent reads, not your display. Each is a count; defaults are `25` for the prenode-queue and unclustered caps, `50` for the nodes-by-status page size, and `10` for the rest.

| Setting | Default |
| --- | --- |
| **Prenode-queue cap** | `25` |
| **Verification-frontier cap** | `10` |
| **Review-blockers cap** | `10` |
| **Pending-closure cap** | `10` |
| **Flagged cap** | `10` |
| **Recent-delegation-events cap** | `10` |
| **Unclustered cap** | `25` |
| **Nodes-by-status page size** | `50` |

**Nodes-by-status page size** is the number of entries per page wherever an agent reads a list a page at a time: nodes by status, the graph's topology, the target list, and a checkpoint's contents.

A *review blocker* is a provisional dependency still waiting for its review; a *pending-closure* node has passed its own review and is waiting for its dependencies. [The graph](../understanding/the-graph.md) explains the provisional and verified statuses and the *Reviewer*'s pass these rest on.

## When an agent writes a setting

An agent can change settings too, and each write lands in one of three ways:

- **Applies at once** when the setting is still at its inherited value — an agent setting a value nobody has chosen is making a first choice, so it takes effect. These show up afterwards as a single tier-4 Attention item, *An agent changed N settings*.
- **Stages for your approval** when the setting already carries a project value, yours or one an earlier agent write set. Some settings stage whatever their value: the four autonomy switches and **Full auto**, **Flag repair mode**, **Max critic rounds**, **Verdict threshold**, everything under **Integration**, a change to the **staff** list, and the capability settings that name an executable or bind a computation (a capability's binary path, routing command, operating mode, sandbox, or kernel settings) — what the agents may decide, how much review the work gets, and what runs on your machine stay yours. A proposed change appears beside the setting it would change, with its own **Accept** and **Reject**, and the group's name in the left rail shows how many are waiting in it. A proposed change to a setting the panel has no row for is listed at the top of the group it belongs to. A proposed research question or conventions appears on the [Project](project.md) page. A proposed roster change appears above the roster under **Staffing** and is accepted or rejected as one. Each proposal also appears in tier 2 of Attention. **Accept** applies the change it shows: where an agent staged it again in the meantime, the accept is refused and the new change is shown.
- **Is refused** for the provider (a switch is yours, through **Provider** under **Staffing**) and for the bootstrap completion flag (only **Finish Setup** ends setup).

A value an agent writes for a whole group of settings is taken apart, and each setting in it lands in one of these three ways on its own.

The capability settings an agent *can* apply directly are the enable switches, the literature search, citation and reachability settings, the Literature **New registrations** stance (`default_build_policy`), the Scholar switch (`scholar_enabled`), and the cartography suggestion threshold; every other capability setting stages.

---

[Front page](../README.md) · **Previous:** [Project](project.md) · **Next:** [Capabilities](capabilities.md)

**See also:** [Project](project.md) · [Capabilities](capabilities.md) · [Staffing](staffing.md) · [Project Guidance](project-guidance.md) · [Control and autonomy](../understanding/control-and-autonomy.md) · [glossary](../understanding/glossary.md)
