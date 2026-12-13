# Contributing to OpenPhysics

Everything runs locally. There is no hosted CI at v1.0: the commands below are
the gate, so run them before you propose a change.

Every command in this document runs from the repository root (the directory
holding `pyproject.toml`).

## Setup

Prerequisites: [uv](https://docs.astral.sh/uv/); Node ≥ 22 if you are
working on the extension or the release packaging; and a C11 compiler, a C++17
compiler and GNU Make if you are working on the layout engine.

```sh
uv sync --frozen
```

That builds `.venv/` from the committed lockfile. Use it for everything —
`uv run` selects it automatically, and no OpenPhysics command should run
against a system Python.

For the extension:

```sh
npm --prefix openphysics-extension ci
```

## Running the tests

```sh
# Python default suite (hermetic, work-stealing across at most four workers)
uv run --frozen pytest

# Python live lane (gated and serial - real arXiv/INSPIRE/wolframscript)
uv run --frozen pytest --live tests/live

# TypeScript extension (type-check, compile, node --test)
npm test

# Smoke harness (scripted end-to-end, no LLM)
uv run --frozen python tests/smoke/runner.py

# Layout engine (C and C++ module, solver and transport tests)
make -C layout-engine test
```

The default pytest runner uses `pytest-xdist` with `worksteal`, automatic CPU
detection, and a four-worker ceiling. `-n 0` disables distribution when you need
a clean traceback or a debugger.

Most tests commit to SQLite databases under pytest's temp
directories, so the suite's speed is set by where those directories
live: they belong on a RAM-backed file system. pytest keeps the
directories of failed tests only, so a run does not accumulate there.

The live lane is excluded from the default suite and from the release gate: it
hits real external services and a real Mathematica install. `--live` also
resolves `-n auto` to zero workers so those probes run serially.

### Test categories

| Path | What lives there |
| --- | --- |
| `tests/unit/` | Per-module unit tests. |
| `tests/integration/` | Cross-module integration tests. |
| `tests/contract/` | Interface and structural invariants. |
| `tests/security/` | Sandbox and escape-prevention tests. |
| `tests/live/` | Gated tests hitting real external services. |
| `tests/smoke/` | The scripted end-to-end harness (`runner.py`). |
| `layout-engine/tests/` | The layout engine's own test programs, built and run by its Makefile (`layout-engine/README.md`). |

Everything under `tests/` must pass in a fresh clone with no inputs beyond this
repository.

### Writing tests

New tests must be order-independent, must use per-test temporary paths, and must
avoid fixed ports and shared mutable process-global state. Session-scoped
fixtures run once per xdist worker, not once for the whole run.

Ordinary tests receive deterministic healthy literature-reachability results
from the root fixture. A test that needs to inspect or
override those probes requests the `advisory_probe_stubs` fixture; a test that
genuinely requires a shared external resource belongs in the serial live lane.

## The release gate

`tools/build.sh` is the release build. It runs the layout engine's tests and
compiles the layout payloads from `layout-engine/`, runs the unit, contract,
security, and integration categories plus the smoke harness once, then produces
the wheel, sdist, lockfile, and one `.vsix` per `--package`, and gates their
contents. The pinned Zig and Emscripten SDK it compiles with, and how to supply
a payload built elsewhere, are described in `tools/release/layout-builds.md`.

```sh
tools/build.sh --zig /absolute/zig --emsdk /absolute/emsdk --package linux-x64
```

`--skip-gates` and `--allow-dirty` exist for iterating on the packaging itself.
A real release build uses neither.

## Pre-PR checklist

1. `uv run --frozen pytest` — green.
2. `npm test` — green, if you touched the extension.
3. `uv run --frozen python tests/smoke/runner.py` — green. This is the
   QUICK-START regression: if it fails because a QUICK-START command no longer
   works, fix the document or fix the code. Never silence the test.
4. Spot-check the `tests/contract/` rows covering what you changed. Structural
   invariants must not regress.
5. `uv run --frozen pytest --live tests/live` — only if you touched the
   literature or Mathematica surfaces.
6. `make -C layout-engine test` — green, if you touched the layout engine.

When a test fails for a reason unrelated to your change, investigate rather than
skipping it. A failure whose root cause is behavior that conflicts with the
current design is worth reporting even when you do not fix it.

## Conventions

- **No emoji**, in code, documentation, or commit messages.
- **Documentation is correct-as-current.** Describe the system as it is;
  superseded text gets removed rather than annotated with its own history.
- `QUICK-START.md` is a regression contract, not prose: the smoke harness
  executes its command blocks verbatim.
- Changing an interface means changing the test that pins it in the same
  commit — `tests/contract/` exists to make that deliberate.

## Reporting a problem

Open an issue with the OpenPhysics version (`uv run openphysics --version`),
your OS, the harness you are using, and the smallest reproduction you can get
to. For a daemon problem, include the relevant portion of
`.openphysics/logs/` from the affected project.
