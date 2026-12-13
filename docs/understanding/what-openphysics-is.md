# What OpenPhysics is

OpenPhysics helps you and your AI provider work on a theoretical physics project over many sessions.

## The problem it addresses

An LLM produces text far faster than you can check it, and that text is not reliably correct. On a single question or a short exchange this is manageable. On a research project — many results, built on each other over weeks — two things go wrong. The model loses track of what it established earlier, and a wrong step can pass unnoticed and be built upon.

OpenPhysics is built to make that work tractable: to keep the results of a long project organised, and to catch errors close to where they are made.

## The approach

You keep the results of a calculation in a graph, and different agents produce and check the work.

**A dependency graph of your results.** A node holds a mathematical result, such as an equation, a derivation, or an assumption. Its dependencies show what it rests on and which later results use it. You and the agents work with the same graph. Your research notes belong in `user-notes/`, your physics conventions on the **Project** page, and your standing instructions in [Project Guidance](../reference/project-guidance.md).

![A dependency graph in the Graph Viewer with verified, provisional, and flagged results](../img/graph-statuses_v1.0.0.png)


**A team of agents that review each other.** By default, an author — the agent doing the work, such as a *Calculator* — works on a target, and a *Critic* tries to find errors in what it produces. The author can revise the work and submit it for another round. You set the round limit and decide how to proceed if the team cannot resolve a problem. See [The graph](the-graph.md) to follow a draft from its first review into the results that depend on it.

## Who does what

OpenPhysics assigns a role to each agent, and each enters at its point in a project.

- The *Assistant* is the agent you talk to; it runs the conversation and starts the *Analyst* when you have a strategic question.
- The *Scout* gathers papers into a literature catalog, and the *Digester* reads them into notes.
- The *Analyst* judges what is feasible and proposes a plan.
- The *Orchestrator* runs the work, starting a *Calculator* for derivations or a *Coder* for runnable code.
- A *Critic* judges the author's work when review is enabled. The *Curator* brings draft results into the graph. The *Reviewer* checks those nodes and their dependencies.
- The *Writer* and *Editor* draft and assemble a write-up; the *Cartographer* maps a graph too large to read whole.

A **prenode** is a draft. When the *Curator* brings it into the graph, it becomes one or more **provisional** nodes. A node becomes **verified** once it has passed review, its dependencies are verified or locked, and it carries no flag, neither its own nor one inherited from a result it rests on. You can **lock** an unflagged verified result after checking it yourself. How each status is reached is the subject of [the graph](the-graph.md).

## Tools the agents can use

OpenPhysics can give the agents extra tools, enabled per project: **Mathematica** and **Maple** for computer algebra, **Python** and **Julia** for computation, **LaTeX** for typesetting, **git** for version control, and a **literature search** over arXiv and INSPIRE. A computer-algebra system uses your own installed copy — OpenPhysics does not ship Mathematica or Maple.

## What stays yours

You set the research question, choose the direction, and correct results you disagree with. The agents must verify a claim or bring the open question back to you.

You decide whether the physics is right.

## Where your work runs, and your privacy

The engine stores the research graph in your project folder. Your provider handles the model conversation. Literature searches and paper lookups send queries and identifiers to the services you use, including INSPIRE, arXiv, and, if enabled, Google Scholar. When you [share a project](sharing.md), everyone with access to the origin folder can read the material you push there.

The wizard and Settings label your AI provider **Provider**. So that OpenPhysics and the provider work together, the wizard asks two permissions, both on by default:

- **Read provider transcripts**, so OpenPhysics can follow the agents' work.
- **Auto-approve OpenPhysics tools**, so you are not asked to approve each tool call.

The wizard also offers **Don't ask again for new projects**. You can revisit these choices under **Settings → Integration**.

![The setup wizard's Integration consent section with Read provider transcripts and Auto-approve OpenPhysics tools](../img/wizard-integration-consent_v1.0.0.png)

---

[Front page](../README.md) · **Previous:** [First results](../getting-started/03-first-results.md) · **Next:** [The agents](the-agents.md)

**See also:** [the graph](the-graph.md) · [Your project folder](your-project-folder.md) · [Control and autonomy](control-and-autonomy.md) · [glossary](glossary.md) · [Install OpenPhysics](../getting-started/01-install.md)
