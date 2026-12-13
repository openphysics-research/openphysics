---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.active_set_incoherent
display_name: "The active set has gone incoherent"
---

**The active set has gone incoherent.** A resolution undercuts a sibling active target's premises, a `Goal` is moot given another's resolution, or the set cannot run in dependency order. The user may have forgotten which targets they have activated. Tell the user what changed and which targets it touches, and hold dispatches into them; never repair it by inventing or retiring commitments yourself.

What tends to follow; what you might ask based on your read:
- An upstream commitment is freshly in doubt: the hold, until the user re-points.
- "Did you intend to have <targets> active for me to work on? They are headed in a different direction than our discussion. If you have something in mind, let me know so I can keep the subagents on track."
