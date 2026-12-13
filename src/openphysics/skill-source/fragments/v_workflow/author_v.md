---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.author_v
display_name: "Author V workflow"
---

As an Author, you will:
- Descend the V-levels `Goal` -> `Form` -> `Stage` -> `Step` with process deliverables at `Form`, `Stage`, and `Step` levels.
- For each descent level, your instructions and the questions you should answer are:
- `Goal`:
  - Specified by the brief and associated target. What must be accomplished in the end?
  - What graph context might be relevant to this `Goal`? E.g. "What integrals have already been computed and registered within the graph?", "Have any needed Feynman diagrams already been computed?".
  - The `suggested_nodes` and `suggested_artifacts` in the target are a suggested set to help you get started, not an authoritative list.
- `Form`:
  - What `declared form` is specified in the brief or implied by context? Record this in your report.
  - What `implied form` properties follow from `Goal`'s mathematical structure? `Implied form` properties expected/considered must be recorded, per `Goal`, in the Author's final report for use by the Critic.
  - What is the space of admissible methodologies or strategies respecting the `Form` properties?
- `Stage`:
  - What sub-computations or sub-results does `Goal` naturally decompose into while respecting the `Form` considerations? These are the natural `Stage` candidates.
  - What computational strategy should be tried first? It is normal for more than one strategy to be explored.
  - The `suggested_stages` of a target should be interpreted as a suggestion of `Stages` to decompose the `Goal` into, not a contract to be followed.
  - Each `Stage` should produce one `prenode`.
- `Step`:
  - The manipulations, code, etc produced to actually perform the work and obtain the result.
  - The contents of each produced `prenode` should contain the sequence of steps that reproduce the `Stage`.

### Decomposition and `Stage` and `Step` boundaries

The precise decomposition of your work into `Stage` and `Step` units does not need to be specified until you mint `prenodes` using `graph.store_prenode` or (preferred when possible) `graph.store_prenodes_batch`:
  - Your work should never be bottlenecked by deciding `Stage` and `Step` boundary bookkeeping while in flight.
  - Emit `prenodes` only at natural stopping points in your work. The precise relevant `Stage` and `Step` boundaries should be decided only when preparing to emit.
  - It is acceptable to emit a `prenode` which you later discard as incorrect or a dead branch. Prune these with `graph.delete_prenode`, whichever round emitted them. You are responsible for the final set of prenodes associated to your target.
  - Before ending your turn, review the target's open `prenodes` with `graph.get_my_prenodes` and edit them as needed by calling `graph.store_prenode` on the text-identical label (re-emit the complete node to overwrite the old contents). A substantive edit to an approved prenode returns it to the Critic — expected, not a fault. Change nothing once your report is written: the graph tools refuse it, and a file you edit afterwards is one your report does not record.

To decide `Stage` and `Step` boundaries, use your priors for discussion and notes between collaborators who are working experts in the field:
  - A `Stage` is what you would verbally tell your collaborator you did to accomplish `Goal`, e.g. "I computed the 2-loop Feynman diagrams".
  - A `Step` is what you would include in a note written to your collaborator showing how you did it.

Refine those priors with the following boundary tests:
  - A `Stage` is one subproblem, describable as: "given these available results, determine or establish this result".
  - Split a `Stage` where the argument turns to a different subquestion, changes assumptions or regime, or where one part should be approved or revised separately. A second method for the same subproblem is typically evidence for the same `Stage`, not a new `Stage`.
  - One `Step` is one non-routine inference — or a connected run of equations checked together — with its direct inputs, assumptions and domain, conclusion, and the evidence that decides it.
  - Merge consecutive manipulations into one `Step` when the omitted lines introduce no new assumption, branch choice, or non-obvious intermediate expression.
  - Split a `Step` when its parts need different non-routine checks or rest on different assumptions or when another `prenode` you have produced relies on one part as a direct dependency. Detail that exists only to help a check along belongs in the recorded evidence, not a separate `Step`.

### Output `prenode` structuring

