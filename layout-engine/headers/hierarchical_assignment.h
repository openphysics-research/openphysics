#pragma once
#include "layout_hierarchy.h"
#include "local_assignment.h"
#include "level_composition.h"

typedef struct {
    uint32_t node_count;
    int64_t *node_levels; /* owned, indexed by original node DAG vertex ID */
    int64_t span; /* 1 + maximum node level; zero when there are no nodes */
    uint32_t stage_scc_count, goal_scc_count;
    int64_t *node_local_levels; /* owned, one value per original node */
    int64_t *stage_scc_offsets; /* owned, one value per source Stage SCC */
    int64_t *goal_scc_offsets; /* owned, one value per source Goal SCC */
    int64_t *node_origins; /* owned: rebase from each Stage SCC's node solve */
    int64_t *stage_origins; /* owned: rebase from each Goal SCC's Stage solve */
    int64_t goal_origin; /* root rebase; all origins are relative to supplied history */
} hierarchical_assignment_result;

/* Borrowed arrays indexed in the current hierarchy's source ID spaces.
 * Any array, or the whole input, may be NULL for new/dirty objects.
 * The producer supplies remapped history and dirt. SCC identity matching and
 * dirt propagation are not performed here. Object movement and descendant
 * rearrangement are separate entries.
 */
typedef struct {
    const assignment_history *nodes;
    const assignment_history *stage_sccs;
    const assignment_history *goal_sccs;
} hierarchical_assignment_history;

void free_hierarchical_assignment_result(hierarchical_assignment_result *result);

/* The local permission masks an assignment selected, separate from its
 * placements. No downstream permission is inferred from container dirt. */
typedef struct {
    unsigned char *nodes, *stage_sccs, *goal_sccs;
    uint32_t released_nodes, released_stage_sccs, released_goal_sccs;
    /* Scopes at node, Stage SCC, and root assignment passes respectively.
     * Without history arrays, a scope with no nonempty child counts as fixed
     * and every other scope as optimized. With history arrays, every scope is
     * policy-solved and counts as optimized, including empty ones. */
    uint32_t fixed_scopes[3], optimized_scopes[3];
} hierarchical_assignment_dirt;
void free_hierarchical_assignment_dirt(hierarchical_assignment_dirt *dirt);

/*
 * Compose one local assignment per scope through the prepared hierarchy:
 * nodes within each Stage SCC, Stage SCCs within each Goal SCC, then Goal
 * SCCs at root. Within each pass, visit SCCs in ascending source SCC ID order.
 * Each policy-solved scope uses the same callback contract. Each parent's
 * problem retains the completed child levels, authored memberships, and all
 * original dependency edges internal to that scope (including parallel edges).
 *
 * hierarchy must be a successful, unchanged build_layout_hierarchy result;
 * it and its borrowed node DAG stay alive and unchanged during this call.
 * parameters are already loaded. policy is non-NULL and satisfies the
 * local_assignment_policy contract; its successful results are not revalidated.
 * No solver-specific data, file I/O, or horizontal ordering is involved.
 *
 * Success gives nonnegative node levels with minimum zero when nonempty,
 * respecting the hierarchy-refined order, with a representable inclusive span.
 * Determinism follows from the chosen policy. Child maps are fixed before
 * parent assignment; local optima do not imply a global optimum.
 *
 * out is non-NULL and zero-initialized. Failure propagates builder/policy
 * status, frees partial work, and leaves out untouched. Success retains no
 * input pointers. Retained local arrays can be recomposed by
 * compose_node_levels; the returned node_levels use additive composition.
 * Per-level grouping and diagnostic summaries are separate
 * transformations of the returned levels.
 */
/* Order history: retain equal/strict relative starts among clean,
 * nonempty siblings, allowing their numerical gaps to change. Actual precedence
 * still separates by child span. The supplied policy must honor start_history.
 * Numeric history contributes only optional stability cost, never pins.
 * Child rebases are included when comparing starts; without a numerical history
 * reference, the solver uses its usual zero origin. This preserves local starts,
 * not all previous comparisons between flattened descendant levels.
 *
 * After completed child spans/rebases, select_start_order_dirt releases every
 * retained group involved in a cycle with current precedence, including paths
 * through new or supplied-dirty children. It runs once per scope; the encoder
 * rebuilds the surviving history once. The rule is sufficient and conservative
 * even with signed origins, rather than a minimum release. Supplied dirt is
 * preserved locally; ancestor dirt grants no descendant permission. With
 * retained arrays, all scopes use the policy; returned dirt records selected
 * order permissions and newly released counts. With no history arrays, every
 * object is dirty. If dirt is supplied, a scope with no nonempty child is
 * normalized directly and every other scope uses the policy. With NULL dirt,
 * all scopes use the policy. out and any supplied dirt must be zero-initialized. */
local_assignment_status assign_start_ordered_hierarchical_levels(
    const layout_hierarchy *hierarchy, const layout_parameters *parameters,
    local_assignment_policy policy, const hierarchical_assignment_history *history,
    hierarchical_assignment_result *out, hierarchical_assignment_dirt *dirt);
