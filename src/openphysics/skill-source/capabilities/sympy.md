---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.sympy
kind: capability
capability_id: sympy
display_name: SymPy

pointer: "SymPy is the in-Python CAS for symbolic algebra. The parent Python skill file carries the exactness and equality gotchas."

max_words: 200
---

SymPy is the in-Python computer-algebra system: symbolic algebra, calculus,
equation solving. Idioms a physics derivation gets wrong unprompted:

- **Stay exact.** Build rationals with `Rational(1, 2)` or `S(1)/2`, and use
  `sympy.pi` / `sympy.sin`, never `math.pi` / a float literal — one stray float
  contaminates the whole expression to inexact.
- **Test math equality, not structure.** `a == b` is *structural* equality and is
  `False` for equal-but-differently-written expressions. Use `a.equals(b)`, or check
  `simplify(a - b) == 0`.
- **Declare assumptions.** `symbols('x', positive=True)` (or `real=True`) — without
  them simplifications like `sqrt(x**2) -> x` stall, because SymPy must stay correct
  for complex `x`.
- **Simplify with a targeted call.** Reach for `factor`, `cancel`, `together`,
  `trigsimp`, or `radsimp` for the transform you want; blanket `simplify()` is slow and
  its output form is unstable.
- **Cross to numerics with `lambdify`.** `f = lambdify(x, expr, "numpy")` compiles a
  symbolic expression to a fast array function. Keep the symbolic and numeric phases
  separate — derive symbolically, then lambdify once for evaluation.

Prefer the Mathematica capability over SymPy when it is available and the problem is
heavy symbolic integration, special functions, or large-expression `FullSimplify` —
Mathematica's engine is stronger there.
