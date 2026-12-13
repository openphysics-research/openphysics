# Headless CLI

Use `openphysics` in a terminal to read your project and make the changes you would make through the extension.

## The engine

The CLI talks to a per-project engine over localhost; the `literature` commands read and write the project directly. A command that needs the engine normally attaches to the one already serving the project. If it starts a temporary engine, it shuts that engine down when the command ends. For a session of repeated commands — or to keep live `--watch` views and agent attribution running — start a long-lived engine:

```bash
openphysics daemon --project-root <dir>      # blocks; serves until stopped or idle
openphysics daemon stop --project-root <dir> # graceful shutdown; waits for the engine to exit
```

The long-lived engine also stops itself after 15 minutes idle by default; set a different bound with `--idle-timeout-seconds <n>`. A hook or a command resets the idle clock.

`daemon stop` waits until the engine has let go of the project and says so, or, after 130 seconds, that the stop was not confirmed. With `--no-wait` it returns as soon as the engine accepts the request, before the engine has finished.

Starting a foreground engine, initializing a project, or upgrading it replaces an answering engine for that project. Where the project's recorded engine is still running but does not answer, the command starts no second engine beside it: it names the recorded process and the `daemon stop` command that stops it.

To point at a project other than the current one, give `--project-root <dir>` before the command; most command groups also accept it after the subcommand. On commands that offer `--json`, put it after the subcommand for structured output. `call` already prints JSON.

## Targets

```bash
openphysics target list [--state S] [--active]
openphysics target get <target>
openphysics target create --label L [--ready] [--type essential|stretch] [--deliverable D]... [--stage S]... [--dependency ID]... [--one-off O]...
openphysics target propose --label L ...      # same fields as create, as an agent-style draft
openphysics target update <target> [--label L] [--type T] [--deliverable D]... [--stage S]... [--dependency ID]... [--one-off O]...
openphysics target transition <target> <to_status> [--reason R]
openphysics target pending-edit <target> accept|reject   # accepting restarts the review loop
openphysics target active <target> true|false
openphysics target complete <target> [--reason R]        # human-only; skips the completion review
openphysics target accept-blocked <target> <reason>      # accept a blocked result as complete
openphysics target resume <target> <reason>              # resume a blocked or completed target
openphysics target delete <target>
```

`<target>` is a target id or its label. `target active <target> true` selects a target for work, the command-line equivalent of the dashboard's **Active** checkbox.

An agent's edit to a target can wait for your accept; `target get <target> --json` shows it under `pending_edit`. `target pending-edit <target> accept` accepts the edit it reads when it runs: an edit staged again before its accept arrives is refused, and stays staged for you to read and accept.

`target create` writes a draft, like the dashboard's and the wizard's **+ Add target**. `--ready` creates the target ready to be worked instead, and needs at least one `--deliverable`: a target with nothing to produce is refused on that edge whichever way you take it.

## Settings

```bash
openphysics settings get
openphysics settings get-resolved          # effective config + cascade + provenance
openphysics settings patch <path> <value> [--scope user|project]
openphysics settings reset <path> [--scope user|project]
openphysics settings flag-repair-mode true|false
openphysics settings agent-flag-clearing true|false
openphysics settings labels-locked true|false
openphysics settings provider <name>
```

`value` for `patch` is read as JSON, falling back to a string, so `settings patch workflow.max_rounds 6` and `settings patch conventions '["SI"]'` both work. A `<path>` that names a group of settings takes a JSON object and writes each setting the object carries: `settings patch capabilities.julia '{"interpreter": "julia"}'`. The roster's models and efforts take a patch keyed by role: `settings patch staff '{"calculator": {"effort": "xhigh"}}'`. Adding a member, removing one, or changing its roles goes through `call`, as [Staffing](staffing.md#change-the-roster-from-the-command-line) shows.

**Allow agent node edits** has no dedicated subcommand; set it through the patch path, `openphysics settings patch workflow.auto_node_edits true`, as **Auto-target** and **Auto-enable project guidance** are also set. The flag-clearing verb keeps its older name, `agent-flag-clearing`, where the panel says **Allow agent flag-clearing**.

A setting's `<path>` is the dotted name `settings get-resolved` lists in its `provenance` section — for example the Settings panel's **Max critic rounds** is `workflow.max_rounds`. Read that section to find the path for any setting; the `effective` section beside it holds the resolved values, nested by group.

