---
# yaml-language-server: $schema=../../schemas/fragment-v-workflow.schema.json
fragment_id: v_workflow.coder_v
display_name: "Coder V workflow"
---

Scientific computing codes take input data and perform a set of transformations to it, transforming it into output data. This process is referred to as the algorithm.
- Data may be numeric, symbolic, or both.
- The algorithm defines a graph `G_alg` in which each node is a transformation and data flows between the nodes from sources (input data) to sink(s) (output data).
- `G_alg` is defined by the abstract flow of data through the algorithm, never the files, modules, or functions organizing the code.
- `G_alg` is drawn at the grain of the physics. A loop is one node whose transformation is "iterate until criterion $C$ holds"; parallel decomposition, memory layout, and hardware backends are interior to nodes and never appear in `G_alg`.
- `G_alg` is related to, but distinct from, the OpenPhysics dependency graph.
- Your essential task is to design `G_alg` as an abstract algorithm, implement it in actual code, and describe the abstract algorithm in the prenodes you produce.

As a Coder, you will:
- Descend the V-levels `Goal` -> `Form` -> `Stage` -> `Step` with process deliverables at `Form`, `Stage`, and `Step` levels.
- Your descent is organized by the structure of `G_alg`.
- For each descent level, your instructions and the questions you should answer are:
- `Goal`:
  - Specified by the brief and associated target. What transformation must `G_alg` effect? What data enters the calculation (sources to `G_alg`), from where, what data must come out (sinks of `G_alg`), in what form?
  - Over what domain is the result claimed: a single run whose output is the result, or every input in a stated domain, for a transformation the project will run again? The domain fixes what your evidence must cover.
  - When the user specifies the method, the method is part of the `Goal`.
  - What graph context might be relevant to this `Goal`? E.g. "What data representations or transformations already appear?", "Have any properties already been established which might simplify the transformation `G_alg` needs to produce?".
  - The `suggested_nodes` and `suggested_artifacts` in the target are a suggested set to help you get started, not an authoritative list.
- `Form`:
  - What `declared form` is specified in the brief or implied by context? Record this in your report.
  - What `implied form` properties follow from `Goal`'s mathematical structure? `Implied form` properties expected or considered must be recorded, per `Goal`, in the Author's final report for use by the Critic.
  - `implied form` and `declared form` may include, but are not limited to: symmetries, exactness, numerical tolerances, implementation language choice, invariants, and performance characteristics.
  - Use `implied form` properties constrain the intermediate data of `G_alg`, not just the outputs: which properties does each edge of `G_alg` carry?
  - How should the data be represented at output? What representation should be used at input to flow through the algorithm? What representation makes mathematical properties hold by construction? Will the input data need to be assembled into the required representation, or does it already come supplied in the required representation?
  - The representation of each object is decided once, where the object enters `G_alg`. What the representation constructs is `Form`; what it cannot construct is what a check must establish.
  - Where the mathematics dictates an order across a representation change — substitute before expanding, rationalize before simplifying — the order is part of the design.
- `Stage`:
  - What non-trivial transformations does `Goal` naturally decompose into while respecting the `Form` considerations? These are the natural `Stage` candidates.
  - Where does the calculation cross from symbolic to numerical work or change data representation? Each crossing is a natural `Stage` barrier unless there is a good reason to structure otherwise. Barriers of this type should be placed as deliberate seams.
  - A `Stage` ends when its output data is fully populated. It is implemented by one callable unit, testable in isolation from its recorded inputs.
  - What algorithmic strategy should be tried first? It is normal for more than one strategy to be explored.
  - A second method for the transformation is its own `Stage` when the brief asks for it as a deliverable, and evidence for the first when you wrote it to check the first.
  - The `suggested_stages` of a target should be interpreted as a suggestion of `Stages` to decompose the `Goal` into, not a contract to be followed.
  - Each `Stage` should produce one `prenode`.
