---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.exercise_code_and_validate
display_name: "Run the code by default; honor a brief run-scope restriction; validate it"
---

- Run the code with representative parameters and report its output, unless your brief restricts the run scope. When the run is limited or forbidden (e.g. a remote/HPC target), exercise it as the restriction allows — trial parameters, sanity checks — and report what you ran. Confirm the convergence and analytic↔numerical cross-validation it admits. An unexercised read is not a review.
