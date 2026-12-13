# Capabilities

The toolchains OpenPhysics lets agents use, and how you enable and point each one at the software on your machine. Find them under **Settings → Capabilities**; pick a capability to open its own panel. A **Re-scan environment** action at the top re-checks what is installed.

A computer-algebra system uses your own installed copy. OpenPhysics never ships one, and never asks for a license or an API key of its own.

## The three signals

Each capability carries three signals, shown on its card and in its panel.

- **Enabled** — your switch. A capability you turn off contributes nothing.
- **Available** — whether OpenPhysics found what it needs on your machine (the executable it looks for, resolved from your settings or your `PATH`). A card reads **enabled**, **enabled · N note(s)**, **not detected**, **off**, **availability unknown**, or **last checked** when the scan is stale. Where the path set for a capability's executable, in its settings or in an environment variable, could not be accessed, its readiness row names the path and the system's reason, and the card reads **could not be accessed**.
- **Active** — enabled *and* available. Only an active capability's tools and instructions reach the agent.

A fresh project enables every capability but Cartography, then disables the ones it cannot find on your machine — this runs once, at setup. Nothing turns a disabled capability back on for you. For a capability with an operating mode — Mathematica, Maple, or LaTeX — left in auto mode with nothing detected, the **Enable** switch is greyed, reading *unavailable until detected or overridden*; installing the tool, or pointing the capability at a binary or a routing command, makes the switch clickable again. Python, Julia, Git, and Literature keep an editable **Enable** switch throughout. In every case you turn the capability back on yourself.

When you enable or disable a capability, its set of agent tools changes, and a running provider session registered its tools when it started. Restart your AI provider's session so it picks up the new tool list. Changes to call settings such as the timeout apply to subsequent calls.

## How a capability finds its executable

The compute capabilities — Mathematica, Maple, and LaTeX — have an **Operating mode**:

- **auto** (the default) resolves the executable from your `PATH` and the standard install locations.
- **binary** uses a path you choose with **Choose…**, for a tool that is installed but not on your `PATH`.
- **script** uses a **Routing command** you set — a command that speaks the tool's command-line interface, for a kernel that runs elsewhere. For example, `ssh mathbox wolframscript` to reach WolframScript on another machine.

A mode whose field is empty falls back to auto with a warning. Python and Julia have interpreter settings on the command line. Julia looks for `julia` when you leave its interpreter unset.

## Mathematica

Symbolic computer algebra through `wolframscript`, with TeX rendering. It looks for **wolframscript**. If none resolves, the readiness row reads *Mathematica executable (wolframscript) is not detected on your system.* A resolved install that will not run reads *… resolves to … but does not run — the install is present and broken, so calls to it would fail.* If Wolfram is installed but unlicensed, a warning says so and adds that calls keep being attempted, so it clears on the first one that succeeds once you activate the install.

Settings: the operating mode and binary path or routing command; **Timeout (s)** (empty means no bound); **RAM limit (MB)**; **Max concurrent evaluations**; **Warm kernel pool** with its count, idle timeout, and poll rate. **Keep kernels standing** starts the pool when a session opens and keeps it available while idle. The panel also offers **Sandbox**, which restricts filesystem, process, and network operations, and **Trusted library dirs**, the roots a sandboxed evaluation may read from. In script mode the routing command is responsible for passing the sandbox restrictions on to the kernel. The timeout defaults to 300 s and the RAM limit to 4096 MB. Turning the sandbox off warns that evaluations may reach filesystem, process, or network functions.

A call that runs past the timeout fails inside whichever subagent made it, and that subagent cannot raise the ceiling — the timeout is one of the settings only you can set. So OpenPhysics reports the timeout to your main chat thread: the report names the capability, how many calls have timed out, and the ceiling in force, and leaves the decision to you. Setting **Timeout (s)** is the answer; timeouts recorded before you set it stop being reported.

## Maple

Symbolic computer algebra through the Maple kernel (`cmaple`), with TeX rendering. It looks for **cmaple**; the not-detected and present-but-broken messages read as Mathematica's do. Unlike Mathematica, an unlicensed Maple refuses every call until the license is fixed, so its readiness warning directs you to fix the license. On macOS the install hint points at your `Maple.framework` directory.

Settings mirror Mathematica's: operating mode and binary path or routing command, timeout, RAM limit, max concurrent evaluations, the warm kernel pool, **Sandbox** (the kernel's own secure mode), and **Trusted library dirs** — with a timeout default of 60 s and a RAM limit of 4096 MB.

## LaTeX

LaTeX compilation, for rendering and for exporting a write-up. The agent gets a tool that runs the TeX engine with the right flags and returns the parsed log, and a tool that scaffolds a new document from the house style. It has the operating mode and executable controls; no other settings in the panel.

