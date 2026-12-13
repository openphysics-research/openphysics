"""Behavioral detection of a registered-but-not-firing pre_call hook.

A config read proves the pre_call attribution hook is *registered*; it cannot
prove the harness actually *fires* it — Codex silently skips a registered hook
until the workspace trusts it (source map §4), and a Claude Code hook can be
registered yet fail before it rewrites the tool input. The store's binding
telemetry closes that gap on every Layer-1 harness alike: an id-ful active-brief
binding (real injected per-subagent id) proves the hook fired; an id-less one
(the ``seq:`` fallback) proves it did not. The signal drives a store-aware
readiness row (distinct from the config-only registration row) and a Tier-1
attention item, for any harness whose adapter declares a hook-firing surface.
"""

from __future__ import annotations

from pathlib import Path

import tomllib

from openphysics.providers.codex import CodexAdapter
from openphysics.providers.codex_hooks_settings import (
    _handler_trust_hash,
    write_codex_hooks_settings,
)
from openphysics.service import BackendService


def _codex_service(project_root: Path, codex_home: Path, *, registered: bool) -> BackendService:
    service = BackendService(project_root)
    service.initialize_project()
    if registered:
        write_codex_hooks_settings(codex_home=codex_home)
    # Bypass settings to pin the Codex provider with a redirected codex_home so
    # the config read never touches the real ~/.codex.
    service._provider = CodexAdapter(codex_home=codex_home)
    return service


def _make_brief(store, n: int) -> dict:
    """A real brief communication (brief_id is a FK, so bindings need one)."""
    target = store.target_create(label=f"Firing fixture {n}")
    return store.upsert_communication(
        kind="brief",
        role_set="calculator",
        target_id=target["id"],
        round=1,
        payload={"success_criteria": ["x"]},
    )


def _bind(store, *, session_id: str, n: int) -> None:
    store.bind_active_brief(
        session_id=session_id, brief_id=_make_brief(store, n)["id"], staffing_snapshot="[]"
    )


# --- store firing-window helper ------------------------------------------


