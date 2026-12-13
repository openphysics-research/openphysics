# Work headless

Set up a project, start work on a target, and read its results from the command line. The CLI and the extension use the same project and engine.

## Before you start

Clone OpenPhysics and set up its virtual environment using the headless section of the [quick start](../../QUICK-START.md). Start the project itself at step 1 below. The examples below assume the clone’s virtual environment is on your path. You can also use its executable by full path, `.venv/bin/openphysics` in the clone on Linux and macOS or `.venv\Scripts\openphysics.exe` on Windows. Install and sign in to your AI provider — Claude Code, Codex, or OpenCode — as on [Install OpenPhysics](../getting-started/01-install.md).

Start in the directory where you want to create the project. After step 1, run the commands inside the new project folder. To point at a project elsewhere, give `--project-root <dir>` before the command name.

## From setup to a first result

1. Create the project. This writes the integration files for your provider:

   ```bash
   openphysics init my-project --provider claude_code
   cd my-project
   ```

   `--provider` takes `claude_code` (the default), `codex`, or `opencode`.

2. Finish setup, giving the project a research question. Put the Step-2 fields in a JSON file and commit them:

   ```bash
   echo '{"research_question": "One-loop beta function of phi^4 theory"}' > step2.json
   openphysics project commit --file step2.json
   ```

   Committing ends setup and, when the Git capability is enabled, makes the folder a git repository with an initial commit.

3. Add a target for the work. The agents can work a target only once it is ready, and readying one needs at least one deliverable, so name both here:

   ```bash
   openphysics target create --label "Warm-up: verify the toolchain" \
     --deliverable "A node recording that the toolchain runs" --ready
   ```

   The new target is ready and inactive. Confirm its status with the target list.

   ```bash
   openphysics target list
   ```

4. Activate the target so the *Orchestrator* will work it:

   ```bash
   openphysics target active "Warm-up: verify the toolchain" true
   ```

   Once it is active, `openphysics dashboard show` lists it under **Active targets**; a ready but inactive target does not appear there.

5. Run your provider inside the project folder. Use `claude`, `codex`, or `opencode` to open its chat. Type `/openphysics-orchestrator` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-orchestrator` in Codex, and `@openphysics-orchestrator` in OpenCode 2 to start the *Orchestrator* on your active targets. The skills you can type are the same as in the extension; see the [skills reference](../reference/skills.md).

6. Watch the results land:

   ```bash
   openphysics dashboard show
   openphysics graph show
   ```

## What you should see

`openphysics target list` shows the target as ready, and after you activate it `openphysics dashboard show` lists it under **Active targets**. After the *Orchestrator* has worked it, `openphysics graph show` lists the results it produced, and `openphysics dashboard show` reflects the target's progress.

## If something is off

- **The agents do not start a draft target.** `openphysics target create` writes a draft, like the extension's **+ Add target**. Once the draft has a deliverable, `openphysics target transition <target> ready` makes it ready **and** active. Only the create-with-`--ready` path above needs a separate activation.
- **Several commands are slow to start.** A command that needs the engine connects to one already running or starts one for the duration of the command. To reuse an engine, run `openphysics daemon --project-root .` in a second terminal in the project folder. By default it exits after 15 minutes idle. The full list of commands is the [Headless CLI](../reference/headless-cli.md).

---

[Front page](../README.md) · **Previous:** [Write up](write-up.md) · **Next:** [Move, back up, or remove a project](move-back-up-or-remove.md)

**See also:** [Headless CLI](../reference/headless-cli.md) · [Set up your first project](../getting-started/02-first-project.md) · [Skills you can type](../reference/skills.md) · the [quick start](../../QUICK-START.md)