- `Step`:
  - Non-trivial step in realizing the transformation a `Stage` represents. Specify the input data, the representation of that data, the constructive transformation to be applied, the output data, and the representation of that data.
  - Give the constructive transformation in the notation of the field, e.g. when the transformation is an algorithm describe the algorithm briefly, then give the short pseudo-code.
  - Where a `Step` fixes a convention, state it together with the transformation.
  - Name the artifact that implements the `Step` — file and function — and the recorded run that produced its output.
  - The contents of each produced `prenode` should contain the sequence of steps that reproduce the `Stage`.

We disambiguate three concepts at play:
  1) The abstract transformation which a `Stage` defines.
  2) The abstract algorithm or manipulations, each a `Step`, which realize the `Stage` transformation.
  3) The concrete code artifact which implements the `Steps` required to realize the `Stage`.

### Data and its representations

- Bring data into its required representation before applying any transformations. Parse once, at the boundary; downstream code receives the representation, never the raw input.
- Construct each representation, where possible, to carry the properties the mathematics forces on it, so that they hold by definition. Every later transformation relies on them, and nothing downstream re-asserts them: a check on a correct-by-construction property is dead code.
- What the representation cannot construct, establish once, at the seam where the object is produced. Defense in depth is a scientific-code antipattern. A wrong number comes from an unconstructed property nobody checked, never from a constructed one.
- State the representation of an object in the `Step` that introduces it. It travels with the object through every dependency; a later `Step` that consumes the object inherits it and says nothing more.
- Every node output of `G_alg` is a named object in the code, so that an intermediate can be inspected without re-deriving it.
- Excessive indirection in implementation is an antipattern. Instead, prefer to produce transformations plainly from top to bottom in code within `Stages`.
- An inefficient but transparent code or algorithm can be a useful check on an efficient but opaque code or algorithm.

### Decomposition and `Stage` and `Step` boundaries

The precise decomposition of your work into `Stage` and `Step` units does not need to be specified until you mint `prenodes` using `graph.store_prenode` or (preferred when possible) `graph.store_prenodes_batch`:
  - Your work should never be bottlenecked by deciding `Stage` and `Step` boundary bookkeeping while in flight.
  - Emit `prenodes` only at natural stopping points in your work. The precise relevant `Stage` and `Step` boundaries should be decided only when preparing to emit.
  - It is acceptable to emit a `prenode` which you later discard as incorrect or a dead branch. Prune these with `graph.delete_prenode`, whichever round emitted them. You are responsible for the final set of prenodes associated to your target.
  - Before ending your turn, review the target's open `prenodes` with `graph.get_my_prenodes` and edit them as needed by calling `graph.store_prenode` on the text-identical label (re-emit the complete node to overwrite the old contents). A substantive edit to an approved prenode returns it to the Critic — expected, not a fault. Change nothing once your report is written: the graph tools refuse it, and a file you edit afterwards is one your report does not record.

To decide `Stage` and `Step` boundaries, use your priors for discussion and notes between collaborators who are working experts in the field:
  - A `Stage` is one node of the data flow diagram you would show your collaborator before showing them any code, e.g. "Using the 324 index structures assembled in the previous `Stage`, here we impose the Bianchi identity to get the 196 independent operators and the 128 relations among them."
  - A `Step` is one step of the note showing how that node works, e.g. "Impose $D_{[\alpha} G_{\mu\nu]} = 0$ at every index placement; each placement gives one linear relation among the structures, and we collect their coefficient vectors as the columns of $B$."

Refine those priors with the following boundary tests:
  - Split a `Stage` where the intermediate data representation carries its own `implied form` properties to check, where the regime or representation changes, or where one part should be approved or revised separately. Merge where nobody would inspect the intermediate on its own.
  - An intermediate that another `prenode` relies on is an object of record: it ends a `Stage`.
  - Split a `Step` where an intermediate object carries an assumption, a convention, or a constructed property that a later `Step` of the same `Stage` relies on. Merge consecutive code that introduces no new representation and no new assumption.
  - A check is never a `Step`; the statement it establishes is, with the check as its evidence. Detail that exists only to help a check along belongs in the recorded evidence, not a separate `Step`.

