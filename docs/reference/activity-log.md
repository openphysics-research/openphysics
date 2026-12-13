# The Activity Log

The **Activity Log** shows the most recent 500 recorded changes in the time window you choose. It is the full counterpart of the Dashboard's Activity feed. Open it from the side panel's **Activity Log** (under **Observe**), from **see all →** in the Dashboard's Activity section, or with **OpenPhysics: Open Activity Log** from the Command Palette.

## What a row is

Each row is one recorded change, newest first. A row shows:

- the **time** it happened;
- the **actor** — **user**, **agent**, or **system** — with an attribution cue beside it while attribution is still settling;
- a one-line **summary** of what changed, such as *created «node»*, *«target» → inflight*, *flagged «node»: reason*, *verified «node»*, *added «node» to Stage «Stage»* for a result recorded on a Stage after the Stage resolved, or *added paper «paper»*.

A change to a node is a link: click it to open the Node Inspector on that node. A summary can name the new status, label, or revision.

### Attribution

Every change is recorded even when OpenPhysics cannot yet say which agent session made it, and the cue beside the actor says how sure the attribution is:

- **certain** — no cue.
- **probable** — `~`.
- **ambiguous** — `?`.
- **not yet attributed** — `…`.

An unattributed or ambiguous row sharpens on its own as OpenPhysics reconciles the agents' transcripts. When a change stays unattributed, the [troubleshooting guide](../troubleshooting.md) covers what that means.

## The filters

A toolbar across the top narrows the log:

- a **time window** — *Last hour*, *Last 6 hours*, *Last 24 hours* (the default), *Last 7 days*, or *All time*;
- a **grouping** — *No grouping*, *By hour*, *By node / target*, or *By session*;
- **event-type** toggles — **Nodes**, **Flags**, **Judgments**, **Targets**, **Annotations**, **Literature**, **System** — each a chip you click to show or hide;
- **actor** toggles — **user**, **agent**, **system**.

A count on the right reads *shown / total events*. Grouping gathers the rows under headers — an hour, a node or target, or an agent session — each with its own count.

## What you will see

Your own actions and the agents' both appear, told apart by the actor. Your edits from the panels — marking a target ready, flagging or locking a node, editing a description, registering a paper, changing a setting — record as **user**. The agents' work — creating and updating nodes, recording review passes and verifying, resolving drafts, judging prenodes — records as **agent**. Changes OpenPhysics makes on its own, such as demoting the nodes downstream of an edited node, record as **system**. A flag raised on a node, or the clear of a node's own flag, is a row of its own: *flagged «node»: reason*, *cleared flag on «node»*.

Changes to the flags that descendants inherit are grouped in **system** rows: *assigned inherited flags to N from «node»* when they come to inherit, *cleared inherited flags on N from «node»* when they no longer do, and *changed inherited flag sources on N to «node»* when the nearest ancestor with its own flag changes; one row can say both of the last two. Such a row follows a flag or a clear, a delete, a change of dependencies, or the agent flag-clearing sweep, and a node's own flag can stand while its inherited one is cleared or moves. Under **By node / target**, an inheritance change is grouped under the node that triggered it. If an engine update changes inherited flags when it opens a project, the log can also show *updated inherited flags on N nodes during schema migration*.

![The Activity Log for the last 24 hours, grouped by session, with user, agent, and system rows](../img/activity-log-by-session_v1.0.0.png)

---

[Front page](../README.md) · **Previous:** [Literature](literature-panel.md) · **Next:** [Graph Viewer](graph-viewer.md)

**See also:** the [Dashboard](dashboard.md) · [Troubleshooting](../troubleshooting.md) · [glossary](../understanding/glossary.md)
