"""Capability children never inherit the researcher's credentials.

The daemon is launched from the user's own shell, so the ambient environment
routinely holds provider API keys, cloud credentials, and agent tokens. A CAS
or LaTeX child needs none of them, and several of those languages can read
their own environment — a computed expression must not be able to exfiltrate a
key that simply happened to be exported.

Every capability spawn therefore builds its environment with
``child_environment``: an allowlist, not a filter of known-bad names, so a
credential variable nobody anticipated is excluded by construction.
"""

from __future__ import annotations

from openphysics.capabilities.child_env import (
    ALLOWED_CHILD_ENV_NAMES,
    child_environment,
    mathematica_child_environment,
)

_CREDENTIAL_NAMES = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GITHUB_TOKEN",
    "GH_TOKEN",
    "CLOUDFLARE_API_TOKEN",
    "OPENPHYSICS_EXAMPLE_SECRET_ACCESS_KEY",
    "OPENPHYSICS_EXAMPLE_HMAC_SECRET",
    "SSH_AUTH_SOCK",
    "KUBECONFIG",
    "NPM_TOKEN",
    "SOME_FUTURE_UNANTICIPATED_SECRET",
)


def test_no_credential_variable_reaches_a_child() -> None:
    source = {name: f"secret-value-for-{name}" for name in _CREDENTIAL_NAMES}
    source["PATH"] = "/usr/bin"
    environment = child_environment(source=source)
    assert set(environment) == {"PATH"}, (
        "a credential variable reached a capability child: "
        f"{sorted(set(environment) - {'PATH'})}"
    )


def test_allowlist_is_exhaustive_not_a_denylist() -> None:
    """An unknown variable is dropped, which is what makes the list safe."""

    environment = child_environment(source={"TOTALLY_UNKNOWN_VARIABLE": "x"})
    assert environment == {}


def test_toolchain_essentials_survive() -> None:
    """Too tight an allowlist breaks a licensed CAS at the user's desk."""

    source = {
        "PATH": "/usr/bin",
        "HOME": "/home/researcher",
        "LANG": "en_US.UTF-8",
        "LD_LIBRARY_PATH": "/opt/maple/bin",
        "LM_LICENSE_FILE": "/opt/licence.dat",
        "TEXMFHOME": "/home/researcher/texmf",
        "TEXINPUTS": "/home/researcher/sty",
        "WOLFRAM_USERBASE": "/home/researcher/.WolframEngine",
    }
    assert child_environment(source=source) == source


def test_capability_overrides_are_applied_after_filtering() -> None:
    environment = child_environment(
        {"MAPLE": "/opt/maple"}, source={"PATH": "/usr/bin", "SECRET": "no"}
    )
    assert environment == {"PATH": "/usr/bin", "MAPLE": "/opt/maple"}


def test_mathematica_route_variables_are_preserved_only_for_mathematica_children() -> (
    None
):
    source = {
        "PATH": "/usr/bin",
        "WOLFRAMSCRIPT_KERNELPATH": "/opt/Wolfram/Kernel",
        "MATHEMATICA_HOME": "/opt/Wolfram/Mathematica/15.0",
        "WOLFRAM_HOME": "/opt/Wolfram/Wolfram/15.0",
        "WOLFRAM_INSTALLATION_DIRECTORY": "/opt/Wolfram",
        "OPENAI_API_KEY": "must-not-reach-a-child",
    }

    assert "WOLFRAMSCRIPT_KERNELPATH" not in ALLOWED_CHILD_ENV_NAMES
    assert "MATHEMATICA_HOME" not in ALLOWED_CHILD_ENV_NAMES
    assert "WOLFRAM_HOME" not in ALLOWED_CHILD_ENV_NAMES
    assert child_environment(source=source) == {
        "PATH": "/usr/bin",
        "WOLFRAM_INSTALLATION_DIRECTORY": "/opt/Wolfram",
    }
    assert mathematica_child_environment(source=source) == {
        "PATH": "/usr/bin",
        "WOLFRAMSCRIPT_KERNELPATH": "/opt/Wolfram/Kernel",
        "MATHEMATICA_HOME": "/opt/Wolfram/Mathematica/15.0",
        "WOLFRAM_HOME": "/opt/Wolfram/Wolfram/15.0",
        "WOLFRAM_INSTALLATION_DIRECTORY": "/opt/Wolfram",
    }


def test_allowlist_carries_no_credential_shaped_names() -> None:
    suspicious = [
        name
        for name in ALLOWED_CHILD_ENV_NAMES
        if any(part in name for part in ("SECRET", "TOKEN", "PASSWORD", "API_KEY"))
    ]
    assert suspicious == [], suspicious