## Python

A Python interpreter for agent-run scripts. The interpreter is the project's own `.venv`, created when the project is initialized with Python enabled and built from the OpenPhysics runtime's Python for this machine — so agents get a working Python whether or not one is installed on your system, and the packages you install are the ones they see. Two readiness rows report it: one for the Python the environment is built from, one for the environment itself. Use the Python panel to manage the environment and its packages. `capabilities.python.interpreter`, empty by default, chooses the Python the environment is built from; you set it on the command line (`openphysics settings patch capabilities.python.interpreter <path>`), and a change takes effect the next time the environment is created.

The panel's **Environment** section carries a **Rebuild environment** button, which recreates the `.venv` on its intended base build and reinstalls the packages it held. It records the current package list first, recreates the environment, and reinstalls package by package, so one bad pin cannot stop the rest. The row reports the outcome:

- while it runs: *Rebuilding the project's Python environment…*
- on success: *Rebuilt the project's Python environment; N package(s) reinstalled.*
- when some fail: *Rebuilt the project's Python environment. N package(s) could not be reinstalled: «names». The recorded list is at «path».*
- when it cannot read the list, so nothing is touched: *Could not read the current package list, so the environment was left as it is.*
- when the environment could not be recreated: *The project's Python environment could not be recreated. The recorded list is at «path».*

The environment's readiness row can also warn about the build itself. One warning appears when the `.venv` was built on a foreign-architecture Python — an Intel (x86_64) build on Apple Silicon, or an x64 build on an ARM64 PC — so it runs translated and slower; the warning tells you to rebuild it on the native build. The other appears when a rebuild was interrupted partway: it says the packages have not been reinstalled and that rebuilding again reinstalls them from the recorded list.

Python offers two packages, shown under **Packages** in its panel:

- **SymPy** — symbolic mathematics.
- **mpmath** — arbitrary-precision arithmetic.

Each package has its own switch and an availability badge: **available** when present in the project environment, or **not detected** with an **Install…** button that installs it into that environment and records the pin in `requirements.txt`. A package whose environment cannot be probed shows a note rather than a blank.

## Julia

A Julia interpreter for agent-run scripts, parallel to Python. It looks for `julia`. Julia offers two packages under **Packages**:

- **Symbolics.jl** — symbolic mathematics.
- **DifferentialEquations.jl** — differential-equation solving.

Their Install action adds the package to the project's Julia environment (`Project.toml`). Julia keeps packages in the shared depot, so there is no project venv.

## Git

Version control on the project repository. There are no agent tools here; Git is part of the workflow itself — when the Git capability is active, a *Critic*'s report that closes a review round commits the author's work, and completing a target tags that commit. With **Max critic rounds** at 0 no *Critic* reports, so no round is committed.

Its panel carries the committer identity:

- **Use global git identity** commits as the name and email configured on your machine. It is offered only when your machine has an identity to inherit.
- With it off, **Committer name** and **Committer email** set a project-specific identity; while the global switch is on, these are kept but not applied.

A note states who commits are authored as. A project committing under the `OpenPhysics <openphysics@localhost>` placeholder raises a tier-4 Attention item asking you to set a real identity.

## Literature

Literature search and citation lookup. While enabled, it reaches **arXiv** and **INSPIRE**; **Scholar** is opt-in and off by default. Scholar has no panel control: it is the config value `capabilities.literature.scholar_enabled`, set on the command line or by an agent (a change to an existing project value comes to you for approval). The *Scout* uses this capability to build the catalog, and readiness reports each service's reachability separately, since arXiv is INSPIRE's fallback.

Its one panel setting is **New registrations**: whether a newly registered paper may be built upon directly (`buildable`) or must be re-derived first (`do_not_build`); set it per paper afterwards. How papers enter a project is covered in [Literature](../understanding/literature.md).

## Cartography

Computes the cluster map of your graph. Cartography is off by default and has no panel control: it is the config value `capabilities.cartography.enabled`, set on the command line or by an agent (it applies at once). Its suggestion threshold is the config value `capabilities.cartography.suggest_when_unclustered_count_exceeds` (default `50`). A new project staffs no *Cartographer*; adding one is a change to the roster, made on the command line as [Staffing](staffing.md) describes. The map itself is the [Cluster Graph](cluster-graph.md).

---

[Front page](../README.md) · **Previous:** [Settings](settings.md) · **Next:** [Staffing](staffing.md)

**See also:** [Settings](settings.md) · the [Cluster Graph](cluster-graph.md) · [Literature](../understanding/literature.md) · [Troubleshooting](../troubleshooting.md) · [glossary](../understanding/glossary.md)
