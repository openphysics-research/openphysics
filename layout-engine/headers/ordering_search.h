#pragma once

#include "ordering_feasibility.h"

typedef struct {
    uint32_t sweep_limit, candidate_limit;
} ordering_search_options;

typedef enum {
    ORDERING_SEARCH_ZERO_SCORE,
    ORDERING_SEARCH_SWEEP_LIMIT,
    ORDERING_SEARCH_CANDIDATE_LIMIT,
    ORDERING_SEARCH_NO_IMPROVEMENT
} ordering_search_stop;

/* Own the returned feasible best state; its problem remains borrowed. sweeps
 * counts started directional passes, including a pass cut short by a budget.
 * candidates counts non-no-op moves attempted, including infeasible ones.
 * feasible counts successfully constructed/scored candidates; accepted counts
 * strict improvements. The initial score evaluation is not in these counters.
 */
typedef struct {
    ordering_state state;
    uint64_t initial_score, score;
    uint32_t sweeps, candidates, feasible, accepted;
    ordering_search_stop stop;
} ordering_search_result;

ordering_search_options default_ordering_search_options(void);
void free_ordering_search_result(ordering_search_result *result);
