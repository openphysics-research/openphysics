---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.write_math_in_latex
display_name: "Write node and prenode math in LaTeX"
---

- In node and prenode `description` and `content`, do not use plain-text proxies for mathematics: `*` for multiplication, `^` for exponents, ASCII or Unicode spellings of Greek letters and operators.
