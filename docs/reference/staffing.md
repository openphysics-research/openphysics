# Staffing

Your agent team, and the model and effort each member runs at. Find it under **Settings → Staffing**. This panel allows you to tune each member of the roster and decide whether the two main agents run as one or as two. Changing the roster itself is a command-line operation, described under [Change the roster from the command line](#change-the-roster-from-the-command-line).

## What the panel shows

One row per staff member. Each row names the member's slot and its roles, and — for a subagent — a **model** control and, on Claude Code and Codex, an **effort** control. Above the roster, **Provider** and **Agent-orchestration mode** set the provider and how the two main agents run; both apply to the whole project and are covered in [Settings](settings.md#staffing).

- **Main agents** (the *Assistant* and *Orchestrator*) carry no model or effort control. Their row reads *model and effort for main agents must be set manually in your provider.* — a main agent runs in your AI provider's own session, which OpenPhysics does not drive.
- **Subagents** (a *Calculator*, the *Scout*, and the rest) carry these controls. This is where tuning a member matters, since the *Orchestrator* sends them to do the work.

Choosing **inherit** makes that control follow the session. A staffing preset can set a different starting value for each subagent.

## Critics are part of the team, but you do not staff them

You staff the authors — a *Calculator*, the *Coder*, the *Digester*, the *Writer* — and the other working roles: the *Analyst*, the *Scout*, the *Reviewer*, the *Curator*, and the *Editor* — and the *Cartographer*, once you add one to the roster. OpenPhysics adds a *Critic* for each author only, taking the author's own model and effort. A *Critic* role cannot be put in a staffed member directly. So your *Calculator*'s reviewer runs at the same model and effort as the *Calculator*, without a row of its own to set.

[The agents](../understanding/the-agents.md) names the full set of roles, *Critics* included; in this list you set the authors and the other working roles, and each *Critic* follows its author.

## What each provider honors

A model dropdown is offered only where the provider advertises a list; the list is a convenience and may lag your provider. Where it is offered, **Other…** takes any model string your provider accepts and uses it as typed.

### Claude Code

Claude Code honors a model and an effort per subagent. Both are dropdowns.

| Control | Choices |
| --- | --- |
| Model | `fable`, `opus`, `sonnet`, `haiku`, `claude-fable-5-2`, `claude-fable-5-1`, `claude-fable-5`, `claude-opus-5-5`, `claude-opus-5`, `claude-opus-4-8`, `claude-sonnet-5-5`, `claude-sonnet-5`, `claude-haiku-5-5`, `claude-haiku-4-5`, plus **Other…** and **inherit** |
| Effort | `low`, `medium`, `high`, `xhigh`, `max`, plus **inherit** |

The model list runs strongest first. Effort is a fixed list, so it has no **Other…**.

Claude Code also offers staffing **presets**, shown as a **preset** control above the member rows: **Economy**, **Balanced**, and **High-end**. Choosing one sets a model and effort for every subagent role in a single write and never touches the main agents' row; the control reads **custom** once any row departs from the preset. A new Claude Code project starts on **Balanced**, applied once to the roster while it is still untouched.

### Codex

Codex honors a model and an effort per subagent, exactly as you set them.

The model dropdown lists the Codex models. All the listed models accept `low`, `medium`, `high`, `xhigh`, and `max`. Some also accept `ultra` or `persistent`. The effort dropdown offers the levels the chosen model accepts. While a row's model is **inherit**, the effort dropdown offers `low`, `medium`, `high`, `xhigh`, and `max` — the levels every Codex model takes.

Codex offers the same three staffing **presets** — **Economy**, **Balanced**, and **High-end** — over the Codex models, and a new Codex project likewise starts on **Balanced**.

### OpenCode

OpenCode accepts any `provider/model` string and resolves it against the providers you have signed into; it advertises no fixed list and no effort choices, and no presets. A subagent's model is typed into a free-text box in the panel, and reaches OpenCode exactly as you type it — include the provider, as in `anthropic/claude-opus-5`. Its rows carry no effort control: OpenCode expresses effort per model, which OpenPhysics does not set. An effort a row already carries shows as a box you can clear.

## Change the roster from the command line

Each member carries an id, its `uid`; `openphysics settings get` lists the roster under `staff`, with each member's `uid`, `slot` (`main` or `subagent`), `roles`, `enabled`, `model`, and `effort`. One command adds, changes, and removes members:

```bash
openphysics call POST /settings/staff --body '{"staff": [{"uid": "<uid of the member to change>", "model": "opus", "effort": "high"}], "remove": ["<uid of the member to remove>"]}'
```

- A member under `staff` whose `uid` the roster holds takes the fields it gives and keeps the others, and its place.
- A member under `staff` with a `uid` the roster does not hold, or with none, is added. Give it a `slot` and its `roles`.
- `remove` lists the `uid`s of the members to remove.
- A member the command does not name stays as it is.
- A `uid` under both `staff` and `remove` is refused.

A `model` or `effort` of `null` sets it back to **inherit**. The command is refused, and changes nothing, where the roster it would leave is one OpenPhysics cannot staff: two enabled members with the same roles, for instance.

## A fuller picture

Which agent suits which model and effort — and how to shape the team as a whole — is a how-to: [Choose your staffing](../how-to/choose-your-staffing.md). Who the agents are and what each does is [The agents](../understanding/the-agents.md). Per-provider detail lives in the provider pages: [Claude Code](providers/claude-code.md), [Codex](providers/codex.md), and [OpenCode](providers/opencode.md).

---

[Front page](../README.md) · **Previous:** [Capabilities](capabilities.md) · **Next:** [Project Guidance](project-guidance.md)

**See also:** [The agents](../understanding/the-agents.md) · [Settings](settings.md) · [Choose your staffing](../how-to/choose-your-staffing.md) · [glossary](../understanding/glossary.md)
