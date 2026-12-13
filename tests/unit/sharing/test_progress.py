"""Each operation reports its stages, in order, with its counters (ruling R42).

`sharing.md` § Progress fixes the stages each operation reports and in what
order; § `publish.py`, § `operations.py`, § `install.py` and § `materialize.py`
fix which entry point reports what. A recording progress stands in for the
daemon's snapshot and keeps every report.
"""

from __future__ import annotations

import ast
import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import (
    OriginUnavailableError,
    PublicationUnverifiedError,
)
from openphysics.sharing import bookkeeping, operations
from openphysics.sharing import origin as origin_module
from openphysics.sharing import publish as publish_module
from openphysics.sharing.diff import comparable_workspace, state_payloads
from openphysics.sharing.families import APPLY_ORDER
from openphysics.sharing.install import commit_install, recover_install, stage_install
from openphysics.sharing.materialize import counted
from openphysics.sharing.origin import OriginStore
from openphysics.sharing.publish import prepare_push, publish_attempt, recover_push
from openphysics.sharing.types import NO_PROGRESS, OBJECTS_PER_REPORT
from openphysics.store import ensure_project
from openphysics.workflow.transitions import queued_to_inflight, ready_to_queued

from install_lab import Share, node_rows
from sharing_lab import goal, node, record_directory, write

SHARING_SOURCE = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "sharing"


class Recorded:
    """Every report an operation makes, in order."""

    def __init__(self, on_report: Any = None) -> None:
        self.reports: list[tuple[str, int | None, int | None, str | None]] = []
        self._on_report = on_report

    def stage(
        self,
        name: str,
        *,
        done: int | None = None,
        total: int | None = None,
        detail: str | None = None,
    ) -> None:
        self.reports.append((name, done, total, detail))
        if self._on_report is not None:
            self._on_report(name, done, total, detail)

    @property
    def stages(self) -> list[str]:
        """The stages in the order entered, a repeated report of one stage once."""
        entered: list[str] = []
        for name, *_ in self.reports:
            if not entered or entered[-1] != name:
                entered.append(name)
        return entered

    def counters(self, stage: str) -> list[tuple[int, int]]:
        return [
            (done, total)
            for name, done, total, _ in self.reports
            if name == stage and done is not None and total is not None
        ]

    def details(self, stage: str) -> list[str | None]:
        return [detail for name, _, _, detail in self.reports if name == stage]


def _project(share: Share, name: str) -> Any:
    """A workspace with two Goals, a research file and a closed round."""
    store = share.workspace(name)
    first, second = goal(store, "G"), goal(store, "H")
    node(store, "X", "x0", first)
    node(store, "Y", "y0", first, dependencies=["X"])
    node(store, "Z", "z0", second, dependencies=["X"])
    write(store, "write-up/intro.tex", "\\section{Intro}")
    record_directory(store, "0000000000000001.0_R1", {"run.log": "ran", "out.json": "{}"})
    return store


def _entries(store: Any) -> int:
    """The units, files and directories a capture of ``store`` under the empty
    scope reads."""
    return sum(
        len(units) for units in state_payloads(comparable_workspace(store, store.paths, ())).values()
    )


def _objects(folder: Path) -> int:
    """The files a Push writes that the origin holds, temporary copies aside:
    its objects, and its checkpoints' databases."""
    objects = sum(
        1
        for path in (folder / "objects").rglob("*")
        if path.is_file() and not path.name.startswith(".")
    )
    return objects + sum(1 for _ in (folder / "checkpoints").glob("*/database.db.xz"))


# --- Push -------------------------------------------------------------------


def test_a_push_reports_capturing_then_the_five_steps_in_order(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")

    preview_progress = Recorded()
    attempt = prepare_push(
        ada, ada.paths, share.origin, collaborator_name="Ada", scope=(), progress=preview_progress
    )
    confirm_progress = Recorded()
    publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id, progress=confirm_progress)

    assert preview_progress.stages == ["capturing", "building"]
    captured = _entries(ada)
    assert preview_progress.counters("capturing")[0] == (0, captured)
    assert preview_progress.counters("capturing")[-1] == (captured, captured)
    # One report per family `APPLY_ORDER` names, as the build writes it.
    written = len(APPLY_ORDER)
    assert preview_progress.counters("building") == [(done, written) for done in range(written + 1)]
    assert confirm_progress.stages == [
        "confirming",
        "writing_objects",
        "verifying",
        "writing_checkpoint",
        "recording",
    ]
    held = _objects(share.origin.root)
    # A first Push: every object the checkpoint needs is checked, written, verified.
    for stage in ("confirming", "writing_objects", "verifying"):
        assert confirm_progress.counters(stage)[0] == (0, held), stage
        assert confirm_progress.counters(stage)[-1] == (held, held), stage


