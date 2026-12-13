"""`openphysics init` Step-1 payload resolution.

The headless track must be able to create a project for any registered
harness, and the fallback provider must be the same member everywhere —
`PROVIDER.default` feeds both `DEFAULT_CONFIG["provider"]` (pinned by
`tests/contract/test_config_defaults_track_registry.py`) and the CLI Step-1
defaults, so a bare `init`, the config fallback, and the flag surface cannot
disagree.
"""

from __future__ import annotations

from openphysics.cli import _build_parser, _resolve_init_payload
from openphysics.providers.registry import provider_names
from openphysics.vocab import PROVIDER


def test_bare_init_fills_step1_from_the_vocab_default() -> None:
    payload = _resolve_init_payload({}, None)
    assert payload["provider"] == PROVIDER.default
    assert payload["assistant_orchestrator"] == "joint"


def test_provider_flag_wins_over_payload_file_entry() -> None:
    payload = _resolve_init_payload({"provider": "claude_code"}, "codex")
    assert payload["provider"] == "codex"


def test_payload_file_entry_survives_without_flag() -> None:
    payload = _resolve_init_payload({"provider": "codex"}, None)
    assert payload["provider"] == "codex"


def test_init_parser_accepts_every_registered_provider() -> None:
    parser = _build_parser()
    for name in provider_names():
        args = parser.parse_args(["init", "/tmp/p", "--provider", name])
        assert args.provider == name
