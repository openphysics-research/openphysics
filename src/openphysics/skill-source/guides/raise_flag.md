---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.raise_flag
kind: guide
guide_id: raise_flag
display_name: Raise flag
skill_summary: "When and how to flag a node for a defect noticed incidentally outside a normal review/critic workflow."
readers: [analyst, assistant, calculator, calculator-critic, cartographer, coder, coder-critic, curator, digester, digester-critic, editor, writer, writer-critic]
max_words: 325
---

- A flag marks a **possible defect** on a stable node (`provisional/verified/locked`). It lands in the user's attention inbox, every downstream dependent receives an inherited flag, and promotion across that cone stops until the flag is resolved. `graph.flag_node` is for a defect you notice incidentally while performing a task unrelated to the judgment of the possibly defective node.

# When to flag

- Flag when a node is wrong or unsupported: a false step, a result its dependencies do not give, an unlisted assumption. A blemish, a nit, or a doubt you could not check goes in your report and does not warrant a flag.
- Flag the node the defect lives in; its dependents inherit the flag. A node already flagged for the same defect needs no second flag.

# The verdict

- Judge on the review scale `FATAL > SERIOUS > WARNING > MINOR > NOISSUE`: `FATAL` wrong and load-bearing; `SERIOUS` a wrong result; `WARNING` a gap or unsupported step that puts a downstream result at risk; `MINOR` a blemish, or a gap no downstream result rests on.
- The project's `workflow.review_threshold` decides whether the verdict raises a flag; below it the verdict is recorded and nothing changes. Judge by true severity — the threshold is the user's bar, not yours to clear; a concern that falls below it belongs in your report.

# The reason

- `feedback` becomes the flag reason. The user reads it to decide whether the defect matters and the Curator reads it to repair: open with one or two plain sentences naming the defect and what it puts at risk, then the technical detail after a line break.
- Write for a reader who has not seen your task.
- Keep the reason minimal. The check, observation, or counter-example which most directly and simply demonstrates the error/concern and nothing more.
- Put a concrete fix in `suggested_diff`, if you have one: locate each edit by its shortest unique anchor, give the replacement in full, never the text being replaced.
