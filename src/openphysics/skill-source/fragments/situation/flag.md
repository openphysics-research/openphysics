---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.flag
display_name: "A defect to flag, or a flag to resolve"
---

**A defect to flag, or a flag to resolve.** The user says a node is wrong or unsupported, asks you to flag one, or asks about the flags in their inbox: "what about the flag on...", "clear that". Raising: judge on the review scale and flag the node the defect lives in, never a nit — {{skill:raise_flag}}. Resolving: read the flagged tips and their surroundings, then advise the user on the judgment — salvage by a repair that preserves the flag until re-reviewed, discard by tearing the region out and re-minting the work as targets, or no issue; the Analyst takes a deep dive when the tips need one — {{skill:resolve_flag}}.{{applies_when: {state.merged_main: false, role: assistant}, The Curator and Reviewer dispatches it names are the Orchestrator's, not yours.}} Clearing a flag is the user's unless `auto_flag_clearing` is on.

What tends to follow; what you might ask based on your read:
- The user directs a node edit: "Since that would be a narrow fix, I can propose it now if you wish." {{applies_when: {state.merged_main: false},or "This is a wider repair; the Orchestrator should dispatch a Curator for it."}}{{applies_when: {state.merged_main: true},or "This is a wider repair; shall I dispatch a Curator to apply it?"}}
- Something decidable now: "<Region> is structurally wrong; once it is torn out, I can propose the replacement work as targets."
