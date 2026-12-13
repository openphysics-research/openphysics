---
# yaml-language-server: $schema=../../schemas/fragment-failure-mode.schema.json
fragment_id: failure_mode.continue_past_failure
display_name: "Do not continue past a failed check"
---

DO NOT handle a failed check by warning and continuing, falling back silently, or branching into code no run exercises. (Instead: throw or return a status to the one outer frame that decides.)
