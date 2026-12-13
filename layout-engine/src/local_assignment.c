#include "../headers/local_assignment.h"

#include <stdlib.h>

void free_local_assignment_problem(local_assignment_problem *problem){
    if (problem == NULL) return;
    free(problem->span);
    *problem = (local_assignment_problem){0};
}

void free_local_assignment_result(local_assignment_result *result){
    if (result == NULL) return;
    free(result->offsets);
    *result = (local_assignment_result){0};
}

local_assignment_status build_local_assignment_problem(
    directed_graph_view order, const uint32_t *object_ids,
    subgraph_view dependencies, const local_assignment_node *nodes,
    const assignment_history *history,
    local_assignment_problem *out){
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)order.vertex_count > SIZE_MAX / sizeof(int64_t)) return LOCAL_ASSIGNMENT_RANGE;
#endif
    local_assignment_problem problem = {
        .order = order, .object_ids = object_ids,
        .dependencies = dependencies, .nodes = nodes, .history = history
    };
    local_assignment_status status = LOCAL_ASSIGNMENT_NO_MEMORY;
    unsigned char *has_zero = order.vertex_count ? calloc(order.vertex_count, sizeof(*has_zero)) : NULL;
    problem.span = order.vertex_count ? calloc(order.vertex_count, sizeof(*problem.span)) : NULL;
    if (order.vertex_count && (!has_zero || !problem.span)) goto cleanup;

    status = LOCAL_ASSIGNMENT_INVALID;
    for (uint32_t i = 0; i < dependencies.vertex_count; ++i) {
        uint32_t object = nodes[i].object;
        int64_t level = nodes[i].level;
        if (object >= order.vertex_count || level < 0) goto cleanup;
        if (level == INT64_MAX) {
            status = LOCAL_ASSIGNMENT_RANGE;
            goto cleanup;
        }
        if (level == 0) has_zero[object] = 1;
        if (level + 1 > problem.span[object]) problem.span[object] = level + 1;
    }
    for (uint32_t object = 0; object < order.vertex_count; ++object) {
        if (problem.span[object] && !has_zero[object]) goto cleanup;
    }
    for (uint32_t edge = 0; edge < order.edge_count; ++edge) {
        if (!problem.span[order.edges[edge].source] ||
            !problem.span[order.edges[edge].target]) goto cleanup;
    }

    *out = problem;
    problem = (local_assignment_problem){0};
    status = LOCAL_ASSIGNMENT_OK;
cleanup:
    free(has_zero);
    free_local_assignment_problem(&problem);
    return status;
}
