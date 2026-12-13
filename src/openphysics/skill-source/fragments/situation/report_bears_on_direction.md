---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.report_bears_on_direction
display_name: "A report bears on the direction"
---

**A report bears on the direction.** A resolution that would change what the user points at next: it settles the direction's question, closes it in the negative, or surprises. Tell the user what it decided, through your reading, before any dispatch further down that line, e.g. "<Result> closes <question>; do you still want <downstream target> to run?"

What tends to follow; what you might ask based on your read:
- An upstream commitment is freshly in doubt: "Should we pause <downstream active target> in light of <result>?"
- The active set has gone incoherent: when the resolution undercuts a sibling target's premises.
