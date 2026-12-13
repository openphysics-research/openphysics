"""The default seed commits its roster and once-only marker together."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from openphysics.errors import ValidationError
from openphysics.service import BackendService


class _SecondWriteFails:
    """Fails whichever of the two writes, marker or roster, comes second."""

    def __init__(self, service: BackendService) -> None:
        self.writes: list[str] = []
        self._config = service.patch_config_setting
        self._staff = service.patch_staff_setting
        service.patch_config_setting = self.patch_config_setting  # type: ignore[method-assign]
        service.patch_staff_setting = self.patch_staff_setting  # type: ignore[method-assign]
        self._service = service

    def _count(self, write: str) -> None:
        self.writes.append(write)
        if len(self.writes) == 2:
            raise RuntimeError(f"forced failure of the {write} write")

    def patch_config_setting(self, **kwargs: Any) -> Any:
        if kwargs.get("path") == "staff_seeded_preset":
            self._count("marker")
        return self._config(**kwargs)

    def patch_staff_setting(self, patch: Any) -> Any:
        self._count("roster")
        return self._staff(patch)

    def restore(self) -> None:
        self._service.patch_config_setting = self._config  # type: ignore[method-assign]
        self._service.patch_staff_setting = self._staff  # type: ignore[method-assign]


def _service(project_root: Path, provider: str) -> BackendService:
    service = BackendService(project_root)
    service.paths.update_config(lambda config: {**config, "provider": provider})
    service.invalidate_runtime_state("provider", "transcripts")
    service.initialize_project()
    return service


def _subagents(service: BackendService) -> dict[str, tuple[Any, Any]]:
    return {
        key: (fields["model"], fields["effort"])
        for key, fields in service._staff_roster_snapshot().items()
    }


def _untouched_and_unseeded(service: BackendService) -> None:
    service.paths.update_config(
        lambda config: {
            **config,
            "staff_seeded_preset": None,
            "staff": [{**m, "model": None, "effort": None} for m in config["staff"]],
        }
    )


# ------------------------------------------------------------------ the restore


def test_a_restore_whose_preset_cannot_apply_writes_neither(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root, "claude_code")
    service.paths.update_config(lambda config: {**config, "staff_seeded_preset": None})
    before = service.paths.config_path.read_bytes()
    from openphysics.providers import model_catalog

    monkeypatch.setitem(
        model_catalog.CATALOGS,
        "codex",
        {**model_catalog.CATALOGS["codex"], "default_preset": "no-such-preset"},
    )

    with pytest.raises(ValidationError, match="unknown staffing preset"):
        service.update_provider_setting("codex")

    assert service.paths.config_path.read_bytes() == before


# ------------------------------------------------------------------ the seeding


def test_guard_the_seed_replaces_config_once_with_the_roster_and_stamp(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root, "claude_code")
    _untouched_and_unseeded(service)
    config_path = service.paths.config_path
    before = service.store.load_config()["staff"]
    replacements = []
    replace = os.replace

    def record_replace(source, destination, *args, **kwargs):
        replace(source, destination, *args, **kwargs)
        if Path(destination) == config_path:
            config = json.loads(config_path.read_text())
            replacements.append((config["staff_seeded_preset"], config["staff"]))

    monkeypatch.setattr(os, "replace", record_replace)

    assert service.seed_default_staffing(trigger="startup")["preset"] == "balanced"
    after = service.store.load_config()["staff"]
    assert after != before
    assert replacements == [("balanced", after)]


def test_a_seeding_whose_roster_write_fails_can_be_retried(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root, "codex")
    _untouched_and_unseeded(service)
    before = _subagents(service)
    def fail(*args, **kwargs):
        raise RuntimeError("forced failure of the roster write")

    with monkeypatch.context() as patch:
        patch.setattr(service, "patch_staff_setting", fail)
        with pytest.raises(RuntimeError, match="forced failure"):
            service.seed_default_staffing(trigger="startup")

    assert service.get_settings()["staff_seeded_preset"] is None
    assert _subagents(service) == before

    assert service.seed_default_staffing(trigger="startup")["preset"] == "balanced"
    assert service.get_settings()["staff_seeded_preset"] == "balanced"
    assert _subagents(service) != before


def test_a_seeding_whose_preset_cannot_apply_writes_neither(
    project_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(project_root, "codex")
    _untouched_and_unseeded(service)
    before = _subagents(service)
    from openphysics.providers import model_catalog

    monkeypatch.setitem(
        model_catalog.CATALOGS,
        "codex",
        {**model_catalog.CATALOGS["codex"], "default_preset": "no-such-preset"},
    )
    fake = _SecondWriteFails(service)

    assert service.seed_default_staffing(trigger="startup") is None

    assert fake.writes == []
    assert service.get_settings()["staff_seeded_preset"] is None
    assert _subagents(service) == before
