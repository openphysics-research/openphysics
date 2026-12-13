---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.verification_strategies
display_name: "Verification strategies"
---

### Verification

A check earns its place by deciding something: name the corruption it would catch that nothing else catches, and say where it is blind. Two properties do the deciding.

- **Locality.** Put a check as close as possible to the corruption it is meant to catch: on the object that corruption would alter, at the point it would enter. Everything between that point and the check — later transformations, cancellations, a summary of many terms — can mask the corruption or reproduce it, and dilutes what the check decides. A literature value or a known limit is direct because nothing of yours stands between it and the result; a second route of your own decides only what the two routes do not share, so it starts from the mathematics, never from the first route's code; an identity evaluated on the final result of a long run decides little about any one step of it.
- **Reach.** Every check is blind somewhere: a convergence test does not see an algebraic source term; an identity evaluated at a degenerate point sees nothing; a spot-check reaches the one point it was evaluated at, so it can falsify a claim and alone establishes nothing algebraic; a check on a property the representation constructs cannot fail. Say where each check is blind, and cover the blind spot with a check of a different kind or state the gap.

Two rules hold for every check:

- **Show it can fail.** Corrupt one input — a sign, an index, a term — and confirm the check catches it. A check never seen to fail has not been shown to check anything.
- **A corruption that occurred becomes a permanent check.**
