# Sharing

Use a sharing origin to exchange research with a collaborator or carry a project between your own machines.

## Origins and checkpoints

An **origin** is a folder that holds a history of **checkpoints**. A checkpoint records the research state at one moment and the optional material included in that Push. Once pushed, the snapshot stays in the history. To correct it, push a new checkpoint.

Choose an origin folder that the intended readers can reach, for example through a synced or network folder. Everyone who can read the folder can read every checkpoint in it.

Each checkpoint records its **parents**, the checkpoints whose histories it incorporates. Its **collaborator name** identifies who pushed it in the panel. Folder access determines who can read the work. Beside the checkpoint you can keep a **note** with a label and message, and edit that note later.

This history is separate from your dependency graph. The graph records what each result rests on; the history records which snapshots each checkpoint was built from.

## The workspace and its draft

Your project folder is the **workspace**, the one copy you work in. For each origin it has attached, the workspace keeps a **draft** of the next checkpoint it would push there:

- its **base**, the checkpoint your work in that origin started from;
- its **scope**, the optional material that travels: what the next Push carries, and what a Pull or Move Base takes in;
- its **pending sources**, what your work since the base draws on: the checkpoints you have pulled, each with what you decided about it, and, after a Move Base, the old base's results your carried work rests on.

A workspace can attach several origins, for example one personal origin and one for collaborators. They have separate histories and drafts but share the same working project. A Pull from one can change results you later Push to another.

## The four operations

- **Push** writes the workspace as a new checkpoint, with its current base, if it has one, and its pending Pulls as parents. The new checkpoint becomes your base in that origin. You can push work in progress, including flagged results and drafts under review.
- **Pull** brings another checkpoint's work into your workspace and keeps your current base. Compatible changes are combined. Where changes conflict, review the choices before applying them. Repeating a Pull under the same scope normally finds nothing new. Widening the scope can bring in material you previously left out, if the checkpoint contains it. **Revisit** offers the material again so you can reconsider earlier decisions.
- **Move Base** makes a checkpoint the new starting point of your work in that origin. Your own work since the old base is carried over, with the results it rests on, even ones you never changed yourself.
- **Diff** compares two states, your workspace or any checkpoint, and changes nothing.

Push, Pull, and Move Base each start with a **preview**. You can inspect it before deciding whether to apply it. Pull and Move Base can offer choices about conflicting results, removals, and duplicate labels. Each required choice needs an answer, and some come with defaults. When reviews differ, the default trust policy takes the higher review that applies to the selected content. You can choose lower trust, prefer one source, or decide each disagreement individually.

A Pull or Move Base changes your research state, so no agent should be running while one is applied; the preview says so.

## Scope and audience

Every origin receives the research graph, including node **Notes** and annotations, targets and plans, project guidance, the research question and conventions, agents' briefs and reports, and review and change history. Calculations, code, records, imports, and manuscripts under `write-up/` travel too. For ordinary papers that you allow agents to build on, the checkpoint carries the citations, catalog entries, and notes. Downloaded source and PDFs can be fetched again from the citations. **Scope** selects additional material, including papers marked do not build, preferences, `user-notes/`, main-agent notes, saved layout and dismissed Attention items, and drafts for other origins.

An origin's **audience** sets the most its checkpoints may carry. A **personal** origin, for your own machines, may carry every kind of optional material; a **collaborators** origin carries the research state alone. Narrowing the scope of a new checkpoint does not take back what earlier checkpoints already put in the folder.

## Arrival

The engine watches attached origins for arriving checkpoints. A **complete** checkpoint is ready to use. **Arriving** means the engine is still waiting for parts or could not read them. **Invalid** means a settled part failed validation. **Unsupported** means this version of OpenPhysics cannot interpret the format or some of its contents. You can Pull or Move Base to a complete checkpoint. To restore into a fresh workspace, use a complete checkpoint from a personal origin.

A checkpoint whose database appears to have been changed outside OpenPhysics is still listed complete, with a warning, and an operation that would load it asks you first.

---

[Front page](../README.md) · **Previous:** [Control and autonomy](control-and-autonomy.md) · **Next:** [Glossary](glossary.md)

**See also:** [Share a project](../how-to/share-a-project.md) · [Sharing panel](../reference/sharing.md) · [Headless CLI](../reference/headless-cli.md#sharing) · [glossary](glossary.md)
