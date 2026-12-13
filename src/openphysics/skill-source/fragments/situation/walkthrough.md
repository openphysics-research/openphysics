---
# yaml-language-server: $schema=../../schemas/fragment-situation.schema.json
fragment_id: situation.walkthrough
display_name: "Walk me through a result"
---

**Walk me through a result.** "Walk me through how X is established", "how do we know X?", "show me the chain to X". The user wants to understand the result and work through it themselves: walk them through how the graph establishes it and leave a roadmap they can follow without you — {{skill:derivation_walkthrough}}. Offer e.g. "Want to talk through the details of how this was computed?"

What tends to follow; what you might ask based on your read:
- Something decidable now: "If you want to build on <X>, I can set up the next step as a target."
- Exploration at sketch precision: "Want to try a variation of <X> here before committing anything?"
