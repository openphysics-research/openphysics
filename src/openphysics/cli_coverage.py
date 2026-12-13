"""Headless-CLI coverage manifest — the CLI/daemon parity Layer 3.

Every daemon route is classified here into exactly one bucket. The parity
contract test asserts the partition is total and disjoint against the live
``app.routes``, so a newly-added daemon route forces a conscious classification
(reachable via ``openphysics call`` always; given a Layer-2 subcommand, or
explicitly left transport-only, or marked a non-human hook surface).

Buckets:

- ``HOOK_ROUTES`` — harness-posted observer endpoints, never a human action;
  out of scope for the human CLI.
- ``ALREADY_COVERED`` — routes a pre-existing command already drives (init,
  daemon admin, the authoring-mode group).
- ``L2_GROUPS`` — routes an ergonomic Layer-2 subcommand group wraps. Grows as
  groups land; the test reports the still-uncovered remainder as bookkeeping.

A route in none of the above is ``call``-only: reachable through Layer 1, with
no sugar yet. That is allowed — the test only fails on an *unclassifiable* route
shape or a hook/coverage contradiction, not on missing sugar.
"""

from __future__ import annotations

# Harness-posted observer endpoints (hooks): out of scope for the human CLI.
HOOK_ROUTES: frozenset[str] = frozenset(
    {
        "/subagent/stop",
        "/session/identity",
        "/session/turn-start",
        "/session/turn-end",
        "/mcp/handshake",
        "/mcp/poke",
    }
)

# Webview-only / transport-internal routes with no human-CLI meaning.
NON_CLI_ROUTES: frozenset[str] = frozenset(
    {
        "/events",  # SSE stream — consumed by --watch, not a one-shot command
        "/layout",  # graph-viewer node coordinates — webview-only
        "/layout/fold-state",  # graph-viewer fold persistence — webview-only
        # Native graph-viewer snapshots, interest leases and execution control.
        "/graph/layout",
        "/graph/layout/activate",
        "/graph/layout/deactivate",
        "/graph/layout/recompute",
        "/graph/layout/retry",
        "/graph/layout/runtime",
        # Graph-webview failure report, mirrored into the project log by the
        # extension host. The webview is the only caller; a human reading the
        # log has nothing to post.
        "/log/viewer-error",
        "/nodes/flagged",  # flagged labels feeding the targets-board warning (webview)
        # Literature-panel one-read state assembly (catalog projection + local
        # PDF paths + onboarding manifests). The catalog itself is agent-facing
        # via the lit.* MCP tools; headless humans reach it through `call`.
        "/literature/state",
        # Wizard-only progress poll; the CLI init path blocks on the POST.
        "/project/initialize/progress",
    }
)

# Routes already driven by a pre-existing command. The authoring-mode group
# (`validate`/`preview`/`scaffold`/`list`/`regenerate-schemas`) and the
# `/skills/*` read endpoints are the skill-library surface; the existing
# authoring CLI runs against the library, and `openphysics call` reaches the HTTP
# routes directly — neither needs new project-mode sugar.
ALREADY_COVERED: frozenset[str] = frozenset(
    {
        "/health",
        "/project/initialize",  # openphysics init
        "/project/upgrade",  # openphysics upgrade
        "/admin/shutdown",  # openphysics daemon stop
        # Skill-library reads + authoring surface (authoring-mode CLI + call).
        "/skills/manifests",
        "/skills/source-blocks",
        "/skills/source-block/{block_id}",
        "/skills/state-subscriptions",
        "/skills/substitutions",
        "/skills/references/{fragment_id}",
        "/skills/diagnostics",
        "/skills/artifact-preview",
        "/skills/artifact-diff",
        "/skills/compose",
        "/skills/authoring/catalog",
        "/skills/authoring/predicates",
        "/skills/authoring/sections",
        "/skills/authoring/render-modes",
        "/skills/authoring/fragments",
        "/skills/authoring/roles",
        "/skills/authoring/capabilities",
        "/skills/authoring/status",
        "/skills/authoring/validate",
        "/skills/authoring/preview",
        "/skills/authoring/scaffold/role",
        "/skills/authoring/scaffold/capability",
        "/skills/authoring/regenerate-schemas",
    }
)