## Project guidance

```bash
openphysics guidance get
openphysics guidance replace --file entries.json   # save the entries of a JSON array
```

`guidance replace` saves the file's entries in the file's order. An entry that carries the `id` of an existing one changes the fields it gives and keeps the others; an entry with no `id` is added. An existing entry the file leaves out is deleted, so start from the entries you have: `guidance get --json` prints them under `entries`, and the file takes that array alone, as `openphysics guidance get --json | python3 -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["entries"], indent=2))' > entries.json` writes it.

## Graph (read)

```bash
openphysics graph show                     # the full graph
openphysics graph stats
openphysics graph node <label>             # full detail incl. private notes, provenance
openphysics graph context <label>          # cumulative upstream context
openphysics graph subgraph <label> [--direction upstream|downstream] [--depth N]
openphysics graph neighborhood <label>     # direct dependencies and dependents
openphysics graph chain <from_label> <to_label>     # shortest dependency path
openphysics graph grep-upstream <label> <query> [--fields F]
openphysics graph frontier <roots|leaves|verification|pending_closure|review_blockers>
openphysics graph prenode-queue
openphysics graph search <query> [--scope S] [--limit N]
openphysics graph blame <label>
openphysics graph reports <shadowing|assumptions>
openphysics graph clusters
```

## Graph (write)

```bash
openphysics node flag <label> --reason R
openphysics node unflag <label> [--flag-token TOKEN]
openphysics node lock <label>
openphysics node unlock <label>
openphysics node rename <label> <new_label>   # requires settings labels-locked false
openphysics node judge <label> --verdict FATAL|SERIOUS|WARNING|MINOR|NOISSUE --feedback "<text>"
                                              # pass/flag follows the review threshold
openphysics node delete <label> [--repair]    # --repair where other nodes depend on it
openphysics node annotate <label> "<content>"
openphysics node create --body '<json node spec>'
openphysics node prenode --body '<json prenode spec>'
openphysics node resolve <draft_handle> [--body '<json>']
```

Read the node with `openphysics graph node <label> --json` to find its top-level `flag_token`. Pass that token to `unflag` to clear the concern you read. If the node only inherits a flag, the refusal names the source to open. Use `--json` on a successful clear to see which descendants were released, left unflagged, and reopened for review.

## Dashboard (observability)

```bash
openphysics dashboard show [--watch] [--scope S]
openphysics dashboard readiness
openphysics dashboard changes [--limit N] [--operations OP] [--actors A] [--target-kinds K] [--watch]
openphysics dashboard attention [--watch]
openphysics dashboard sessions [--watch]
openphysics dashboard capabilities
openphysics dashboard provider-capabilities
openphysics dashboard communications [--target-id T] [--role-set R] [--kind brief|report] [--limit N]
```

`--watch` re-renders live as the engine's state changes (Ctrl-C to stop). The engine stays alive while a watch stream is open, so a short-lived one works too; start a long-lived engine if you want it to outlast the watch.

## Literature

```bash
openphysics literature list [--tier T] [--tag T] [--author A] [--year Y] [--limit N]
openphysics literature show <identifier>
openphysics literature register <identifier> --relevance R [--tier 1|2]
openphysics literature fetch <identifier> [--only source|pdf]
openphysics literature check                          # catalog consistency diagnostics
openphysics literature check-citations [--label L]    # audit cited sources on graph nodes
```

## Sharing

An origin is a folder holding an immutable history of checkpoints, each holding the project's research state and the optional material its scope includes; the workspace keeps a draft of its next checkpoint for every origin it has attached. The four operations are Push, Pull, Move Base, and Diff, and Revisit is a choice within a Pull. These commands are the command-line equivalents of the [Sharing](sharing.md) panel; the model behind them is [Sharing](../understanding/sharing.md).