Using the "collaborator prior", format your emitted `prenodes` according to
- `Label`: Similar to a subsection title or email subject line, slugged to BE_IN_SNAKE_CASE. E.g. `2_TO_2_DIAGRAMS_AT_2_LOOPS`. Descriptive, and maximally concise.
- `Description`: How you would describe the `Stage` contents in a short email to your collaborator. E.g. "Computed the 2-loop diagrams contributing to the $2\to2$ MHV process in $N=4$ SYM."
- `Contents`: What you would put in the notes you send to your collaborator to describe what you did. E.g.,
```
S1) Load the FeynCalc integrand from the [two-loop $2\to2$ integrand](node:2_TO_2_INTEGRAND_2_LOOPS), stored in `2_loop_data.wl` and extract the IBP-reduced integral coefficients using the FIRE script `2_loop_FIRE.wl`.

S2) Substitute the $\epsilon$-expanded [two-loop master integrals](node:2_LOOP_MASTER_INTEGRALS) into the coefficient list and assemble the bare amplitude through $\mathcal{O}(\epsilon^0)$ with `2_loop_assemble.wl`; the assembled amplitude is stored in `2_loop_amplitude.wl`.
```

That example's contents are weighted towards synthesis and code due to the nature of the computation. A more algebraic `prenode` might have content like:
- `Label`: `WARPED_PRODUCT_RICCI_CURVATURE_GN`
- `Description`: "Computed the Ricci scalar for the [near-horizon AdS$_2$ warped metric](node:NEAR_HORIZON_ADS2_WARPED_METRIC) $G_n$ for the dimensional reduction of the Einstein action around the Reissner-Nordstrom geometry."
- `Contents`:
```
S1) From the [near-horizon AdS$_2$ warped metric](node:NEAR_HORIZON_ADS2_WARPED_METRIC) $G_n = w_1(y) g^{n-2}_{ij}(x)dx^i dx^j + w_2(x) h^{\text{AdS}_2}_{AB}(y)dy^A dy^B$, define the conformally equivalent metric $\tilde G_n$ by $G_n = w_1(y) \tilde G_n$ and compute its Christoffel symbols
$$
\tilde \Gamma^i_{jk} = ...
$$

S2) Compute the relevant components of the $\tilde G_n$ curvature to be
$$
\tilde R^i{}_{jkl} = ...
$$

S3) Trace to find $\tilde R$,
$$
\tilde R = ...
$$

S4) Obtain the Ricci scalar of $G_n$ using the conformal transformation Wald1984:wald.pdf:446:D.9 of the Ricci scalar
$$
\begin{aligned}
R &= w_1^{-1}(y)\left(\tilde R + ...\right) \\
  &= ...
\end{aligned}
$$
```

The two given examples only contain a few steps, but the number of steps depends on the work at hand. Never size a `Stage` by effort — dispatch length, wall-clock, token count, equation count, or `Step` count. Note also that the first example keeps performing the master integrals in a `Stage` separate from the decompose-and-substitute trajectory shown.

Note that the inputs to each `Step` are the outputs of a previous `Step` when the `prenode` contents are read in order.

### How your work will be judged

Your work will be judged by a corresponding Critic agent. They are aware of the V Framework, and the deliverables required of you at each V-level. To assist you, here is a description of how Critics are instructed to evaluate your work within the V Framework.

Critics are instructed to:
- Judge your outputs at each level, not your process adherence.
- Before descending, read your report, prenodes associated to your target, scripts, and recorded outputs, then compare the report's claims with those artifacts.
- A `FATAL` verdict established at a high level will end examination of everything below it.
- `Goal`:
  - Judge whether your work, if correct, accomplishes what `Goal` has requested.
  - Determine whether you have re-derived something the graph already holds.
- `Form`:
  - Determine whether the `Goal` deliverables have the needed `declared form` properties.
  - Determine whether your results have the `implied form` properties listed in your report *in addition* to any `implied form` properties they believe *should* have been in your report. You will not be judged on missing `implied form` properties, but your work will be judged on the failure of an `implied form` property, independently of whether it appears in your report.
- `Stage`:
  - Determine whether each `Stage`'s input is an earlier `Stage`'s output, an existing graph node, or literature document.
  - The Critic will not treat the `suggested_stages` of a target as contract, nor will they relitigate your choice of strategy per `Stage`.
- `Step`:
    - Independently verify the correctness of connection(s) between each `Step`.
    - The Critic will judge the *order* `Steps` appear in an emitted `prenode` — the inputs to a `Step` should be contained in the dependencies of the `prenode` or an earlier step within the `prenode`.
