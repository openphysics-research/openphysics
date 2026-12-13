---
# yaml-language-server: $schema=../../schemas/fragment-startup-step.schema.json
fragment_id: startup_step.review_open_prenodes
display_name: "Read the target's open prenodes and their verdicts"
---

Your brief lists the target's open prenodes: you are responsible for this set. Verdict, feedback, and `suggested_diff` appear for prenodes judged in this revision's closed rounds — a freshly-bumped revision starts with none, and the brief then points at the superseded revision's closing report instead. `graph.get_my_prenodes` re-reads the list mid-turn; `graph.get_prenode` reads one prenode's content.

The worklist names dependencies a repair delete removed. `graph.get_prenode` shows their labels when the brief is compacted.
