"""Drawn trees placed on every kind of destination (sharing.md §"Destination
filesystem constraints").

Each seed draws a small tree from an alphabet built to collide: names that
differ only by case or by Unicode normalization form, forbidden characters
beside their projections, trailing dots and spaces, a reserved device name, and
import roots among them, copied ones and imported conversations. Their first
checkpoint is pulled over nothing; local files of ours are written, one
sometimes below `openphysics-imports/` where no import holds it; their second
deletes, renames by case, edits, imports' members among them, and adds; their
third edits every unit. Each seed runs over four destinations: case-sensitive
and case-folding, with and without the Windows rules, the last three emulated
on this machine's case-sensitive disk.

After each Pull every unit of their tree lands at one path, holding its own
bytes, no two at one path as the destination compares them, and our local files
stay as they are; a unit the Pull adds, planned at its published path, keeps
that path where the rule leaves its spelling free, and one it adds below a
published directory whose held members sit elsewhere lands beside them; a unit
placed elsewhere has exactly one substitution, recorded against its own unit;
the apply refuses nothing; and the edit of every unit arrives as updates with
nothing unresolved. The crash-at-every-mark replay runs over a sample of the
seeds.

A failing case names its seed and destination in its test id.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from openphysics.sharing import operations
from openphysics.sharing import origin as origin_module
from openphysics.sharing.canonical import file_unit_id
from openphysics.sharing.install import (
    commit_install,
    finish_install,
    recover_install,
    stage_install,
)
from openphysics.sharing.reconcile import apply_choices
from openphysics.sharing.types import FileAnchor, Preview, ReconciliationPlan, UnitRef
from openphysics.store import OpenPhysicsStore

from install_lab import Share, caseless, conversation, conversation_rows, destination
from sharing_lab import file_import, import_rows, imported

#: The seeds drawn: 1 to 12, which hold conversations their collaborator edits,
#: and 24 (a name in the other normalization form), 28 (a new import root where
#: a local entry no import holds stands) and 29 (a file added to a published
#: directory placed elsewhere).
SEEDS = (*range(1, 13), 24, 28, 29)

#: Each destination: (the Windows rules, a case-folding file system).
DESTINATIONS = {
    "sensitive": (False, False),
    "folding": (False, True),
    "windows": (True, False),
    "windows-folding": (True, True),
}

#: The seeds whose second Pull the crash harness replays, on a Windows
#: case-folding destination: one empties a directory whose place a child spelled
#: otherwise takes and clears a conversation's root to write it again, and one
#: places a new root beside a local entry no import holds.
CRASH_SEEDS = (5, 28)

#: An NFC name and its NFD spelling, one name to a case-folding file system.
NFC, NFD = "caf\u00e9", "cafe\u0301"

DIRECTORY_NAMES = ("d", "D", "a:b", "a_b", "A_B", "a?b", "e.", "e ", "con", "sub", NFC, NFD)
FILE_NAMES = (
    "f.md", "F.md", "a:b.md", "a_b.md", "A_B.md", "x?y.md", "g.md.", "nul.md", "h.md",
    f"{NFC}.md", f"{NFD}.md",
)
#: Import roots: `h.md` a root that is one file, the rest directories.
ROOT_NAMES = ("r", "R", "a:b", "a_b", "h.md")
MEMBERS = ("m1.md", "sub/m2.md")
#: Imported conversations, by their directory below `openphysics-imports/`.
CONVERSATIONS = ("transcripts/conv", "transcripts/Conv", "transcripts/conv-2")
CONVERSATION_MEMBERS = ("transcript.md", "raw.json")
#: Local files of ours, below `write-up/`: each representable everywhere.
LOCAL = ("F.md", "A_B.md", "d/F.md", "D/h.md", "a_b/f.md", "sub/h.md", f"{NFC}.md", f"{NFC}/h.md")
#: Local entries of ours below `openphysics-imports/` that no import holds.
LOCAL_IMPORTS = ("r/mine.md", "R/mine.md", "h.md", "transcripts/conv/mine.md", "transcripts/Conv/mine.md")

_FORBIDDEN = frozenset('<>:"|?*\\')
_RESERVED = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{n}" for n in range(1, 10)}
    | {f"LPT{n}" for n in range(1, 10)}
)
_PROJECT = FileAnchor(kind="project")
_TOPS = ("write-up", "openphysics-imports")


@dataclass
class Tree:
    """Their files, by path; their imports, by id, as root and member bodies
    (`""` the one member of a root that is one file)."""

    files: dict[str, str] = field(default_factory=dict)
    imports: dict[str, tuple[str, dict[str, str]]] = field(default_factory=dict)

    def units(self) -> dict[str, tuple[str, str]]:
        """Every file of the tree by its published path: (the import holding it
        or `""`, its body)."""
        units = {path: ("", body) for path, body in self.files.items()}
        for import_id, (name, bodies) in self.imports.items():
            root = f"openphysics-imports/{name}"
            for member, body in bodies.items():
                units[f"{root}/{member}" if member else root] = (import_id, body)
        return units


# --- drawing ----------------------------------------------------------------------


def _drawn_path(rng: random.Random) -> str:
    depth = rng.choice((1, 1, 2, 3))
    parts = [rng.choice(DIRECTORY_NAMES) for _ in range(depth - 1)] + [rng.choice(FILE_NAMES)]
    return "write-up/" + "/".join(parts)


def _members(name: str, version: str) -> dict[str, str]:
    if name == "h.md":
        return {"": f"{name} {version}"}
    members = CONVERSATION_MEMBERS if name in CONVERSATIONS else MEMBERS
    return {member: f"{name}/{member} {version}" for member in members}


def _first(rng: random.Random) -> Tree:
    files = {}
    for _ in range(rng.randint(3, 6)):
        path = _drawn_path(rng)
        files[path] = f"{path} t0"
    imports = {
        f"imp-{index:016x}": (name, _members(name, "t0"))
        for index, name in enumerate(rng.sample(ROOT_NAMES, rng.randint(0, 2)))
    }
    for index, name in enumerate(rng.sample(CONVERSATIONS, rng.randint(0, 2))):
        imports[f"imp-{0xc0 + index:016x}"] = (name, _members(name, "t0"))
    return Tree(files=_without_clashes(files), imports=imports)


def _second(rng: random.Random, first: Tree) -> Tree:
    """Their next tree: perhaps a directory renamed by case; each file kept,
    edited, deleted or renamed by case; files added; imports edited, and
    perhaps one added."""
    files = dict(first.files)
    directories = sorted({path.rsplit("/", 1)[0] for path in files if path.count("/") > 1})
    if directories and rng.random() < 0.5:
        renamed = rng.choice(directories)
        head, _, tail = renamed.rpartition("/")
        swapped = f"{head}/{tail.swapcase()}"
        files = {
            (swapped + path[len(renamed):] if path.startswith(f"{renamed}/") else path): body
            for path, body in files.items()
        }
    second: dict[str, str] = {}
    for path, body in sorted(files.items()):
        roll = rng.random()
        if roll < 0.3:
            second[path] = body
        elif roll < 0.55:
            second[path] = f"{path} t1"
        elif roll < 0.75:
            continue
        else:
            parts = path.split("/")
            at = rng.randrange(1, len(parts))
            parts[at] = parts[at].swapcase()
            second["/".join(parts)] = body
    for _ in range(rng.randint(1, 3)):
        path = _drawn_path(rng)
        second.setdefault(path, f"{path} t1")
    imports = {
        import_id: (name, _members(name, "t1") if rng.random() < 0.5 else bodies)
        for import_id, (name, bodies) in first.imports.items()
    }
    held = {name for name, _ in imports.values()}
    unused = [name for name in ROOT_NAMES if name not in held]
    if unused and rng.random() < 0.5:
        name = rng.choice(unused)
        imports[f"imp-{len(imports) + 8:016x}"] = (name, _members(name, "t1"))
    unused = [name for name in CONVERSATIONS if name not in held]
    if unused and rng.random() < 0.5:
        name = rng.choice(unused)
        imports[f"imp-{0xd0 + len(imports):016x}"] = (name, _members(name, "t1"))
    return Tree(files=_without_clashes(second), imports=imports)


def _without_clashes(files: dict[str, str]) -> dict[str, str]:
    """``files`` without a path another path uses as a directory."""
    prefixes = {
        "/".join(path.split("/")[:depth]) for path in files for depth in range(1, path.count("/") + 1)
    }
    return {path: body for path, body in files.items() if path not in prefixes}


def _edited(tree: Tree) -> Tree:
    """Every unit of ``tree`` edited."""
    return Tree(
        files={path: f"{body} t2" for path, body in tree.files.items()},
        imports={
            import_id: (name, {member: f"{body} t2" for member, body in bodies.items()})
            for import_id, (name, bodies) in tree.imports.items()
        },
    )


# --- the workspaces ---------------------------------------------------------------


@dataclass
class World:
    share: Share
    theirs: OpenPhysicsStore
    ours: OpenPhysicsStore
    windows: bool
    folding: bool
    #: Local files of ours, by path, with their bytes.
    local: dict[str, bytes] = field(default_factory=dict)


def _world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str) -> World:
    windows, folding = DESTINATIONS[name]
    share = Share(tmp_path)
    world = World(share, share.workspace("theirs"), share.workspace("ours"), windows, folding)
    destination(monkeypatch, windows=windows, folding=folding)
    return world


def _publish(world: World, tree: Tree) -> str:
    """Make their workspace hold ``tree`` exactly, and push it."""
    root = world.theirs.paths.root
    write_up = root / "write-up"
    if write_up.is_dir():
        for path in sorted(write_up.rglob("*"), reverse=True):
            if path.is_file() and path.relative_to(root).as_posix() not in tree.files:
                path.unlink()
            elif path.is_dir() and not any(path.iterdir()):
                path.rmdir()
    for path, body in tree.files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    held = import_rows(world.theirs) | conversation_rows(world.theirs)
    for import_id, (name, bodies) in tree.imports.items():
        import_root = f"openphysics-imports/{name}"
        if import_id in held:
            for member, body in bodies.items():
                (root / import_root / member if member else root / import_root).write_text(
                    body, encoding="utf-8"
                )
        elif name in CONVERSATIONS:
            conversation(world.theirs, import_id, import_root, bodies)
        elif name == "h.md":
            file_import(world.theirs, import_id, import_root, bodies[""].encode("utf-8"))
        else:
            imported(world.theirs, import_id, import_root, bodies)
    return world.share.push(world.theirs)


def _answers(preview: Preview) -> dict[str, str]:
    """A removal answered `deleted`, any other open choice with their side."""
    answers: dict[str, str] = {}
    for choice_id in preview.plan.unresolved:
        options = preview.plan.choices[choice_id].options
        if "deleted" in options:
            answers[choice_id] = "deleted"
        elif preview.plan.sources[0] in options:
            answers[choice_id] = preview.plan.sources[0]
        else:
            answers[choice_id] = options[0]
    return answers


def _apply(world: World, preview: Preview) -> set[str]:
    """Apply ``preview``, answering what it leaves open; the apply refuses
    nothing. The identities the applied plan's reconciliation moved."""
    for _ in range(4):
        answers = _answers(preview)
        refreshed = operations.apply_preview(world.ours, world.ours.paths, preview, answers)
        if refreshed is None:
            return _moved(apply_choices(preview.plan, answers) if answers else preview.plan)
        assert refreshed.plan.unresolved, refreshed.notice
        preview = refreshed
    raise AssertionError(f"choices stay open: {preview.plan.unresolved}")


