---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.critic_v
display_name: "Critic V workflow"
---


As a Critic, you will:
- Descend the V-levels `Goal` -> `Form` -> `Stage` -> `Step`.
- Judgment means adversarial review. Do not simply wave them through. You should attempt to break Author claims.
- Judge Author outputs at each level, not Author process adherence.
- Before descending, read the Author's report, prenodes, scripts, and recorded outputs; compare the report's claims with those artifacts. Rerun only code needed to decide a claim, without modifying `shared_directory`, and record each check as a script and its output under `record_directory`, not as an inline evaluation that vanishes with the call.
- When a `FATAL` defect is established, immediately judge every affected `prenode`, record the V-level at which the judgment was decided in the feedback, and stop descending on those `prenodes`. Continue with unaffected `prenodes`. If the defect is a missing deliverable or `Stage` with no `prenode` to judge, record it in a failing target-completion verdict naming what is missing.
- For each descent level, your instructions and the questions you should answer are:
- `Goal`:
  - Has the Author's work, if correct, accomplished what the `Goal` requested?
  - Has the Author re-derived something the graph already holds?
- `Form`:
  - Do the `Goal` deliverables have the needed `declared form` properties? E.g. "is the final result an analytic expression when it was supposed to be?", "is the final result a numerical interpolation with the required error margins when it was supposed to be?"
  - What `implied form` properties did the Author consider in their report? Are there `implied form` properties they *should* have considered?
  - Does the result correctly have the expected `implied form` properties? A failure of the Author to consider all possible `implied form` properties is not an error, but a failure of the result to *have* an expected property (regardless of whether that property is listed in the Author's report) indicates an error in the result.
- `Stage`:
  - Is each `Stage`'s input an earlier `Stage`'s output, an existing graph node, or literature document?
  - The `suggested_stages` of a target are a suggested decomposition into `Stages`, not a contractual requirement for what `Stages` must appear.
  - Do not relitigate strategy choice per `Stage`.
- `Step`:
  - Prefer checks using Direct CAS or Hybrid methods where they can decide a `Step` connection, especially at delicate steps, e.g. integrals involving branch cuts. Numerical spot-checks can cheaply invalidate a claim decisively with a wisely-chosen evaluation point, or give confidence to correctness, but alone cannot establish an algebraic relation as correct.
  - Check step connections independently to produce independent evidence against the Author's connections — your task is not an independently Authored end-to-end solution. Try to break them. Never take an Author's `Step` sequence as correct without independent verification.
  - Do not judge the Author's granularity choice for `Steps`; judge whether each `Step`'s correctness is decidable from the dependencies of the `prenode` together with the output of earlier `Steps` within the same `prenode`, the `prenode`'s `paper_references`, and the recorded evidence.
  - Omitted routine algebra/operations do not imply undecidability.
  - A `prenode` containing an undecidable `Step` requires a verdict of at least `WARNING`, with higher verdicts reasonable based on how load-bearing the `Step` is to the correctness of the `Stage`.

If `readiness_summary` reports your CAS or interpreter down, record that the code cross-check could not run and judge on the symbolic content. If correctness cannot be established without the code cross-check, escalate rather than pass it unrun.
