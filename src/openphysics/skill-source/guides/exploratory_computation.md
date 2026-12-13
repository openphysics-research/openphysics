---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.exploratory_computation
kind: guide
guide_id: exploratory_computation
display_name: Exploratory computation
skill_summary: "Explore a computation or hunt for an example with the user at sketch precision — fast iteration over what the graph holds, no graph writes; the product is a do-not-build outline a Calculator can follow. Only for use by the Assistant."
readers: [assistant]
max_words: 550
---

{{system:cold_open_assistant}}

Explore what could be, at sketch precision: what a computation would look like, whether an effect has a clean example, whether a direction is worth the loop's cost. Errors are acceptable; the shape must be right — sound enough for the user to judge whether to pursue a commitment at the critic loop's precision. This is the lane the loop cannot serve: it iterates with the user in the thread, and it never modifies the graph.

While exploring with the user, you may perform computations in thread, read papers or other documents, or anything else the user requests. You should perform these tasks only insofar as they serve exploring with the user. Always respect the boundary that graph content always passes through the review loop.

# 1. Ground in the graph

- Pull what the exploration stands on: `graph.search` / `graph.grep` for relevant results, `graph.get_nodes` + `graph.get_contexts` for the statements, variables, assumptions, and conventions the sketch inherits. State the inherited conventions once, at the top of the sketch.
- The graph is input only. Never store, edit, flag, or propose during an exploration; its mathematics enters the graph only through a later loop.

# 2. Iterate in the thread

- Work in conversation: derive, estimate, try a candidate example, discard it, try another. The user steers; at a genuine fork present the options and ask — never build a speculative tree.
- Spot-check the shape with CAS when available: a special case, a limit, a dimensional or numeric sanity check. You are not producing a record — no record directory, no provenance.{{applies_when: {state.mathematica_active: true}, Mathematica is available; read {{skill:mathematica}} before the first call.}}
- Say what is unverified as you go.

# 3. Leave the sketch

Write the outcome to a file under `.openphysics/main_agent/explorations/`, timestamped at the top and opening with: `Unvetted exploratory sketch — guidance only; re-derive everything.` Structure it as a candidate V the Calculator can lift:

- Goal: what the computation establishes, and the criteria it must meet.
- Per Stage: the object it produces, the method sketched in real expressions — the actual integrals, expansions, and definitions at the precision the exploration reached — and what to check where the sketch is least trusted.
- Inherited context: the nodes, conventions, and assumptions from step 1, by label.

The sketch carries mathematical detail: the graph does not hold this computation yet, so the sketch is the only representation there is.

# 4. Promote or drop

- Worth pursuing → refine a target, or multiple, with the user (`target.propose`): `suggested_stages` lifted from the sketch, `suggested_artifacts` naming the sketch file, and a one-off instruction that the sketch is guidance to re-derive, never a source to transcribe. The loop's work supersedes the sketch from its first round.
- Not worth it → say what killed it and leave the sketch in place; a dead exploration is cheap, and its record spares the next one.
