---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.python
kind: capability
capability_id: python
display_name: Python

render_as_separate_skill_file: true
render_when_unattached: true

composes_capabilities: [sympy, mpmath]

skill_summary: "OpenPhysics conventions and best practices for Python {{python:version}} scripting, numerical computation, and prototyping."

pointer: "Python is available locally with standard scientific libraries. Use the `openphysics-python` skill for OpenPhysics use conventions."

behavior_rules:
  - behavior_rule.adhoc_dependencies_allowed
  - behavior_rule.adhoc_dependencies_restricted

provides_substitutions:
  - token: python:version
    source_callable: openphysics.capabilities.python.get_version
    formatter: openphysics.capabilities.python.format_version_for_skill
  - token: python:uv_command
    source_callable: openphysics.capabilities.python.get_uv_command
    formatter: openphysics.capabilities.python.format_uv_command_for_skill

max_words: 550
---

The project's Python environment is `{{python:version}}`; run every script
with exactly that interpreter. Run scripts through the regular `Bash` tool —
there is no OpenPhysics MCP tool for Python.

## Environment and running

- Run the interpreter directly for stdlib and pre-installed work.
{{applies_when: { state.allow_adhoc_dependencies: true },- Add third-party packages to the project venv at the **project root**, never under a target's
  working directories. Use uv as `{{python:uv_command}}` — an absolute path there
  means uv is not on your PATH; use the path as the command. The environment already
  exists at `<project>/.venv`; add a package with
  `{{python:uv_command}} pip install --python <project>/.venv/bin/python <pkg>`. Record each pin in
  `<project>/requirements.txt` (`pkg==version`; `{{python:uv_command}} pip freeze` lists every pin) — the
  venv holds the environment, `requirements.txt` reconstructs it. Never install
  anywhere else: no system or `--user` installs, no venv in `calculations/` or
  scratch directories. `<project>/.venv` is the only environment, shared by every
  agent.}}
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
- A checkpoint or expensive self-check sits behind one module-level constant read once at the top of a `Stage`, never inside a loop. For performance work read {{skill:performance}}; for code that runs on more than one rank, thread, or device, {{skill:parallel_codes}}; for a discretised field equation, {{skill:pde_solvers}}.