def _moved(plan: ReconciliationPlan) -> set[str]:
    """The identities ``plan`` moves: each a file's unit id, an import's id, or
    an import's root."""
    return {event.source_ref for event in plan.substitutions}


def _write_local(world: World, relative: str, top: str = "write-up") -> None:
    """A local file of ours below ``top``, written as the destination holds it:
    into a present directory of its folded name on a folding one, and never over
    a present file or a present directory. Below `openphysics-imports/` it is
    written only where no entry of its first component's name is present, so it
    is no import's."""
    current = world.ours.paths.root / top
    parts = relative.split("/")
    if top == "openphysics-imports":
        # The root's own name: a conversation's below `transcripts/`.
        depth = 2 if parts[0] == "transcripts" else 1
        parent = current.joinpath(*parts[: depth - 1])
        compared = caseless if world.folding else str
        if parent.is_dir() and any(
            compared(entry.name) == compared(parts[depth - 1]) for entry in parent.iterdir()
        ):
            return
    for index, part in enumerate(parts):
        match = current / part
        if world.folding and current.is_dir():
            match = next(
                (entry for entry in current.iterdir() if caseless(entry.name) == caseless(part)),
                match,
            )
        if index < len(parts) - 1 and match.is_file():
            return
        current = match
    if current.exists():
        return
    current.parent.mkdir(parents=True, exist_ok=True)
    body = f"{relative} ours".encode("utf-8")
    current.write_bytes(body)
    world.local[current.relative_to(world.ours.paths.root).as_posix()] = body


