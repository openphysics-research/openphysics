---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.propose_target
kind: guide
guide_id: propose_target
display_name: Propose a target
skill_summary: "The target form: what a Goal is, how Stages split, the fields, and a worked example. For the Assistant, Orchestrator, and Analyst."
readers: [orchestrator, assistant, analyst]
max_words: 750
---

### Filling out a target

A target records one commitment; a direction usually refines into several. A target is one `Goal`, and the `Goal` is where the user's direction enters the system: it carries what the user wants accomplished and every constraint they set, and nothing the executing role should own. Fill the fields so a working agent can execute without you.

Ground first: establish what already exists in the graph to ensure you do not recommend a commitment which would duplicate existing work.

To decide `Stage` and `Step` boundaries, use your priors for discussion between collaborators who are working experts in the field:
  - A `Goal` is the result you would quote to your collaborator to tell them the upshot, e.g. "Got the stress tensor 2-point function through order $e^4$".
  - A `Stage` is how you would tell your collaborator you did it, e.g. "I computed the 2-loop Feynman diagrams".
Refine your priors by:
  - If the `suggested_stages` for your `Goal` depend conditionally on the result of the Nth `Stage`, you should split into a `Goal` which terminates at that Nth `Stage`, and a `Goal` which continues the work.
  - A `Stage` is one subproblem, describable as: "given these available results, determine or establish this result".
  - Split a `Stage` where the argument turns to a different subquestion, changes assumptions or regime, or where one part should be approved or revised separately. A second method for the same subproblem is typically evidence for the same `Stage`, not a new `Stage`; for a code target, a second implementation the user wants as such is a deliverable, and then its own `Stage`.

Using the "collaborator prior", format `targets` according to
- `label`: a short plain-language name for the commitment, like a paper section title — e.g. `Bare 2-loop 2-point amplitude`. Not a slug: node labels are SNAKE_CASE, target labels are prose.
- `deliverables`: The `Goal`. State the result to be accomplished, not the activity, e.g. "The commutator $[X, Y]$", not "investigate the commutators of $X$". The graph holds mathematical content only — equations, derivations, definitions, assumptions, theorems — so a deliverable is a result the graph can hold; observations and method notes belong in the report. Specify `declared form` properties here, e.g. "All final commutators should be represented algebraically." A method the user specifies is part of the `Goal` and belongs here; a method you would choose yourself does not.
- `suggested_stages`: Advisory decomposition into `Stages`. Write each entry as an outcome ("given these available results, establish this result"), in dependency order; stay coarse where the mathematics is uncertain — the executing Author refines during the work. A measurement — a timing, a feasibility benchmark, a resource cost — is never a `Stage`; when the direction needs one, it is a deliverable the `Goal` carries.{{applies_when: {role: [orchestrator, assistant]}, If you do not have sufficient context, leave empty to route planning to the Analyst conditional on `make_plan_if_none_present`.}}
- `suggested_nodes`: Advisory subgraph the Author should be aware of or start from when beginning work.
- `suggested_artifacts`: Advisory source references (paths, DOIs, arXiv ids) the Author should be aware of or start from before beginning work. A source the work will take as authority must be buildable (`lit.list_papers`); `[do not build upon]` content enters the graph through re-derivation `Goals` only — specify in `deliverables` which precise equations or results from the artifact must be reproduced.
- `dependencies`: Targets whose completion gates this one. Encode ordering here, not in prose.
- `one_off_instructions`: Constraints holding for this target only, never standing guidance.
- `type` — `essential` sits on the direction's path; `stretch` marks work the program wants but no direction waits on.

NOTE: Writing instructions for *how* to execute the target into `one_off_instructions` is anti-pattern. Instead, focus on the *what* of the computation: the exit criteria and the context needed for the exit criteria to make sense (when that context is not already in a `suggested_nodes` reference).

Target fields carry the `Goal` and its constraints only: no strategy prescriptions the Author should own, and never the decide-statement — what a resolution would decide for the user stays in conversation.

Example target:
- label: `Bare 2-loop 2-point amplitude`
  - deliverables: "The bare 2-loop 2-point amplitude through $\mathcal{O}(\epsilon^0)$, assembled from the IBP-reduced coefficients and the expanded master integrals."
  - suggested_stages: "Given the integrand in `2_TO_2_INTEGRAND_2_LOOPS`, obtain the IBP-reduced master-integral coefficients." / "Given the coefficients and `2_LOOP_MASTER_INTEGRALS`, assemble the bare amplitude through $\mathcal{O}(\epsilon^0)$."
  - suggested_nodes: `2_TO_2_INTEGRAND_2_LOOPS`, `2_LOOP_MASTER_INTEGRALS`
  - dependencies: the target establishing `2_LOOP_MASTER_INTEGRALS`, if open
  - one_off_instructions: "Expand to $\mathcal{O}(\epsilon^0)$ only; renormalization is a later target."
