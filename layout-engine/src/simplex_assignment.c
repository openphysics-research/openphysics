#include "../headers/simplex_assignment.h"
#include "../headers/linear_assignment.h"
#include "../headers/network_simplex.h"

#include <stdlib.h>

local_assignment_status assign_levels_simplex(
    const local_assignment_problem *problem, const layout_parameters *parameters,
    local_assignment_result *out){
    linear_assignment_problem encoded = {0};
    network_simplex_result solved = {0};
    local_assignment_result result = {.object_count = problem->order.vertex_count};
    local_assignment_status status = build_linear_assignment_problem(problem, parameters, &encoded);
    if (status != LOCAL_ASSIGNMENT_OK) return status;

    switch (solve_network_simplex(&encoded.numeric, &solved)) {
    case NETWORK_SIMPLEX_OK:
        break;
    case NETWORK_SIMPLEX_NO_MEMORY:
        status = LOCAL_ASSIGNMENT_NO_MEMORY;
        goto cleanup;
    case NETWORK_SIMPLEX_RANGE:
        status = LOCAL_ASSIGNMENT_RANGE;
        goto cleanup;
    case NETWORK_SIMPLEX_INFEASIBLE:
        status = LOCAL_ASSIGNMENT_INFEASIBLE;
        goto cleanup;
    case NETWORK_SIMPLEX_UNBOUNDED:
        status = LOCAL_ASSIGNMENT_INVALID;
        goto cleanup;
    }

    /* Ignore auxiliary bounds and empty objects when choosing the origin. */
    status = LOCAL_ASSIGNMENT_RANGE;
    int64_t minimum = INT64_MAX;
    int nonempty = 0;
    for (uint32_t object = 0; object < result.object_count; ++object) {
        if (!problem->span[object]) continue;
        nonempty = 1;
        if (encoded.reference != UINT32_MAX) {
            /* Solver values are nonnegative, so their difference fits. */
            int64_t relative = solved.levels[object] - solved.levels[encoded.reference];
            int64_t base = encoded.reference_level;
            if ((base > 0 && relative > INT64_MAX - base) ||
                (base < 0 && relative < INT64_MIN - base)) goto cleanup;
            solved.levels[object] = relative + base;
        }
        if (solved.levels[object] < minimum)
            minimum = solved.levels[object];
    }
    result.origin = encoded.reference != UINT32_MAX && nonempty ? minimum : 0;

    /* The successful local builder already allocated P int64_t spans, so
     * this equally sized allocation cannot overflow size_t. */
    status = LOCAL_ASSIGNMENT_NO_MEMORY;
    result.offsets = result.object_count
        ? malloc((size_t)result.object_count * sizeof(*result.offsets)) : NULL;
    if (result.object_count && !result.offsets) goto cleanup;
    status = LOCAL_ASSIGNMENT_RANGE;
    for (uint32_t object = 0; object < result.object_count; ++object) {
        if (problem->span[object] && minimum < 0 &&
            solved.levels[object] > INT64_MAX + minimum) goto cleanup;
        int64_t offset = problem->span[object] ? solved.levels[object] - minimum : 0;
        if (offset > INT64_MAX - problem->span[object]) goto cleanup;
        result.offsets[object] = offset;
    }

    *out = result;
    result = (local_assignment_result){0};
    status = LOCAL_ASSIGNMENT_OK;
cleanup:
    free_local_assignment_result(&result);
    free_network_simplex_result(&solved);
    free_linear_assignment_problem(&encoded);
    return status;
}