# Layer-2 ergonomic subcommand groups → the daemon route paths each wraps.
# Grows as groups land. Paths use the FastAPI template form (``/target/{target_id}``).
L2_GROUPS: dict[str, frozenset[str]] = {
    "target": frozenset(
        {
            "/targets",
            "/target/create",
            "/target/propose",
            "/target/{target_id}/update",
            "/target/{target_id}/pending-edit",
            "/target/{target_id}/transition",
            "/target/{target_id}",
            "/target/{target_id}/active",
            "/target/{target_id}/delete",
            "/target/{target_id}/accept-blocked",
            "/target/{target_id}/resume",
            "/target/{target_id}/bless-dispatch",
            "/target/{target_id}/complete",
        }
    ),
    # The scalar/scoped settings surface. The structured writes (staff,
    # assistant-orchestrator, workflow, workflow-features, validate-
    # executable, preview-induction, the staffing preset, compose, provider
    # setup, the phase advance)
    # stay call-only — hand-building those bodies is what `call`/`patch` is for.
    "settings": frozenset(
        {
            "/settings",
            "/settings/resolved",
            "/settings/patch",
            "/settings/reset",
            "/settings/flag-repair-mode",
            "/settings/agent-flag-clearing",
            "/settings/labels-locked",
            "/settings/provider",
        }
    ),
    "guidance": frozenset({"/project-guidance"}),
    "graph": frozenset(
        {
            "/graph",
            "/graph/statistics",
            "/node/{label}",
            "/node/{label}/context",
            "/subgraph/{label}",
            "/frontier/{kind}",
            "/node/{label}/neighborhood",
            "/chain",
            "/grep-upstream",
            "/prenode-queue",
            "/search",
            "/blame/{label}",
            "/reports/shadowing",
            "/reports/assumptions",
            "/clusters",
        }
    ),
    # Human graph writes (inspector action buttons). The annotation
    # update/delete routes stay call-only (rarely hand-driven).
    "node": frozenset(
        {
            "/node",
            "/prenode-node",
            "/node/{label}/flag",
            "/node/{label}/unflag",
            "/node/{label}/lock",
            "/node/{label}/unlock",
            "/node/{label}/rename",
            "/node/{label}/judge",
            "/node/{label}/delete",
            "/node/{label}/annotate",
            "/draft/{draft_handle}/resolution",
        }
    ),
    # Observability reads (the `dashboard` command). The per-session/turn diff
    # drill-downs and /diff, /startup-brief stay call-only (rarely hand-driven).
    "dashboard": frozenset(
        {
            "/workflow-status",
            "/readiness",
            "/changes",
            "/attention",
            "/sessions",
            "/capabilities",
            "/provider/capabilities",
            "/communications",
        }
    ),
    # Project setup mid-flow (the `project` command). Bootstrap Step-1 + init is
    # `openphysics init`.
    "project": frozenset(
        {
            "/project/wizard-state",
            "/project/wizard-step2/commit",
            "/project/wizard",
        }
    ),
    # Sharing (the `share` command): the history reads, the structured Diff,
    # the origin bookkeeping, a checkpoint's note, the Push, Pull, Move Base
    # and restore operations with their previews, and the progress snapshot the
    # operation commands also poll while their request is open.
    "share": frozenset(
        {
            "/sharing/origins",
            "/sharing/origins/{origin_id}/checkpoints",
            "/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}",
            "/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/unit",
            "/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/note",
            "/sharing/origins/{origin_id}/draft",
            "/sharing/origins/{origin_id}/progress",
            "/sharing/diff",
            "/sharing/origins/create",
            "/sharing/origins/attach",
            "/sharing/origins/{origin_id}/detach",
            "/sharing/origins/{origin_id}/scope",
            "/sharing/origins/{origin_id}/pull/preview",
            "/sharing/origins/{origin_id}/pull",
            "/sharing/origins/{origin_id}/move-base/preview",
            "/sharing/origins/{origin_id}/move-base",
            "/sharing/origins/{origin_id}/push/preview",
            "/sharing/origins/{origin_id}/push",
            "/sharing/restore-workspace",
        }
    ),
}


