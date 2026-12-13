# Manual extension smoke gate

Two success-checklist items cannot be asserted from the headless
smoke runner:

- All panels open without console errors.
- Graph viewer renders the smoke-test fixture project.

This file is the procedure a human operator runs to tick those boxes.
The automated `extension-contract` smoke scenario (`tests/smoke/runner.py`)
only verifies that the daemon surfaces the extension boots against
exist; it cannot reach into the webview, observe console output, or
render the cytoscape graph.

## Prerequisites

1. `npm run compile` in `openphysics-extension/` is clean.
2. `uv run --frozen python -m tests.smoke.runner --verbose` is green.
3. VS Code is installed, with the OpenPhysics extension loaded from
   this checkout (`code --extensionDevelopmentPath openphysics-extension`).
4. A scratch workspace folder (any empty directory).

## Procedure

1. **Boot.** Open the scratch workspace in the VS Code instance launched
   with the extension dev path. From the Command Palette run
   `OpenPhysics: Initialize Project` and accept the wizard defaults
   through both steps.

2. **Open each panel.** From the Command Palette open, in order:
   - `OpenPhysics: Open Graph`
   - `OpenPhysics: Open Dashboard`
   - `OpenPhysics: Open Node Inspector`
   - `OpenPhysics: Open Session Diff`
   - `OpenPhysics: Open Staffing`
   - `OpenPhysics: Open Launch Composer`
   - `OpenPhysics: Open Project Guidance`
   - `OpenPhysics: Open Workflow Settings`
   - `OpenPhysics: Open Skill Workshop`
   - `OpenPhysics: Open Assistant Control`
   - `OpenPhysics: Open Critic Loop Progress`
   - `OpenPhysics: Open Prenode Queue Browser`
   - `OpenPhysics: Open Cluster Graph`

   Tick the checkbox below when each opens without an `Error` or
   `Uncaught` entry in **Help → Toggle Developer Tools → Console**.

   - [ ] Every panel above opened without console errors.

3. **Graph viewer fixture.** Load the smoke fixture project from
   `tests/fixtures/` (any of the sample projects with a populated graph)
   into the workspace. Open `OpenPhysics: Open Graph`. Confirm the
   cytoscape canvas renders nodes + edges (not an empty box, not a
   spinner stuck on "Loading…").

   - [ ] Graph viewer renders the smoke-fixture project.

4. **Narrow the target cards.** With targets on the board, drag the
   Dashboard panel narrow enough that a card's state and type pills no
   longer fit beside its label. The pills must wrap onto a second line
   inside the card's border — never spill across or past it. Repeat on
   the wizard's step-2 target list, which renders the same card.

   - [ ] Target-card pills wrap inside the card on Dashboard and wizard.

5. **Close + reopen each new panel.** For Dashboard, Assistant
   Control, Critic Loop Progress, Prenode Queue Browser, and Cluster
   Graph: close the panel, reopen it via the Command Palette, and
   trigger a state-changing operation (e.g. mark a target active,
   write a guidance entry). The panel must update without a manual
   refresh — this exercises the `attachSubscriptions` lifecycle.

   - [ ] Every new panel still receives SSE updates after close + reopen.

## Reporting

Save the ticked file (or paste the checkbox state into the closing
commit message) so the gate is auditable.