def test_firing_window_splits_idful_and_idless(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    store = service.store
    _bind(store, session_id="sub-A", n=1)
    _bind(store, session_id="seq:x", n=2)
    _bind(store, session_id="seq:y", n=3)

    window = store.brief_binding_firing_window(seconds=3600)
    assert window["idful"] == 1
    assert window["idless"] == 2
    assert window["latest_idless_at"] is not None


def test_firing_window_excludes_main_rows(project_root: Path) -> None:
    service = BackendService(project_root)
    service.initialize_project()
    store = service.store
    # Main-thread identity rows carry no brief_id and must not count as activity.
    store.bind_main_session_role(session_id="main-1", role_set="orchestrator")
    window = store.brief_binding_firing_window(seconds=3600)
    assert window["idful"] == 0 and window["idless"] == 0


# --- verdict ---------------------------------------------------------------


def test_verdict_not_firing_when_registered_and_only_idless(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="seq:x", n=1)

    signal = service._hook_firing_signal()
    assert signal is not None
    assert signal["registered"] is True and signal["parallel"] is True
    assert signal["verdict"] == "not_firing"


def test_verdict_firing_when_any_idful(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="seq:x", n=1)
    _bind(service.store, session_id="sub-1", n=2)

    # Any id-ful binding proves the hook fired, even alongside an id-less one.
    assert service._hook_firing_signal()["verdict"] == "firing"


def test_verdict_unknown_when_not_registered(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=False)
    _bind(service.store, session_id="seq:x", n=1)
    # Not registered is the registration row's concern, not the approval row's.
    assert service._hook_firing_signal()["verdict"] == "unknown"


def test_signal_is_none_on_an_uninitialized_project(project_root: Path, tmp_path: Path) -> None:
    """No store means no brief was ever dispatched, so there is no behavior to
    read. The ``project`` readiness row owns an uninitialized project; this
    diagnostic stays silent rather than raising through the readiness envelope."""
    home = tmp_path / "codex_home"
    write_codex_hooks_settings(codex_home=home)
    service = BackendService(project_root)  # deliberately not initialized
    service._provider = CodexAdapter(codex_home=home)
    assert not service.paths.db_path.exists()
    assert service._hook_firing_surface() is not None  # the adapter half is live
    assert service._hook_firing_signal() is None
    assert service._hook_firing_readiness_checks() == []
    assert service._hook_firing_cadence_check() is None


def test_signal_is_none_when_adapter_declares_no_surface(project_root: Path) -> None:
    """A harness whose hook path OpenPhysics cannot observe is reported as
    unknown rather than guessed at: the base adapter's ``hook_firing_surface``
    returns ``None`` and no verdict is derived from it."""

    class _Bare:
        provider_name = "bare"

        def hook_firing_surface(self, project_root: Path) -> None:
            return None

    service = BackendService(project_root)
    service.initialize_project()
    _bind(service.store, session_id="seq:x", n=1)
    service._provider = _Bare()
    assert service._hook_firing_signal() is None
    assert service._hook_firing_readiness_checks() == []
    assert service._hook_firing_cadence_check() is None


# --- readiness row (distinct from the registration row) -------------------


def test_readiness_warns_on_not_firing(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="seq:x", n=1)

    rows = service._hook_firing_readiness_checks()
    assert [r.id for r in rows] == ["hook_approval"]
    assert rows[0].status == "warning"
    # The message carries the consequence and the agent-actionable
    # mitigation; the user's trust steps travel as the remedy.
    assert "sequential" in rows[0].message
    assert "serial_dispatch" in rows[0].message
    assert "Approve the OpenPhysics hooks" in (rows[0].remedy or "")


def test_readiness_ready_on_firing(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="sub-1", n=1)

    rows = service._hook_firing_readiness_checks()
    assert [r.id for r in rows] == ["hook_approval"]
    assert rows[0].status == "ready"


def test_readiness_silent_when_unknown(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    # No bindings → no verdict to report → no spurious row on a fresh project.
    assert service._hook_firing_readiness_checks() == []


# --- Tier-1 attention item ------------------------------------------------


def test_attention_item_raised_on_not_firing(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    service.set_active_brief(_make_brief(service.store, 1))  # end-to-end: id-less → seq:

    att = service.get_attention()
    hook_items = [it for it in att["items"] if it["type"] == "codex_hook_not_firing"]
    assert len(hook_items) == 1
    assert hook_items[0]["tier"] == 1
    assert hook_items[0]["ackable"] is False  # resolves by approving the hook
    assert hook_items[0]["body"]


def test_attention_item_absent_when_firing(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    service.set_active_brief(_make_brief(service.store, 1), subagent_session_id="sub-1")

    att = service.get_attention()
    assert not any(it["type"] == "codex_hook_not_firing" for it in att["items"])


def test_attention_item_self_clears_when_hook_recovers(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    service.set_active_brief(_make_brief(service.store, 1))  # id-less → item present
    assert any(it["type"] == "codex_hook_not_firing" for it in service.get_attention()["items"])

    # An id-ful binding lands (hook approved) → verdict flips → item self-clears.
    # The binding bumps the ``sessions`` revision so the attention cache re-derives.
    service.set_active_brief(_make_brief(service.store, 2), subagent_session_id="sub-1")
    assert not any(
        it["type"] == "codex_hook_not_firing" for it in service.get_attention()["items"]
    )


# --- Hourly cadence check --------------------------------------------------


def test_cadence_check_reports_not_firing(project_root: Path, tmp_path: Path) -> None:
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="seq:x", n=1)
    result = service._hook_firing_cadence_check()
    assert result["verdict"] == "not_firing"


def test_cadence_check_covers_claude_code(project_root: Path) -> None:
    """The silent-drop failure the watch exists for is a property of the hook
    path, not of Codex — so the hourly watch runs on Claude Code too."""
    service = _claude_service(project_root, registered=True)
    _bind(service.store, session_id="seq:x", n=1)

    assert service._hook_firing_cadence_check()["verdict"] == "not_firing"


# --- trust arm: registered but never approved ------------------------------


def _set_trust(monkeypatch, verdict: str) -> None:
    """Pin the adapter's approval read. The reader itself is covered by
    ``tests/unit/hooks/test_codex_hook_trust.py``; these pin the verdict logic
    that consumes it."""
    monkeypatch.setattr(CodexAdapter, "hooks_trust_state", lambda self: verdict)


def test_verdict_untrusted_when_registered_and_unapproved(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """No brief activity is needed: the approval record is direct evidence, so
    the blocker is named before the first dispatch that would collide."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _set_trust(monkeypatch, "untrusted")

    signal = service._hook_firing_signal()
    assert signal["registered"] is True
    assert signal["trust"] == "untrusted"
    assert signal["verdict"] == "untrusted"


def test_verdict_untrusted_outranks_not_firing(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """Both arms describe one blocker; the one that read the cause wins."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _bind(service.store, session_id="seq:x", n=1)
    _set_trust(monkeypatch, "untrusted")

    assert service._hook_firing_signal()["verdict"] == "untrusted"


def test_verdict_firing_outranks_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """An id-ful binding proves the hook ran, whatever the record says."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _bind(service.store, session_id="sub-1", n=1)
    _set_trust(monkeypatch, "untrusted")

    assert service._hook_firing_signal()["verdict"] == "firing"


def test_verdict_unknown_when_unapproved_but_not_registered(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """Nothing to approve yet — the registration row owns this."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=False)
    _set_trust(monkeypatch, "untrusted")

    assert service._hook_firing_signal()["verdict"] == "unknown"


def test_verdict_keeps_behavioral_arm_when_trust_is_unknown(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """No approval evidence must not suppress the behavioral verdict."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _bind(service.store, session_id="seq:x", n=1)
    _set_trust(monkeypatch, "unknown")

    assert service._hook_firing_signal()["verdict"] == "not_firing"


def test_verdict_untrusted_reads_the_real_config(
    project_root: Path, tmp_path: Path
) -> None:
    """End to end through the real reader: Codex records approvals in this
    config (there is one for another hook) and holds none for ours."""
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    config_path = home / "config.toml"
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + '\n[hooks.state]\n[hooks.state."/elsewhere/config.toml:pre_tool_use:0:0"]\n'
        'trusted_hash = "sha256:' + "a" * 64 + '"\n',
        encoding="utf-8",
    )
    assert service._hook_firing_signal()["verdict"] == "untrusted"


def test_readiness_emits_hook_trust_row_on_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _set_trust(monkeypatch, "untrusted")

    rows = service._hook_firing_readiness_checks()
    assert [r.id for r in rows] == ["hook_trust"]
    assert rows[0].status == "warning"
    # The row names the open gate (approval, not registration) and carries the
    # agent-actionable mitigation; the user's approval step travels as remedy.
    assert "approval" in rows[0].message.lower()
    remedy = rows[0].remedy or ""
    assert remedy.startswith("Approve the OpenPhysics hooks in Codex's hooks settings.")
    assert remedy == (
        "Approve the OpenPhysics hooks in Codex's hooks settings. "
        "Only Codex can record approval. Until approval, use sequential subagent dispatch "
        "(integration.serial_dispatch)."
    )


def test_attention_item_raised_on_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The tier-1 inbox item covers both arms of the blocker under its single
    contract-named id, and deep-links to the row the verdict actually emits."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _set_trust(monkeypatch, "untrusted")

    items = [
        it
        for it in service.get_attention()["items"]
        if it["type"] == "codex_hook_not_firing"
    ]
    assert len(items) == 1
    assert items[0]["tier"] == 1
    assert items[0]["ackable"] is False
    assert items[0]["deep_link"]["check_id"] == "hook_trust"


def test_cadence_check_reports_untrusted(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The hourly watch catches the unapproved hook too — same blocker, and it
    needs no dispatch to have happened first."""
    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _set_trust(monkeypatch, "untrusted")

    assert service._hook_firing_cadence_check()["verdict"] == "untrusted"


# --- window and cadence pins (adversarial-review closures) ------------------


def test_firing_window_excludes_stale_bindings(project_root: Path) -> None:
    """The window is a window: an id-less binding from days ago is history,
    not evidence — otherwise one stale seq: row pins not_firing forever."""
    from datetime import datetime, timedelta, timezone

    service = BackendService(project_root)
    service.initialize_project()
    store = service.store
    old = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat().replace(
        "+00:00", "Z"
    )
    store.bind_active_brief(
        session_id="seq:stale", brief_id=_make_brief(store, 90)["id"],
        staffing_snapshot="[]", started_at=old,
    )

    window = store.brief_binding_firing_window(seconds=6 * 3600)
    assert window["idless"] == 0
    assert window["idful"] == 0


def test_cadence_events_carry_their_ids(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The hourly watch's value IS the log line; pin both event ids."""
    from openphysics.logging import read_log_records

    service = _codex_service(project_root, tmp_path / "codex_home", registered=True)
    _bind(service.store, session_id="seq:x", n=91)
    service._hook_firing_cadence_check()
    events = [r.get("event") for r in read_log_records(service.paths)]
    assert "hook_not_firing_cadence" in events

    _set_trust(monkeypatch, "untrusted")
    service._hook_firing_cadence_check()
    events = [r.get("event") for r in read_log_records(service.paths)]
    assert "hook_untrusted_cadence" in events


# --- clearing: the file the user actually edits ------------------------------

_STATE_LABELS = {
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "UserPromptSubmit": "user_prompt_submit",
    "Stop": "stop",
    "SubagentStop": "subagent_stop",
}


def _record_approval(config_path: Path) -> None:
    """Append the ``[hooks.state]`` record Codex writes when the user approves
    every OpenPhysics handler in this config."""
    config = tomllib.loads(config_path.read_text(encoding="utf-8"))
    lines = ["", "[hooks.state]"]
    for event, entries in config.get("hooks", {}).items():
        if event == "state" or not isinstance(entries, list):
            continue
        for entry_index, entry in enumerate(entries):
            for handler_index, handler in enumerate(entry.get("hooks") or []):
                if "-m openphysics.hooks." not in handler.get("command", ""):
                    continue
                key = (
                    f"{config_path}:{_STATE_LABELS[event]}"
                    f":{entry_index}:{handler_index}"
                )
                digest = _handler_trust_hash(
                    event=event, matcher=entry.get("matcher"), handler=handler
                )
                lines.append(f'[hooks.state."{key}"]')
                lines.append(f'trusted_hash = "{digest}"')
    config_path.write_text(
        config_path.read_text(encoding="utf-8") + "\n".join(lines) + "\n",
        encoding="utf-8",
    )


def _record_foreign_approval(config_path: Path) -> None:
    """A ``[hooks.state]`` table that covers a handler at our coordinates but
    not our definition — the shape an unapproved OpenPhysics install reads as."""
    config_path.write_text(
        config_path.read_text(encoding="utf-8")
        + '\n[hooks.state]\n[hooks.state."/elsewhere/config.toml:pre_tool_use:0:0"]\n'
        'trusted_hash = "sha256:' + "a" * 64 + '"\n',
        encoding="utf-8",
    )


def test_attention_cache_key_tracks_the_provider_config(
    project_root: Path, tmp_path: Path
) -> None:
    """Approving a hook is a write to Codex's own config and to nothing else, so
    that file's identity on disk is what has to move the key the inbox is cached
    on."""
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    before = service._attention_cache_key()

    _record_foreign_approval(home / "config.toml")

    assert service._attention_cache_key() != before


def test_attention_config_signature_is_empty_without_an_adapter_surface(
    project_root: Path,
) -> None:
    """An adapter that names no files contributes no signature, the same way it
    contributes no hook verdict and no blocking readiness signal."""
    service = BackendService(project_root)
    service.initialize_project()
    service._provider = object()

    assert service._attention_config_signature() == ()


def test_attention_item_clears_when_codex_records_approval(
    project_root: Path, tmp_path: Path
) -> None:
    """The blocker's whole remedy happens outside OpenPhysics: the user approves
    in Codex, no revision moves, and the inbox still has to notice."""
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    config_path = home / "config.toml"
    _record_foreign_approval(config_path)
    assert any(
        it["type"] == "codex_hook_not_firing" for it in service.get_attention()["items"]
    )

    config_path.write_text(
        config_path.read_text(encoding="utf-8").split("\n[hooks.state]")[0],
        encoding="utf-8",
    )
    _record_approval(config_path)

    assert service._hook_firing_signal()["trust"] == "trusted"
    assert not any(
        it["type"] == "codex_hook_not_firing" for it in service.get_attention()["items"]
    )


def _age_out_the_window(monkeypatch, service: BackendService) -> None:
    """The id-less bindings slide out of the firing window: the same rows, the
    same files, a verdict that moved because time passed."""
    monkeypatch.setattr(
        service.store,
        "brief_binding_firing_window",
        lambda **kwargs: {"idless": 0, "idful": 0, "latest_idless_at": None},
    )


def test_reading_the_list_retires_an_item_its_window_has_aged_out(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The behavioral arm is the one a harness without an approval gate can
    raise, and its evidence expires with nothing on disk or in the store moving
    — so reading the list has to re-read the verdict, or the row can never be
    rechecked from a surface."""
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="seq:x", n=1)
    assert any(
        it["type"] == "codex_hook_not_firing" for it in service.get_attention()["items"]
    )

    _age_out_the_window(monkeypatch, service)

    assert not any(
        it["type"] == "codex_hook_not_firing" for it in service.get_attention()["items"]
    )


def test_the_revalidation_costs_nothing_while_the_item_is_not_standing(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The windowed read is paid for by the row being up. With no row, the list
    is served from cache without touching the store."""
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    service.get_attention()

    def refuse(**kwargs):
        raise AssertionError("the firing window was read with no item standing")

    monkeypatch.setattr(service.store, "brief_binding_firing_window", refuse)
    assert not any(
        it["type"] == "codex_hook_not_firing" for it in service.get_attention()["items"]
    )


def test_cadence_check_retires_an_item_its_window_has_aged_out(
    project_root: Path, tmp_path: Path, monkeypatch
) -> None:
    """The hourly watch retires the same row with no dashboard attached, which
    is the whole reason it runs."""
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="seq:x", n=1)
    service.get_attention()
    _age_out_the_window(monkeypatch, service)

    assert service._hook_firing_cadence_check()["verdict"] == "unknown"
    assert service._attention_cache is None


def test_cadence_check_leaves_a_standing_item_cached(
    project_root: Path, tmp_path: Path
) -> None:
    """An hourly verdict that agrees with the cached list must not churn it —
    the inbox is rebuilt for a disagreement, not for a heartbeat."""
    home = tmp_path / "codex_home"
    service = _codex_service(project_root, home, registered=True)
    _bind(service.store, session_id="seq:x", n=1)
    service.get_attention()
    cached = service._attention_cache

    service._hook_firing_cadence_check()

    assert service._attention_cache is cached


# --- Claude Code: the same behavioral verdict on the other Layer-1 harness ---


def _claude_service(project_root: Path, *, registered: bool) -> BackendService:
    """Claude Code is the default provider and project init composes the hook
    registration, so the un-registered case is produced by removing the settings
    file that init wrote."""
    from openphysics.providers.claude_code import ClaudeCodeAdapter
    from openphysics.providers.claude_code.hooks_settings import (
        write_claude_hooks_settings,
    )
    from openphysics.project import ProjectPaths

    service = BackendService(project_root)
    service.initialize_project()
    service._provider = ClaudeCodeAdapter()
    native_root = ProjectPaths(project_root).provider_native_root
    if registered:
        write_claude_hooks_settings(native_root)
    else:
        (native_root / ".claude" / "settings.json").unlink(missing_ok=True)
    return service


def test_claude_code_declares_a_trusted_surface(project_root: Path) -> None:
    """Claude Code has no approval gate, so its surface reports ``trusted``:
    once the hook is registered there is nothing further to approve, and the
    untrusted arm can never fire for it."""
    service = _claude_service(project_root, registered=True)
    surface = service._hook_firing_surface()
    assert surface is not None
    assert surface.registered is True
    assert surface.trust == "trusted"
    assert surface.untrusted_message == ""


def test_claude_code_verdict_not_firing_on_idless_bindings(project_root: Path) -> None:
    """The regression class this issue exists for: registration is correct and
    the hook still never injects. Registration alone cannot see it."""
    service = _claude_service(project_root, registered=True)
    _bind(service.store, session_id="seq:x", n=1)

    signal = service._hook_firing_signal()
    assert signal["registered"] is True and signal["parallel"] is True
    assert signal["verdict"] == "not_firing"


def test_claude_code_verdict_firing_on_idful_binding(project_root: Path) -> None:
    service = _claude_service(project_root, registered=True)
    _bind(service.store, session_id="sub-1", n=1)

    assert service._hook_firing_signal()["verdict"] == "firing"


def test_claude_code_verdict_unknown_when_not_registered(project_root: Path) -> None:
    """Unregistered is the registration row's concern, on either harness."""
    service = _claude_service(project_root, registered=False)
    _bind(service.store, session_id="seq:x", n=1)

    assert service._hook_firing_signal()["verdict"] == "unknown"


def test_claude_code_readiness_row_carries_its_own_prose(project_root: Path) -> None:
    """The row id and label are shared (the consequence is); the cause and the
    fix are the adapter's — Claude Code must not tell the user to approve
    anything in Codex."""
    service = _claude_service(project_root, registered=True)
    _bind(service.store, session_id="seq:x", n=1)

    rows = service._hook_firing_readiness_checks()
    assert [r.id for r in rows] == ["hook_approval"]
    assert rows[0].status == "warning"
    assert "serial_dispatch" in rows[0].message
    assert "Codex" not in rows[0].message
    assert "Configure MCP" in (rows[0].remedy or "")


def test_claude_code_attention_item_raised(project_root: Path) -> None:
    """The tier-1 inbox item keeps its contract-named id on every harness that
    declares a surface, and renders that harness's copy."""
    service = _claude_service(project_root, registered=True)
    service.set_active_brief(_make_brief(service.store, 1))  # id-less → seq:

    items = [
        it
        for it in service.get_attention()["items"]
        if it["type"] == "codex_hook_not_firing"
    ]
    assert len(items) == 1
    assert items[0]["tier"] == 1
    assert items[0]["ackable"] is False
    assert items[0]["deep_link"]["check_id"] == "hook_approval"
    assert "Codex" not in items[0]["title"]
    assert "Codex" not in items[0]["body"]
