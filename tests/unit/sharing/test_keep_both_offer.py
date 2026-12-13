"""`keep_both` only where the family carries the renamed path (sharing.md
§ Keep-both, removals and support, § Deterministic renames).

A kept-both file is installed at the deterministic rename of the path its side
published. A file's `unit:` choice offers `keep_both` only where the family it
is keyed under carries that rename, so a kept copy is never a file no family
carries: an environment record, the preamble and a note named exactly `.md` are
planned by an exact name or a suffix their renames do not keep. A node and a
directory always offer it.
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import ValidationError
from openphysics.sharing.canonical import (
    anchor_from_json,
    anchor_to_json,
    file_unit_id,
    is_contained_path,
)
from openphysics.sharing.diff import logical_family
from openphysics.sharing.families import (
    FAMILY_REGISTRY,
    SHAPE_BY_FAMILY,
    family_for,
    main_agent_file,
    research_file,
    user_note_file,
)
from openphysics.sharing.families.research_file import (
    LOCAL_DIR_NAMES,
    PAPER_NOTE_SUFFIX,
    PREAMBLE_PATH,
    PROJECT_ROOT_FILES,
    TARGET_STAMP_NAME,
    WORKING_DIR_KINDS,
    WRITE_UP_BASE,
)
from openphysics.sharing import reconcile
from openphysics.sharing.reconcile import _offers_keep_both, apply_choices, plan_names, plan_pull
from openphysics.sharing.renames import rename_form
from openphysics.sharing.types import ComparisonStates, FileAnchor, Holding, IdentityEvent, UnitRef

from install_lab import Share
from sharing_lab import Lab, goal, node, paper, record_directory, write


KEEP_BOTH = "keep_both"

#: The scope a Push and the workspace carry, so that a restricted paper's notes,
#: the user notes and the main agent's files take part in the Pull.
SCOPE = ("restricted_literature", "user_notes", "main_agent")

PROJECT = FileAnchor(kind="project")
BUILDABLE = "arxiv:2501.00001"
RESTRICTED = "arxiv:2501.00002"

#: The four `project`-anchored names planned by exact name, as `(path,
#: anchor)`: with a note named exactly `.md`, the five names whose renames no
#: family carries.
EXACT_NAMES = (
    ("requirements.txt", PROJECT),
    ("Project.toml", PROJECT),
    ("Manifest.toml", PROJECT),
    (".openphysics/preamble.tex", PROJECT),
)

#: The files of no keep-both, as `(path, anchor)`, and their ids.
WITHHELD = (
    *EXACT_NAMES,
    (".md", FileAnchor(kind="paper_dir", paper=BUILDABLE)),
    (".md", FileAnchor(kind="paper_dir", paper=RESTRICTED)),
)
WITHHELD_IDS = [path for path, _ in EXACT_NAMES] + [".md-buildable", ".md-do_not_build"]

#: The files whose renames their families carry, as `(family, path, anchor)`,
#: the working directory's anchor `None` until a fixture names its Goal.
CONTROLS = (
    ("research_file", "write-up/a.tex", PROJECT),
    ("research_file", "solver.py", None),
    ("research_file", "n.md", FileAnchor(kind="paper_dir", paper=BUILDABLE)),
    ("research_file", "n.md", FileAnchor(kind="paper_dir", paper=RESTRICTED)),
    ("user_note_file", "user-notes/u.md", PROJECT),
    ("main_agent_file", ".openphysics/main_agent/m.md", PROJECT),
)
CONTROL_IDS = [
    "write-up", "working-directory", "n.md-buildable", "n.md-do_not_build", "user-note", "main-agent",
]


# --- the choice says where keep_both is withheld ----------------------------------
#
# Every plan this module builds, by a Pull, a Move Base or an answer, is read:
# a choice says `keep_both_withheld` exactly where it is a `unit:` choice over
# a file the workspace holds and offers no `keep_both`.


@pytest.fixture(scope="module", autouse=True)
def _built_plans():
    """Every plan made while the module runs, from the one place a plan is made."""
    built: list[Any] = []
    make = reconcile._plan

    def recorded(basis: Any) -> Any:
        plan = make(basis)
        built.append(plan)
        return plan

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(reconcile, "_plan", recorded)
        yield built


def _withheld_where_a_held_file_offers_no_keep_both(plan: Any) -> None:
    names = plan_names(plan)
    for choice in plan.choices.values():
        expected = (
            choice.choice_id.startswith("unit:")
            and SHAPE_BY_FAMILY.get(choice.unit.family) == "file"
            and names.held(choice.unit.family, choice.unit.unit_id)
            and KEEP_BOTH not in choice.options
        )
        assert choice.keep_both_withheld is expected, choice.choice_id


@pytest.fixture(autouse=True)
def _every_plan_says_where_keep_both_is_withheld(_built_plans: list[Any]):
    yield
    plans = list(_built_plans)
    _built_plans.clear()
    for plan in plans:
        _withheld_where_a_held_file_offers_no_keep_both(plan)


def _stamp(store: Any, target: str) -> None:
    """The Goal's calculations working directory, stamped as a brief writer
    stamps one."""
    directory = store.paths.root / "calculations" / "Horizon.0"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / TARGET_STAMP_NAME).write_text(
        json.dumps({"target_id": target, "revision": 0}), encoding="utf-8"
    )


def _note(store: Any, row: dict[str, Any], name: str, body: str, *, register: bool) -> None:
    """A note file in a paper's folder, written by hand, and its `paper_notes`
    row where ``register`` asks for one."""
    relative = f"literature/{row['folder']}/{name}"
    write(store, relative, body)
    if register:
        store.insert_paper_note(
            paper_id=int(row["paper_id"]), author_role="digester", file_path=relative
        )


def _edit_every_file(store: Any, folders: dict[str, str], body: str) -> None:
    """Every file the Pull decides, written with ``body``."""
    for path, _ in EXACT_NAMES:
        write(store, path, body)
    write(store, "write-up/a.tex", body)
    write(store, "calculations/Horizon.0/solver.py", body)
    write(store, "user-notes/u.md", body)
    write(store, ".openphysics/main_agent/m.md", body)
    for folder in folders.values():
        write(store, f"literature/{folder}/.md", body)
        write(store, f"literature/{folder}/n.md", body)


def _pull_of_every_file(root: Path, *, mine_edits: bool):
    """A Pull of a checkpoint in which the collaborator changed every file, and
    the workspace too where ``mine_edits`` says so: the incoming side, the plan,
    compared against the checkpoint both started from, and the working
    directory's anchor."""
    lab = Lab(root)
    mine = lab.project("mine")
    target = goal(mine, "Horizon")
    _stamp(mine, target)
    folders: dict[str, str] = {}
    for identity, policy in ((BUILDABLE, "buildable"), (RESTRICTED, "do_not_build")):
        row = paper(mine, {"arxiv_id": identity.split(":", 1)[1]}, build_policy=policy)
        folders[identity] = str(row["folder"])
        _note(mine, row, ".md", "base", register=True)
        _note(mine, row, "n.md", "base", register=True)
    _edit_every_file(mine, folders, "base")
    common = lab.publish(mine, scope=SCOPE)
    theirs = lab.clone(mine, "theirs")
    if mine_edits:
        _edit_every_file(mine, folders, "mine")
    _edit_every_file(theirs, folders, "theirs")
    incoming = lab.publish(theirs, scope=SCOPE)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(
        lab.workspace(mine, SCOPE),
        [source],
        comparison=[ComparisonStates(incoming=incoming, research=(common,), scopes={
            key: (common,) for key in SCOPE
        })],
        states={common: lab.checkpoint(mine, common)},
    )
    working_dir = FileAnchor(kind="working_dir", target=target, revision=0, dir="calculations")
    return source, plan, working_dir


