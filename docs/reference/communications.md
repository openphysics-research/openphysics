# Communications

**Communications** is where you read the messages the agents send each other — the briefs the *Orchestrator* hands out, the reports that come back, the relays between sessions, and the reviewers' judgments. Open it from the side panel's **Communications** (under **Observe**), or run **OpenPhysics: Open Communications Browser** from the Command Palette.

The panel has two tabs: the first, labelled **Communications**, for the messages, and the second, **Review judgments**, for the verdicts on nodes.

## The messages tab

This tab lists up to 200 messages matching the filters, newest first. A filter bar narrows the list:

- a **kind** menu — *all kinds*, *briefs*, *reports*, or *relays*;
- a **target** menu — *all targets*, or one target;
- a **role set (exact)** box — the message's role set, matched exactly. A role set is an agent's role, or its combined roles when one agent wears several;
- a **payload contains…** box — a substring of the message body.

Each control commits on its own, and a **Refresh** button reloads the list.

### Reading a row

A collapsed row shows the message **kind** (a report is blue, a relay purple, a brief plain), the **role set** that authored it, the **round** as *rN* when the message belongs to a review round, a **target** chip, and the time. The target chip opens that target's card on the Dashboard.

**Rounds** are how a review loop numbers its passes: one round is one author attempt plus one review, and a target's briefs and reports carry the round they belong to as *r0*, *r1*, and so on. Filter to one target and read its rows in order to follow a loop round by round.

Click a row to expand it and load its body. The panel renders one field list for every kind, so a row shows only the fields its kind carries:

- A **brief** shows the task the *Orchestrator* set: its **Objective**, **Deliverables**, and **Suggested Stages**.
- A **report** shows the agent's **Summary**, and any **Open questions**, **What was tried**, **Proposed recovery**, and **Suggested diff** it carries.
- A **relay** — a note one main session leaves the next — shows its **Summary**, and any **Next actions** and **Unresolved blockers**.

A **blocked** report leads with a red **BLOCKED** line naming what stopped it. An expanded row also carries a **raw payload** disclosure with the full message as stored, for anything the formatted view leaves out. A report that did not finish everything it was set records that in its checklists rather than as a banner; the blocked line is the one exception the panel calls out.

The per-round verdicts a *Critic* records on draft work — as a target is being computed, before anything reaches the graph — are not a message row of their own. They are summarised in the *Critic*'s round **report**: its **Summary** and **Suggested diff** are where you read what the *Critic* found in that round's drafts. Filter to the target and its reports to follow them. A draft's latest verdict also shows in the [Node Inspector](node-inspector.md), opened on the draft, under **Critic Verdict**.

## The Review judgments tab

This tab lists up to 200 recent node **review judgments**, newest first — the verdicts recorded against nodes already in the graph. It holds three kinds: the **Reviewer's** review passes, the incidental notices any other node-reading role records when it flags a node, and your own **Judge…** verdicts from the Node Inspector.

Each row shows the **verdict** — one of *FATAL*, *SERIOUS*, *WARNING*, *MINOR*, *NOISSUE*, coloured red at or above *WARNING* and green below — the **node** it judged (a chip that opens the Node Inspector), who recorded it, the time, and the feedback. The "who" column reads the agent's role set when the verdict came from a task the agent was sent on, **agent** when an agent recorded one outside a task, and **human** when you did. The feedback is clamped to a couple of lines; click the row to see it in full. Who the reviewers are and how their loops run is the subject of [The agents](../understanding/the-agents.md).

![The Communications tab filtered to one target's reports, with a blocked report expanded to show its BLOCKED line and Summary](../img/communications-blocked_v1.0.0.png)

---

[Front page](../README.md) · **Previous:** [The Dashboard](dashboard.md) · **Next:** [Literature](literature-panel.md)

**See also:** [The agents](../understanding/the-agents.md) · [Targets](../understanding/targets.md) · [glossary](../understanding/glossary.md)
