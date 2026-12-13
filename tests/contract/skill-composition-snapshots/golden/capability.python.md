# Capability: Python

The project's Python environment is `<project>/.venv/bin/python (Python 3.12.0)`; run every script
with exactly that interpreter. Run scripts through the regular `Bash` tool —
there is no OpenPhysics MCP tool for Python.

## Environment and running

- Run the interpreter directly for stdlib and pre-installed work.
- Add third-party packages to the project venv at the **project root**, never under a target's
  working directories. Use uv as `uv` — an absolute path there
  means uv is not on your PATH; use the path as the command. The environment already
  exists at `<project>/.venv`; add a package with
  `uv pip install --python <project>/.venv/bin/python <pkg>`. Record each pin in
  `<project>/requirements.txt` (`pkg==version`; `uv pip freeze` lists every pin) — the
  venv holds the environment, `requirements.txt` reconstructs it. Never install
  anywhere else: no system or `--user` installs, no venv in `calculations/` or
  scratch directories. `<project>/.venv` is the only environment, shared by every
  agent.
- Keep load-bearing work in script files under the working directories your brief assigns.
- Header every script with a comment recording its stack: the Python version plus the versions of load-bearing packages (`numpy.__version__`, …).

## Reproducibility and numerical correctness

- Seed PRNGs explicitly and record the seed: `rng = np.random.default_rng(seed)`, then
  draw from `rng`. The bare `np.random.*` globals are not reproducible across runs.
- Compare floats with a tolerance: `np.allclose(a, b)` for arrays, `math.isclose(a, b)`
  for scalars. `==` on floats is a silent trap.

## NumPy / SciPy

NumPy and SciPy are the numeric default: array math, linear algebra, quadrature,
optimization, special functions. Vectorize; drop to explicit loops only when the
algorithm needs them.

## Failure and representation

- Parse the input once, at the point it enters the calculation, into a structure whose properties are checked there — a `dataclass` whose `__post_init__` checks what its annotations do not enforce, or an array through `np.asarray(x, dtype=…)` with its shape asserted. Downstream code takes the structure, never the raw input.
- Raise a typed exception at a public seam (`ValueError`, `LinAlgError`); a bare `assert` guards only your own invariants — it is stripped under `-O`, so it is never input validation. Attempt the operation and handle the failure rather than pre-checking for it.
- NumPy's factory default warns and continues on divide, overflow, and invalid: run load-bearing array numerics under `with np.errstate(divide="raise", over="raise", invalid="raise"):` — leave underflow at its default, since denormals arise in correct code — or check `np.isfinite` at the seam (SciPy's `check_finite` idiom). `errstate` governs NumPy floating-point operations only; Python scalars raise on their own.
- The decision to stop lives in the runner (`if __name__ == "__main__":`); library code raises or returns a status and never calls `sys.exit`.
- A checkpoint or expensive self-check sits behind one module-level constant read once at the top of a `Stage`, never inside a loop. For performance work read the `openphysics-performance` skill; for code that runs on more than one rank, thread, or device, the `openphysics-parallel-codes` skill; for a discretised field equation, the `openphysics-pde-solvers` skill.

## SymPy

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

## mpmath

mpmath is arbitrary-precision floating point: use it to cross-check a double-precision
result at higher precision, or where catastrophic cancellation makes 64-bit floats
untrustworthy.

- Set working precision with `mp.dps` (decimal digits) or `mp.prec` (bits) before
  computing; it is global interpreter state, so set it explicitly rather than assuming.
- Build values from mpmath constructors (`mpf`, `mpc`, `mpmath.pi`) — feeding a Python
  float in already discards precision at that point.
- A stable result should agree across two precisions (e.g. 15 vs 50 digits); divergence
  flags an ill-conditioned computation, not just rounding.
