#pragma once

#include "ordering_exact.h"
#include "ordering_forster.h"

typedef struct {
    ordering_preference_limits preferences;
    ordering_exact_limits exact;
    uint32_t forster_visits;
} ordering_policy_options;

ordering_policy_options default_ordering_policy_options(void);

/* Adapters for ordering_proposal_function; context borrows policy options.
 * Require a non-NULL order pointer with *order initially NULL; failure leaves
 * it untouched. Success transfers the owned child permutation to the caller.
 * Forster needs no pair table. Exact builds bounded costs/preferences then
 * solves their SCCs. A prerequisite construction LIMIT falls back to Forster;
 * a DP limit retains the exact operation's feasible partial result. Allocation
 * and arithmetic failures remain errors. No complete-score acceptance here.
 * Detailed standalone solver results remain available through their own APIs.
 */
local_ordering_status propose_ordering_forster(const local_ordering_problem *problem,
                                              void *context, uint32_t **order);
local_ordering_status propose_ordering_exact(const local_ordering_problem *problem,
                                            void *context, uint32_t **order);