@pytest.fixture(scope="module")
def both_changed(tmp_path_factory: pytest.TempPathFactory):
    """Both sides changed every file."""
    return _pull_of_every_file(tmp_path_factory.mktemp("both-changed"), mine_edits=True)


@pytest.fixture(scope="module")
def theirs_changed(tmp_path_factory: pytest.TempPathFactory):
    """The collaborator alone changed every file."""
    return _pull_of_every_file(tmp_path_factory.mktemp("theirs-changed"), mine_edits=False)


def _choice(plan: Any, family: str, anchor: FileAnchor, path: str):
    return plan.choices[f"unit:{family}:{file_unit_id(anchor, path)}"]


def _kept_at_the_carried_rename(
    plan: Any, choice_id: str, anchor: FileAnchor, published: str, side: str
) -> None:
    """Keeping both writes the copy, and records its substitution, at the rename
    of the path ``side`` published under the same anchor, a path its family
    carries; and every file the plan writes is one its family carries."""
    kept = apply_choices(plan, {choice_id: KEEP_BOTH})
    path = rename_form(published, side.rpartition(":")[2][:8], whole=False)
    copy = file_unit_id(anchor, path)
    assert [
        (event.source_ref, event.local_ref) for event in kept.substitutions if event.local_ref == copy
    ] == [(file_unit_id(anchor, published), copy)]
    (written,) = [
        (key.partition(":")[0], payload)
        for key, payload in kept.writes.items()
        if key.partition(":")[2] == copy
    ]
    family, payload = written
    assert (payload["anchor"], payload["path"]) == (anchor_to_json(anchor), path)
    assert family_for(family).carries(anchor, path)
    for key, payload in kept.writes.items():
        name = key.partition(":")[0]
        if SHAPE_BY_FAMILY[name] == "file":
            assert family_for(name).carries(anchor_from_json(payload["anchor"]), payload["path"]), key


