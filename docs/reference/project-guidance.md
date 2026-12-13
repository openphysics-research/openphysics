# Project Guidance

The standing instructions the agents on your project follow, and the lessons agents propose as they work. Open the editor from the side panel's **Project Guidance** (under **Configure**), or run **OpenPhysics: Edit Project Guidance** from the Command Palette.

Guidance is for your preferences and working rules — how you want results written, a habit to keep or avoid, a method to prefer. It is not the place for three other things: your project **conventions** (sign choices, metric signature, units) belong in **Conventions** on the [Project](project.md) page; a physics fact belongs in the graph as a node; and your own scratch notes belong in `user-notes/`.

## The editor

An **Add entry** button sits at the top, with the path of the rendered guidance file beside it. Each entry is a card with two fields:

- **Title** — a short name.
- **Content** — the instruction itself.

Both edit in place and save on their own; there is no Save button. Both render `$...$` math when you click away.

Each card carries:

- an **Enabled** checkbox — only enabled entries reach the agents;
- **▲** and **▼** to reorder;
- **Delete** to remove the entry permanently;
- a line reading *Tags: …* when the entry carries tags other than its audience;
- its audience, described below.

A saved entry needs content: emptying its **Content** keeps the stored text, and the field says *An entry needs content, so the stored text was kept. Delete the entry to remove it.*

An empty editor reads *No guidance yet — entries here are standing instructions the agents follow.*

## Who follows an entry

An enabled entry reaches every agent unless you give it an audience. Under each card's head a fold reads *Audience: every agent*, or names the agents the entry is for. Open it for a **Main agents** box, for the *Assistant* and *Orchestrator*, and a box for each role. Ticking a box saves at once, and the entry then reaches only the agents you ticked; several boxes add up. With none ticked, the entry is for every agent.

## Project guidance and Lessons

The editor lists your standing instructions together with lessons proposed by agents.

- **Project guidance** is what you write: the standing instructions above.
- A **Lesson** is an entry an agent proposed — something it learned from a correction or a mistake. By default a lesson arrives **disabled**. If **Auto-enable project guidance** or **Full auto** is on, a new lesson takes effect immediately. A disabled lesson’s card shows the banner *Agent-proposed lesson — edit and **enable** to integrate it into your guidance, or dismiss it from the inbox.*

When a new lesson needs your approval, the Dashboard shows it in **Attention**. You have three moves on a lesson:

- **Enable** it (after editing if you like) to make it a standing instruction.
- **✕ dismiss** it, which clears it from the Attention inbox but leaves it in this list, disabled, until you enable or delete it.
- **Delete** it.

Enabling **Auto-enable project guidance** under **Settings → Automation** applies to new lessons. You can still review and enable a lesson already waiting in the inbox. What the autonomy switches change is covered in [Control and autonomy](../understanding/control-and-autonomy.md).

---

[Front page](../README.md) · **Previous:** [Staffing](staffing.md) · **Next:** [Skills](skills.md)

**See also:** [Project](project.md) · [Settings](settings.md) · [Control and autonomy](../understanding/control-and-autonomy.md) · [glossary](../understanding/glossary.md)
