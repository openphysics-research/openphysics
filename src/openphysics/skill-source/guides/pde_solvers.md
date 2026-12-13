---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.pde_solvers
kind: guide
guide_id: pde_solvers
display_name: PDE solvers
skill_summary: "Discretised field equations — the physics seam, run inputs, manufactured solutions, conservation: read before the first code that integrates a PDE in time or solves one on a mesh."
readers: [calculator, calculator-critic, coder, coder-critic, reviewer]
max_words: 600
---

Three things set the structure of a solver: where the physics enters, what a run may change, and how the discretisation is verified apart from the physics it models.

# 1. The physics enters at one narrow seam

The update integrates the equations knowing nothing of the physics; a physics module supplies only the state, its transformations, and its source term. The seam is the `Form` of the state — conserved or primitive, converted once — plus one plug-in signature. Hold it: the update is then blind to the physics and the physics blind to the grid, each is checked alone, and substituting a solver is a change of one function rather than a second code.

# 2. What a run may change is kept apart from what it may not

Mesh and material properties, how to solve, and the fields are three different things, kept in three places, and the array dimensions everything must fit are fixed in one. Mesh, scheme, tolerances, refinement criterion, and the Courant number — the time step in units of the scheme's stability bound — are the recorded inputs of a `Stage`; a reproduction is from those, never from a script's defaults. The stability bound is computed from the current state with the Courant number an input; a fixed step is a stated choice. Where a convention could go either way — a grid-nesting rule, a sign — the rule in force is stated.

# 3. Verification is the mathematics, validation the physics

A manufactured solution with its source term derived symbolically exercises every term of the equations at once, and the order of accuracy on a refinement sequence is the diagnostic: the expected order confirms, one order lower points at the reconstruction or at the ghost-layer fill that applies the boundary conditions. The method is invasive — it lives in the code, not in a test added afterwards. Its blind spot: an algebraic source term converges at the same rate wrong as right, so `S(U)` is checked by direct comparison against an independent evaluation at sampled states. A verified result names the version it verified; a modified code is a new code. Validation decomposes the physical problem, not the source tree: one element of physical complexity first, then progressively larger couplings. Errors cancel in a whole-code comparison; a check at the seam decides what the end-to-end one cannot, and steps tested singly keep round-off from compounding.

# 4. Constructed properties

For a conservative scheme the total over the interior changes only by the boundary fluxes, to rounding; the discretisation constructs that, so a drift is a corruption, never a tolerance. Symmetry under reflecting the initial data, a steady state held exactly, positivity or realisability after each update, a discontinuity problem with a known solution, a diffusing Gaussian, a plane-wave dispersion relation — each names the corruption it catches. A floor or clamp that repairs a state is a change of scheme; if it exists it is named and counted, never a silent line in the loop.

# 5. No ambient state

The state a kernel reads is declared at its seam — the argument list or an explicit whitelist — and a routine's reads and writes are declared so that a missing declaration fails at startup rather than in the answer. A boundary condition or a unit conversion applied inside the update loop is a second, hidden scheme.