# --- a Pull -------------------------------------------------------------------


@pytest.mark.parametrize(("path", "anchor"), WITHHELD, ids=WITHHELD_IDS)
def test_a_file_whose_rename_no_family_carries_offers_no_keep_both(
    both_changed, path: str, anchor: FileAnchor
) -> None:
    source, plan, _ = both_changed
    choice = _choice(plan, "research_file", anchor, path)
    assert choice.kind == "alternatives"
    assert choice.options == ("workspace", source.label)
    assert choice.choice_id in plan.unresolved


@pytest.mark.parametrize(("family", "path", "anchor"), CONTROLS, ids=CONTROL_IDS)
def test_a_file_whose_rename_its_family_carries_offers_keep_both(
    both_changed, family: str, path: str, anchor: FileAnchor | None
) -> None:
    source, plan, working_dir = both_changed
    choice = _choice(plan, family, anchor or working_dir, path)
    assert choice.kind == "alternatives"
    assert choice.options == ("workspace", source.label, KEEP_BOTH)


@pytest.mark.parametrize(("path", "anchor"), WITHHELD, ids=WITHHELD_IDS)
def test_an_update_of_a_file_whose_rename_no_family_carries_offers_no_keep_both(
    theirs_changed, path: str, anchor: FileAnchor
) -> None:
    source, plan, _ = theirs_changed
    choice = _choice(plan, "research_file", anchor, path)
    assert (choice.kind, choice.selected) == ("update", source.label)
    assert choice.options == ("workspace", source.label)


@pytest.mark.parametrize(("family", "path", "anchor"), CONTROLS, ids=CONTROL_IDS)
def test_an_update_of_a_file_whose_rename_its_family_carries_offers_keep_both(
    theirs_changed, family: str, path: str, anchor: FileAnchor | None
) -> None:
    source, plan, working_dir = theirs_changed
    choice = _choice(plan, family, anchor or working_dir, path)
    assert (choice.kind, choice.selected) == ("update", source.label)
    assert choice.options == ("workspace", source.label, KEEP_BOTH)


@pytest.mark.parametrize("pull", ["both_changed", "theirs_changed"])
@pytest.mark.parametrize(("family", "path", "anchor"), CONTROLS, ids=CONTROL_IDS)
def test_an_offered_keep_both_writes_the_copy_at_a_carried_rename_of_the_published_path(
    request: pytest.FixtureRequest, pull: str, family: str, path: str, anchor: FileAnchor | None
) -> None:
    source, plan, working_dir = request.getfixturevalue(pull)
    anchor = anchor or working_dir
    choice = _choice(plan, family, anchor, path)
    _kept_at_the_carried_rename(plan, choice.choice_id, anchor, path, source.label)


