# Capability: Julia

Julia is available locally: julia 1.11.0. Run scripts through the regular `Bash`
tool — there is no OpenPhysics MCP tool for Julia.

## Environment and running

- Run `julia --project=<project>` (an absolute or working-directory path), so package
  resolution honors the project's `Project.toml` rather than the user's global
  environment.
- `Project.toml` + `Manifest.toml` are the environment record: `Pkg.add` under
  `--project` declares the package and pins exact versions — commit both so the
  environment reconstructs. Prefer the project's declared packages over ad-hoc adds
  mid-run. If a declared package fails to load, run `Pkg.instantiate` once.
- Header every script with a comment recording its stack: `VERSION` plus `Pkg.status()`.

## Reproducibility and correctness

- Seed the RNG explicitly: `Random.seed!(seed)`, or thread an explicit `rng =
  Xoshiro(seed)` through the draws. Record the seed.
- Compare floats with a tolerance: `isapprox(a, b; atol=…, rtol=…)` (the `≈` operator),
  never `==`.
- Write type-stable inner code — a function whose output type depends on runtime values
  defeats Julia's compiler. Check hot paths with `@code_warntype` (flags `Any` /`Union`
  in red) and time them with `@time` (or BenchmarkTools' `@btime` when the project
  declares it).

## LinearAlgebra and arrays

The stdlib `LinearAlgebra` plus native arrays are the numeric default: factorizations,
eigenproblems, linear solves. Arrays are column-major and 1-indexed — iterate the
leftmost index innermost for cache locality. For symbolic work see Symbolics below; for
differential equations see DifferentialEquations below.

## Failure and representation

- Parse the input once into a typed `struct` at the seam; let multiple dispatch be the guard — one method per argument type rather than a branch inside one method. Dispatch sees types, not values: a case set by a value is a branch, or a `Val`.
- `throw` a typed exception at a public seam and name the remedy in the message (LinearAlgebra's "Try wrapping it with `Hermitian(...)`"); `@assert` guards only your own invariants, and no flag strips it.
- A function that skips a check carries `unsafe_` in its name. Mark an elidable check with `@boundscheck` rather than removing it: it is skipped only for callers that opt out with `@inbounds`, and stays for everyone else.
- A switch is a top-level `const Bool` read in an `if`; the compiler folds the branch away. `@static if` is for conditions the parser must decide, such as the platform. Build an error message inside a hot function with `LazyString`, so its construction does not weigh on the function's compiled code.
- The decision to stop lives in the script's top level; library code throws and never calls `exit`. For performance work read the `openphysics-performance` skill; for code that runs on more than one rank, thread, or device, the `openphysics-parallel-codes` skill; for a discretised field equation, the `openphysics-pde-solvers` skill.

## Symbolics.jl

Symbolics.jl is Julia's computer-algebra system. Its API diverges from SymPy — the
traps below are where the SymPy reflex is wrong:

- **Declare with `@variables x y`.** There is **no assumptions system** — no `real=` /
  `positive=` as in SymPy. A variable is a generic symbolic `Num`; the closest control
  is a type annotation (`@variables z::Complex`). Do not expect assumption-driven
  simplification.
- **`==` does not compare — it builds.** On two symbolic expressions `a == b` returns a
  *symbolic equality*, not a `Bool` (using it in an `if` errors). For a real Boolean use
  `isequal(a, b)` — but note it is a **structural** check (same symbolic tree), not a
  mathematical one. To decide math-equality, `simplify` the difference and inspect the
  result rather than trusting `isequal` on unsimplified forms.
- **`~` is the equation constructor.** `lhs ~ rhs` builds an `Equation` (for systems,
  ODEs); it is not a comparison.
- **Simplify with `simplify` / `expand`.** `simplify` takes `expand=true` and
  `simplify_fractions=false` options. SymPy's `factor` / `trigsimp` have **no direct
  named analogues**; `simplify_fractions` is the near-`cancel`. Reach for
  `simplify`/`expand`/`simplify_fractions`.
- **Substitute with a `Dict`:** `substitute(expr, Dict(x => 1))`.
- **Cross to numerics with `build_function`** (the `lambdify` analogue): it compiles a
  symbolic expression into a fast callable; pass `expression=Val{false}` to get the
  function handle directly.

## DifferentialEquations.jl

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
