"""Every role that works in a project-root directory is told where it is.

The golden snapshots staff only the two mains + Calculator, so a regression in
the Writer / Editor / Scout / Digester bundles would not surface there. This
test asserts the attachment directly, over the authored role files.

The gap it guards is real: an orchestrator once directed write-up output to an
invented `papers/` directory because no role naming the write-up home said where
it was. A path an agent must name itself has to be stated in that agent's bundle.

The mains state their paths in one place: the Boundaries directories paragraph
(``behavior_rule.boundary_directories``) names the main-agent directory, the
per-target calculation and code directories, the write-up, and the literature
folders, so a role carrying it satisfies every directory rule below.
"""

from __future__ import annotations

from pathlib import Path

import pytest



SKILL_ROOT = Path(__file__).resolve().parents[3] / "src" / "openphysics" / "skill-source"

# fragment id -> the roles whose composed bundle must carry it.
_REQUIRED_ATTACHMENTS = {
    "behavior_rule.write_up_directory": (
        # Author, reviewer, and assembler of the write-up all address the path.
        "writer",
        "writer-critic",
        "editor",
        # The mains plan and discuss the layout with the user.
        "orchestrator",
        "assistant",
    ),
    "behavior_rule.literature_directory": (
        "scout",
        "digester",
        "digester-critic",
        "orchestrator",
        "assistant",
    ),
    # The per-target calculation and code directories: Calc/Coder roles receive
    # their dir in the brief and carry working_directory_discipline instead, and
    # the mains, which author briefs and discuss layout, state the naming
    # convention in the Boundaries directories paragraph — the standalone rule
    # was retired with the spine refactor.
}


# A fragment that states the same paths as the rules it stands in for.
_CARRIES_ALL = "behavior_rule.boundary_directories"


def _behavior_rules(role_id: str) -> set[str]:
    text = (SKILL_ROOT / "roles" / f"{role_id}.md").read_text(encoding="utf-8")
    found: set[str] = set()
    for line in text.splitlines():
        stripped = line.strip().lstrip("-").strip()
        if stripped.startswith("behavior_rule."):
            found.add(stripped.split(",")[0].split("}")[0].strip())
        elif "id: behavior_rule." in stripped:
            token = stripped.split("id:", 1)[1].strip()
            found.add(token.split(",")[0].split("}")[0].strip())
    return found


@pytest.mark.parametrize(
    ("fragment_id", "role_id"),
    [(frag, role) for frag, roles in _REQUIRED_ATTACHMENTS.items() for role in roles],
)
def test_directory_fragment_attached(fragment_id: str, role_id: str) -> None:
    rules = _behavior_rules(role_id)
    assert fragment_id in rules or _CARRIES_ALL in rules, (
        f"{role_id} must carry {fragment_id} (or {_CARRIES_ALL}, which states the "
        "same path): it addresses that directory by path, and a role that cannot "
        "name its output location invents one."
    )


@pytest.mark.parametrize("fragment_id", sorted(_REQUIRED_ATTACHMENTS))
def test_directory_fragment_source_exists(fragment_id: str) -> None:
    """The fragment file exists, so an attachment above is not a typo.

    (`openphysics validate` fails on an unresolved id too; this keeps the failure
    local to the roster when a fragment is renamed or removed.)"""
    bare = fragment_id.split(".", 1)[1]
    path = SKILL_ROOT / "fragments" / "behavior_rule" / f"{bare}.md"
    assert path.is_file(), f"{fragment_id} has no source file at {path}"