def test_apply_choices_refuses_keep_both_for_an_environment_record(both_changed) -> None:
    source, plan, _ = both_changed
    choice = _choice(plan, "research_file", PROJECT, "requirements.txt").choice_id
    with pytest.raises(ValidationError, match=r"offers \[.*\], not 'keep_both'"):
        apply_choices(plan, {choice: KEEP_BOTH})
    assert apply_choices(plan, {choice: source.label}).choices[choice].selected == source.label


def test_a_name_a_family_comes_to_plan_by_exactly_offers_no_keep_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The offer follows what the family carries, not a list of names: a name
    added to the constant the family plans its environment records from is
    offered one side or the other."""
    monkeypatch.setattr(research_file, "PROJECT_ROOT_FILES", (*PROJECT_ROOT_FILES, "environment.yml"))
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    for path in ("environment.yml", "write-up/a.tex"):
        write(mine, path, "base")
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for store, body in ((mine, "mine"), (theirs, "theirs")):
        for path in ("environment.yml", "write-up/a.tex"):
            write(store, path, body)
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(
        lab.workspace(mine), [source],
        comparison=[ComparisonStates(incoming=incoming, research=(common,))],
        states={common: lab.checkpoint(mine, common)},
    )
    environment = _choice(plan, "research_file", PROJECT, "environment.yml")
    assert (environment.kind, environment.options) == ("alternatives", ("workspace", source.label))
    assert _choice(plan, "research_file", PROJECT, "write-up/a.tex").options == (
        "workspace", source.label, KEEP_BOTH
    )


# --- a file an alignment moved ----------------------------------------------------
#
# A side's lineage is given by hand, in the shape `history.held_identities`
# answers it: `X.from` held under `to`. The side's file at `to` then continues
# the workspace's file at `from`, and is published at `to`.


class _Held:
    """A `held_identities` answer naming the members a substitution names."""

    def __init__(self, named: dict[tuple[str, str, str], Holding]) -> None:
        self.named = named

    def held(self, source: str, family: str, member: str, unit: UnitRef) -> Holding | None:
        return self.named.get((source, family, member))

    def before_consideration(self, source: str) -> _Held:
        return _Held({key: holding for key, holding in self.named.items() if key[0] != source})


def _lineage(side: str, source: str, moved: str, to: str) -> dict[str, _Held]:
    """``side`` holds ``source``'s project file ``moved`` as its own ``to``."""
    key = (source, "research_file", file_unit_id(PROJECT, moved))
    return {side: _Held({key: Holding(
        side=frozenset({file_unit_id(PROJECT, to)}),
        workspace=frozenset({file_unit_id(PROJECT, moved)}),
    )})}


def _moved_onto(tmp_path: Path, local: str, published: str):
    """The workspace publishes S with its file ``local``; a collaborator's X
    publishes the file it continues at ``published``; the workspace revises
    ``local`` and pulls X, compared against S."""
    lab = Lab(tmp_path)
    mine, theirs = lab.project("mine"), lab.project("theirs")
    write(mine, local, "the workspace's file")
    s = lab.publish(mine)
    write(theirs, published, "the workspace's file, revised by them")
    x = lab.publish(theirs)
    write(mine, local, "the workspace's file, revised here")
    source = lab.checkpoint(mine, x)
    plan = plan_pull(
        lab.workspace(mine), [source], held=_lineage(x, s, local, published),
        comparison=[ComparisonStates(incoming=x, research=(s,))],
        states={s: lab.checkpoint(mine, s)},
    )
    return source, plan


def test_a_file_published_at_an_exact_name_and_moved_onto_a_carried_path_offers_no_keep_both(
    tmp_path: Path,
) -> None:
    source, plan = _moved_onto(tmp_path, "write-up/y.tex", "requirements.txt")
    choice = _choice(plan, "research_file", PROJECT, "write-up/y.tex")
    assert (choice.kind, choice.options) == ("alternatives", ("workspace", source.label))


def test_a_file_published_at_a_carried_path_and_moved_onto_an_exact_name_offers_keep_both(
    tmp_path: Path,
) -> None:
    source, plan = _moved_onto(tmp_path, "requirements.txt", "write-up/q.tex")
    choice = _choice(plan, "research_file", PROJECT, "requirements.txt")
    assert (choice.kind, choice.options) == ("alternatives", ("workspace", source.label, KEEP_BOTH))
    _kept_at_the_carried_rename(plan, choice.choice_id, PROJECT, "write-up/q.tex", source.label)


