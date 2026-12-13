"""OpenCode's hook-trust reporting: the approval arms collapse.

The Codex sibling (``test_codex_hook_trust.py``) reads an approval record,
because Codex skips a registered hook until the workspace approves it. OpenCode
has no such gate: a plugin named in a config layer is loaded. So its firing
surface reports ``trusted`` in every state, carries no approval copy, and the
service's ``untrusted`` readiness arm — the one that tells a user to go and
approve something — can never be reached on this harness.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openphysics.providers.opencode import hooks_settings
from openphysics.providers.opencode.adapter import OpenCodeAdapter


def test_trust_is_trusted_whether_or_not_the_plugin_is_registered(
    tmp_path: Path, monkeypatch
) -> None:
    for registered in (False, True):
        monkeypatch.setattr(
            hooks_settings, "plugin_registered", lambda _root, value=registered: value
        )
        surface = hooks_settings.hook_firing_surface(tmp_path)
        assert surface.trust == "trusted"
        assert surface.registered is registered


def test_the_untrusted_arm_carries_no_copy_because_it_cannot_be_reached(
    tmp_path: Path,
) -> None:
    """A message for a state that cannot occur would be copy nobody ever reads,
    and the service renders whichever arm the verdict names."""
    surface = OpenCodeAdapter().hook_firing_surface(tmp_path)
    assert surface.untrusted_message == ""
    assert surface.untrusted_remedy == ""
    assert surface.untrusted_title == ""
    assert surface.untrusted_body == ""


def test_the_not_firing_arm_names_the_cause_the_consequence_and_the_fix(
    tmp_path: Path,
) -> None:
    """A registered-yet-silent plugin is a delivery fault on OpenCode, so its
    copy points at the setup action rather than at an approval step."""
    surface = OpenCodeAdapter().hook_firing_surface(tmp_path)
    for text in (surface.not_firing_message, surface.not_firing_body):
        assert "opencode.json" in text
        assert "active-brief" in text
    assert surface.not_firing_remedy
    assert surface.not_firing_title


@pytest.mark.parametrize(
    "attribute",
    ["untrusted_message", "untrusted_remedy", "untrusted_title", "untrusted_body"],
)
def test_no_approval_language_reaches_a_user_of_this_harness(
    tmp_path: Path, attribute: str
) -> None:
    surface = OpenCodeAdapter().hook_firing_surface(tmp_path)
    assert "approve" not in getattr(surface, attribute).lower()
