"""Harness-independent hook entry points for OpenPhysics.

Hook scripts consume a *normalized* envelope shape; per-harness
translation lives under ``_envelopes/<harness>.py``. The adapter
generator emits per-harness hook registrations pointing at the
``pre_call`` / ``log_write`` modules with a ``--harness <name>`` flag.
"""
