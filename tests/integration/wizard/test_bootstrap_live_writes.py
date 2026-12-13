"""Bootstrap live writes: the Assistant's write reaches the panel.

Against an initialized project, the Assistant's ``setting.set_config`` call
lands in ``config.json`` immediately — there is no draft to stage it in — and
advances the ``settings`` revision that drives ``settings_changed`` SSE, which
is what the wizard panel re-reads on.

The contract (``daemon-api-contract.md`` §Wizard Fill-Helper) is explicit that
the fill-helper is a **tool call**, not a paste-back protocol. The fragment
``skill-source/fragments/behavior_rule/assistant_fill_helper.md`` is the
in-bundle restatement: "emit your proposal as a tool call... Do not paste
structured text into the conversation for the user to copy by hand". This test
exercises the tool-call path end-to-end.
"""

from __future__ import annotations

from openphysics.mcp.setting_tools import setting_get_config, setting_set_config
from openphysics.service import BackendService, settings_revision


def _initialized(project_root) -> BackendService:
    backend = BackendService(project_root)
    backend.initialize_project()
    return backend


def test_assistant_write_lands_in_config_and_reads_back(project_root) -> None:
    """End-to-end happy path: Assistant calls ``setting.set_config`` → the value
    is in config → the panel's settings read returns it.

    Under the live-write model the write *is* the value: nothing waits for a
    submit, and the user's own typing goes down the same path.
    """
    backend = _initialized(project_root)
    setting_set_config(
        backend,
        values={
            "research_question": "What sets the neutrino mass scale?",
            "conventions": ["hbar = c = 1"],
        },
    )

    config = backend.paths.load_config()
    assert config["research_question"] == "What sets the neutrino mass scale?"
    assert config["conventions"] == ["hbar = c = 1"]

    # And the agent reads back what it wrote through the same surface.
    assert "What sets the neutrino mass scale?" in setting_get_config(
        backend, paths=["research_question"]
    )


def test_write_advances_the_settings_revision_the_panel_watches(project_root) -> None:
    """``settings_changed`` SSE is driven by the persisted ``settings``
    revision; an Assistant write advances it, so the panel re-reads.

    This replaces the retired ``wizard_draft_changed`` channel — with the draft
    gone, the field values ride the settings channel like every other config
    value.
    """
    backend = _initialized(project_root)
    before = settings_revision(backend)

    setting_set_config(backend, values={"research_question": "Why is the muon g-2 anomalous?"})

    assert settings_revision(backend) > before


def test_bootstrap_stays_open_while_fields_are_written(project_root) -> None:
    """Writing Step-2 fields must not end bootstrap.

    The completion signal is ``wizard_active``, not the presence of a field —
    the coupling that forced the draft to exist in the first place.
    """
    backend = _initialized(project_root)
    setting_set_config(backend, values={"research_question": "Still deciding"})
    assert backend.paths.load_config()["wizard_active"] is True