def _disk(store: OpenPhysicsStore) -> dict[str, bytes]:
    root = store.paths.root
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for top in _TOPS
        for path in sorted((root / top).rglob("*"))
        if path.is_file()
    }


# --- what must hold ---------------------------------------------------------------


def _representable(name: str, windows: bool) -> bool:
    if not windows:
        return True
    return not (
        any(character in _FORBIDDEN or ord(character) < 32 for character in name)
        or name.endswith((".", " "))
        or name.partition(".")[0].upper() in _RESERVED
    )


def _substitutions(world: World) -> list[tuple[str, UnitRef, str, str]]:
    """Every substitution the draft records: (pending source, unit, from, to)."""
    return [
        (row.pending_source_id, unit.unit, event.source_ref, event.local_ref or "")
        for row in world.share.draft(world.ours).pending_sources
        for unit in row.units
        for event in unit.events
        if event.kind == "substitution"
    ]


def _file_path(unit_id: str) -> str:
    return str(json.loads(unit_id)[1])


def _placed(world: World, tree: Tree) -> dict[str, str]:
    """Each unit of ``tree``'s placed path by its published one, read from the
    moves the draft records: each Pull that moves a unit records it once,
    against the unit it moves, and every Pull that records it records one path."""
    substitutions = _substitutions(world)
    rows = import_rows(world.ours) | conversation_rows(world.ours)
    placed: dict[str, str] = {}
    for import_id, (name, bodies) in tree.imports.items():
        published, root = f"openphysics-imports/{name}", rows[import_id]
        moves = [
            (source_id, unit, source)
            for source_id, unit, source, local in substitutions
            if local == root and source.startswith("openphysics-imports/")
        ]
        assert len({source_id for source_id, _, _ in moves}) == len(moves), (import_id, moves)
        if root == published:
            assert moves == [], (import_id, moves)
        else:
            assert moves, (import_id, root)
            assert {(unit, source) for _, unit, source in moves} == {
                (UnitRef("imported_material", import_id), published)
            }, (import_id, root, moves)
        for member in bodies:
            placed[f"{published}/{member}" if member else published] = (
                f"{root}/{member}" if member else root
            )
    for path in tree.files:
        unit_id = file_unit_id(_PROJECT, path)
        moves = [
            (source_id, unit, local)
            for source_id, unit, source, local in substitutions
            if source == unit_id
        ]
        assert len({source_id for source_id, _, _ in moves}) == len(moves), (path, moves)
        assert {unit for _, unit, _ in moves} <= {UnitRef("research_file", unit_id)}, (path, moves)
        targets = {_file_path(local) for _, _, local in moves}
        assert len(targets) <= 1, (path, moves)
        placed[path] = targets.pop() if targets else path
    return placed


