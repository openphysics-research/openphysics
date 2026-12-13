---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.symbolics
kind: capability
capability_id: symbolics
display_name: Symbolics.jl
package_name: Symbolics

pointer: "Symbolics.jl is the Julia CAS. Its API differs from SymPy — the parent Julia skill file carries the equality and assumptions traps."

max_words: 220
---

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
