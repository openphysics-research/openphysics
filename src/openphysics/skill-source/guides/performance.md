---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.performance
kind: guide
guide_id: performance
display_name: Performance
skill_summary: "Performance discipline for scientific code: read when a run's cost, not its correctness, is the problem."
readers: [calculator, calculator-critic, coder, coder-critic, reviewer]
max_words: 600
---

Correctness work stays where it is. What follows is where the time goes, and what may leave the hot path without changing what the code delivers.

# 1. Measure before blind fixes

- Profile the whole run and name the hot `Stage` (`@time` / `@profile`, `cProfile` / `%timeit`, `AbsoluteTiming` / `RepeatedTiming`, `CodeTools:-Usage`). Optimize that `Stage` and nothing else.
- Say which role the code you are changing plays — kernel, setup, or analysis — and set the correctness-versus-time trade for that role. A kernel loop and a setup routine are held to different standards on purpose; state which you are in.
- A performance measurement is a run-log fact: it goes in your report and `record_directory`, never into a `prenode`.

# 2. Take the checks out of the kernel

- Validate at setup boundaries and leave the inner loop bare: the seam checks run once per `Stage`, the kernel trusts them.
- Two tiers of assertion: always-on at seams; a compile-out tier (`-O`, `@static if`, `kernelopts(assertlevel)`, a top-level switch) only inside a hot loop, and only where you have counted that the always-on form costs something.
- A runtime property no type can pin — two arrays on the same grid, two tensors of the same rank — gets one cheap check reused at every call site rather than a slow one at a few.
- Exact arithmetic is the correctness default; when it is the bottleneck, evaluate at random rational or finite-field points and reconstruct, and keep the exact path as the check.

# 3. Make diagnostics cost nothing when nothing is wrong

- Defer construction of a message until it is printed (`SetAttributes[fcPrint, HoldRest]`, `LazyString`, `logging.debug("%s", x)`), so a verbose branch that is off costs one comparison.
- Gate verbosity behind one integer compare, graduated and documented; never behind a string match or a rebuilt expression.

# 4. Checked and unchecked pairs

- Where a check is expensive, offer both forms: the checked one is the default, the unchecked one carries the cost of skipping in its own name (`unsafe_…`, `@inbounds`, `check_finite=False`) and prices the risk in its docstring. Never silently remove the check from the only form.

# 5. Language levers

- Vectorize over arrays before writing a loop; write type-stable inner code (`@code_warntype`); reach for `Compile`, `evalhf`, or a compiled kernel only after the profile names the loop.
- Cache with a memo table only with a `Clear` discipline: a remembered value outlives the definition that produced it.
- Cache-aware iteration: innermost over the contiguous index (column-major in Julia, Fortran, and Mathematica packed arrays; row-major in NumPy).

# 6. Record the trade

- Comment a speed-versus-reproducibility trade at the decision point — an unpinned iteration order, a reduced tolerance, a dropped check — and say what it can change. Pin whatever selects the delivered answer; leave unpinned only what cannot change it.
