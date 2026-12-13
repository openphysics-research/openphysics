"""Keep-both across every kind of unit one Pull can meet, and trust selection.

Ada and Bob diverge on everything at once: two nodes independently labelled L,
a node X both edited (Ada's now resting on a new node N), `write-up/intro.tex`,
a copied file onboarded as a single-file import root, a node R only Ada
reviewed, and a round Ada closed whose record directory has the name of a round
still open in Bob's project. Bob pulls Ada's checkpoint.

The contracts: `sharing-history-dag-design.md` § 5 (Labels), § 7 (trust
selection), § 9 (Research files); `sharing.md` § Deterministic renames,
§ Keep-both, removals and support, § Identity and labels, § Installing Pull and
Move Base (the open-round conflict, ruling R26), § Trust selection;
`daemon-api-contract.md` § Sharing (the preview's `policy`, and the apply
answering the preview its answers leave open).
"""

from __future__ import annotations

import json
from typing import Any

from share_e2e import Scenario, checkpoint_rows

ROUND = ".openphysics/record/code/r.1_R1"


def _choice(preview: dict[str, Any], choice_id: str) -> dict[str, Any]:
    (choice,) = [c for c in preview["choices"] if c["choice_id"] == choice_id]
    return choice


def test_keep_both_of_nodes_files_imports_and_an_open_round(scenario: Scenario) -> None:
    ada, bob = scenario.workspaces_for("Ada", "Bob")
    folder = scenario.folder("group")
    origin = ada.create_origin(folder, label="Group", audience="collaborators")
    bob.attach(folder)
    goal = ada.goal("G")
    x = ada.node("X", "x0", goal)
    r = ada.node("R", "a result", goal)
    ada.write("write-up/intro.tex", "intro, first draft\n")
    ada.file_import("imp-00000000000000aa", "openphysics-imports/handout.pdf", b"%PDF handout v0")
    p = ada.push(origin)
    bob.pull(origin, p)

    ada_l = ada.node("L", "Ada's lemma", goal)
    bob_l = bob.node("L", "Bob's lemma", goal)
    n = ada.node("N", "a new support", goal)
    ada.node("X", "x, Ada's reading", goal, dependencies=["N"], update=True)
    bob.node("X", "x, Bob's reading", goal, update=True)
    ada.store.judge_node(label="R", verdict="NOISSUE", feedback="stands", role_set="reviewer", actor="agent")
    ada.write("write-up/intro.tex", "intro, Ada's draft\n")
    bob.write("write-up/intro.tex", "intro, Bob's draft\n")
    ada.file_import("imp-00000000000000aa", "openphysics-imports/handout.pdf", b"%PDF Ada's handout")
    bob.file_import("imp-00000000000000aa", "openphysics-imports/handout.pdf", b"%PDF Bob's handout")
    ada.record_directory("r.1_R1", {"out.txt": "Ada's closed round"})
    bob.record_directory("r.1_R1", {"out.txt": "Bob's open round"}, closed=False)
    q = ada.push(origin)
    side, c8 = f"{origin}:{q}", q[:8]

    # Trust selection (design § 7): R's two copies agree in content and differ
    # in review, so higher trust takes Ada's review and lower trust keeps Bob's.
    lower = bob.share("pull-preview", origin, q, "--policy", "lower")
    assert lower["trust_policy"] == "lower"
    assert lower["plan"]["assessments"][r]["review_state"] == "unreviewed"
    individual = bob.share("pull-preview", origin, q, "--policy", "individual")
    assert f"review:{r}" in individual["unresolved"]
    assert _choice(individual, f"review:{r}")["options"] == ["workspace", side]
    preview = bob.pull_preview(origin, q)
    assert preview["trust_policy"] == "higher"
    assert preview["plan"]["assessments"][r]["review_state"] == "local_verified"
    assert preview["plan"]["assessments"][r]["selected"] == side

    # The label collision is settled by default, the incoming L taking the
    # suffix; the three conflicts are open.
    assert _choice(preview, f"label:node:{ada_l}")["selected"] == "suffix"
    intro = 'unit:research_file:[{"kind":"project"},"write-up/intro.tex"]'
    handout = "unit:imported_material:imp-00000000000000aa"
    assert set(preview["unresolved"]) == {f"unit:node:{x}", intro, handout}
    for conflict in (f"unit:node:{x}", intro, handout):
        assert "keep_both" in _choice(preview, conflict)["options"]
    assert _choice(preview, f"unit:record_directory:{ROUND}")["kind"] == "addition"

    # Keeping both of X brings Ada's copy, which rests on N, and Bob declines
    # N, leaving the file and the handout for later: the copy's support choice
    # has no default, so the apply answers the preview resolved under these
    # answers, showing it with its options.
    first = {f"unit:node:{x}": "keep_both", f"unit:node:{n}": "workspace"}
    refused = bob.apply(origin, preview, first)
    assert refused["ok"] is False
    answered = refused["preview"]
    support, label = f"support:node:{x}@{side}:node:{n}", f"label:node:{x}@{side}"
    assert set(answered["unresolved"]) == {support, f"support:node:{x}:node:{n}", intro, handout}
    assert _choice(answered, support)["options"] == ["include", "exclude"]
    assert _choice(answered, label)["selected"] == "suffix"
    assert answered["notice"] == refused["errors"][0]["message"] and support in answered["notice"]
    assert answered["preview_id"] != preview["preview_id"]
    assert bob.nodes()["X"]["content"] == "x, Bob's reading"

    # Including N settles both support choices; the file and the handout are
    # still open, so the next preview asks for them alone.
    refused = bob.apply(origin, answered, {support: "include", label: "X_ada"})
    assert refused["ok"] is False
    remaining = refused["preview"]
    assert set(remaining["unresolved"]) == {intro, handout}
    assert _choice(remaining, support)["selected"] == "include"
    assert _choice(remaining, label)["selected"] == "X_ada"

    # Applying it with the remaining answers installs it.
    applied = bob.apply(origin, remaining, {intro: "keep_both", handout: "keep_both"})
    assert applied["ok"] is True and applied["applied"] is True, applied

    rows = bob.nodes()
    assert rows["L"]["uid"] == bob_l and rows["L"]["content"] == "Bob's lemma"
    ada_label = f"L_{ada_l.split('-', 1)[1][:6].upper()}"
    assert rows[ada_label]["uid"] == ada_l and rows[ada_label]["content"] == "Ada's lemma"
    assert rows["X"]["uid"] == x and rows["X"]["content"] == "x, Bob's reading"
    assert rows["X_ADA"]["content"] == "x, Ada's reading" and rows["X_ADA"]["uid"] != x
    assert ("X_ADA", "N") in bob.edges()
    assert rows["R"]["review_state"] == "local_verified"

    # Files and roots: the local copy keeps its path, the incoming one takes
    # the deterministic name from its source checkpoint; the file root stays
    # one file (U9b).
    root = bob.root
    assert (root / "write-up/intro.tex").read_text() == "intro, Bob's draft\n"
    assert (root / f"write-up/intro_{c8}.tex").read_text() == "intro, Ada's draft\n"
    assert (root / "openphysics-imports/handout.pdf").read_bytes() == b"%PDF Bob's handout"
    kept = root / f"openphysics-imports/handout_{c8}.pdf"
    assert kept.is_file() and kept.read_bytes() == b"%PDF Ada's handout"
    imports = {row["import_id"]: row["path"] for row in bob.store.get_onboarded_files()}
    assert imports.pop("imp-00000000000000aa") == "openphysics-imports/handout.pdf"
    ((fresh, path),) = imports.items()
    assert fresh.startswith("imp-") and path == f"openphysics-imports/handout_{c8}.pdf"

    # The round still open here keeps its name and its contents; Ada's closed
    # round arrives renamed, and the report arriving with it cites the rename
    # (ruling R26), so nothing closes Bob's round.
    assert (root / ROUND / "out.txt").read_text() == "Bob's open round"
    assert (root / f"{ROUND}_{c8}/out.txt").read_text() == "Ada's closed round"
    cited = [
        artifact["ref"]
        for row in bob.store.list_communications()
        if row["kind"] == "report"
        for artifact in (row.get("payload") or {}).get("artifacts", [])
    ]
    assert cited == [f"{ROUND}_{c8}"]

    pending = {row["source"]: row for row in bob.draft(origin)["pending_sources"]}
    events = {
        (event["family"], event["from"], event["to"])
        for unit in pending[q]["units"]
        for event in unit.get("substitutions", [])
    }
    assert ("node", x, rows["X_ADA"]["uid"]) in events
    assert (
        "research_file",
        '[{"kind":"project"},"write-up/intro.tex"]',
        f'[{{"kind":"project"}},"write-up/intro_{c8}.tex"]',
    ) in events
    assert ("imported_material", "imp-00000000000000aa", fresh) in events
    assert (
        "imported_material", "openphysics-imports/handout.pdf", f"openphysics-imports/handout_{c8}.pdf"
    ) in events
    assert ("record_directory", ROUND, f"{ROUND}_{c8}") in events

    # An ordinary repeat of the Pull is a no-op.
    assert bob.share("pull-preview", origin, q) == {"ok": True, "noop": True}

    # Once Bob closes his own round, his next checkpoint carries both rounds,
    # both handouts and both drafts under their own names.
    bob.report(ROUND, summary="Bob's round")
    t = bob.push(origin)
    rounds = checkpoint_rows(
        folder,
        t,
        "SELECT unit_id FROM checkpoint_directory_members "
        "WHERE family = 'record_directory' AND path = '' ORDER BY unit_id",
    )
    assert [unit_id for (unit_id,) in rounds] == [ROUND, f"{ROUND}_{c8}"]
    (imports,) = checkpoint_rows(
        folder, t, "SELECT value_json FROM project_state_values WHERE key = 'wizard.onboarded_files'"
    )
    roots = {row["path"] for row in json.loads(imports[0])}
    assert roots == {"openphysics-imports/handout.pdf", f"openphysics-imports/handout_{c8}.pdf"}
    files = {
        path
        for (path,) in checkpoint_rows(
            folder, t, "SELECT path FROM checkpoint_files WHERE family = 'research_file'"
        )
    }
    assert {"write-up/intro.tex", f"write-up/intro_{c8}.tex"} <= files
