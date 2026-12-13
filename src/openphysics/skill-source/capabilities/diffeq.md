---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.diffeq
kind: capability
capability_id: diffeq
display_name: DifferentialEquations.jl
package_name: DifferentialEquations

pointer: "DifferentialEquations.jl (SciML) solves ODE/SDE/DAE/PDE systems. The parent Julia skill file notes solver and tolerance discipline."

max_words: 180
---

DifferentialEquations.jl (the SciML ecosystem) solves ODE, SDE, DAE, and
discretized-PDE systems. The workflow: define the problem (the RHS function, initial
state, and time span), pick a solver, then `solve`.

- **Match the solver to the problem.** A stiff system solved with a non-stiff explicit
  method silently takes tiny steps or diverges. When stiffness is unknown, use an
  auto-switching solver rather than guessing, and say which you chose and why.
- **Set tolerances deliberately.** `abstol` / `reltol` govern accuracy; the defaults are
  loose for scientific work. Tighten them and confirm the result is stable under a
  further tighten — an answer that moves when you halve the tolerance has not converged.
- **State the physics checks.** Conserved quantities (energy, norm) should hold to
  tolerance over the integration; report the drift.