```bash
openphysics share origins                                   # the attached origins
openphysics share checkpoints <origin>                      # an origin's checkpoints, with their arrival states
openphysics share checkpoint <origin> <checkpoint>
openphysics share unit <origin> <checkpoint> --family F --id ID
openphysics share draft <origin>                            # the next checkpoint: base, selected scope, pending sources
openphysics share progress <origin>                         # the operation the origin is running
openphysics share diff <left> <right>                       # each side 'workspace' or <origin>:<checkpoint>

openphysics share create --folder DIR --label L --audience personal|collaborators
openphysics share attach --folder DIR
openphysics share detach <origin>
openphysics share scope <origin> [KEY ...]                  # the next Push's scope; no keys selects the empty scope
openphysics share note <origin> <checkpoint> --collaborator-name NAME [--label L] [--message M]

openphysics share push-preview <origin> --collaborator-name NAME [--scope KEY ...] [--label L] [--message M]
openphysics share push <origin> <attempt_id>                # confirm the previewed attempt
openphysics share pull-preview <origin> <checkpoint> [--revisit] [--policy P] [--prefer-source S]
openphysics share pull <origin> <preview_id> [--choice CHOICE_ID ANSWER]... [--choices-file F] [--load-modified]
openphysics share move-base-preview <origin> <checkpoint> [--policy P] [--prefer-source S]
openphysics share move-base <origin> <preview_id> [--choice CHOICE_ID ANSWER]... [--choices-file F] [--load-modified]
openphysics share restore --folder DIR --checkpoint ID [--load-modified]
```

`<origin>` is an origin id, as `share origins` lists them. Push, Pull, and Move Base each run in two steps: a preview, then the apply that names it by id. The preview and apply commands, and `share progress`, need the same long-lived engine (*The engine*, above). Pull and Move Base keep their previews in memory. Prepare Push saves its candidate on disk. A Pull or Move Base preview lists the choices it needs answered; give the answers with `--choice` or `--choices-file`, naming a side by the 12-character checkpoint id the preview shows beside its collaborator name, and an apply with choices still open reports them instead of applying. `--policy` sets how review disagreements between the two sides are settled: `higher` (the default), `lower`, `prefer_source` with `--prefer-source` naming the preferred side, or `individual`. `--revisit` offers the checkpoint's material again, setting aside the decisions recorded for it. Make sure no agents are running while a Pull, Move Base, or restore is applied.

Scope selects the optional material a Push carries beside the research graph, which is always in scope: `preferences`, `user_notes`, `main_agent`, `restricted_literature`, `presentation`, and `bookkeeping`. A `personal` origin accepts every key and a `collaborators` origin none, so a Push to a collaborators origin carries the research material, including node Notes, targets, project guidance, and manuscripts.

`share restore` fills a fresh workspace from a **personal** origin. Its research question and conventions must be blank, with no research state or other attached origin. Where a checkpoint's database appears to have been changed outside OpenPhysics, a Pull, Move Base, or restore that would load it asks before going on; `--load-modified` answers in advance, which a script needs because the question is only put at a terminal. At a terminal, an operation command prints the stage its operation is in to stderr as it runs.

## Project setup

Bootstrap a project with `openphysics init`:

```bash
openphysics init <dir> [--provider claude_code|codex|opencode] [--payload payload.json]
```

`--provider` is the wizard's Step-1 choice (default: `claude_code`). The commands for the rest of setup:

```bash
openphysics project state                  # wizard state + the onboarded material
openphysics project commit --file step2.json
openphysics project validate --file wizard.json
```

After an OpenPhysics update, bring a project's generated files up to date:

```bash
openphysics upgrade [--harness claude_code|codex|opencode] [--backup]
```

## Any endpoint: `call`

Every engine route is reachable directly, with no per-command wrapper:

```bash
openphysics call <METHOD> <path> [--body '<json>'] [--query k=v]...
```

Examples:

```bash
openphysics call GET /targets
openphysics call POST /target/<target-id>/active --body '{"active": true}'
openphysics call POST /settings/staff --body '{"staff": [{"uid": "<uid>", "model": "opus"}]}'
```

Replace `<target-id>` with the `id` from `openphysics target get <target> --json`, and `<uid>` with the member’s id from `openphysics settings get`. Use `call` for writes and reads that have no dedicated subcommand, such as the roster's members ([Staffing](staffing.md#change-the-roster-from-the-command-line)).

## Authoring commands

The `validate`, `preview`, `scaffold`, `regenerate-schemas`, `list`, `status`, and `adapters` groups are for people changing OpenPhysics itself; see
[CONTRIBUTING.md](https://github.com/openphysics-research/openphysics/blob/main/CONTRIBUTING.md).

---

[Front page](../README.md) · **Previous:** [OpenCode](providers/opencode.md) · **Next:** [where things are](where-things-are.md)

**See also:** [Work headless](../how-to/work-headless.md) · the [quick start](../../QUICK-START.md) · [glossary](../understanding/glossary.md)