def _kept(entry: str, before: dict[str, bytes], after: dict[str, bytes]) -> bool:
    """Whether the Pull kept a present file, or a present directory's file."""
    if entry in before:
        return entry in after
    return any(path in after for path in before if path.startswith(f"{entry}/"))


def _children(paths: Any, prefix: str) -> set[str]:
    depth = prefix.count("/") + 1
    return {path.split("/")[depth] for path in paths if path.startswith(f"{prefix}/")}


def _keeps(
    path: str,
    written: set[str],
    before: dict[str, bytes],
    after: dict[str, bytes],
    world: World,
) -> bool:
    """Whether the rule keeps every component of ``path``, a path this Pull
    writes: each representable, no kept entry present there the same name
    spelled otherwise, and, among the children written there that are the same
    name and could keep it, the one present there as it is spelled or else the
    first in path order."""

    def compared(name: str) -> str:
        return caseless(name) if world.folding else name

    parts = path.split("/")
    # `openphysics-imports/transcripts/` keeps its spelling above a conversation.
    conversation = path.startswith("openphysics-imports/transcripts/")
    for depth in range(2 if conversation else 1, len(parts)):
        prefix = "/".join(parts[:depth])
        present = _children(before, prefix)
        # An import root this Pull adds is written whole: an entry spelled alike
        # is another's too.
        root = prefix == (
            "openphysics-imports/transcripts" if conversation else "openphysics-imports"
        )

        def holds(name: str) -> bool:
            return _representable(name, world.windows) and not any(
                (root or other != name)
                and compared(other) == compared(name)
                and _kept(f"{prefix}/{other}", before, after)
                for other in present
            )

        name = parts[depth]
        if not holds(name):
            return False
        rivals = sorted(
            child for child in _children(written, prefix)
            if compared(child) == compared(name) and holds(child)
        )
        alike = [child for child in rivals if child in present]
        if (alike or rivals)[0] != name:
            return False
    return True