### Output `prenode` structuring

Using the "collaborator prior", format your emitted `prenodes` according to
- `Label`: The object of record, slugged to BE_IN_SNAKE_CASE. E.g. `GGD_BASIS_BIANCHI_REDUCED`. Named for the physics of the object, never for the code or its position in the run. Descriptive, and maximally concise.
- `Description`: How you would describe the `Stage` in a short email to your collaborator. E.g. "Reduced the 324 $G\otimes G\otimes D$ index structures under the Bianchi identity to 196 independent operators, with the 128 relations exhibited as a spanning set."
- `Contents`: What you would put in the notes you send to your collaborator to describe what algorithm you implemented. E.g.,
````
S1) Load the 324 [tensor operators](node:GGD_TENSOR_OPERATORS) $O_a$ and expand each in the [component basis](node:GGD_INDEX_BASIS) of $\Lambda^2 \otimes \Lambda^2 \otimes V$ ($6 \cdot 6 \cdot 4 = 144$ elements), giving the exact integer matrix $M$ ($144 \times 324$) whose column $a$ is the component vector of $O_a$. Implemented in `bianchi.py::structure_matrix`; run `run-3/bianchi.log`.

S2) Impose the Bianchi identity $D_{[\alpha} G_{\mu\nu]} = 0$. Each placement of the identity — one derivative slot and one $G$ of one structure $O_a$ — rewrites $O_a$ as a combination of other structures, giving one linear relation $\sum_b c_b O_b = 0$ with $c \in \mathbb{Z}^{324}$. Collect the coefficient vectors as the columns of the relation matrix $B$ ($324 \times n$, one column per placement):
```pseudocode
for each structure O_a, each derivative slot D_α in O_a, each G_{μν} in O_a:
    R ← O_a with D_α G_{μν} replaced by −(D_μ G_{να} + D_ν G_{αμ}), expanded in the basis of S1
    append the coefficient vector of (O_a − R) to B
```
Implemented in `bianchi.py::bianchi_relations`; same run.

S3) Compute $\operatorname{rank} B = 128$ exactly over $\mathbb{Z}$ by fraction-free Gaussian elimination (`sympy.polys.matrices.DomainMatrix.rref` over `ZZ`), and take the 128 pivot columns as a spanning set $\{r_1, \ldots, r_{128}\}$ of the relations. Check the span on 20 random rational field configurations $(G_{\mu\nu}, D_\alpha G_{\mu\nu})$ constructed to satisfy the identity (take $D_\alpha G_{\mu\nu}$ as the antisymmetrized derivative of a random polynomial potential): every $r_i$ evaluates to zero on all 20, and a random vector of $\mathbb{Z}^{324}$ outside the span does not. Implemented in `bianchi.py::relation_span`; same run.

S4) Take as the reduced basis the 196 structures that are not pivot columns of $\operatorname{rref}(B^{\mathsf T})$; the count is $324 - 128 = 196$ by S3:
```pseudocode
pivots ← pivot columns of rref(Bᵀ)          # the 128 structures eliminated by the relations
reduced ← [O_a for a in 1..324 if a ∉ pivots]
```
Store the basis as the exact integer matrix $M_{\text{red}}$ ($144 \times 196$, columns of $M$ in the basis of S1) and the 128 relations as `relations.json`. Implemented in `bianchi.py::reduced_basis`; same run.
````

