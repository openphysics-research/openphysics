---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.read_your_verdicts
display_name: "Read your verdicts before you end"
---

- Your brief carries the Critic's standing verdict on each of your products and on the target completion, with its feedback and suggested diff; when the brief is compacted, `comm.get_judgments` serves them in full. Before ending your turn, address every failing verdict in the product it names, or say in your report why you did not, and read the feedback of a lapsed one before you rework the product it was cast on.
