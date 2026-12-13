# Capability: Maple

Maple 2026.0.
- Runs a stateless kernel — no definitions carry between calls.
- Use `evaluate_maple` for short expressions and quick checks.
- Use `run_maple_script` to execute multi-step computations from a `.mpl` script. Return value is the **last expression** of the script; use `print(...)` to surface additional return values.
- `output_form`: `plain` (default, Maple syntax) or `tex` (LaTeX via Maple `latex`).

## Libraries

Select libraries by name with `libraries=[...]` in `evaluate_maple` calls — values must be exact library names from `list_maple_libraries()`. A library load does not persist to the next call.

Trusted libraries discovered on this machine at startup:

_No trusted Maple libraries discovered on this machine._

## Sandbox

The kernel runs in Maple's secure mode. A file read passes only under a trusted read root — the directories in the `trusted_library_dirs` setting and the project working trees: `calculations/`, `code/`, and the record directories under `.openphysics/record/`, which hold your `shared_directory` and `record_directory`. A file write (`save`, `fopen`, `writeto`, `fprintf` to a file, …) passes only under those working trees. `system`, `ssystem`, `FileTools`, sockets, and external-code loading are blocked.

## Reproducibility

When writing `.mpl` scripts and running them with `run_maple_script`:
- Outputs are automatically recorded by OpenPhysics for provenance to `<script-dir>/outputs/<script>-<timestamp>.txt`.
- When drawing random values, always use `randomize(OpenPhysicsSeed)` at the top of your script. OpenPhysics will choose a random integer for the seed and record it for provenance.
- If you require multiple runs with a controlled seed, set the value of `OpenPhysicsSeed` at the top of your script.

## Time and memory bounds

Every call runs under the capability's Timeout setting
(`capabilities.maple.timeout_seconds`, currently 60 s) and RAM
limit (`ram_limit_mb`, default 4096 MiB). Pass `timeout=` on
`evaluate`/`run_script` to bound one call more tightly; a longer request clamps
to the setting — when routine work needs more, ask the user to raise Timeout in
Settings → Capabilities. Do not route around a timeout through Bash: the
automatic run records capture tool calls only. A result that reports kernel
messages is unverified until you have inspected them — the kernel may have
returned an unevaluated or degraded form.

## Symbolic correctness

- Stay exact for as long as possible: `Pi`, `exp(1)`, `sqrt(2)`, rationals — and `convert(x, 'rational')` inexact inputs at the boundary. Premature `evalf` poisons downstream simplification.
- Blind `simplify` is anti-pattern and leads to long runtimes on large expressions. Always prefer simplification strategies that leverage known analytic structure, e.g. `collect` or `normal`.
- Simplify with a target under explicit assumptions: `normal`, `factor`, `combine`, `radnormal`, or `simplify(expr) assuming ...`. Bare `simplify` with no assumptions canonicalizes toward the wrong branch — declare domains (`x > 0`, `n :: integer`) instead of accepting a conditional result silently.
- Compare numerics with a tolerance, never exact equality: `abs(evalf(a - b)) < tol`, with the tolerance stated. `Digits` sets working precision; state it when it matters.
- Bridge symbolic → numeric deliberately: `evalf[digits](expr)` for one-off checks, `evalhf` for hot hardware-float loops. Cross-check a closed form against its numeric evaluation at representative parameter values before reporting it.

## Failure and representation

- Parse the input once at the seam and let parameter types be the guard: `proc(A::Matrix, n::posint)` rejects a wrong argument before any work runs, cheaply.
- Signal failure with `error "…"`; catch only in the runner, with `try … catch … end try`, and decide there. Library procedures raise and never `quit`.
- Parameter types are checked always. Local and return-type assertions (`local x::integer`, `proc(…)::Matrix`) are checked from `kernelopts(assertlevel=1)`, and `ASSERT(cond, "…")` — your own invariants — only at `assertlevel=2`: Maple's compile-out tier. Set it once at the top of a script, never inside a loop.
- A package is a `module()` with `export` for its interface and `local` for the rest. For performance work read the `openphysics-performance` skill.
