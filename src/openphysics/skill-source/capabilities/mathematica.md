---
# yaml-language-server: $schema=../schemas/skill-block-capability.schema.json
block_id: capability.mathematica
kind: capability
capability_id: mathematica
display_name: Mathematica

render_as_separate_skill_file: true
render_when_unattached: true

skill_summary: "Mathematica {{mathematica:version}} for symbolic algebra and numerical evaluation."

pointer: "Prefer Mathematica for symbolic mathematical work over other tools. The `openphysics-mathematica` skill contains OpenPhysics use rules and best practices."

pointer_overrides:
  - pointer: "Mathematica backs exploratory spot-checks — a special case, a limit, a numeric sanity check — at sketch precision, not record precision. The `openphysics-mathematica` skill contains OpenPhysics use rules; read it before your first call."
    applies_when:
      state.bundle_has_assistant: true

provides_tools:
  - evaluate_wolfram
  - run_wolfram_script
  - list_wolfram_libraries

behavior_rules:
  - behavior_rule.never_assume_libraries_loaded

provides_substitutions:
  - token: mathematica:libraries
    source_callable: openphysics.capabilities.mathematica.list_libraries
    formatter: openphysics.capabilities.mathematica.format_libraries_for_skill
  - token: mathematica:version
    source_callable: openphysics.capabilities.mathematica.get_version
    formatter: openphysics.capabilities.mathematica.format_version_for_skill
  - token: mathematica:timeout
    source_callable: openphysics.capabilities.mathematica.get_timeout_seconds
    formatter: openphysics.capabilities.mathematica.format_timeout_for_skill

max_words: 1250
---

Mathematica {{mathematica:version}}.
- Runs a stateless kernel — no definitions carry between calls.
- Use `evaluate_wolfram` for short expressions and quick checks.
- Use `run_wolfram_script` to execute multi-step computations from a `.wl` script. A script that finishes evaluating normally returns its **last expression**. Use `Print[...]` to include additional output.
- A run that exits cleanly before returning a value still reports success. Its output includes anything it printed, and a note says the run ended before it returned a value.
- `output_form`: `plain` (default, Mathematica `InputForm`) or `tex` (Mathematica `TeXForm`). A script returns a string as written and an empty result for `Null`. The output form applies to its other results, to inline expressions and to each non-string `Print` argument. A string prints as written. So a formatting wrapper (`NumberForm`, `StringForm`, `Row`, `TableForm`) prints as code unless you convert it with `ToString[…]` first, and an object Mathematica abbreviates on screen (a plot, an interpolating function) prints in full.

## Libraries

Select libraries by name with `libraries=[...]` in `evaluate_wolfram` calls — values must be exact contexts from `list_wolfram_libraries()`, including trailing backtick. A library load does not persist to the next call.

- Package bootstrap globals such as `$FeynRulesPath` are auto-initialized when `libraries=[...]` is used.
- Collection packages require child contexts such as `xAct\`xTensor\`` rather than parent collection names like `xAct\``.
- Example:
```
evaluate_wolfram(
  expression="DefManifold[M, 2, {a, b}]; ManifoldQ[M]",
  libraries=["xAct`xTensor`"])
```
- Trusted libraries discovered on this machine at startup:

{{mathematica:libraries}}

## Sandbox

The kernel is sandboxed. Guarded reads such as `OpenRead`, `Import` and `ReadString` can read paths under the trusted roots. The trusted read roots are the Wolfram installation and base directories (`$InstallationDirectory`, `$BaseDirectory`) plus the directories in the `trusted_library_dirs` setting — registered libraries live there, and the user can add more — and the project working trees: `calculations/`, `code/`, and the record directories under `.openphysics/record/`, which hold your `shared_directory` and `record_directory`. A local kernel can also read and write its private temporary directory when one is available. The directory is removed when the call ends. Guarded writes allow the working trees and that directory, and refuse links out of them and paths containing a `..` component. Path-less file and directory creators require `$TemporaryDirectory` to be the private directory or one of its descendants and `$TemporaryPrefix` to be strictly below it. The default sandbox blocks network calls. The installed front end can start with its fixed arguments. The sandbox blocks other process launches and refuses command filenames. `CreateArchive` checks every source against the read roots and the destination against the write roots. Directory sources are checked one level at a time, and directory links are refused. `ExtractArchive` is blocked because ArchiveTools writes entries in native code. TeX, PDF, PNG and SVG exports, `Rasterize` and `UsingFrontEnd` can use the installed front end. Local subkernel startup is refused at `LinkLaunch`. ZIP and XLSX exports are refused when J/Link tries to start Java. CSV, JSON, HDF5 and MX exports work. An `Image` can be exported to PNG or GIF without the front end. The functions that list or inspect paths (`FileNames`, `FileType`, `DirectoryQ`, `FileExistsQ`, `FileByteCount`, `FileDate`) and the host queries (`Environment`, `GetEnvironment`, `SystemInformation`) are refused when they appear in your code: do not enumerate or probe paths — read known paths under the trusted roots.

