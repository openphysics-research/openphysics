"""No file published from ``public/`` names a real person's home or identity.

Everything under ``public/`` is snapshot-pushed to the public GitHub repository
at a release, so a path literal written to work on one machine is published
along with it. This is invisible to every other gate: the language auditor reads
for banned project vocabulary, and a home-directory literal in a fixture is not
configuration and changes no behaviour, so nothing else looks.

It is also the natural mistake. A developer writing a fixture reaches for a path
that exists on their machine, the test passes, and review sees a path-shaped
string. The instances this gate was written for were a panel harness's sample
onboard paths, a Windows username captured from a bug report, a session display
name, and — in this very directory — a contract test whose expected value spelled
out the maintainer's working-directory layout.

The rule is about *literals naming a specific person*. ``$HOME``, ``~``,
``Path.home()`` and every other resolved-at-runtime form are how a path should be
written and are invisible here.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path


PUBLIC_ROOT = Path(__file__).resolve().parents[3]

#: The stand-in user names the tree already uses. Extend this rather than
#: inventing a new one, so the set stays small enough to recognise on sight.
#: The single letters are the compute and oscompat fixtures' short form
#: (``/home/u/maple2026/license/…``); ``profile`` and ``me`` belong to the
#: platform-profile and path-resolution tests.
PLACEHOLDER_USERS = frozenset(
    {"researcher", "user", "test", "alice", "me", "a", "r", "u", "profile"}
)

#: Identity tokens that name a maintainer. Given names and the account handle,
#: not surnames: a surname is also how a cited author is named (``Myers`` for
#: the diff algorithm in the sharing model), which is not personal data.
MAINTAINER_TOKENS = frozenset({"richard", "ruben", "rmhepth"})  # gate-allow

#: Path -> why the file is allowed to name a person. These are the documents
#: whose *job* is to name one. Do not "clean" them: removing the name from a
#: copyright notice makes the document wrong.
EXEMPT_PATHS: dict[str, str] = {
    "NOTICE": "copyright holders — the notice exists to name them",
    "CITATION.cff": "the software's authors — the citation file exists to name them",
    "openphysics-extension/NOTICE": "the extension's own copyright notice",
    "tools/release/runtime-licenses/MUSL-COPYRIGHT.txt": (
        "upstream musl copyright holders; retain the distributed notice verbatim"
    ),
    "tools/release/runtime-licenses/ZIG-MUSL-COPYRIGHT.txt": (
        "Zig's bundled musl copyright holders; retain the distributed notice verbatim"
    ),
}

#: This gate has to spell out the tokens it rejects, so one line of it cannot
#: pass its own rule. That line carries ``# gate-allow`` and is skipped — a
#: line-level hole rather than the whole-file exemption this started as, so
#: anything added to this file later is still read. The marker is honoured in
#: this file alone and is therefore not a way to silence the gate elsewhere.
_SELF = "tests/contract/no-personal-paths-in-public/test_no_personal_paths_in_public.py"
_SELF_ALLOW = "# gate-" + "allow"

#: A user directory is "a home-ish segment, a separator, a name". One pattern
#: rather than one per platform, because the variants differ only in separator
#: and casing: ``/home/user``, ``/Users/user``, ``C:\Users\user``, its
#: escaped-source form ``C:\\Users\\user``, and the backslash-delimited shares a
#: pasted bug report arrives in — ``\\fileserver\home\user``,
#: ``\\wsl$\Ubuntu\home\user`` — which a drive-letter pattern never sees.
#: Case-insensitive because Windows paths are: ``C:\users\user`` names the same
#: directory as ``C:\Users\user``, and a gate that
#: reads only one casing misses a real name for a reason that has nothing to do
#: with whose name it is.
_USER_DIRECTORY = re.compile(r"[/\\]+(home|users)[/\\]+([A-Za-z0-9_.-]+)", re.I)
_NAME_PATTERNS = [
    (token, re.compile(rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])", re.I))
    for token in sorted(MAINTAINER_TOKENS)
]

_REMEDY = (
    "use one of the placeholder users "
    f"({', '.join(sorted(PLACEHOLDER_USERS))}), or "
    "resolve the home directory at runtime ($HOME, ~, Path.home())"
)


def _published_files() -> list[Path]:
    """Every tracked file under ``public/`` — what a release actually pushes.

    Tracked, not merely present: ``openphysics-extension/bundled/`` is local
    build output, is git-ignored, and is rebuilt by ``tools/build.sh``.
    """
    listing = subprocess.run(
        ["git", "ls-files", "-z", "."],
        cwd=PUBLIC_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [PUBLIC_ROOT / name for name in listing.split("\0") if name]


def _read_text(path: Path) -> str | None:
    """The file's text, or ``None`` when it is binary or unreadable as UTF-8."""
    try:
        return path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return None


def _offending_lines(text: str, *, allow_marker: str | None = None) -> list[tuple[int, str]]:
    """``(line number, what is wrong)`` for each personal literal in ``text``.

    ``allow_marker`` skips lines carrying it, and is passed only for this gate's
    own source.
    """
    found: list[tuple[int, str]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if allow_marker is not None and allow_marker in line:
            continue
        for segment, name in _USER_DIRECTORY.findall(line):
            if name.lower() not in PLACEHOLDER_USERS:
                found.append(
                    (lineno, f"{segment.lower()}/{name} names a specific user")
                )
        for token, pattern in _NAME_PATTERNS:
            if pattern.search(line):
                found.append((lineno, f"{token!r} names a maintainer"))
    return found


def test_the_published_tree_is_present() -> None:
    """Guard the guard: a moved tree must fail loudly, not scan nothing."""
    files = _published_files()
    assert files, f"no tracked files under {PUBLIC_ROOT}; this gate is inert"
    assert any(
        path.suffix == ".py" for path in files
    ), "no tracked Python under public/; this gate is inert"


def test_every_exempt_path_still_exists() -> None:
    """An exemption for a file that has moved silently stops exempting it — and
    silently stops being a record of why the name is allowed to be there."""
    missing = [name for name in EXEMPT_PATHS if not (PUBLIC_ROOT / name).exists()]
    assert not missing, (
        "exempt paths no longer in the tree; re-point or drop them:\n"
        + "\n".join(sorted(missing))
    )


def test_no_published_file_names_a_person() -> None:
    offenders: list[str] = []
    for path in _published_files():
        key = path.relative_to(PUBLIC_ROOT).as_posix()
        if key in EXEMPT_PATHS:
            continue
        text = _read_text(path)
        if text is None:
            continue
        marker = _SELF_ALLOW if key == _SELF else None
        for lineno, problem in _offending_lines(text, allow_marker=marker):
            offenders.append(f"{key}:{lineno} {problem}")
    assert not offenders, (
        "public/ is snapshot-pushed to the public repository, and these publish "
        f"a real person. For a path, {_REMEDY}. For a name, remove it — unless "
        "the file's job is to name someone, in which case add it to "
        "EXEMPT_PATHS with the reason.\n" + "\n".join(sorted(offenders))
    )
