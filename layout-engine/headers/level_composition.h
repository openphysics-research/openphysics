#pragma once
#include "layout_hierarchy.h"
#include "local_assignment.h"

/* Compose retained local assignments into one level per original node.
 * Arrays use source node/Stage-SCC/Goal-SCC IDs from the supplied hierarchy.
 * All local values are nonnegative and the assignment satisfies its hierarchy
 * order. Sum the three values without compressing gaps. No dirt or scoring
 * decisions occur here.
 *
 * Caller provides node_count output entries; span is zero for no nodes and
 * otherwise max(level)+1. Input/output arrays must not alias. Empty arrays may
 * be NULL. Failure can partially write levels; caller discards that candidate.
 */
local_assignment_status compose_node_levels(
    const layout_hierarchy *hierarchy, const int64_t *goal_offsets,
    const int64_t *stage_offsets, const int64_t *node_local_levels,
    int64_t *levels, int64_t *span);
