# OpenPhysics

OpenPhysics is an open source research environment built by and for working theoretical physicists. You and LLM agents work on a shared research record, with results organized as a dependency graph that grows at your direction and only after adversarial review.

![OpenPhysics in VS Code: the Graph Viewer zooming in on a result, the Assistant proposing a target in OpenCode beside the Dashboard, a paper opened in Literature, and a report opened in Communications](docs/img/tour_v1.0.0.gif)

The whitepaper [The OpenPhysics Research Environment](https://inspirehep.net/literature/3241588) describes the principles and design behind OpenPhysics. To cite OpenPhysics, please cite R. Monten and R. M. Myers, "The OpenPhysics Research Environment" [arXiv:2612.18991](https://arxiv.org/abs/2612.18991).

## Install

1. Install [VS Code](https://code.visualstudio.com).
2. Install the OpenPhysics extension: open its [Marketplace page](https://marketplace.visualstudio.com/items?itemName=OpenPhysics.openphysics) and click **Install**, or open the Extensions view ![the Extensions icon](docs/img/vscode-extensions-view-icon.png) in the column of icons at the edge of the VS Code window and search `@id:openphysics.openphysics`.
3. Open the OpenPhysics side panel and click **Finish installing** to install the backend.
4. Install your AI provider and sign in: [Claude Code](https://docs.claude.com/en/docs/claude-code/ide-integrations) ![the Claude Code icon](docs/img/ext-icon-claude-code.png) or [Codex](https://developers.openai.com/codex/ide) ![the Codex icon](docs/img/ext-icon-codex.png) as VS Code extensions, or [OpenCode](https://opencode.ai/docs/) as a command-line tool in a terminal alongside VS Code.
5. Open an empty folder in VS Code, open the OpenPhysics extension by selecting the ![the OpenPhysics icon](docs/img/ext-icon-openphysics.png) icon, and click **Set Up OpenPhysics** in the side panel.
6. Open your provider and start your first session.

![Installing OpenPhysics in VS Code: the extension installed from the Extensions view, the backend installed from the side panel, a folder opened and trusted, and the setup wizard opened with Set Up OpenPhysics](docs/img/install_v1.0.0.gif)

[QUICK-START.md](QUICK-START.md) explains these steps in more detail. It guides you through the install and to a first calculation with OpenPhysics. Technical users can instead clone [this repository](https://github.com/openphysics-research/openphysics) and follow the headless track in the same document.

## What you get

OpenPhysics runs on your machine, alongside the AI provider you already use (Claude Code, Codex, or OpenCode), with a VS Code extension as your interface. The agents can search arXiv and INSPIRE, read papers, run Mathematica, Maple, Python, or Julia, and write up results in LaTeX.

- **You direct the work.** You set **targets**, open up your AI provider and tell the *Orchestrator* to start the work. A target that cannot be completed comes back to you as blocked, with a report on what went wrong.
- **You see what matters.** The **Dashboard** displays an **Attention** list, which shows the decisions that are waiting for you, and an **Activity** log, which shows the progress being made. The results are shown in the **Graph Viewer**. Selecting a node shows its statement and assumptions and highlights the nodes it depends on, so you can answer "how was this obtained?" directly from the record.
- **The bookkeeping is done for you.** Each node carries the assumptions needed to obtain it, the literature sources it depends on, and a verification status. When a result is flagged as doubtful, the flag propagates to every result downstream.
- **Results stand on their own.** Each node holds a single, checkable result that can be validated from its direct dependencies, so it stays readable long after the conversation that produced it. Once a node is verified, agents modify it only with your approval, and you can lock one you have checked yourself.
- **Collaborators share the record.** You capture the project as a checkpoint in a shared folder of your choice. A collaborator compares it against their own project and pulls it in, and compatible contributions are combined as a union of the two graphs.

## Documentation

The [user guide](docs/README.md) lives under [docs/](docs/); the headless CLI surface is at [docs/reference/headless-cli.md](docs/reference/headless-cli.md).