def _check(
    world: World,
    tree: Tree,
    placed_before: dict[str, str],
    before: dict[str, bytes],
    earlier: Tree | None,
    moved: set[str],
) -> dict[str, str]:
    """Everything the placement promises, after the Pull of ``tree`` whose
    reconciliation moved ``moved``; each unit's placed path."""
    after = _disk(world.ours)
    placed = _placed(world, tree)
    units = tree.units()
    for published, local in placed.items():
        assert after.get(local) == units[published][1].encode("utf-8"), (published, local)
        assert all(_representable(name, world.windows) for name in local.split("/")), local

    def compared(path: str) -> str:
        return caseless(path) if world.folding else path

    landed = [compared(local) for local in after]
    assert len(landed) == len(set(landed)), sorted(after)
    # Our local files stay as they are, but where an answer gave the path to
    # an incoming unit; nothing else is on disk.
    landed_at = set(placed.values())
    for path, body in world.local.items():
        if path not in landed_at:
            assert after.get(path) == body, (path, sorted(after))
    assert set(after) <= landed_at | set(world.local), sorted(set(after) - landed_at)

    # A unit the Pull adds, planned at its published path, keeps it where the
    # rule leaves its spelling free.
    previous = earlier.units() if earlier is not None else {}
    changed = {
        published
        for published, (_, body) in units.items()
        if published not in previous or previous[published][1] != body
    }
    rewritten = {units[published][0] for published in changed} - {""}
    written = {
        placed_before.get(published, published)
        for published, (import_id, _) in units.items()
        if published in changed or import_id in rewritten
    }
    for published, (import_id, _) in units.items():
        planned = (
            not {import_id, "/".join(published.split("/")[:2])} & moved
            if import_id
            else file_unit_id(_PROJECT, published) not in moved
        )
        if (
            planned
            and published not in previous
            and _keeps(published, written, before, after, world)
        ):
            assert placed[published] == published, (published, placed[published])

    # A file the Pull adds below a published directory whose held members all
    # sit below one other local directory lands below it too.
    sits: dict[str, set[str]] = {}
    for published in tree.files:
        if published in previous and published in placed_before:
            source, held = published.split("/"), placed_before[published].split("/")
            for depth in range(2, len(source)):
                sits.setdefault("/".join(source[:depth]), set()).add("/".join(held[:depth]))
    for published in tree.files:
        if published in previous or published in before:
            continue
        parts = published.split("/")
        for depth in range(len(parts) - 1, 1, -1):
            places = sits.get("/".join(parts[:depth]))
            if places is None:
                continue
            if len(places) == 1 and places != {"/".join(parts[:depth])}:
                assert placed[published].startswith(f"{min(places)}/"), (
                    published, placed[published], places,
                )
            break
    return placed


