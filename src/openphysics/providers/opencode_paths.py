"""OpenCode path locator.

OpenCode resolves its user-level directories through the ``xdg-basedir``
package rather than through each OS's native application-data conventions, so
its data directory is ``$XDG_DATA_HOME/opencode`` (falling back to
``<home>/.local/share/opencode``) and its config directory
``$XDG_CONFIG_HOME/opencode`` (falling back to ``<home>/.config/opencode``) on
every platform, Windows and macOS included. That is why this module computes the
roots itself instead of reading them off :class:`PlatformProfile`, which reports
the OS-native roots the rest of OpenPhysics uses; only the home directory is
taken from the profile, so a test can inject one.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from openphysics.oscompat import (
    PlatformProfile,
    detect_platform_profile,
    expand_user,
    find_executable,
)
from openphysics.oscompat.user_paths import absolute_env_path


#: Channels whose installs write the unsuffixed ``opencode.db``. Every other
#: channel — ``local`` among them, which is what a from-source build reports —
#: gets ``opencode-<channel>.db``.
RELEASE_CHANNELS: tuple[str, ...] = ("latest", "beta", "prod")

#: The literal ``$OPENCODE_DB`` value that selects an in-memory database.
IN_MEMORY_DB = ":memory:"

#: How a resolution decided its ``database``. ``binary`` and ``rule`` are the
#: two this module can produce on its own; the three refinements of ``rule``
#: name why a probe that was made did not decide it, and only the prober
#: (:mod:`openphysics.providers.opencode.probe`) knows which applies. Readiness
#: words its row from this, so every value must be a fact rather than an
#: inference.
DATABASE_FROM_BINARY = "binary"
DATABASE_FROM_RULE = "rule"
DATABASE_FROM_RULE_NO_BINARY = "rule_no_binary"
DATABASE_FROM_RULE_SILENT = "rule_silent"
DATABASE_FROM_RULE_UNUSABLE = "rule_unusable"

#: Every value ``database_source`` may carry, in the order above.
DATABASE_SOURCES: tuple[str, ...] = (
    DATABASE_FROM_BINARY,
    DATABASE_FROM_RULE,
    DATABASE_FROM_RULE_NO_BINARY,
    DATABASE_FROM_RULE_SILENT,
    DATABASE_FROM_RULE_UNUSABLE,
)

_CHANNEL_UNSAFE = re.compile(r"[^a-zA-Z0-9._-]")


@dataclass(frozen=True, slots=True)
class OpenCodePaths:
    """The user-level OpenCode roots and the session database beneath them.

    ``database`` is ``None`` when an in-memory database is selected — by
    ``$OPENCODE_DB``, or by ``opencode db path`` reporting ``:memory:``: there
    is then no file to observe, which transcript discovery reports as an empty
    pass naming the reason rather than as an error. That pass is incomplete —
    "nothing to look at" is not "looked and found nothing", and only the latter
    may retire cursors.

    ``database_source`` says which answer the path came from:
    :data:`DATABASE_FROM_BINARY` when the installed binary named it, and
    :data:`DATABASE_FROM_RULE` when it was computed here without asking. Where
    the binary *was* to be asked and its answer still did not decide the path,
    the prober records which of :data:`DATABASE_FROM_RULE_NO_BINARY`,
    :data:`DATABASE_FROM_RULE_SILENT` and :data:`DATABASE_FROM_RULE_UNUSABLE`
    happened. Readiness reports it, because a path computed from the channel
    rule is a guess about the install and a path the binary named is not — and
    because "the rule named it" and "the rule named it after the binary failed
    to" are different things to tell someone.
    """

    home: Path
    data: Path
    config: Path
    database: Path | None
    database_source: str = DATABASE_FROM_RULE


def project_opencode_dir(project_root: str | Path) -> Path:
    """The project's own ``.opencode`` directory.

    OpenCode treats every ``.opencode`` directory between the working directory
    and the worktree root as a config directory, discovering agents
    (``agent/**/*.md``), skills (``skill/**/SKILL.md``), plugins, and
    ``opencode.json[c]`` under each. This is the one OpenPhysics writes.
    """
    return Path(project_root) / ".opencode"


def project_opencode_config_path(project_root: str | Path) -> Path:
    """``<project>/.opencode/opencode.json`` — the config file the adapter owns
    keys in. A sibling ``opencode.jsonc`` merges after it and is never written."""
    return project_opencode_dir(project_root) / "opencode.json"


def project_opencode_config_jsonc_path(project_root: str | Path) -> Path:
    """``<project>/.opencode/opencode.jsonc`` — the sibling that merges *after*
    the ``.json`` and can therefore override scalars the adapter wrote.
    Readiness reads it; nothing writes it."""
    return project_opencode_dir(project_root) / "opencode.jsonc"


def project_agents_dir(project_root: str | Path) -> Path:
    """Where OpenCode discovers agent definitions for this project."""
    return project_opencode_dir(project_root) / "agent"


def project_skills_dir(project_root: str | Path) -> Path:
    """Where OpenCode discovers skills for this project (``skill/<name>/SKILL.md``)."""
    return project_opencode_dir(project_root) / "skill"


def resolve_opencode_paths(
    *,
    data_dir: str | Path | None = None,
    config_dir: str | Path | None = None,
    channel: str | None = None,
    database: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    profile: PlatformProfile | None = None,
) -> OpenCodePaths:
    """Resolve OpenCode's user-level roots and its session-database path.

    ``data_dir`` / ``config_dir`` are test-injection overrides. ``channel`` is
    the installation channel of the binary in use; the default assumes a release
    install, which is what a downloaded binary reports and what decides the
    database filename.

    ``database`` is the answer to that same question from something that
    already knows it — ``opencode db path``, which resolves it inside the
    installed binary. It is what the binary prints: an absolute path, a
    data-directory-relative one, or ``:memory:`` for a database with no file.
    It settles the path outright, ``$OPENCODE_DB`` and the channel rule
    included, and the resolution records itself as
    :data:`DATABASE_FROM_BINARY`.
    """
    environment = os.environ if env is None else env
    detected = profile or detect_platform_profile(environment)
    home = detected.home
    windows = detected.os_name == "windows"

    if data_dir is not None:
        data = expand_user(data_dir)
    else:
        data_root = absolute_env_path(environment.get("XDG_DATA_HOME"), windows=windows, home=home)
        data = (data_root or home / ".local" / "share") / "opencode"

    if config_dir is not None:
        config = expand_user(config_dir)
    elif environment.get("OPENCODE_CONFIG_DIR"):
        # The flag replaces the config directory outright; it does not move the
        # data directory, so the database stays where it was.
        config = expand_user(environment["OPENCODE_CONFIG_DIR"])
    else:
        config_root = absolute_env_path(environment.get("XDG_CONFIG_HOME"), windows=windows, home=home)
        config = (config_root or home / ".config") / "opencode"

    return OpenCodePaths(
        home=home,
        data=data,
        config=config,
        database=resolve_database_path(
            data, channel=channel, database=database, env=environment
        ),
        database_source=(
            DATABASE_FROM_RULE if database is None else DATABASE_FROM_BINARY
        ),
    )


def resolve_database_path(
    data: Path,
    *,
    channel: str | None = None,
    database: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> Path | None:
    """The session database OpenCode would open, or ``None`` for in-memory.

    A ``database`` the caller already holds — what ``opencode db path`` printed
    — is the answer, since the binary resolved it against its own environment
    and its own installation channel. Failing that, this mirrors OpenCode's
    resolution: an ``$OPENCODE_DB`` override first — the literal ``:memory:``,
    an absolute path used as given, or anything else joined onto the data
    directory — then the unsuffixed ``opencode.db`` on a release channel or
    when ``$OPENCODE_DISABLE_CHANNEL_DB`` is set, and otherwise
    ``opencode-<channel>.db`` with every character outside ``[A-Za-z0-9._-]``
    replaced by ``-``.
    """
    environment = os.environ if env is None else env
    if database is not None:
        return _database_value(database, data)
    override = environment.get("OPENCODE_DB")
    if override:
        return _database_value(override, data)

    resolved_channel = channel or RELEASE_CHANNELS[0]
    if resolved_channel in RELEASE_CHANNELS or _truthy(
        environment.get("OPENCODE_DISABLE_CHANNEL_DB")
    ):
        return data / "opencode.db"
    return data / f"opencode-{_CHANNEL_UNSAFE.sub('-', resolved_channel)}.db"


def find_opencode_executable(
    *,
    explicit_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve the ``opencode`` binary, or ``None`` when it is not installed."""
    return find_executable(
        "opencode",
        explicit_path=explicit_path,
        env_var="OPENPHYSICS_OPENCODE_PATH",
        env=env,
    )


def _database_value(value: str | Path, data: Path) -> Path | None:
    """One named database, read the way OpenCode reads ``$OPENCODE_DB``.

    ``:memory:`` names no file; an absolute path is used as given; anything
    else is joined onto the data directory rather than the working directory,
    which is what OpenCode does with a relative ``$OPENCODE_DB`` (it tests
    ``path.isAbsolute``, so ``~`` is a relative segment there too).
    """
    text = str(value)
    if text == IN_MEMORY_DB:
        return None
    candidate = Path(text)
    return candidate if candidate.is_absolute() else data / candidate


def _truthy(value: str | None) -> bool:
    """OpenCode's own truthiness for its env flags: ``1`` or ``true`` only.

    Compared exactly, because ``database.ts`` compares exactly: ``TRUE`` does
    not disable the channel suffix there, so it does not here.
    """
    return value in {"1", "true"}