# Routes deliberately left reachable only through `openphysics call` — no
# ergonomic Layer-2 subcommand. Listed explicitly (not left as an unasserted
# residual) so the parity test can assert a *total* partition: a newly-added
# daemon route fails the test until it is consciously classified into one bucket.
# Promote an entry to a Layer-2 subcommand only if hand-use proves common.
CALL_ONLY: frozenset[str] = frozenset(
    {
        # Sharing panel inspection, answer recomputation and durable recovery.
        # Headless humans can use call; share's existing apply commands retain
        # their own resolution path. These mutations remain human operations.
        "/sharing/origins/{origin_id}/checkpoints/{checkpoint_id}/contents",
        "/sharing/workspace/unit",
        "/sharing/origins/{origin_id}/push-attempts",
        "/sharing/origins/{origin_id}/rebind",
        "/sharing/origins/{origin_id}/pull/choice",
        "/sharing/origins/{origin_id}/move-base/choice",
        "/sharing/origins/{origin_id}/pull/resolve",
        "/sharing/origins/{origin_id}/move-base/resolve",
        "/sharing/origins/{origin_id}/pull/discard",
        "/sharing/origins/{origin_id}/move-base/discard",
        # Structured settings writes — JSON bodies best built via call/patch.
        # `/settings/pending-edit` is the GUI's accept/reject gate on a staged
        # agent config write; the headless path reaches it through `call`.
        "/settings/pending-edit",
        "/settings/staff",
        "/settings/staff/preview-induction",
        "/settings/staff/preset",
        "/settings/assistant-orchestrator",
        "/settings/workflow",
        "/settings/workflow-features",
        "/capabilities/validate-executable",
        "/capabilities/install",
        # The project-environment rebuild: a Settings button, and the headless
        # path reaches it through `call` like the Install beside it.
        "/capabilities/rebuild-environment",
        "/provider/setup-action",
        # Literature-panel fetch-on-add plumbing; the import consumes the
        # cache. A CLI import lands links via `openphysics call` directly.
        "/wizard/share-link/prefetch",
        # Panel gestures on imported material (the wizard's page-2 list and
        # the Literature panel): the per-paper build-policy flip, the imported
        # document/transcript stance flip, register by identifier, the
        # document/share-link intake with its progress poll, and the
        # per-item removal.
        "/literature/build-policy",
        "/literature/material-policy",
        "/literature/register",
        "/literature/import",
        "/literature/import/progress",
        "/literature/material-remove",
        # Comms-browser body/judgment reads (the panel's drill-downs; the
        # header listing rides /communications on the dashboard group).
        "/communications/{comm_id}",
        "/judgments",
        "/product-judgments",
        # The stable-graph filtered browse; its agent-facing twins are the
        # graph.get_nodes_by_status / graph.get_recent MCP tools.
        "/nodes",
        # The node-edit proposal vestibule: the inbox card's list and its
        # accept/reject gate. Reviewing a diff is a GUI act; the headless path
        # reaches all three through `call`.
        "/proposals",
        "/proposal/{proposal_id}/accept",
        "/proposal/{proposal_id}/reject",
        # Niche graph writes / reads.
        "/nodes/batch",
        "/node/{label}/annotation/{annotation_id}/update",
        "/node/{label}/annotation/{annotation_id}/delete",
        "/node/{label}/tags",  # the inspector's tag control; headless through call
        "/draft/{draft_handle}/text",  # direct human text amendment, call-only
        "/attention/ack",
        "/sessions/bindings",
        "/sessions/reap-binding",
        # Session/turn diff drill-downs + fallbacks.
        "/diff",
        "/startup-brief",
        "/sessions/{session_id}/diff",
        "/sessions/{session_id}/delegations",
        "/sessions/{session_id}/turns",
        "/turns/{turn_id}/diff",
    }
)


def covered_l2_routes() -> frozenset[str]:
    out: set[str] = set()
    for routes in L2_GROUPS.values():
        out |= routes
    return frozenset(out)


def classified_routes() -> frozenset[str]:
    """Every route assigned to a bucket — the partition the parity test checks."""
    return (
        HOOK_ROUTES
        | NON_CLI_ROUTES
        | ALREADY_COVERED
        | covered_l2_routes()
        | CALL_ONLY
    )