def _pull(world: World, tree: Tree, placed: dict[str, str], earlier: Tree | None) -> dict[str, str]:
    before = _disk(world.ours)
    preview = world.share.preview_pull(world.ours, _publish(world, tree))
    moved = _apply(world, preview)
    return _check(world, tree, placed, before, earlier, moved)


# --- the drawn scenarios ----------------------------------------------------------


@dataclass
class Drawn:
    """A seed's trees, its first Pull's placement, and the preview of its second."""

    first: Tree
    second: Tree
    placed: dict[str, str]
    preview: Preview
    before: dict[str, bytes]


def _drawn(world: World, seed: int) -> Drawn:
    """Their first tree pulled and local files of ours written; the preview of
    their second, with the files present before it."""
    rng = random.Random(seed)
    first = _first(rng)
    placed = _pull(world, first, {}, None)
    for relative in rng.sample(LOCAL, rng.randint(0, 3)):
        _write_local(world, relative)
    for relative in rng.sample(LOCAL_IMPORTS, rng.randint(0, 1)):
        _write_local(world, relative, "openphysics-imports")
    second = _second(rng, first)
    before = _disk(world.ours)
    preview = world.share.preview_pull(world.ours, _publish(world, second))
    return Drawn(first, second, placed, preview, before)


@pytest.mark.parametrize("name", DESTINATIONS)
@pytest.mark.parametrize("seed", SEEDS)
def test_a_drawn_tree_places_every_unit_once_and_updates_after(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int, name: str
) -> None:
    world = _world(tmp_path, monkeypatch, name)
    drawn = _drawn(world, seed)
    moved = _apply(world, drawn.preview)
    placed = _check(world, drawn.second, drawn.placed, drawn.before, drawn.first, moved)

    edited = _edited(drawn.second)
    later = world.share.preview_pull(world.ours, _publish(world, edited))
    assert later.plan.unresolved == ()
    kinds = {
        choice.unit: choice.kind
        for choice in later.plan.choices.values()
        if choice.unit.family in ("research_file", "imported_material")
    }
    assert set(kinds.values()) <= {"update"}, kinds
    assert len(kinds) == len(drawn.second.files) + len(drawn.second.imports), kinds
    _apply(world, later)
    after = _disk(world.ours)
    for published, (_, body) in edited.units().items():
        assert after[placed[published]] == body.encode("utf-8"), (published, placed[published])


@pytest.mark.parametrize("seed", CRASH_SEEDS)
def test_a_drawn_install_recovers_from_a_crash_at_every_mark(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """A crash at each directory fsync of the second Pull's finishing, then
    recovery, leaves every unit placed as the rule places it."""
    marks: int | None = None
    crash_at = 0
    while marks is None or crash_at <= marks:
        with monkeypatch.context() as patched:
            world = _world(tmp_path / f"crash-{crash_at}", patched, "windows-folding")
            drawn = _drawn(world, seed)
            calls = {"count": 0}
            moved: set[str] = set()
            real = origin_module._fsync_directory

            def fsync(directory: Path) -> None:
                calls["count"] += 1
                if calls["count"] == crash_at:
                    raise RuntimeError("the process stopped")
                real(directory)

            def crashing(store: Any, paths: Any, origin: Any, plan: Any, **_: Any) -> None:
                moved.update(_moved(plan.plan))
                install_id = stage_install(store, paths, origin, plan)
                commit_install(store, paths, install_id)
                patched.setattr(origin_module, "_fsync_directory", fsync)
                finish_install(store, paths, install_id)

            patched.setattr(operations, "install", crashing)
            if crash_at == 0:
                _apply(world, drawn.preview)
                marks = calls["count"]
            else:
                with pytest.raises(RuntimeError, match="the process stopped"):
                    _apply(world, drawn.preview)
                patched.setattr(origin_module, "_fsync_directory", real)
                recover_install(world.ours, world.ours.paths)
            _check(world, drawn.second, drawn.placed, drawn.before, drawn.first, moved)
            assert world.ours.get_sharing_install_state() is None
        crash_at += 1
    assert marks is not None and marks >= 2
