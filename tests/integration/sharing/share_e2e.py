"""Workspaces sharing through origin folders, each served by its own daemon process.

A scenario is people working in separate projects: each project has a real
daemon process (``share_e2e_daemon.py``) and every sharing operation is an
``openphysics share … --json`` command, whose transport finds that daemon
through the project's lock file and posts to its ``/sharing`` routes. The
command runs in this process (``openphysics.cli.main``); the daemon it talks to
does not. Six of the routes no command reaches — a checkpoint's contents, the
workspace's unit read, a held Pull's choice and its resolution, the unfinished
Push attempts and the rebinding of an origin's folder — are called by their
address through `Daemon.call`. Research state is written through the store, as
an agent's MCP process writes it, and read back through the store to see what an
operation left.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

import httpx

from openphysics import cli
from openphysics.daemon_runtime import READY_PREFIX
from openphysics.store import OpenPhysicsStore, ensure_project

DAEMON_ENTRY = Path(__file__).with_name("share_e2e_daemon.py")

#: Ceiling on a daemon's start, sized for a loaded machine.
START_TIMEOUT_SECONDS = 90.0
#: Ceiling on one route call, sized for a materialization on a loaded machine.
CALL_TIMEOUT_SECONDS = 120.0

NODE_FIELDS: dict[str, Any] = {
    "description": "a statement",
    "variables_introduced": [],
    "variables_used": [],
    "assumptions": [],
    "actor": "human",
}


# --- daemons -----------------------------------------------------------------


@dataclass
class Daemon:
    """One daemon process serving one project."""

    root: Path
    process: subprocess.Popen[str]
    ready: dict[str, Any]
    stderr: list[str] = field(default_factory=list)

    @property
    def base_url(self) -> str:
        return f"http://{self.ready['host']}:{self.ready['port']}"

    def call(self, method: str, path: str, *, body: Any = None, query: Any = None) -> Any:
        """One route call; the decoded answer, whatever its status."""
        response = httpx.request(
            method,
            f"{self.base_url}{path}",
            json=body,
            params=query,
            headers={"Authorization": f"Bearer {self.ready['token']}"},
            timeout=CALL_TIMEOUT_SECONDS,
        )
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, response.text

    def get(self, path: str, **query: Any) -> Any:
        status, payload = self.call("GET", path, query=query or None)
        assert status == 200, (path, status, payload)
        return payload

    def wait_exit(self, timeout: float = 30.0) -> int:
        return self.process.wait(timeout=timeout)

    def stop(self) -> None:
        """A clean stop: the daemon unlinks its lock and flushes what it holds."""
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)


def spawn_daemon(root: Path, faults: dict[str, Any] | None = None) -> subprocess.Popen[str]:
    env = os.environ.copy()
    env["OPENPHYSICS_E2E_FAULTS"] = json.dumps(faults or {})
    return subprocess.Popen(
        [
            sys.executable,
            str(DAEMON_ENTRY),
            "--project-root",
            str(root),
            "--host",
            "127.0.0.1",
            "--port",
            "0",
            "--idle-timeout-seconds",
            "0",
            "--lock-check-interval-seconds",
            "1",
            "--log-level",
            "warning",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )


def await_ready(root: Path, process: subprocess.Popen[str]) -> Daemon:
    assert process.stdout is not None and process.stderr is not None
    captured: list[str] = []
    threading.Thread(
        target=lambda: captured.extend(process.stderr),  # type: ignore[arg-type]
        daemon=True,
    ).start()
    deadline = time.monotonic() + START_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        line = process.stdout.readline()
        if not line:
            if process.poll() is not None:
                time.sleep(0.2)
                raise AssertionError(
                    f"daemon for {root} exited before ready (rc={process.returncode}):\n"
                    + "".join(captured)
                )
            continue
        if line.startswith(READY_PREFIX):
            ready = json.loads(line[len(READY_PREFIX):])
            # Keep the pipe drained so the daemon never blocks on a full stdout.
            threading.Thread(
                target=lambda: [None for _ in process.stdout],  # type: ignore[union-attr]
                daemon=True,
            ).start()
            return Daemon(root=root, process=process, ready=ready, stderr=captured)
    process.kill()
    raise AssertionError(f"daemon for {root} did not report ready")


# --- workspaces --------------------------------------------------------------


class Refused(AssertionError):
    """An ``openphysics share`` command that exited non-zero."""

    def __init__(self, argv: Sequence[str], code: int, out: str, err: str) -> None:
        super().__init__(f"share {' '.join(argv)} exited {code}:\n{out}\n{err}")
        self.code = code
        self.answer = json.loads(out) if out.strip() else None
        self.stderr = err


@dataclass
class Workspace:
    """One person's project, its daemon, and the store an agent writes through."""

    name: str
    root: Path
    store: OpenPhysicsStore
    daemon: Daemon | None = None
    #: The Critic's brief `verdict` casts under, by Goal and its revision.
    briefs: dict[tuple[str, int], str] = field(default_factory=dict)

    # --- the CLI -------------------------------------------------------------

    def share(self, *argv: str) -> Any:
        """Run ``openphysics share <argv> --json`` against this project's daemon.

        Returns the route's answer as the command printed it; a command that
        exits non-zero raises `Refused` carrying what it printed. The command
        prints to the process's `sys.stdout`, which this redirects, so one runs
        at a time: a call made while another is open goes through
        `Daemon.call` from its own thread.
        """
        out, err = io.StringIO(), io.StringIO()
        full = ["share", *argv, "--project-root", str(self.root), "--json"]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(full)
        if code != 0:
            raise Refused(argv, code, out.getvalue(), err.getvalue())
        return json.loads(out.getvalue())

    def refused(self, *argv: str) -> Refused:
        """Run a command that must exit non-zero; what it printed."""
        try:
            answer = self.share(*argv)
        except Refused as refusal:
            return refusal
        raise AssertionError(f"share {' '.join(argv)} was not refused: {answer}")

    # --- sharing operations, each through the CLI ----------------------------

    def create_origin(self, folder: Path, *, label: str, audience: str) -> str:
        answer = self.share(
            "create", "--folder", str(folder), "--label", label, "--audience", audience
        )
        assert answer["ok"] is True, answer
        return str(answer["origin"]["origin_id"])

    def attach(self, folder: Path) -> str:
        answer = self.share("attach", "--folder", str(folder))
        assert answer["ok"] is True, answer
        return str(answer["origin"]["origin_id"])

    def push_preview(self, origin_id: str, *, scope: Sequence[str] | None = None) -> dict[str, Any]:
        argv = ["push-preview", origin_id, "--collaborator-name", self.name]
        if scope is not None:
            argv += ["--scope", *scope]
        answer = self.share(*argv)
        assert answer["ok"] is True and answer["state"] == "previewed", answer
        return answer

    def push(self, origin_id: str, *, scope: Sequence[str] | None = None) -> str:
        """Preview and confirm a Push; the published checkpoint's id."""
        previewed = self.push_preview(origin_id, scope=scope)
        confirmed = self.share("push", origin_id, previewed["attempt_id"])
        assert confirmed["ok"] is True and confirmed["state"] == "recorded", confirmed
        assert confirmed["checkpoint_id"] == previewed["checkpoint_id"], confirmed
        return str(confirmed["checkpoint_id"])

    def pull_preview(self, origin_id: str, checkpoint: str, *, revisit: bool = False) -> dict[str, Any]:
        argv = ["pull-preview", origin_id, checkpoint]
        if revisit:
            argv.append("--revisit")
        answer = self.share(*argv)
        assert answer["ok"] is True, answer
        return answer

    def move_base_preview(self, origin_id: str, checkpoint: str) -> dict[str, Any]:
        answer = self.share("move-base-preview", origin_id, checkpoint)
        assert answer["ok"] is True, answer
        return answer

    def apply(
        self,
        origin_id: str,
        preview: dict[str, Any],
        choices: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Apply a preview with ``choices`` given as ``--choice`` pairs; the answer."""
        verb = "pull" if preview["operation"] == "pull" else "move-base"
        argv = [verb, origin_id, preview["preview_id"]]
        for choice_id, answer in (choices or {}).items():
            argv += ["--choice", choice_id, answer]
        try:
            return self.share(*argv)
        except Refused as refusal:
            if refusal.answer is None:
                raise
            return refusal.answer

    def pull(
        self,
        origin_id: str,
        checkpoint: str,
        choices: dict[str, str] | None = None,
        *,
        revisit: bool = False,
    ) -> dict[str, Any]:
        """Preview and apply a Pull that must install; the preview it applied."""
        preview = self.pull_preview(origin_id, checkpoint, revisit=revisit)
        assert not preview.get("noop"), preview
        applied = self.apply(origin_id, preview, choices)
        assert applied["ok"] is True and applied.get("applied") is True, applied
        assert applied["warnings"] == [], applied
        return preview

    def move_base(
        self, origin_id: str, checkpoint: str, choices: dict[str, str] | None = None
    ) -> dict[str, Any]:
        preview = self.move_base_preview(origin_id, checkpoint)
        applied = self.apply(origin_id, preview, choices)
        assert applied["ok"] is True and applied.get("applied") is True, applied
        assert applied["warnings"] == [], applied
        return preview

    def draft(self, origin_id: str) -> dict[str, Any]:
        return self.share("draft", origin_id)

    def checkpoints(self, origin_id: str) -> dict[str, dict[str, Any]]:
        """The origin's checkpoints by id, as the listing classifies them."""
        listing = self.share("checkpoints", origin_id)
        return {row["checkpoint_id"]: row for row in listing["checkpoints"]}

    # --- research state, written as an agent writes it ------------------------

    def goal(self, label: str) -> str:
        return str(self.store.target_create(label=label, deliverables=["a result"], actor="human")["id"])

    def node(
        self,
        label: str,
        content: str,
        target: str,
        *,
        dependencies: Sequence[str] | None = None,
        update: bool = False,
        **fields: Any,
    ) -> str:
        """Store or update a node; its uid. An update given no ``dependencies``
        keeps the node's own."""
        self.store.store_node(
            label=label,
            content=content,
            target=target,
            dependencies=None if dependencies is None else list(dependencies),
            may_update=True if update else None,
            **{**NODE_FIELDS, **fields},
        )
        return self.uid(label)

    def uid(self, label: str) -> str:
        with self.store.read_transaction() as conn:
            row = conn.execute("SELECT uid FROM nodes WHERE label = ?", (label,)).fetchone()
        assert row is not None, label
        return str(row["uid"])

    def write(self, relative: str, body: str | bytes) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(body, bytes):
            path.write_bytes(body)
        else:
            path.write_text(body, encoding="utf-8")
        return path

    def record_directory(self, name: str, members: dict[str, str], *, closed: bool = True) -> str:
        """A round's record directory; closed by a report citing it where ``closed``."""
        reference = f".openphysics/record/code/{name}"
        for relative, body in members.items():
            self.write(f"{reference}/{relative}", body)
        if closed:
            self.report(reference, summary=name)
        return reference

    def report(self, reference: str, *, summary: str) -> str:
        row = self.store.upsert_communication(
            kind="report",
            role_set="calculator",
            payload={"summary": summary, "artifacts": [{"kind": "record_dir", "ref": reference}]},
        )
        return str(row["id"])

    def file_import(self, import_id: str, root: str, body: bytes) -> None:
        """One copied file onboarded as its own import root."""
        self.write(root, body)
        rows = [row for row in self.store.get_onboarded_files() if row.get("import_id") != import_id]
        self.store.set_onboarded_files(
            rows + [{"import_id": import_id, "path": root, "build_policy": "buildable", "origin": "/elsewhere"}]
        )

    def stage(
        self,
        stem: str,
        goal: str,
        *,
        products: Sequence[str] = (),
        dependencies: Sequence[str] | None = None,
        note: str | None = None,
    ) -> tuple[str, str]:
        """A prenode under ``goal`` declaring ``dependencies`` and, given
        ``products``, its Stage resolved into a stable node of each of those
        labels, in their order, with ``note`` as the resolution's note.

        The human's override passes the review gate, which refuses a prenode
        with no counted verdict and one whose Goal is not completed. Returns
        the handle, ``draft:`` and the stem in upper case, and the Stage's uid.
        """
        written = self.store.store_prenode(
            label_stem=stem,
            description=f"the Stage {stem}",
            content=f"{stem}: the narrative of the Stage",
            dependencies=None if dependencies is None else list(dependencies),
            target=goal,
            actor="human",
        )
        assert written.draft is not None, written
        handle = written.draft.draft_handle
        for label in products:
            self.store.store_node(
                label=label,
                content=f"{label}: a result of {handle}",
                draft_handle=handle,
                override_review=True,
                **NODE_FIELDS,
            )
        if products:
            self.store.mark_draft_resolved(
                draft_handle=handle, resolution_state="resolved", note=note, actor="human"
            )
        with self.store.read_transaction() as conn:
            row = conn.execute(
                "SELECT uid FROM draft_handles WHERE draft_handle = ?", (handle,)
            ).fetchone()
        assert row is not None, handle
        return handle, str(row["uid"])

    def verdict(self, kind: str, ref: str, goal: str, *, report: str | None = None) -> str:
        """A Critic's verdict in round 1 on one product of ``goal``, at the hash the
        store answers for it now and under the Goal's current revision; the
        judgment's id.

        ``kind`` is ``prenode`` (``ref`` the handle), ``file`` or ``directory``
        (``ref`` the project-relative path) or ``target_completion`` (``ref`` the
        Goal's id). The verdict carries a suggested diff, names ``report`` where
        one is given, and is cast under the Calculator's Critic's brief of the
        Goal's current revision, which the first verdict at that revision writes.
        """
        from openphysics.store.product_judgments import Product

        revision = int(self.store.target_get(goal)["revision"])
        if (goal, revision) not in self.briefs:
            self.briefs[(goal, revision)] = str(
                self.store.upsert_communication(
                    kind="brief",
                    role_set="calculator-critic",
                    target_id=goal,
                    revision=revision,
                    round=1,
                    payload={"instructions": "Judge each product of the round."},
                )["id"]
            )
        digest = (
            self.store.prenode_live_hash(ref)
            if kind == "prenode"
            else self.store.live_product_hash(Product(kind=kind, ref=ref))
        )
        assert digest is not None, (kind, ref)
        row = self.store.judge_product(
            product_kind=kind,
            product_ref=ref,
            hash=digest,
            critic_role_set="calculator-critic",
            verdict="MINOR",
            feedback=f"{ref} stands, with one remark",
            round=1,
            target_id=goal,
            revision=revision,
            brief_id=self.briefs[(goal, revision)],
            suggested_diff=f"reword the opening of {ref}",
            report_id=report,
        )
        return str(row["judgment_id"])

    def paper(
        self,
        arxiv_id: str,
        *,
        note: str | None = None,
        tier: int = 2,
        target: str | None = None,
    ) -> dict[str, Any]:
        """A paper's metadata at ``tier`` with every published field, its row as
        the store answers it.

        The paper holds an INSPIRE texkey made from the arXiv identifier
        (``2401.00001`` holds ``Smith:2024aab``), which names its identity and
        its folder, and a ``doi``. Given ``note``, a note file of that name stands
        directly in the paper's folder, with its row naming ``target``.
        """
        texkey = f"Smith:20{arxiv_id[:2]}" + "".join(
            chr(ord("a") + int(digit)) for digit in arxiv_id[-3:]
        )
        row = self.store.upsert_paper_metadata(
            {
                "inspire_texkey": texkey,
                "arxiv_id": arxiv_id,
                "doi": f"10.1000/{arxiv_id}",
                "title": f"A paper, {arxiv_id}",
                "authors": ["A. Smith", "B. Jones"],
                "abstract": f"The abstract of {arxiv_id}.",
                "publication_year": 2000 + int(arxiv_id[:2]),
                "bibtex": f"@article{{{texkey},\n  title = {{A paper, {arxiv_id}}}\n}}",
                "relevance": "the conventions the Goal follows",
                "tags": ["conventions", "two-loop"],
                "tier": tier,
            },
            actor="human",
        )
        if note is not None:
            relative = f"literature/{row['folder']}/{note}"
            self.write(relative, f"Notes on {arxiv_id}.\n")
            self.store.insert_paper_note(
                paper_id=int(row["paper_id"]),
                author_role="digester",
                author_user=self.name,
                file_path=relative,
                target_id=target,
            )
        return row

    def working_dir(
        self, kind: str, name: str, goal: str, members: dict[str, str | bytes]
    ) -> str:
        """A working directory ``<kind>/<name>`` of ``goal``'s current revision,
        ``kind`` ``calculations`` or ``code``: its stamp, written here, and its
        ``members``. Returns the directory's project-relative path."""
        directory = f"{kind}/{name}"
        revision = int(self.store.target_get(goal)["revision"])
        self.write(
            f"{directory}/.openphysics-target",
            json.dumps({"target_id": goal, "revision": revision}, sort_keys=True),
        )
        for relative, body in members.items():
            self.write(f"{directory}/{relative}", body)
        return directory

    # --- reading what an operation left ---------------------------------------

    def nodes(self) -> dict[str, dict[str, Any]]:
        """Every node's stored row, by label."""
        with self.store.read_transaction() as conn:
            rows = conn.execute(
                "SELECT node_id, uid, label, content, status, review_state, flagged, flag_reason FROM nodes"
            ).fetchall()
        return {str(row["label"]): dict(row) for row in rows}

    def edges(self) -> set[tuple[str, str]]:
        """Every dependency edge, as ``(dependent label, dependency label)``."""
        with self.store.read_transaction() as conn:
            rows = conn.execute(
                "SELECT n.label AS dependent, d.label AS dependency FROM dependencies e "
                "JOIN nodes n ON n.node_id = e.node_id "
                "JOIN nodes d ON d.node_id = e.depends_on_node_id"
            ).fetchall()
        return {(str(row["dependent"]), str(row["dependency"])) for row in rows}

    def label_of(self, uid: str) -> str:
        with self.store.read_transaction() as conn:
            row = conn.execute("SELECT label FROM nodes WHERE uid = ?", (uid,)).fetchone()
        assert row is not None, uid
        return str(row["label"])

    def revisions(self) -> dict[str, Any]:
        return self.store.get_project_state_revision_snapshot()


# --- a project at scale ---------------------------------------------------------


def populate(store: OpenPhysicsStore, nodes: int) -> dict[str, int]:
    """Fill a project with ``nodes`` nodes and proportional Goals, files and changes.

    Twenty nodes to a Goal, each resting on the one before it, the first on the
    previous Goal's first and every fifth also on its counterpart there; a
    research file of about 1.5 KB for every ten nodes; a closed round's record
    directory of three files for every two Goals; every node's creation in the
    change log and one node in ten revised once. Returns the counts.
    """
    per_goal = 20
    goals = nodes // per_goal
    fields = {key: value for key, value in NODE_FIELDS.items() if key != "actor"}
    for g in range(goals):
        target = store.target_create(label=f"Goal {g}", deliverables=["a result"], actor="human")["id"]
        batch = []
        for j in range(per_goal):
            dependencies = [f"G{g}N{j - 1}"] if j else ([f"G{g - 1}N0"] if g else [])
            if g and j % 5 == 4:
                dependencies.append(f"G{g - 1}N{j}")
            batch.append({
                "label": f"G{g}N{j}",
                "content": f"Statement G{g}N{j}: " + "x" * 150,
                "target": target,
                "dependencies": dependencies,
                **fields,
            })
        result = store.store_nodes_batch(batch, actor="human")
        assert not result.failed, result.failed
    root = store.paths.root
    for i in range(nodes // 10):
        path = root / f"write-up/sections/s{i}.tex"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"% section {i}\n" + ("A line of the section's argument.\n" * 45), encoding="utf-8")
    for g in range(0, goals, 2):
        reference = f".openphysics/record/code/{g:016x}.0_R1"
        for name in ("run.log", "result.json", "calc.py"):
            member = root / reference / name
            member.parent.mkdir(parents=True, exist_ok=True)
            member.write_text(f"{name} of round {g}\n" * 20, encoding="utf-8")
        store.upsert_communication(
            kind="report",
            role_set="calculator",
            payload={"summary": f"round {g}", "artifacts": [{"kind": "record_dir", "ref": reference}]},
        )
    revise(store, nodes, step=10, tag="revised")
    return {"nodes": goals * per_goal, "goals": goals, "files": nodes // 10, "rounds": (goals + 1) // 2}


def revise(
    store: OpenPhysicsStore, nodes: int, *, step: int, tag: str, offset: int = 0
) -> int:
    """Revise one node in ``step``, from the node at ``offset``; the number revised."""
    per_goal = 20
    revised = 0
    with store.read_transaction() as conn:
        targets = {
            str(row["label"]): str(row["target_id"])
            for row in conn.execute("SELECT label, target_id FROM nodes")
        }
    for index in range(offset, nodes, step):
        label = f"G{index // per_goal}N{index % per_goal}"
        store.store_node(
            label=label,
            content=f"Statement {label}, {tag}: " + "y" * 150,
            target=targets[label],
            may_update=True,
            **NODE_FIELDS,
        )
        revised += 1
    return revised


# --- transport and the agent's read-only tools --------------------------------


def transport(
    source: Path,
    destination: Path,
    *,
    manifests: bool = True,
    databases: bool = True,
    objects: bool = True,
) -> None:
    """Deliver one copy of an origin folder into another, as a sync service does.

    The origin file always travels; ``manifests``, ``databases`` and
    ``objects`` say which of the checkpoints' manifests, their databases and the
    object files travel on this delivery, as a folder still syncing holds some
    of them and not yet the rest. Each file lands whole under its own name.
    """
    for path in sorted(source.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(source)
        top = relative.parts[0]
        database = top == "checkpoints" and path.name == "database.db.xz"
        if (
            (top == "checkpoints" and not database and not manifests)
            or (database and not databases)
            or (top == "objects" and not objects)
        ):
            continue
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(f".{target.name}.part")
        partial.write_bytes(path.read_bytes())
        os.replace(partial, target)


class Tools:
    """The agent's read-only `share.*` tools, run as the MCP server runs them:
    the sharing library in its own process, beside the workspace's daemon.

    A call runs the tool, whose text is the rendering of the read route's
    payload, and answers that payload, read through the same surface, so a test
    asserts on the fields the rendering is made of."""

    def __init__(self, root: Path) -> None:
        from openphysics.mcp import share_tools
        from openphysics.mcp.registry import collect_registry
        from openphysics.service import BackendService

        self.backend = BackendService(root, process="mcp")
        self.registry = collect_registry([share_tools])

    def __call__(self, tool_id: str, **arguments: Any) -> Any:
        _metadata, handler = self.registry[tool_id]
        rendered = handler(self.backend, **arguments)
        assert isinstance(rendered, str) and rendered, f"{tool_id} rendered nothing"
        return self._payload(tool_id, **arguments)

    def _payload(self, tool_id: str, **arguments: Any) -> Any:
        surface = {
            "share.list_origins": self.backend.sharing_origins,
            "share.list_checkpoints": self.backend.sharing_checkpoints,
            "share.get_checkpoint": self.backend.sharing_checkpoint,
            # The route's payload is the checkpoint's whole listing; `family`
            # and `offset` choose the view the tool renders of it.
            "share.list_contents": lambda origin_id, checkpoint_id, **_view: (
                self.backend.sharing_contents(origin_id, checkpoint_id)
            ),
            "share.inspect": self.backend.sharing_unit,
            "share.diff": self.backend.sharing_diff,
        }[tool_id]
        return surface(**arguments)


#: The display names a draft's dispositions carry beside their identities.
_NAME_KEYS = frozenset({"name", "from_name", "to_name"})


def identities(entries: Any) -> Any:
    """A view's entries by their identities, without the display names they and
    the entries inside them carry: a draft's dispositions as its manifest's
    provenance records them."""
    if isinstance(entries, dict):
        return {
            key: identities(value) for key, value in entries.items() if key not in _NAME_KEYS
        }
    if isinstance(entries, list):
        return [identities(entry) for entry in entries]
    return entries


def checkpoint_rows(folder: Path, checkpoint_id: str, sql: str) -> list[tuple[Any, ...]]:
    """What ``sql`` reads from a checkpoint's database in the origin folder at
    ``folder``, off a local copy."""
    import lzma
    import sqlite3
    import tempfile

    compressed = folder / "checkpoints" / checkpoint_id / "database.db.xz"
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / "checkpoint.db"
        copy.write_bytes(lzma.decompress(compressed.read_bytes()))
        conn = sqlite3.connect(copy)
        try:
            return [tuple(row) for row in conn.execute(sql)]
        finally:
            conn.close()


def write_unsupported(folder: Path, like: str) -> str:
    """A verifying checkpoint of a newer sharing format, made from ``like``'s."""
    from openphysics.sharing import SHARING_FORMAT_VERSION
    from openphysics.sharing.canonical import canonical_json, object_hash

    payload = json.loads((folder / "checkpoints" / like / "checkpoint.json").read_bytes())
    payload["format_version"] = SHARING_FORMAT_VERSION + 98
    payload["collaborator_name"] = "Future"
    raw = canonical_json(payload)
    checkpoint_id = object_hash(raw)
    (folder / "checkpoints" / checkpoint_id).mkdir()
    (folder / "checkpoints" / checkpoint_id / "checkpoint.json").write_bytes(raw)
    return checkpoint_id


def write_damaged(folder: Path) -> str:
    """A checkpoint file whose bytes do not hash to its name."""
    checkpoint_id = "e" * 64
    (folder / "checkpoints" / checkpoint_id).mkdir()
    (folder / "checkpoints" / checkpoint_id / "checkpoint.json").write_bytes(b'{"not": "this"}')
    return checkpoint_id


class Scenario:
    """The workspaces and origin folders of one scenario, and their daemons."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.workspaces: dict[str, Workspace] = {}
        self._daemons: list[Daemon] = []

    def folder(self, name: str) -> Path:
        return self.root / "folders" / name

    def workspaces_for(
        self, *names: str, faults: dict[str, dict[str, Any]] | None = None
    ) -> list[Workspace]:
        """Fresh projects, each with its daemon started; the daemons start together."""
        roots = []
        for name in names:
            root = self.root / name
            root.mkdir(parents=True)
            ensure_project(root)
            roots.append(root)
        processes = [
            spawn_daemon(root, (faults or {}).get(name)) for name, root in zip(names, roots)
        ]
        made = []
        for name, root, process in zip(names, roots, processes):
            daemon = await_ready(root, process)
            self._daemons.append(daemon)
            workspace = Workspace(name=name, root=root, store=OpenPhysicsStore(root), daemon=daemon)
            self.workspaces[name] = workspace
            made.append(workspace)
        return made

    def serve(self, workspace: Workspace, faults: dict[str, Any] | None = None) -> Daemon:
        """Start a daemon for a project the scenario has so far driven directly."""
        daemon = await_ready(workspace.root, spawn_daemon(workspace.root, faults))
        self._daemons.append(daemon)
        workspace.daemon = daemon
        return daemon

    def restart(self, workspace: Workspace, faults: dict[str, Any] | None = None) -> Daemon:
        """Start ``workspace``'s daemon again, its previous process gone."""
        if workspace.daemon is not None and workspace.daemon.process.poll() is None:
            workspace.daemon.stop()
        daemon = await_ready(workspace.root, spawn_daemon(workspace.root, faults))
        self._daemons.append(daemon)
        workspace.daemon = daemon
        return daemon

    def close(self) -> None:
        for daemon in self._daemons:
            daemon.stop()