def test_a_second_proposing_side_that_published_at_an_exact_name_withholds_keep_both(
    tmp_path: Path,
) -> None:
    """Two sides propose different copies of the workspace's file: the first
    published it where it stands, the second at `requirements.txt`, moved onto
    it. The second side's kept copy would be a file no family carries."""
    lab = Lab(tmp_path)
    mine, two = lab.project("mine"), lab.project("two")
    y = "write-up/y.tex"
    write(mine, y, "the workspace's file")
    s = lab.publish(mine)
    one = lab.clone(mine, "one")
    write(one, y, "the first side's file")
    x1 = lab.publish(one)
    write(two, "requirements.txt", "the second side's file")
    x2 = lab.publish(two)
    write(mine, y, "the workspace's file, revised here")
    sides = [lab.checkpoint(mine, x1), lab.checkpoint(mine, x2)]
    plan = plan_pull(
        lab.workspace(mine), sides, held=_lineage(x2, s, y, "requirements.txt"),
        comparison=[ComparisonStates(incoming=x1, research=(s,)), ComparisonStates(incoming=x2, research=(s,))],
        states={s: lab.checkpoint(mine, s)},
    )
    choice = _choice(plan, "research_file", PROJECT, y)
    assert choice.kind == "alternatives"
    assert choice.options == ("workspace", sides[0].label, sides[1].label)


# --- a Move Base and a Revisit --------------------------------------------------


REQUIREMENTS = file_unit_id(PROJECT, "requirements.txt")
WRITE_UP = file_unit_id(PROJECT, "write-up/a.tex")


def _started(tmp_path: Path):
    """Two workspaces of one origin: theirs publishes a requirements file and a
    write-up file, and ours moves its base onto that checkpoint."""
    share = Share(tmp_path)
    theirs = share.workspace("theirs")
    write(theirs, "requirements.txt", "numpy\n")
    write(theirs, "write-up/a.tex", "draft\n")
    first = share.push(theirs)
    ours = share.workspace("ours")
    share.move_base(ours, first)
    return share, theirs, ours


def _both_edit(share: Share, theirs: Any, ours: Any) -> str:
    """Both sides change both files; theirs publishes: its checkpoint."""
    write(theirs, "requirements.txt", "numpy\nscipy\n")
    write(theirs, "write-up/a.tex", "their draft\n")
    second = share.push(theirs)
    write(ours, "requirements.txt", "numpy\nsympy\n")
    write(ours, "write-up/a.tex", "our draft\n")
    return second


def test_a_move_base_onto_a_changed_environment_record_offers_no_keep_both(tmp_path: Path) -> None:
    share, theirs, ours = _started(tmp_path)
    second = _both_edit(share, theirs, ours)

    plan = share.preview_move_base(ours, second).plan
    (side,) = plan.sources
    requirements = plan.choices[f"unit:research_file:{REQUIREMENTS}"]
    assert (requirements.kind, requirements.options) == ("alternatives", ("workspace", side))
    write_up = f"unit:research_file:{WRITE_UP}"
    assert plan.choices[write_up].options == ("workspace", side, KEEP_BOTH)
    _kept_at_the_carried_rename(plan, write_up, PROJECT, "write-up/a.tex", side)


def test_a_revisit_of_a_decided_environment_record_offers_no_keep_both(tmp_path: Path) -> None:
    share, theirs, ours = _started(tmp_path)
    second = _both_edit(share, theirs, ours)
    requirements = f"unit:research_file:{REQUIREMENTS}"
    write_up = f"unit:research_file:{WRITE_UP}"
    share.pull(ours, second, {requirements: "workspace", write_up: "workspace"})
    assert share.preview_pull(ours, second).noop

    plan = share.preview_pull(ours, second, revisit=True).plan
    (side,) = plan.sources
    assert (plan.choices[requirements].kind, plan.choices[requirements].options) == (
        "alternatives", ("workspace", side)
    )
    assert plan.choices[write_up].options == ("workspace", side, KEEP_BOTH)
    _kept_at_the_carried_rename(plan, write_up, PROJECT, "write-up/a.tex", side)