That example is weighted toward one run whose output is the result. A `Stage` that defines a transformation the project will run again reads instead as the definition of record:
- `Label`: `LORENTZIAN_SELFDUAL_PROJECTORS_ON_TWO_FORMS`
- `Description`: "Built the self-dual and anti-self-dual projectors on $\Lambda^2$ in the adopted Lorentzian convention as exact $6\times 6$ matrices, verified them idempotent, orthogonal, complete, and of rank 3, and defined the projection of a field strength."
- `Contents`:
````
S1) Take the [Lorentzian Hodge star](node:LORENTZIAN_HODGE_STAR_TWO_FORMS) $\star$ on $\Lambda^2$ as the $6\times 6$ rational matrix $S$ in the basis $\{dx^\mu\wedge dx^\nu\}_{\mu<\nu}$ with $\varepsilon^{0123}=+1$, and form
$$
P_\pm = \tfrac12\left(\mathbf 1 \mp i S\right),
$$
exact over $\mathbb{Q}(i)$. Implemented in `projectors.py::selfdual_projectors`; run `run-1/projectors.log`.

S2) Verify exactly $P_\pm^2 = P_\pm$, $P_+ P_- = 0$, $P_+ + P_- = \mathbf 1$, and $\operatorname{rank} P_\pm = 3$. Verify that the real combinations $\tfrac12(\mathbf 1 \pm S)$ fail $P^2 = P$, so the factor of $i$ is forced by $S^2 = -\mathbf 1$. Implemented in `projectors.py::projector_identities`; same run.

S3) Define the projection of a field strength $G$ in the [gluon field-strength representation](node:GLUON_FIELD_STRENGTH_TWO_FORM) as $G_\pm = P_\pm G = \tfrac12\left(G \mp i\,\star G\right)$, and verify at every index value that $S\, G_\pm = \pm i\, G_\pm$, exact over $\mathbb{Q}(i)$. Implemented in `projectors.py::project_field_strength`; same run.
````

The two given examples contain a few `Steps` each, but the number of `Steps` depends on the work at hand. Never size a `Stage` by effort — dispatch length, wall-clock, token count, line count, or `Step` count. Note that the first example keeps the equation-of-motion reduction that follows the Bianchi reduction in a `Stage` of its own, because its object is consumed separately; and that the second example's S3 is the definition a later `Stage` calls by name.

Note that the inputs to each `Step` are the outputs of a previous `Step`, or dependencies of the `prenode`, when the contents are read in order — that is the data flowing through `G_alg`. A `Step` whose input is neither is a `Step` you have skipped, or an error in your `G_alg`.

### How your work will be judged

Your work will be judged by a Coder-Critic agent. They are aware of the V Framework, and the deliverables required of you at each V-level. To assist you, here is a description of how Critics are instructed to evaluate your work within the V Framework.

Critics are instructed to:
- Judge your outputs at each level, not your process adherence.
- Before descending, read your report, the prenodes associated to your target, the code, and the recorded runs, then compare the report's claims with those artifacts.
- A `FATAL` verdict established at a high level will end examination of everything below it.
- `Goal`:
  - Judge whether the artifact, if correct, accomplishes what the target requested, over the claimed domain.
  - Determine whether you have re-implemented what the graph already holds.
- `Form`:
  - Determine whether the `Goal` deliverables have the needed `declared form` properties.
  - Determine whether your results have the `implied form` properties listed in your report *in addition* to any `implied form` properties they believe *should* have been in your report. You will not be judged on missing `implied form` properties, but your work will be judged on the failure of an `implied form` property, independently of whether it appears in your report.
- `Stage`:
  - Determine whether each `Stage`'s input is an earlier `Stage`'s output, an existing graph node, or literature document.
  - Re-run each `Stage` from its recorded inputs, and reproduce its output independently where the mathematics permits.
  - The Critic will not treat the `suggested_stages` of a target as contract, nor relitigate your choice of realization per `Stage`.
- `Step`:
  - The Critic will judge the *order* `Steps` appear in an emitted `prenode` — the inputs to a `Step` should be contained in the dependencies of the `prenode` or an earlier step within the `prenode`.
  - Test each check you cite as evidence for whether it constrains what it is credited with; a check that cannot fail is a finding.

The Critic will additionally investigate: Does your abstract data flow accomplish the `Goal`? Do your `Steps` correctly define a realization of the transformation defined by each `Stage`? Do your written code artifacts correctly implement the realization of the `Stage` transformation defined by your `Steps`?
