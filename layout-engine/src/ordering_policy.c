#include "../headers/ordering_policy.h"

#include <stdlib.h>

ordering_policy_options default_ordering_policy_options(void){
    return (ordering_policy_options){.preferences=default_ordering_preference_limits(),
        .exact=default_ordering_exact_limits(), .forster_visits=default_ordering_forster_visit_limit()};
}

static local_ordering_status forster(const local_ordering_problem *problem,
                                     const ordering_policy_options *options, uint32_t **order){
    ordering_forster_result result = {0};
    local_ordering_status status = order_local_forster(problem, options->forster_visits, &result);
    if (status == LOCAL_ORDERING_OK) {
        *order = result.order;
        result.order = NULL;
    }
    free_ordering_forster_result(&result);
    return status;
}

local_ordering_status propose_ordering_forster(const local_ordering_problem *problem,
                                              void *context, uint32_t **order){
    return forster(problem, context, order);
}

local_ordering_status propose_ordering_exact(const local_ordering_problem *problem,
                                            void *context, uint32_t **order){
    const ordering_policy_options *options = context;
    local_ordering_costs costs = {0};
    ordering_preferences preferences = {0};
    ordering_exact_result exact = {0};
    local_ordering_status status = build_local_ordering_costs(problem, options->preferences, &costs);
    if (status == LOCAL_ORDERING_OK)
        status = build_ordering_preferences(problem, &costs, options->preferences, &preferences);
    if (status == LOCAL_ORDERING_OK)
        status = solve_ordering_exact(&costs, &preferences, options->exact, &exact);
    if (status == LOCAL_ORDERING_OK) {
        *order = exact.order;
        exact.order = NULL;
    }
    free_ordering_exact_result(&exact);
    free_ordering_preferences(&preferences);
    free_local_ordering_costs(&costs);
    if (status == LOCAL_ORDERING_LIMIT) return forster(problem, options, order);
    return status;
}
