#pragma once

#include "ordering_preferences.h"

/* Per-SCC child/table limits; append_trials is shared by the whole solve.
 * workspace_bytes bounds just the two DP tables, not the borrowed pair matrix,
 * retained result or linear indexing arrays. Zero disables that resource.
 * The uint32 subset representation additionally limits SCCs to 31 children.
 */
typedef struct {
    uint32_t children, workspace_bytes, append_trials;
} ordering_exact_limits;

typedef enum {
    ORDERING_EXACT_TRIVIAL = 0,
    ORDERING_EXACT_SOLVED,
    ORDERING_EXACT_CHILD_LIMIT,
    ORDERING_EXACT_MEMORY_LIMIT,
    ORDERING_EXACT_WORK_LIMIT
} ordering_exact_stop;

typedef struct {
    uint32_t begin, count; /* Slice of the returned order, indexed by SCC ID. */
    ordering_exact_stop stop;
    uint64_t seed_cost, cost, lower_bound; /* Internal pairs only. */
    /* Reachable subset prefixes visited (including a partially processed one
     * on interruption), append attempts, and successfully allocated DP bytes. */
    uint64_t prefixes, append_trials, workspace_bytes;
} ordering_exact_component;

/* Own a feasible whole-local permutation and one report per preference SCC.
 * SCCs retain their supplied topological order. Solved interiors minimize the
 * pair objective under the hard arcs; an equally good seed interior is kept.
 * Limited interiors keep their supplied seed. Completed improvements survive
 * a later limit, and lower_bound substitutes exact solved costs for their
 * pairwise minima. optimal certifies this local problem, not a whole layout.
 */
typedef struct {
    uint32_t child_count, component_count, unresolved_count;
    uint32_t *order;
    ordering_exact_component *components;
    uint64_t cost, lower_bound, append_trials, peak_workspace_bytes;
    int optimal;
} ordering_exact_result;

ordering_exact_limits default_ordering_exact_limits(void);

/* Borrow successful costs/preferences from the same unchanged local problem.
 * Their candidate is the feasible seed. No hierarchy or incidence data needed.
 * out is non-NULL/zero-initialized. OK includes bounded partial results, whose
 * reports identify limits; a limit never means infeasibility. Actual failure
 * leaves inputs and out untouched. Output survives release of both inputs.
 *
 * DP tests appending each absent child at every reachable subset prefix,
 * charging a trial even if hard predecessors prevent that append. Each trial
 * takes O(k) work to sum pair costs. No incumbent-based pruning is used.
 */
local_ordering_status solve_ordering_exact(const local_ordering_costs *costs,
                                          const ordering_preferences *preferences,
                                          ordering_exact_limits limits,
                                          ordering_exact_result *out);
void free_ordering_exact_result(ordering_exact_result *result);