To load a package directly, use `Get["/absolute/path/pkg.wl"]` or use `Needs["Ctx\`"]` after adding its directory to `$Path`. These calls run the package's code, so use a package you trust. Do **not** wrap the load in `OpenRead`/`Import` streams: those are blocked outside trusted roots, and `.wl`/`.m` package sources are ASCII (escaped `\[Alpha]`-style symbols), so plain `Get` parses them correctly with no encoding driver.

## Reproducibility

When writing `.wl` scripts and running them with `run_wolfram_script`:
- Outputs are automatically recorded by OpenPhysics for provenance to `<script-dir>/outputs/<script>-<timestamp>.txt`.
- When using any `Random*`, always use `SeedRandom[$OpenPhysicsSeed]` at the top of your script. OpenPhysics will choose a random integer for the seed and record it for provenance.
- A blanket `ClearAll["Global`*"]` will clear `$OpenPhysicsSeed` and is not necessary at the top of a script since every kernel is fresh.
- If you require multiple runs with a controlled seed, set the value of `$OpenPhysicsSeed` at the top of your script.

## Time and memory bounds

Every call runs under the capability's Timeout setting
(`capabilities.mathematica.timeout_seconds`, currently {{mathematica:timeout}}) and RAM
limit (`ram_limit_mb`, default 4096 MiB). Pass `timeout=` on
`evaluate`/`run_script` to bound one call more tightly; a longer request clamps
to the setting — when routine work needs more, ask the user to raise Timeout in
Settings → Capabilities. Do not route around a timeout through Bash: the
automatic run records capture tool calls only. A call stopped by the timeout or
the RAM limit returns what it had printed up to then. A result that reports
kernel messages is unverified until you have inspected them — the kernel may
have returned an unevaluated or degraded form.

## Symbolic correctness

- Stay exact for as long as possible: `Pi`, `E`, `Sqrt[2]`, rationals — and `Rationalize` inexact inputs at the boundary. Premature `N[]` poisons downstream simplification.
- Blind `FullSimplify` is anti-pattern and leads to long runtimes on large expressions. Always prefer simplification strategies that leverage known analytic structure, e.g. `Collect`.
- Simplify with a target under explicit assumptions: `Together`, `Cancel`, `Factor`, `TrigReduce`, or `FullSimplify[expr, Assumptions -> ...]`. Bare `Simplify` with no assumptions canonicalizes toward the wrong branch — declare domains (`x > 0`, `n ∈ Integers`) instead of accepting a conditional result silently.
- Compare numerics with a tolerance, never exact equality: `Chop[a - b]` or `Abs[a - b] < tol`, with the tolerance stated.
- Bridge symbolic → numeric deliberately: `N[expr, precision]` for one-off checks, `Compile` for hot numeric loops. Cross-check a closed form against its numeric evaluation at representative parameter values before reporting it.

## Failure and representation

- Signal failure with `Message[f::tag]` followed by `Abort[]` in a script, or by returning `$Failed` from a package function; a `*Q` predicate returns `False` only when `False` is a legitimate answer, and aborts when the question is ill-posed.
- An unmatched call echoes unevaluated with no diagnostic. A function that must never return unevaluated gets a fallthrough definition — `f[___] := (Message[f::args]; Abort[])` — which Mathematica orders last whatever the definition order, so it fires only when no specific definition and no `Condition` matched. A head that is meant to stay symbolic on some arguments gets none. Rebind a global that must be initialized first to a definition that aborts on read.
- Let pattern dispatch be the guard: head patterns on arguments, a degenerate case as its own equation (`f[{}] := 1`) rather than a branch, a `Message` inside the rule's own `Condition`. `Confirm`/`Enclose` catch an internal failure and throw to the nearest `Enclose`.
- Definitions use `SetDelayed`; bare `Set` only for constants and the memo write `f[x_] := f[x] = …`. Localize with `Module`; `Block` merely makes a name collision unlikely. A delayed definition with an impure body (`y := RandomReal[]`) re-evaluates on every use.
- The kernel is stateful within a script: `Clear` a memoized function before redefining it, `ClearAll` a symbol before redefinition, and reset package state you set (`FCClearScalarProducts[]`). A test file executes everything outside its tests on load; inject values with `With`.
- A checkpoint or expensive self-check sits behind one top-level switch resolved once, never inside a loop; graduated verbosity behind one integer compare with `HoldRest` on the printer.
- Calculations in the FeynCalc/FeynArts family: read {{skill:amplitudes_toolchain}} before the first call. A package deliverable: read {{skill:wl_package}}. Performance work: {{skill:performance}}.
