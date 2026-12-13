# Where things are

Two maps: where OpenPhysics installs its own software, and what lives inside a project folder.

## The install home

When you finish installing, OpenPhysics downloads its runtime into one folder. You can change the location before installing; the default per operating system is:

| System | Default install home |
| --- | --- |
| Windows | `%LOCALAPPDATA%\openphysics\` |
| macOS | `~/Library/Application Support/openphysics/` |
| Linux | `~/.local/share/openphysics/`, or `$XDG_DATA_HOME/openphysics/` if `XDG_DATA_HOME` names an absolute path |

The backend install folder contains:

```text
<install home>/
  venv/          the OpenPhysics runtime (Python and its libraries)
  venv.prev/     the previous runtime, restored by Roll Back Last Update
  python/        the Python it runs on
  bin/           the pinned uv tool OpenPhysics uses to install the runtime
  cache/         the package cache
  logs/          install and update logs
  state.json     a record of what was installed
```

**OpenPhysics: Remove Installed Files…** removes the installed software and caches; your projects are untouched. Two files that control graph layout remain under `cache/layout/execution/`, so that a project engine still open cannot restart graph layout during removal. A successful reinstall enables graph layout again. If a graph layout is running, let it finish and retry removal.

## The project folder

A project is the folder you set up. Its layout:

```text
<your project>/
  CLAUDE.md / AGENTS.md   your AI provider's entry file, with one region OpenPhysics manages
  user-notes/             your own notes; agents read them on request and never write here
  write-up/               the drafted write-up (the Writer and Editor own it)
  calculations/           one working folder per target revision, for a Calculator's latest work
  code/                   one folder per target revision, for a Coder's runnable code
  literature/             one folder per registered paper (its source, PDF, and citation)
  .venv/                  the project's Python environment
  .python-version         the Python version that environment is built to
  requirements.txt        the pinned Python packages for this project
  Project.toml            the project's Julia environment
  .gitignore              keeps OpenPhysics' runtime and generated files out of git
  .git/                   the git repository, when the Git capability is enabled
  .openphysics/           OpenPhysics' private state for this project
```

Only a few of these exist right after setup: `.openphysics/`, your provider's entry file and its integration files, `user-notes/`, `literature/`, and — with the Python capability enabled — `.venv/` with its `.python-version`. The rest appear as the work produces them — `calculations/` and `code/` when a target runs, `write-up/` when you write up, `requirements.txt` when the first Python package is installed, `Project.toml` when the first Julia package is added. With Git enabled (the default), **Finish Setup** ensures the project’s `.gitignore` and initializes a repository if the project is outside an existing work tree. A bare `openphysics init` leaves that step until setup finishes.

`.openphysics/` is the engine's private state, and you do not edit it by hand. The main things inside it:

- `graph.db` — the project database, holding your research graph.
- `config.json` — the project's configuration. This is the one file under `.openphysics/` that git tracks.
- `generated/` — the context the engine renders for your provider (the composed guidance and your provider's include file), rebuilt when settings change.
- `main_agent/` — the main agents' shared workspace; an exploratory-computation sketch is saved here under `explorations/`.
- `logs/` — the engine's logs.

What each folder is for, and what to back up, is the project-folder concept page, [Your project folder](../understanding/your-project-folder.md).

---

[Front page](../README.md) · **Previous:** [Headless CLI](headless-cli.md) · **Next:** [Troubleshooting](../troubleshooting.md)

**See also:** [Install](../getting-started/01-install.md) · [Your project folder](../understanding/your-project-folder.md) · [glossary](../understanding/glossary.md)