def test_a_retry_reports_from_the_step_its_attempt_resumes_at(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    attempt = prepare_push(ada, ada.paths, share.origin, collaborator_name="Ada", scope=())

    def unreachable(self: OriginStore, manifest: Any, **kwargs: Any) -> str:
        raise OSError("the folder went away")

    with monkeypatch.context() as patched:
        patched.setattr(OriginStore, "write_checkpoint", unreachable)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id)
    assert ada.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "objects_written"

    retry = Recorded()
    publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id, progress=retry)

    assert retry.stages == ["writing_objects", "verifying", "writing_checkpoint", "recording"]
    # Every object is already in the origin: nothing is left to write.
    assert retry.counters("writing_objects") == [(0, 0)]


def test_a_published_attempt_resumes_at_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    attempt = prepare_push(ada, ada.paths, share.origin, collaborator_name="Ada", scope=())
    record = publish_module._record

    def stopped(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the process stopped")

    with monkeypatch.context() as patched:
        patched.setattr(publish_module, "_record", stopped)
        with pytest.raises(RuntimeError):
            publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id)
    assert publish_module._record is record
    assert ada.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "published"

    retry = Recorded()
    publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id, progress=retry)

    assert retry.stages == ["recording"]


def test_object_counters_are_reported_once_per_placed_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A step 2 report names exactly the objects the writer has placed: the
    reports follow the batches `write_objects` makes durable together."""
    monkeypatch.setattr(origin_module, "_WRITE_BATCH", 4)
    monkeypatch.setattr(publish_module, "OBJECTS_PER_REPORT", 4)
    share = Share(tmp_path)
    ada = _project(share, "ada")
    for index in range(10):
        write(ada, f"write-up/part{index}.tex", f"part {index}\n")
    attempt = prepare_push(ada, ada.paths, share.origin, collaborator_name="Ada", scope=())
    placed_at_report: list[tuple[int, int]] = []

    def on_report(name: str, done: int | None, total: int | None, detail: str | None) -> None:
        if name == "writing_objects" and done is not None:
            placed_at_report.append((done, _objects(share.origin.root)))

    publish_attempt(
        ada, ada.paths, share.origin, attempt.attempt_id, progress=Recorded(on_report)
    )

    total = _objects(share.origin.root)
    assert total > 8
    assert [done for done, _ in placed_at_report] == [
        0,
        *range(4, total, 4),
        total,
    ]
    assert all(done == placed for done, placed in placed_at_report)


def test_the_writers_batch_is_the_object_report() -> None:
    """Step 2 reports once per batch the writer places, so the writer's batch
    and the object counter's cadence are one number (sharing.md § Types)."""
    assert origin_module._WRITE_BATCH == OBJECTS_PER_REPORT
    assert publish_module.OBJECTS_PER_REPORT == OBJECTS_PER_REPORT


def test_a_counter_at_its_own_cadence_reports_twice_for_a_small_push(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    attempt = prepare_push(ada, ada.paths, share.origin, collaborator_name="Ada", scope=())
    progress = Recorded()

    publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id, progress=progress)

    held = _objects(share.origin.root)
    assert held < publish_module.OBJECTS_PER_REPORT
    for stage in ("confirming", "writing_objects", "verifying"):
        assert progress.counters(stage) == [(0, held), (held, held)], stage


# --- Pull and Move Base previews --------------------------------------------


