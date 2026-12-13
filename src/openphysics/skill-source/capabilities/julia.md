---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.julia
kind: capability
capability_id: julia
display_name: Julia

render_as_separate_skill_file: true
render_when_unattached: true

composes_capabilities: [symbolics, diffeq]

skill_summary: "Julia {{julia:version}} for numerical and scientific computing; run through the regular `Bash` tool."

pointer: "Julia is available locally with a project environment. Use the `openphysics-julia` skill for OpenPhysics use conventions."

behavior_rules:
  - behavior_rule.adhoc_dependencies_allowed
  - behavior_rule.adhoc_dependencies_restricted

provides_substitutions:
  - token: julia:version
    source_callable: openphysics.capabilities.julia.get_version
    formatter: openphysics.capabilities.julia.format_version_for_skill

max_words: 450
---

Julia is available locally: {{julia:version}}. Run scripts through the regular `Bash`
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
- The decision to stop lives in the script's top level; library code throws and never calls `exit`. For performance work read {{skill:performance}}; for code that runs on more than one rank, thread, or device, {{skill:parallel_codes}}; for a discretised field equation, {{skill:pde_solvers}}.