# --- the family gate --------------------------------------------------------------


class _Unread:
    """Published paths that are not to be read."""

    def __iter__(self):
        raise AssertionError("the published paths were read")


@pytest.mark.parametrize(
    "family", sorted(name for name, shape in SHAPE_BY_FAMILY.items() if shape != "file")
)
def test_a_node_and_a_directory_offer_keep_both_and_no_other_unit_does(family: str) -> None:
    offered = family == "node" or SHAPE_BY_FAMILY[family] == "directory"
    assert _offers_keep_both(family, _Unread()) is offered


# --- the sweep ------------------------------------------------------------------


#: Names a file class may hold: an ordinary name, one that is only a suffix,
#: one with no suffix, one that starts with a dot, and the names the families
#: plan by, with `.` and `..`, which no stored path holds.
_NAMES = (
    "a.tex", "n.md", "notes.txt", "a.tar.gz", "README", "a", ".hidden", ".hidden.md",
    ".md", ".tex", ".txt", ".toml", "md", "n.md.bak", ".", "..",
    PAPER_NOTE_SUFFIX, TARGET_STAMP_NAME,
    *(Path(name).name for name in (*PROJECT_ROOT_FILES, PREAMBLE_PATH)),
    *(Path(name).stem for name in (*PROJECT_ROOT_FILES, PREAMBLE_PATH)),
    *LOCAL_DIR_NAMES,
)

#: The directories a name may sit in: the bases the file families plan
#: project-relative paths under, each with a sub-directory and a directory a
#: walk skips, the directory the preamble lies in, and none.
_PROJECT_BASES = (WRITE_UP_BASE, user_note_file.BASE, main_agent_file.BASE)
_DIRECTORIES = (
    "",
    "sub/",
    *(f"{local}/" for local in LOCAL_DIR_NAMES),
    *(f"{base}/" for base in _PROJECT_BASES),
    *(f"{base}/sub/" for base in _PROJECT_BASES),
    *(f"{base}/{local}/" for base in _PROJECT_BASES for local in LOCAL_DIR_NAMES),
    f"{Path(PREAMBLE_PATH).parent.as_posix()}/",
)

_ANCHORS = (
    PROJECT,
    *(
        FileAnchor(kind="working_dir", target="target-0000000000000000", revision=0, dir=kind)
        for kind in WORKING_DIR_KINDS
    ),
    FileAnchor(kind="paper_dir", paper=BUILDABLE),
)

#: Several checkpoint prefixes and counters a rename may take.
_RENAMES = tuple(itertools.product(("00000000", "9f3a07c1", "ffffffff"), (1, 2, 11)))


def _drawn() -> tuple[list[str], list[str]]:
    """Every path the sweep draws, and those of them that are stored paths."""
    drawn = sorted(
        {*(f"{directory}{name}" for directory in _DIRECTORIES for name in _NAMES),
         *PROJECT_ROOT_FILES, PREAMBLE_PATH, *_PROJECT_BASES}
    )
    return drawn, [path for path in drawn if is_contained_path(path)]


def test_keep_both_is_offered_exactly_where_the_family_carries_the_rename() -> None:
    drawn, stored = _drawn()
    # A base's own `.` is drawn and is no stored path.
    for base in _PROJECT_BASES:
        assert f"{base}/." in drawn and f"{base}/." not in stored
    file_families = {name: family for name, family in FAMILY_REGISTRY.items() if family.shape == "file"}
    assert set(file_families) == {
        "research_file", "user_note_file", "main_agent_file", "restricted_literature_file"
    }

    carried: list[tuple[str, FileAnchor, str]] = []
    not_carried: set[tuple[str, str, str]] = set()
    for (name, family), anchor, path in itertools.product(file_families.items(), _ANCHORS, stored):
        if not family.carries(anchor, path):
            continue
        carried.append((name, anchor, path))
        renamed = {family.carries(anchor, rename_form(path, c8, n, whole=False)) for c8, n in _RENAMES}
        assert len(renamed) == 1, (name, anchor, path)
        keeps = renamed.pop()
        assert _offers_keep_both(logical_family(name), [(anchor, path)]) is keeps, (name, anchor, path)
        if not keeps:
            not_carried.add((name, anchor.kind, path))

    assert {name for name, _, _ in carried} == set(file_families)
    assert not_carried == {
        ("research_file", "project", "requirements.txt"),
        ("research_file", "project", "Project.toml"),
        ("research_file", "project", "Manifest.toml"),
        ("research_file", "project", ".openphysics/preamble.tex"),
        ("research_file", "paper_dir", ".md"),
        ("restricted_literature_file", "paper_dir", ".md"),
    }


