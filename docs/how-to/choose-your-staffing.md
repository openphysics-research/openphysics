# Choose your staffing

Choose the model and effort your AI provider uses for each member of the project team.

## Choose a preset

1. Open **Settings** in the side panel and choose **Staffing**.
2. On Claude Code or Codex, open **preset**. **Economy**, **Balanced**, and **High-end** assign models and effort levels across the subagents. A new project with the standard roster starts on **Balanced**. OpenCode uses individual model choices.
3. Use a preset as a starting point. For example, on **Balanced** the *Calculator* runs on Opus at `xhigh` in Claude Code and Astra at `high` in Codex. Changing a member by hand makes the preset read **custom** if the assignments no longer match any preset.

## Tune a member

In the **subagent** row for the role you want, choose **model** and, where offered, **effort**. **inherit** leaves that choice to the provider. The main agents' row, for the *Assistant* and *Orchestrator*, has no model or effort control: set those in your provider’s session. When *Critic* review is enabled, a *Critic* takes its author’s model and effort, so tuning the *Calculator* also tunes the *Calculator-Critic*.

| Provider | What to set |
| --- | --- |
| Claude Code | Choose a listed model, or select **Other…** to type an ID. The effort choices are `low`, `medium`, `high`, `xhigh`, and `max`. The effect depends on the model. |
| Codex | Choose a model and one of its listed effort levels. With an inherited model, the menu offers the levels common to the listed models, from `low` through `max`. Some models also offer `ultra`. |
| OpenCode | Type the model as `provider/model`, for example `anthropic/claude-opus-5`. OpenPhysics passes that string to OpenCode. Leave the field empty to inherit. |

Staffing changes take effect on the next agent turn. If a model cannot be used, read the message next to its control. For the full roster and provider-specific details, see [Staffing](../reference/staffing.md).

---

[Front page](../README.md) · **Previous:** [Handle a blocked target](handle-a-blocked-target.md) · **Next:** [Switch provider](switch-provider.md)

**See also:** [Staffing](../reference/staffing.md) · [The agents](../understanding/the-agents.md) · [Settings](../reference/settings.md) · [Claude Code](../reference/providers/claude-code.md) · [Codex](../reference/providers/codex.md) · [OpenCode](../reference/providers/opencode.md)
