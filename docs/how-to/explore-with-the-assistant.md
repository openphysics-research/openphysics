# Explore with the Assistant

Explore a research question with the *Assistant* and sketch a calculation before deciding whether to make it a target.

Skills are shown with a leading `/`: type `/openphysics-assistant` in Claude Code or OpenCode 1 (where it should be followed by a space or picked from `/skills`), `$openphysics-assistant` in Codex, and `@openphysics-assistant` in OpenCode 2.

## Talk the question through, then sketch

1. Start a fresh chat with your AI provider in the project and type `/openphysics-assistant`. Describe the physical system, what you want to establish, and where you are uncertain.
2. To try a calculation, type `/openphysics-exploratory-computation`. The *Assistant* reads relevant graph results and can consult a paper you point it to. Work through the integrals, expansions, limits, or special cases at the precision you need to choose a direction.
3. Look under `.openphysics/main_agent/explorations/` for the written sketch. It opens with *Unvetted exploratory sketch — guidance only; re-derive everything.* The graph still holds the results you started from.
4. If the route is worth pursuing, ask the *Assistant* to propose a target. The draft identifies the sketch and suggested stages. Review it on the **Dashboard** and choose **Mark ready** to activate the target. The *Calculator* can now use the sketch as guidance for a derivation that goes through review.

Under the default joint staffing, the *Assistant* and *Orchestrator* work in the same chat. When you want work to begin, give the *Orchestrator* the go-ahead there. With split staffing, start the *Orchestrator* in its own chat with `/openphysics-orchestrator`.

---

[Front page](../README.md) · **Previous:** [Glossary](../understanding/glossary.md) · **Next:** [Build the literature](build-the-literature.md)

**See also:** [The agents](../understanding/the-agents.md) · the [skills you can type](../reference/skills.md) · [Get a plan](get-a-plan.md) · [Communications](../reference/communications.md)
