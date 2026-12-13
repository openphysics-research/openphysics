# Routing a capability through your own command

Any capability that runs an external program — the Mathematica and Maple kernels,
the LaTeX engine — can run it through a **command of your own** instead of the
program on this machine. Set the capability's operating mode to **Script** in
Settings → Capabilities and give it a command; OpenPhysics then launches that
command in place of the local program, handing it the same arguments and input it
would have given the program directly. Your command does whatever routing it needs
— credentials, SSH, a scheduler, a cloud endpoint — and forwards to a real engine
that need not be local.

## Operating modes

Each of these capabilities has an operating mode:

- **Auto** — find the program on `PATH` and in the standard install locations
  (the default).
- **Binary** — point at the program's executable when it is not on `PATH`.
- **Script** — supply the command described here.

Binary mode changes *which* program runs; script mode changes *how* it is reached.

## The contract

When you set a command, OpenPhysics invokes:

```
<your command tokens>  <the exact arguments it would pass the local program>
```

and delivers the program by the capability's normal channel (see *What each
capability sends*). Your command must:

1. accept the same arguments and input OpenPhysics would give the local program,
2. do whatever routing or credential work it needs,
3. forward them to a real engine of the same kind,
4. return that engine's standard output and exit code **unchanged**.

OpenPhysics reads the result exactly as it would from a local program. Your
command is a transparent pipe: it never has to understand how the output is
framed, only to preserve stdout and the exit code.

## The command is an argv vector

A command is a list of tokens (argv), not a shell line — e.g.

```json
["/usr/local/bin/maple-remote"]
["python", "C:/tools/wolfram_remote.py"]
["ssh", "hpc.example.edu", "maple-on-cluster"]
```

The first token is the program; OpenPhysics resolves it the way a shell would
(a bare name is found on `PATH`; an explicit path is used as given; on Windows the
usual executable extensions apply). Supplying the launcher yourself — `python
script.py` rather than a bare `script.py` — keeps this portable: there is no
reliance on a shebang line or a Unix execute bit. The remaining tokens, then the
program's own arguments, are appended on every call.

## What each capability sends

The arguments and the way the program is delivered differ per capability. A
faithful command forwards both unchanged.

**Maple** (`cmaple`). Arguments: `-q`, the sandbox flags `-z -s` when the sandbox
is on, the resource limit `-T…`, and a `--secure-read=…` entry per trusted-library
path. The program — the capture-wrapped code — arrives on **stdin**; `cmaple -q`
with no file argument executes its stdin, so a faithful command can stream it
straight to a remote `cmaple`. Inline evaluation is fully transport-clean.

**Mathematica** (`wolframscript`). Inline evaluation passes `-code <code>`; the
program travels in the arguments, so it too is transport-clean. Running a saved
script passes `-file <path>`, naming a file on the local machine.

**LaTeX** (`pdflatex` / `xelatex` / `lualatex`). Arguments: the engine's compile
flags — `-no-shell-escape`, `-interaction=nonstopmode`, `-halt-on-error=0`,
`-draftmode`, `-jobname=…` — followed by the `.tex` file to build. The source is a
file in a working directory rather than stdin, and the engine resolves `\input` /
graphics relative to that directory. A routing command therefore reaches a remote
engine only if that working tree is reachable there too (a shared mount, or a
wrapper that copies it across); the common use is a local wrapper or an alternate
local engine. The configured engine name (one of the three above) selects the
flags; the command supplies the binary.

## Local files in saved scripts

Some calls name a file you wrote — Maple's `read "<path>"`, Mathematica's
`-file <path>` / `Get["<path>"]`, LaTeX's `.tex` sources. Only you know whether
that file exists on the far side, so making it reachable — copying it, mounting a
shared directory, or rewriting the path — is the command's responsibility. Inline
evaluation (the common Mathematica/Maple path) carries everything in the arguments
and stdin and needs no shared files.

## Environment

The command inherits this machine's environment, so it can read its own
credentials and configuration from it. In script mode Maple does **not** set
`MAPLE` or any library-path variable — there may be no local install to derive
them from, and a routing command does not need them. Mathematica and LaTeX set
nothing in any mode.

## Security

A command override is a deliberate trust escalation:

- OpenPhysics **passes** the sandbox flags but cannot guarantee enforcement it
  does not perform. A command that faithfully forwards them to a real engine
  preserves the sandbox on the far side. Settings shows the sandbox as *delegated*
  while a command is configured — the Maple/Mathematica kernel sandbox, or LaTeX's
  `-no-shell-escape` shell-out guard.
- The local pre-scan over your restricted-symbol list still runs here, before
  anything is sent, in every mode.
- Arguments that name **local paths** (`--secure-read=<dir>` for Maple) describe
  *this* machine. A remote setup normally configures its trusted libraries on the
  remote side and leaves the trusted-library list here empty.

## Readiness

A capability in script mode reports ready as soon as the command's first token
resolves. OpenPhysics does not probe the remote engine on every readiness check —
a command that cannot reach its engine surfaces that as an ordinary failure when
you run something, carrying the engine's own error.

## A worked example (Maple over SSH)

A wrapper that re-establishes the kernel environment on a cluster and streams the
program through:

```sh
#!/bin/sh
# maple-remote — forward OpenPhysics's flags + stdin to a cluster cmaple.
exec ssh hpc.example.edu \
  "MAPLE=/opt/maple LD_LIBRARY_PATH=/opt/maple/bin.X86_64_LINUX \
   /opt/maple/bin.X86_64_LINUX/cmaple $*"
```

Set Maple's mode to **Script** with command `["/usr/local/bin/maple-remote"]`.
Inline evaluation works as-is; saved scripts need their file present on the
cluster.