def test_a_pull_preview_reports_materializing_comparing_planning(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")

    progress = Recorded()
    preview = share.preview_pull(bob, first, progress=progress)

    assert preview.plan is not None
    assert progress.stages == ["materializing", "comparing", "planning"]
    assert [
        (done, total, detail)
        for name, done, total, detail in progress.reports
        if name == "materializing"
    ] == [(0, 1, first), (1, 1, first)]


def test_an_incremental_pull_counts_the_checkpoints_it_compares_against(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")
    share.pull(bob, first)
    node(ada, "X", "x1", goal_of(ada, "G"), update=True)
    second = share.push(ada)

    progress = Recorded()
    share.preview_pull(bob, second, progress=progress)

    assert progress.stages == ["materializing", "comparing", "planning"]
    assert [
        (done, total, detail)
        for name, done, total, detail in progress.reports
        if name == "materializing"
    ] == [(0, 1, second), (1, 2, first), (2, 2, first)]


def test_a_preview_that_reads_again_reads_under_comparing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A write landing as the plan resolves makes the preview read its inputs
    again: every read of the comparison happens while `comparing` shows."""
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")
    share.pull(bob, first)
    node(ada, "X", "x1", goal_of(ada, "G"), update=True)
    second = share.push(ada)
    read_under: list[str] = []
    held = operations._held

    def spied(*args: Any, **kwargs: Any) -> Any:
        read_under.append(progress.stages[-1])
        return held(*args, **kwargs)

    monkeypatch.setattr(operations, "_held", spied)
    written = False

    def on_report(name: str, done: Any, total: Any, detail: Any) -> None:
        nonlocal written
        if name == "planning" and not written:
            written = True
            node(bob, "W", "w0", goal(bob, "Local"))

    progress = Recorded(on_report)
    share.preview_pull(bob, second, progress=progress)

    assert progress.stages == ["materializing", "comparing", "planning", "comparing", "planning"]
    assert read_under == ["comparing", "comparing"]


def test_an_ordinary_repeat_pull_reports_nothing(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")
    share.pull(bob, first)

    progress = Recorded()
    preview = share.preview_pull(bob, first, progress=progress)

    assert preview.noop
    assert progress.reports == []


def test_a_move_base_preview_counts_the_target_and_the_base(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    node(ada, "Y", "y1", goal_of(ada, "G"), update=True)
    second = share.push(ada)
    bob = share.workspace("bob")
    share.move_base(bob, first)

    progress = Recorded()
    share.preview_move_base(bob, second, progress=progress)

    assert progress.stages == ["materializing", "comparing", "planning"]
    assert [
        (done, total, detail)
        for name, done, total, detail in progress.reports
        if name == "materializing"
    ] == [(0, 2, second), (1, 2, first), (2, 2, first)]


# --- the apply and the install --------------------------------------------------


def test_an_apply_reports_the_install_phases_with_their_counters(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")
    preview = share.preview_pull(bob, first)

    progress = Recorded()
    assert operations.apply_preview(bob, bob.paths, preview, progress=progress) is None

    assert progress.stages == ["materializing", "staging", "committing", "finishing"]
    files = progress.counters("staging")[-1][1]
    assert files >= 3  # the research file and the round's two members
    assert progress.counters("staging")[0] == (0, files)
    assert progress.counters("staging")[-1] == (files, files)
    steps = progress.counters("finishing")[-1][1]
    assert progress.counters("finishing")[0] == (0, steps)
    assert progress.counters("finishing")[-1] == (steps, steps)
    assert "Y" in node_rows(bob)


def test_an_apply_bringing_answers_reports_planning_first(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")
    share.pull(bob, first)
    g = goal_of(ada, "G")
    node(ada, "X", "x ada", g, update=True)
    node(bob, "X", "x bob", g, update=True)
    preview = share.preview_pull(bob, share.push(ada))
    (open_choice,) = preview.plan.unresolved

    progress = Recorded()
    applied = operations.apply_preview(
        bob, bob.paths, preview, {open_choice: "workspace"}, progress=progress
    )

    assert applied is None
    assert progress.stages == ["planning", "materializing", "staging", "committing", "finishing"]


def test_an_apply_whose_inputs_moved_reports_its_refresh(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")
    preview = share.preview_pull(bob, first)
    node(bob, "W", "w0", goal(bob, "Local"))

    progress = Recorded()
    refreshed = operations.apply_preview(bob, bob.paths, preview, progress=progress)

    assert refreshed is not None
    assert progress.stages == ["materializing", "comparing", "planning"]


def test_an_install_beside_a_main_session_in_its_turn_reports_no_wait(tmp_path: Path) -> None:
    """Running agents are the user's to stop (ruling R51): an install goes
    straight from staging to its commit."""
    share = Share(tmp_path, audience="personal")
    ada = share.workspace("ada")
    write(ada, ".openphysics/main_agent/roadmap.md", "# Roadmap")
    checkpoint = share.push(ada, ("main_agent",))
    bob = share.workspace("bob")
    bookkeeping.select_scope(bob, share.origin_id, ("main_agent",))
    bob.mark_turn_running(session_id="main-1")
    preview = share.preview_pull(bob, checkpoint)

    progress = Recorded()
    assert operations.apply_preview(bob, bob.paths, preview, progress=progress) is None

    assert progress.stages == ["materializing", "staging", "committing", "finishing"]


def test_an_install_over_a_goal_in_flight_reports_no_wait(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = share.workspace("ada")
    g = ada.target_create(label="Horizon", deliverables=["x"], state="ready", actor="human")["id"]
    workdir = ada.paths.root / "calculations" / "horizon.0"
    workdir.mkdir(parents=True)
    (workdir / ".openphysics-target").write_text(json.dumps({"target_id": g, "revision": 0}))
    (workdir / "run.py").write_text("print(1)")
    bob = share.workspace("bob")
    share.pull(bob, share.push(ada))
    ready_to_queued.apply(bob, g, actor="system")
    queued_to_inflight.apply(bob, g, actor="system")
    (workdir / "run.py").write_text("print(2)")
    preview = share.preview_pull(bob, share.push(ada))

    progress = Recorded()
    assert operations.apply_preview(bob, bob.paths, preview, progress=progress) is None

    assert progress.stages == ["materializing", "staging", "committing", "finishing"]


def test_a_restore_reports_its_move_base_then_its_install(tmp_path: Path) -> None:
    share = Share(tmp_path, audience="personal")
    ada = _project(share, "ada")
    checkpoint = share.push(ada)
    store = ensure_project(share.root / "fresh")

    progress = Recorded()
    operations.restore_workspace(
        store, store.paths, share.origin.root, checkpoint, progress=progress
    )

    assert progress.stages == [
        "materializing",
        "comparing",
        "planning",
        "staging",
        "committing",
        "finishing",
    ]


# --- recovery ---------------------------------------------------------------


def test_recovery_reports_the_install_it_finishes(tmp_path: Path) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    first = share.push(ada)
    bob = share.workspace("bob")
    preview = share.preview_pull(bob, first)
    _, plan = operations._install_plan(
        bob, bob.paths, preview, preview.plan, preview.draft, operation="pull",
        materialization=preview.materializations[preview.checkpoint_id],
    )
    install_id = stage_install(bob, bob.paths, share.origin, plan)
    commit_install(bob, bob.paths, install_id)
    assert bob.get_sharing_install_state()["phase"] == "finishing"

    progress = Recorded()
    recover_install(bob, bob.paths, progress=progress)

    assert progress.stages == ["finishing"]
    steps = progress.counters("finishing")[-1][1]
    assert progress.counters("finishing")[-1] == (steps, steps)
    assert bob.get_sharing_install_state() is None


def test_recovery_reports_the_steps_of_a_push_it_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    share = Share(tmp_path)
    ada = _project(share, "ada")
    attempt = prepare_push(ada, ada.paths, share.origin, collaborator_name="Ada", scope=())

    def unreachable(self: OriginStore, manifest: Any, **kwargs: Any) -> str:
        raise OSError("the folder went away")

    with monkeypatch.context() as patched:
        patched.setattr(OriginStore, "write_checkpoint", unreachable)
        with pytest.raises(PublicationUnverifiedError):
            publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id)

    progress = Recorded()
    recover_push(ada, ada.paths, share.origin, progress=progress)

    assert progress.stages == ["writing_objects", "verifying", "writing_checkpoint", "recording"]
    assert ada.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"


def test_recovery_reports_a_published_attempt_only_under_its_own_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every `published` attempt is recorded by the first recovery that runs; a
    handle of another origin does not report it as its own."""
    share = Share(tmp_path)
    ada = _project(share, "ada")
    attempt = prepare_push(ada, ada.paths, share.origin, collaborator_name="Ada", scope=())

    def stopped(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the process stopped")

    with monkeypatch.context() as patched:
        patched.setattr(publish_module, "_record", stopped)
        with pytest.raises(RuntimeError):
            publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id)
    other = OriginStore.create(tmp_path / "other", label="other", audience="personal")
    bookkeeping.attach_origin(ada, other.identity(), other.root)

    elsewhere = Recorded()
    recover_push(ada, ada.paths, other, progress=elsewhere)

    assert ada.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"
    assert elsewhere.reports == []


# --- the pieces -----------------------------------------------------------------


def test_recovery_reports_its_own_published_attempt_when_its_folder_does_not_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recording is a store write: the origin's own `published` attempt reports
    `recording` under it whether or not its folder answers."""
    share = Share(tmp_path)
    ada = _project(share, "ada")
    attempt = prepare_push(ada, ada.paths, share.origin, collaborator_name="Ada", scope=())

    def stopped(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the process stopped")

    with monkeypatch.context() as patched:
        patched.setattr(publish_module, "_record", stopped)
        with pytest.raises(RuntimeError):
            publish_attempt(ada, ada.paths, share.origin, attempt.attempt_id)
    shutil.rmtree(share.origin.root)

    progress = Recorded()
    with pytest.raises(OriginUnavailableError):
        recover_push(ada, ada.paths, share.origin, progress=progress)

    assert progress.stages == ["recording"]
    assert ada.get_sharing_publish_attempt(attempt.attempt_id)["state"] == "recorded"


def test_counted_fills_in_the_count_a_report_does_not_carry() -> None:
    progress = Recorded()
    counted(progress, 1, 3).stage("materializing", detail="c")
    counted(progress, 1, 3).stage("materializing", done=5, total=9)

    assert progress.reports == [("materializing", 1, 3, "c"), ("materializing", 5, 9, None)]


def test_the_default_progress_reports_nowhere() -> None:
    assert NO_PROGRESS.stage("capturing", done=1, total=2, detail="x") is None


def test_nothing_under_sharing_imports_the_daemon() -> None:
    """The library reports through its callback; the daemon, the service and the
    surface that hold the snapshot stay outside it (ruling R42)."""
    forbidden = {"daemon", "service", "sharing_surface", "fastapi", "uvicorn", "starlette"}
    found: list[str] = []
    for path in sorted(SHARING_SOURCE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        depth = len(path.relative_to(SHARING_SOURCE).parts)
        for statement in ast.walk(tree):
            if isinstance(statement, ast.Import):
                names = [alias.name for alias in statement.names]
            elif isinstance(statement, ast.ImportFrom):
                if statement.level and statement.level <= depth:
                    continue  # a module of `sharing/` itself
                prefix = statement.module or ""
                names = [
                    f"{prefix}.{alias.name}" if prefix else alias.name
                    for alias in statement.names
                ]
            else:
                continue
            for name in names:
                parts = name.split(".")
                if parts[0] == "openphysics" and len(parts) > 1:
                    parts = parts[1:]
                if parts[0] in forbidden:
                    found.append(f"{path.relative_to(SHARING_SOURCE)}: {name}")
    assert found == []


def goal_of(store: Any, label: str) -> str:
    """The id of the Goal labelled ``label``."""
    (target,) = [row for row in store.list_targets() if row["label"] == label]
    return str(target["id"])


def test_a_checkpoint_diff_reports_materialization_before_comparing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from openphysics import sharing_surface

    share = Share(tmp_path)
    ada = _project(share, "ada")
    checkpoint = share.push(ada)
    bob = share.workspace("bob")
    surface = sharing_surface.SharingSurface(bob, bob.paths)
    progress = Recorded()
    stage = sharing_surface._Run.stage

    def record(run, name, **kwargs):
        progress.stage(name, **kwargs)
        stage(run, name, **kwargs)

    monkeypatch.setattr(sharing_surface._Run, "stage", record)

    surface.diff("workspace", f"{share.origin_id}:{checkpoint}")

    assert progress.stages == ["materializing", "comparing"]
    assert progress.counters("materializing") == [(0, 1)]