def test_the_two_note_file_families_carry_alike() -> None:
    """A note file is keyed under `research_file` whichever note family holds it,
    so the logical family answers for both."""
    _, stored = _drawn()
    research, restricted = family_for("research_file"), family_for("restricted_literature_file")
    for anchor, path in itertools.product(_ANCHORS, stored):
        if anchor.kind != "paper_dir":
            continue
        for candidate in (path, *(rename_form(path, c8, n, whole=False) for c8, n in _RENAMES)):
            assert research.carries(anchor, candidate) is restricted.carries(anchor, candidate), candidate


# --- the choice that says keep_both is withheld ------------------------------------


def _withheld(plan: Any, choice_id: str) -> bool:
    return plan.choices[choice_id].keep_both_withheld


@pytest.mark.parametrize("pull", ["both_changed", "theirs_changed"])
@pytest.mark.parametrize(("path", "anchor"), WITHHELD, ids=WITHHELD_IDS)
def test_a_held_file_offered_no_keep_both_says_so_through_an_answer(
    request: pytest.FixtureRequest, pull: str, path: str, anchor: FileAnchor
) -> None:
    source, plan, _ = request.getfixturevalue(pull)
    choice = _choice(plan, "research_file", anchor, path)
    assert choice.kind == ("alternatives" if pull == "both_changed" else "update")
    assert choice.keep_both_withheld is True
    for answer in ("workspace", source.label):
        assert _withheld(apply_choices(plan, {choice.choice_id: answer}), choice.choice_id) is True
    assert _withheld(apply_choices(plan, {}, replace_answers=True), choice.choice_id) is True


@pytest.mark.parametrize("pull", ["both_changed", "theirs_changed"])
@pytest.mark.parametrize(("family", "path", "anchor"), CONTROLS, ids=CONTROL_IDS)
def test_a_held_file_offered_keep_both_does_not_say_it_is_withheld(
    request: pytest.FixtureRequest, pull: str, family: str, path: str, anchor: FileAnchor | None
) -> None:
    _, plan, working_dir = request.getfixturevalue(pull)
    choice = _choice(plan, family, anchor or working_dir, path)
    assert KEEP_BOTH in choice.options
    assert choice.keep_both_withheld is False
    assert _withheld(apply_choices(plan, {choice.choice_id: KEEP_BOTH}), choice.choice_id) is False


def test_a_file_moved_onto_a_carried_path_from_an_exact_name_says_keep_both_is_withheld(
    tmp_path: Path,
) -> None:
    _, plan = _moved_onto(tmp_path, "write-up/y.tex", "requirements.txt")
    assert _choice(plan, "research_file", PROJECT, "write-up/y.tex").keep_both_withheld is True


def test_a_file_moved_onto_an_exact_name_from_a_carried_path_does_not_say_it_is_withheld(
    tmp_path: Path,
) -> None:
    _, plan = _moved_onto(tmp_path, "requirements.txt", "write-up/q.tex")
    assert _choice(plan, "research_file", PROJECT, "requirements.txt").keep_both_withheld is False


def test_a_move_base_and_a_revisit_say_where_keep_both_is_withheld(tmp_path: Path) -> None:
    share, theirs, ours = _started(tmp_path)
    second = _both_edit(share, theirs, ours)
    requirements = f"unit:research_file:{REQUIREMENTS}"
    write_up = f"unit:research_file:{WRITE_UP}"

    moved = share.preview_move_base(ours, second).plan
    assert (_withheld(moved, requirements), _withheld(moved, write_up)) == (True, False)

    share.pull(ours, second, {requirements: "workspace", write_up: "workspace"})
    revisited = share.preview_pull(ours, second, revisit=True).plan
    assert (_withheld(revisited, requirements), _withheld(revisited, write_up)) == (True, False)


