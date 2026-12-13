---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.write_math_in_latex_in_text_fields
display_name: "Write math in target and report text as LaTeX"
---

- In target fields (`deliverables`, `suggested_stages`, `one_off_instructions`) and report text, do not use plain-text proxies for mathematics: `*` for multiplication, `^` for exponents, ASCII or Unicode spellings of Greek letters and operators.
