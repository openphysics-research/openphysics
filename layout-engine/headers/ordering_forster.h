#pragma once

#include "local_ordering.h"

typedef enum {
    ORDERING_FORSTER_COMPLETE = 0,
    ORDERING_FORSTER_WORK_LIMIT
} ordering_forster_stop;

/* Own a feasible proposal, not necessarily an improvement or an optimum.
 * Merges are temporary heuristic groups, never new hard constraints. On a
 * work limit, return the original seed, with the completed-work counters.
 */
typedef struct {
    uint32_t child_count, *order;
    uint32_t merges;
    uint64_t constraint_visits;
    ordering_forster_stop stop;
} ordering_forster_result;

uint32_t default_ordering_forster_visit_limit(void);

/* Forster's constrained barycenter grouping, using weighted incidences directly.
 * Input follows local_ordering.h, including a feasible seed. No pair matrix or
 * preference SCC construction is needed. Equal final group keys keep seed
 * order; equal keys joined by a hard arc are merged in the required order.
 * Zero-incidence groups use mean seed ranks scaled to the fixed row's range.
 * When merged with an incident group they add no weight to its barycenter.
 * With no incidences at all, preserve the seed without grouping.
 *
 * Barycenters use double arithmetic; feasibility does not depend on their
 * exactness. This is a heuristic; exact uint64 crossing scores remain separate.
 * The limit counts scans of mutable hard arcs to build/traverse/rewrite their
 * adjacency. Input setup and final sorting are outside it. OK includes a
 * work-limited result; that is not infeasibility. Actual allocation/size errors
 * leave inputs and the non-NULL, zero-initialized out untouched. The result
 * survives release of all input arrays.
 */
local_ordering_status order_local_forster(const local_ordering_problem *problem,
                                          uint32_t visit_limit,
                                          ordering_forster_result *out);
void free_ordering_forster_result(ordering_forster_result *result);
