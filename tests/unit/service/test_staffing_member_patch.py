"""The staffing member patch on the human write path.

`POST /settings/patch` takes the same member patch at project scope that the
agent stages, and applies it at once through the staffing setter. What the
patch buys is the lost-update fix behind it: the roster is read and written
inside one lock, so an edit made before the previous one has been read back
carries no stale copy of it. The user-global layer is isolated by the autouse
fixture.
"""

import pytest

from openphysics.errors import ValidationError
from openphysics.logging import read_log_records
from openphysics.service import BackendService


def _service(project_root) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    return service


def _roster_state(service: BackendService) -> tuple:
    """The file's bytes and the two revisions a roster write moves."""
    revisions = service.store.get_revision_snapshot()
    return (
        service.paths.config_path.read_bytes(),
        revisions.get("settings"),
        revisions.get("staffing"),
    )


def _write_transaction_log(service: BackendService) -> list[tuple[str, str, str]]:
    """The rows the store's write transactions logged on a rollback."""
    return [
        (record["level"], record["event"], record["context"]["exception_type"])
        for record in read_log_records(service.paths)
        if record["event"] in {"store_write_failed", "store_write_rolled_back"}
    ]


def _by_roles(service: BackendService) -> dict:
    return {tuple(m["roles"]): m for m in service.get_settings()["staff"]}


def test_two_member_patches_in_sequence_both_persist(project_root):
    """The race the whole-roster write lost: neither payload carries the
    other's field, so neither can revert it."""
    service = _service(project_root)

    service.patch_config_setting(path="staff", value={"calculator": {"model": "fable"}})
    service.patch_config_setting(path="staff", value={"curator": {"effort": "high"}})

    members = _by_roles(service)
    assert members[("calculator",)]["model"] == "fable"
    assert members[("curator",)]["effort"] == "high"


def test_a_patch_then_an_orchestrator_flip_keeps_the_subagent_field(project_root):
    service = _service(project_root)
    service.patch_config_setting(path="staff", value={"calculator": {"model": "fable"}})

    service.set_assistant_orchestrator("joint")

    members = _by_roles(service)
    assert members[("calculator",)]["model"] == "fable"
    assert [tuple(m["roles"]) for m in service.get_settings()["staff"] if m["slot"] == "main"] == [
        ("orchestrator", "assistant")
    ]


def test_a_normalized_staff_path_reaches_the_same_setter(project_root):
    """`.staff` and `staff.` resolve to `staff`; the branch matches the
    normalized path, so neither spelling walks past it into the store's
    whole-map refusal."""
    service = _service(project_root)
    service.patch_config_setting(path=".staff", value={"calculator": {"effort": "low"}})
    assert _by_roles(service)[("calculator",)]["effort"] == "low"


@pytest.mark.parametrize(
    "patch,expected",
    [
        ({"orchestrator--assistant": {"model": "opus"}}, "is a main agent"),
        ({"archivist": {"model": "opus"}}, "matches no staffed subagent member"),
        ({"calculator": {"enabled": False}}, "only model and effort"),
        ({"calculator": {"roles": ["coder"]}}, "roster surgery stays with the user"),
        ({}, "non-empty mapping"),
    ],
)
def test_a_refused_patch_carries_the_validators_message_and_writes_nothing(
    project_root, patch, expected
):
    service = _service(project_root)
    before = service.get_settings()["staff"]

    with pytest.raises(ValidationError) as excinfo:
        service.patch_config_setting(path="staff", value=patch)

    assert expected in str(excinfo.value)
    assert service.get_settings()["staff"] == before


def test_user_scope_is_refused(project_root):
    service = _service(project_root)
    with pytest.raises(ValidationError) as excinfo:
        service.patch_config_setting(
            path="staff", value={"calculator": {"model": "opus"}}, scope="user"
        )
    assert "project-scoped" in str(excinfo.value)


def test_the_pending_edit_accept_applies_its_staged_patch(project_root):
    """The agent's staged patch and the human's immediate one land through the
    same locked primitive: a roster edit between staging and accept survives."""
    service = _service(project_root)
    service.set_config(values={"staff": {"calculator": {"model": "haiku"}}})

    service.patch_config_setting(path="staff", value={"curator": {"effort": "low"}})
    resolved = service.resolve_pending_config_edit(accept=True)

    assert resolved["ok"] is True and resolved["accepted"] is True
    members = _by_roles(service)
    assert members[("calculator",)]["model"] == "haiku"
    assert members[("curator",)]["effort"] == "low"


def test_a_validate_that_raises_leaves_the_roster_unchanged(project_root):
    """The validator runs inside the lock, so a refused roster is never
    written — the file still holds what it held. The refusal is the write
    declining, logged below the level a triage pass reads."""
    service = _service(project_root)
    before = service.get_settings()["staff"]
    state = _roster_state(service)

    def refuse(roster):
        raise ValidationError("no")

    with pytest.raises(ValidationError):
        service.store.update_staff_roster(lambda _roster: [], validate=refuse)

    assert service.get_settings()["staff"] == before
    assert _roster_state(service) == state
    assert _write_transaction_log(service) == [
        ("info", "store_write_rolled_back", "ValidationError")
    ]


def test_a_roster_without_the_orchestrator_on_a_main_is_refused_as_a_refusal(
    project_root,
):
    service = _service(project_root)
    state = _roster_state(service)

    with pytest.raises(ValidationError, match="Orchestrator"):
        service.update_staff_setting(
            [{"slot": "main", "roles": ["assistant"], "enabled": True}]
        )

    assert _roster_state(service) == state
    assert _write_transaction_log(service) == [
        ("info", "store_write_rolled_back", "ValidationError")
    ]


def test_a_callback_failure_inside_a_config_write_is_logged_as_a_failure(
    project_root,
):
    """Only a refusal is logged as one: any other escape from a config write
    keeps the error row."""
    service = _service(project_root)
    state = _roster_state(service)

    def fail(roster):
        raise RuntimeError("the callback failed")

    with pytest.raises(RuntimeError):
        service.store.update_staff_roster(lambda roster: roster, validate=fail)

    assert _roster_state(service) == state
    assert _write_transaction_log(service) == [
        ("error", "store_write_failed", "RuntimeError")
    ]


def test_the_mutator_reads_the_roster_as_it_stands_in_the_lock(project_root):
    """A writer holding a roster read before another write still lands its own
    edit on the current one."""
    service = _service(project_root)
    stale = [dict(m) for m in service.get_settings()["staff"]]
    service.patch_config_setting(path="staff", value={"calculator": {"model": "fable"}})

    seen: list[list] = []

    def note(roster):
        seen.append([dict(m) for m in roster])
        return roster

    service.store.update_staff_roster(note)

    assert {tuple(m["roles"]): m["model"] for m in seen[0]}[("calculator",)] == "fable"
    # The copy read before the write still carries what the default-preset seed
    # left, so the mutator's roster is the current one, not this one.
    assert {tuple(m["roles"]): m["model"] for m in stale}[("calculator",)] != "fable"
