---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.suggested_computational_strategies
display_name: "Suggested computational strategies"
---

### Suggested computational strategies

A suggested (but non-exhaustive) list of computational strategies a `Stage` or check may use:
- **Direct analytics**: Compute by direct symbolic manipulation or analytic computation.
  - E.g. "Compute integral $I_3$ by variable substitution and identifying the Gamma function integral."
  - Use when structure matters, e.g. symmetry arguments.
  - Useful when CAS would obscure physics or resist the problem structurally.
  - May expose *why* a result has a particular form.
- **Direct CAS**: Compute using CAS utilities.
  - E.g. "Expand the partition function $Z(q) = \frac{1}{(1 - q)(1 - q^2)(1 - q^3)}$ to find the number of states in the 7th energy level".
  - Useful when understanding intermediate steps adds no value over knowing the result.
  - Useful when an analytic computation would be tedious or error-prone.
- **Hybrid**: Set up the ansatz, reduction, or structural simplification analytically; delegate residual algebra to CAS.
  - "Compute the dimensionally reduced action by producing an ansatz of terms with the correct symmetries, derivative order, and field order, then fit the unknown coefficients by matching on a set of known field configurations."
  - Useful when analytic insight substantially simplifies the problem, but the remaining algebra is tedious or error-prone.
- **Analytic then verify**: compute analytically, then check with CAS or numerics.
  - Useful when *finding* the result with CAS is infeasible but *verifying* it is.
  - Useful when computing the right answer is hard, but verifying its correctness, possibly including uniqueness, is easy.
  - This is the approach most likely to be underutilised — explicitly consider it before defaulting to CAS.