def test_a_file_the_workspace_does_not_hold_proposed_in_two_versions_is_not_withheld(
    tmp_path: Path,
) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    one, two = lab.clone(mine, "one"), lab.clone(mine, "two")
    for store, body in ((one, "numpy\n"), (two, "scipy\n")):
        write(store, "requirements.txt", body)
        write(store, "write-up/n.tex", body)
    sides = [lab.checkpoint(mine, lab.publish(one)), lab.checkpoint(mine, lab.publish(two))]
    plan = plan_pull(lab.workspace(mine), sides)
    for path in ("requirements.txt", "write-up/n.tex"):
        choice = _choice(plan, "research_file", PROJECT, path)
        assert (choice.kind, choice.options) == ("alternatives", ("workspace", *(s.label for s in sides)))
        assert choice.keep_both_withheld is False


def test_a_file_only_the_collaborator_holds_is_not_withheld(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    theirs = lab.clone(mine, "theirs")
    write(theirs, "requirements.txt", "numpy\n")
    source = lab.checkpoint(mine, lab.publish(theirs))
    choice = _choice(plan_pull(lab.workspace(mine), [source]), "research_file", PROJECT, "requirements.txt")
    assert (choice.kind, choice.options) == ("addition", ("workspace", source.label))
    assert choice.keep_both_withheld is False


def test_a_goals_and_a_guidance_entrys_choice_offer_no_keep_both_and_are_not_withheld(
    tmp_path: Path,
) -> None:
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    plans = goal(mine, "Plans")
    (entry,) = mine.update_project_guidance([{"content": "Use natural units."}])["entries"]
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    for store, side in ((mine, "mine"), (theirs, "theirs")):
        store.target_update(plans, deliverables=[f"{side} result"], actor="human")
        store.update_project_guidance([{"id": entry["id"], "content": f"Use {side} units."}])
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(
        lab.workspace(mine), [source],
        comparison=[ComparisonStates(incoming=incoming, research=(common,))],
        states={common: lab.checkpoint(mine, common)},
    )
    for choice_id in (f"unit:goal:{plans}", f"unit:guidance_entry:{entry['id']}"):
        choice = plan.choices[choice_id]
        assert (choice.kind, choice.options) == ("alternatives", ("workspace", source.label))
        assert choice.keep_both_withheld is False


def test_a_node_a_record_directory_an_addition_and_a_field_choice_are_not_withheld(
    tmp_path: Path,
) -> None:
    """The plans the reconciliation's own tests build: a node both sides edited,
    a record directory both hold apart, a node only the collaborator added, and a
    note both sides changed."""
    lab = Lab(tmp_path)
    mine = lab.project("mine")
    horizon = goal(mine, "Horizon")
    a = node(mine, "A", "A0", horizon)
    b = node(mine, "B", "B0", horizon)
    common = lab.publish(mine)
    theirs = lab.clone(mine, "theirs")
    node(mine, "A", "A1", horizon, update=True)
    node(theirs, "A", "A2", horizon, update=True)
    node(mine, "B", "B0", horizon, update=True, notes="mine")
    node(theirs, "B", "B0", horizon, update=True, notes="theirs")
    c = node(theirs, "C", "C0", horizon)
    directory = record_directory(mine, "calc.1_R1", {"run.py": "print(1)"})
    record_directory(theirs, "calc.1_R1", {"run.py": "print(2)"})
    incoming = lab.publish(theirs)
    source = lab.checkpoint(mine, incoming)
    plan = plan_pull(
        lab.workspace(mine), [source],
        comparison=[ComparisonStates(incoming=incoming, research=(common,))],
        states={common: lab.checkpoint(mine, common)},
    )
    expected = {
        f"unit:node:{a}": ("alternatives", True),
        f"unit:record_directory:{directory}": ("alternatives", True),
        f"unit:node:{c}": ("addition", False),
        f"field:node:{b}:notes": ("field", False),
    }
    for choice_id, (kind, offered) in expected.items():
        choice = plan.choices[choice_id]
        assert (choice.kind, KEEP_BOTH in choice.options) == (kind, offered), choice_id
        assert choice.keep_both_withheld is False, choice_id
