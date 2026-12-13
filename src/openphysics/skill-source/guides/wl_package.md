---
# yaml-language-server: $schema=../schemas/skill-block-guide.schema.json
block_id: guide.wl_package
kind: guide
guide_id: wl_package
display_name: WL package
skill_summary: "Read when the deliverable is a Wolfram Language package or paclet rather than a script: layout, definitions, messages, state, loading, and tests."
readers: [calculator, calculator-critic, coder, coder-critic, reviewer]
max_words: 600
---

A script is a driver; a package is an interface: what it exports, how it fails, and what it keeps stable for the code that calls it.

# 1. Layout: usage first, implementation private

- Open with `BeginPackage["Name`"]`, declare every exported symbol with a `::usage` string before any implementation, then `Begin["`Private`"]`. The usage strings are the interface documentation; a reader learns the package from them without opening the body.
- Everything below `Begin["`Private`"]` is implementation. Only the symbols declared above escape; a helper that leaks into `Global`` is a defect.
- Names: public symbols are PascalCase with the package's prefix; private helpers are lowerCamel. One symbol is the interface to one function; options and sub-behaviours hang off it.
- Load implementation files in the order a calculation runs through them, so the file order is the pipeline.

# 2. Definitions

- Functions use `SetDelayed`; bare `Set` only for constants and the memo write `f[x_] := f[x] = …`. A delayed definition with an impure body re-evaluates every call.
- Keep definitions at top level, one clause per case, ordered from specific to general. A degenerate case is its own equation (`f[{}] := 1`), never a branch inside the general clause.
- Options: `Options[f] = {…}` beside the definition; read them once at the top of the body with `OptionValue`, into locals, and use the locals.
- Localize with `Module`; `Block` only where dynamic scoping is the point. `With` for values that are constants of the body.

# 3. Messages and failure

- Define `f::tag` messages next to the usage string. On failure: `Message[f::tag, …]` then return `$Failed` — a package function returns, the calling script decides whether to `Abort[]`.
- A `*Q` predicate returns `False` only when `False` is a legitimate answer to a well-posed question; when the question is ill-posed it messages and returns `$Failed`.
- A function that must never return unevaluated gets a fallthrough definition — `f[___] := (Message[f::args]; $Failed)` — so a wrong call fails loudly instead of echoing unevaluated; Mathematica orders it last whatever the definition order. A head meant to stay symbolic on some arguments gets none: the fallthrough would turn its inert form into an error. A global that must be initialized first is rebound to a definition that messages on read.
- Where a check is expensive, expose it as an option that is off by default, and state its cost and its false-positive behaviour in the usage string.

# 4. State

- No `Global`` state as the crossing medium between functions: arguments in, values out. A `$`-prefixed global is a documented switch only.
- Memoized tables are cleared before their definition changes; provide a `ClearName[]` if the package memoizes.
- Anything session-dependent — timings, `$SessionID`, random draws without `SeedRandom` — never selects an output.

# 5. Tests and loading

- A test file executes everything outside `VerificationTest` on load; keep setup inside the tests and inject values with `With`.
- Ship a `PacletInfo.wl`; the package loads by `Needs["Name`"]` after its directory is on `$Path`, or by `Get` with an absolute path where the kernel is sandboxed.
- The `CheckSyntax`-style hygiene (leaked symbols, `Global`` pollution) runs as a development check, off by default.
