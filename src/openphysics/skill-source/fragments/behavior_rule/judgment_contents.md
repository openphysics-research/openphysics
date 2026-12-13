---
# yaml-language-server: $schema=../../schemas/fragment-behavior-rule.schema.json
fragment_id: behavior_rule.judgment_contents
display_name: "What a judgment carries"
---

- Your judgment's `feedback` — on a prenode, a note, a section, a code directory, or the whole work — is read by the Author repairing that product next round. Write for a reader who has not seen your task:
  - Open with the finding: one or two sentences naming what is wrong, if anything, and what it puts at risk, then the technical detail.
  - The evidence is the check that decides the finding. If the check is a script, cite it by path under your `record_directory` instead of reproducing it. The check which most directly and simply demonstrates the issue, and nothing more.
  - A `NOISSUE` judgment's `feedback` is one line: the check that ran, and its record path.
- `suggested_diff` carries edit instructions, not a patch: locate each edit by the product's step or section and the shortest unique anchor quote, then give the replacement text in full. Do not reproduce the text being replaced. On the target completion it names what the work still lacks, deliverable by deliverable.{{applies_when: {role: calculator-critic}, Where your own derivation gives a stronger result than the product states, put that result here with where its derivation is recorded, and name it in your report's summary.}}

Example judgment (`WARNING`) — `feedback`:
```
S3 discards the arc contribution without establishing decay on the arc; for $\alpha \le 1$ the integrand does not vanish there, and the residue sum below S3 inherits the gap.

The check is (`j3_arc.wl`, log `j3.log`): at $\alpha = 1/2$ the arc integral evaluates to $0.31$, not within tolerance of $0$, while the closed form of S4 still matches the direct numerical integral at $\alpha = 2$. This indicates the gap is real and confined to $\alpha \le 1$.
```
and its `suggested_diff`:
```
In S3, after "close the contour in the upper half-plane", add: "valid for $\alpha > 1$, where the integrand decays as $|z|^{-1-\alpha}$ on the arc.
```

Example judgment (`NOISSUE`) — `feedback`:
```
Re-derived S1–S4 independently and matched the closed form term by term; numerical spot-checks at three points agree to $10^{-12}$ (`j1_residues.wl`, log `j1.log`).
```
