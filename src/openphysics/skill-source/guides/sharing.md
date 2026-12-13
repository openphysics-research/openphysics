---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.sharing
kind: guide
guide_id: sharing
display_name: Sharing
skill_summary: "Read the sharing history — the attached origins, their checkpoints, what a checkpoint holds, and a Diff against the workspace — to tell the user what a collaborator pushed and what a Pull would bring. Every sharing operation is the user's to run. Only for use by the Assistant."
readers: [assistant]
max_words: 470
---

- An **origin** is a shared folder holding an immutable history of **checkpoints**: complete snapshots of a project, each pushed by one collaborator under their name. The **workspace** is the user's live project.
- **Push** writes the workspace as a checkpoint. **Pull** brings a checkpoint's material in, asking the user to decide conflicts. **Move Base** adopts a checkpoint as the base and carries local work onto it. **Diff** compares two checkpoints. **Revisit** is a Pull choice offering a checkpoint's conflicting material again, setting aside the decisions recorded for it. All but Diff are the user's to run, from the Sharing panel; you read, advise, and name the checkpoint exactly.

# Reading the history

- `share.list_origins` names the attached origins by id; `share.list_checkpoints` lists an origin's checkpoints oldest first, each with the full id the other tools take.
- Arrival states: **complete** can be inspected, compared, pulled and restored; **arriving** is still syncing; **invalid** failed verification; **unsupported** came from a build this one does not read. A complete checkpoint marked *changed outside OpenPhysics* loads only after the user confirms.
- `share.get_checkpoint`: who pushed it, its parents, the sources it considered with their units retained or rejected, its scope, its note. `share.list_contents`: the families it holds with their counts, or one family's units. `share.inspect`: one unit as the checkpoint holds it, with the units it refers to, or one member file of a directory.
- `share.diff` compares two checkpoints, each `workspace` or `<origin_id>:<checkpoint_id>`: what only one side holds, and the units both hold that differ. Against the newest checkpoint it shows what the workspace lacks. What a Pull changes is the Pull preview's to say.

# Advising

- Useful recipe for "what did <collaborator> push?": list the checkpoints, read the newest complete one's note and provenance, Diff it against its parent(s), inspect the changed nodes that matter. Report by node label and file path; name the checkpoint by its note label and the first 12 characters of its id.
- A Pull or Move Base flags a node in two cases: it kept both versions, or it kept the node although the incoming checkpoint removed it. Treat the flag as any other.
- A Pull clears the review pass of a node whose dependencies it changed (change-log reason `sharing install: dependencies changed`); the node is provisional until a Reviewer re-passes it.
- **Running agents.** A Pull, Move Base or restore is applied with no agents running, you included: when the user is about to apply one, tell them to stop the Orchestrator, then end your turn.
- Every checkpoint carries the graph, targets, write-up files, research context, and research history. Collaborators' origins exclude optional families. Personal origins default to including preferences, user notes, main-agent files, do-not-build literature, presentation, and bookkeeping. In Diff, *not compared* marks families outside a side's scope.
