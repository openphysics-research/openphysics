#pragma once

#include "local_ordering.h"
#include "ordering_search.h"

/* Require a non-NULL output pointer with *order initially NULL.
 * On OK, transfer a malloc-owned full feasible child permutation into *order.
 * On LIMIT, skip this local solve; on any other error, abort the search.
 * Failure leaves *order NULL. The problem and its arrays are immutable and
 * may not be retained. Caller-owned context can hold options/work counters.
 * Producer establishes the permutation contract.
 */
typedef local_ordering_status (*ordering_proposal_function)(const local_ordering_problem *problem,
                                                           void *context, uint32_t **order);

typedef enum {
    ORDERING_TRIAL_LOCAL_LIMIT, ORDERING_TRIAL_SEED, ORDERING_TRIAL_INFEASIBLE,
    ORDERING_TRIAL_REJECTED, ORDERING_TRIAL_ACCEPTED
} ordering_trial_outcome;

/* One completed local attempt, including skips and no-ops.
 * trial_score is meaningful for REJECTED
 * and ACCEPTED; before/after always refer to the complete objective. */
typedef struct {
    ordering_scope parent;
    uint32_t sweep, row, children, incidences, precedences;
    int predecessors;
    ordering_trial_outcome outcome;
    uint64_t before, trial_score, after;
} ordering_sibling_trial;

/* Optional read-only observation. No state/input pointers are retained. A
 * callback error aborts with the same atomic output convention as score errors.
 * External diagnostic writes belong to the observer and are not rolled back. */
typedef ordering_status (*ordering_trial_function)(const ordering_sibling_trial *trial, void *context);
