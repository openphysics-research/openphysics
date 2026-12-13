#include "../headers/linear_assignment.h"

#include <stdlib.h>

typedef struct {
    uint32_t goal;
    uint32_t object;
    int64_t level;
} goal_member;

typedef struct {
    int64_t previous;
    uint32_t object;
} start_member;

static int compare_members(const void *left, const void *right){
    const goal_member *a = left, *b = right;
    if (a->goal != b->goal) return a->goal < b->goal ? -1 : 1;
    return (a->object > b->object) - (a->object < b->object);
}

static int compare_starts(const void *left, const void *right){
    const start_member *a = left, *b = right;
    if (a->previous != b->previous) return a->previous < b->previous ? -1 : 1;
    return (a->object > b->object) - (a->object < b->object);
}

/* IDs are present by the local input's induced-subgraph precondition. */
static uint32_t node_position(const subgraph_view *nodes, uint32_t id){
    uint32_t begin = 0, end = nodes->vertex_count;
    while (begin < end) {
        uint32_t middle = begin + (end - begin) / 2;
        if (nodes->vertex_ids[middle] < id) begin = middle + 1;
        else end = middle;
    }
    return begin;
}

static int add_value(int64_t *sum, int64_t value){
    if ((value > 0 && *sum > INT64_MAX - value) ||
        (value < 0 && *sum < INT64_MIN - value)) return 1;
    *sum += value;
    return 0;
}

static int subtract_value(int64_t a, int64_t b, int64_t *out){
    if ((b > 0 && a < INT64_MIN + b) ||
        (b < 0 && a > INT64_MAX + b)) return 1;
    *out = a - b;
    return 0;
}

static int weighted_value(int64_t value, uint32_t weight, int64_t *out){
    if (weight != 0 && (value > INT64_MAX / (int64_t)weight ||
                        value < INT64_MIN / (int64_t)weight)) return 1;
    *out = value * (int64_t)weight;
    return 0;
}

void free_linear_assignment_problem(linear_assignment_problem *problem){
    if (problem == NULL) return;
    free_level_problem(&problem->numeric);
    free(problem->goal_ids);
    *problem = (linear_assignment_problem){0};
}

local_assignment_status build_linear_assignment_problem(
    const local_assignment_problem *local, const layout_parameters *parameters,
    linear_assignment_problem *out){
    uint32_t node_count = local->dependencies.vertex_count;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)node_count > SIZE_MAX / sizeof(goal_member)) return LOCAL_ASSIGNMENT_RANGE;
#endif
    local_assignment_status status = LOCAL_ASSIGNMENT_NO_MEMORY;
    linear_assignment_problem result = {.object_count = local->order.vertex_count, .reference = UINT32_MAX};
    goal_member *members = node_count ? malloc((size_t)node_count * sizeof(*members)) : NULL;
    start_member *starts = NULL;
    if (node_count && !members) goto cleanup;
    for (uint32_t i = 0; i < node_count; ++i) {
        members[i] = (goal_member){local->nodes[i].goal, local->nodes[i].object, local->nodes[i].level};
    }
    if (node_count > 1) qsort(members, node_count, sizeof(*members), compare_members);

    uint32_t intersections = 0;
    for (uint32_t i = 0; i < node_count; ++i) {
        if (i == 0 || members[i].goal != members[i - 1].goal) ++result.goal_count;
        if (i == 0 || members[i].goal != members[i - 1].goal ||
            members[i].object != members[i - 1].object) ++intersections;
    }
    uint64_t variables = (uint64_t)result.object_count + 2 * (uint64_t)result.goal_count;
    uint64_t constraints = (uint64_t)local->order.edge_count + 2 * (uint64_t)intersections;
    uint32_t start_count = 0, start_groups = 0;
    if (local->start_history) {
        status = LOCAL_ASSIGNMENT_INVALID;
        for (uint32_t i = 0; i < result.object_count; ++i) {
            const assignment_history prior = local->start_history[i];
            if (!local->span[i] || prior.dirty) continue;
            if (!prior.present) goto cleanup;
            ++start_count;
        }
        status = LOCAL_ASSIGNMENT_RANGE;
#if SIZE_MAX <= UINT32_MAX
        if ((uint64_t)start_count > SIZE_MAX / sizeof(*starts)) goto cleanup;
#endif
        status = LOCAL_ASSIGNMENT_NO_MEMORY;
        starts = start_count ? malloc((size_t)start_count * sizeof(*starts)) : NULL;
        if (start_count && !starts) goto cleanup;
        uint32_t next_start = 0;
        for (uint32_t i = 0; i < result.object_count; ++i) {
            const assignment_history prior = local->start_history[i];
            if (local->span[i] && prior.present && !prior.dirty)
                starts[next_start++] = (start_member){prior.previous, i};
        }
        if (start_count > 1) qsort(starts, start_count, sizeof(*starts), compare_starts);
        for (uint32_t i = 0; i < start_count; ++i)
            if (i == 0 || starts[i].previous != starts[i - 1].previous) ++start_groups;
        if (start_groups) constraints += (uint64_t)start_groups - 1;
    }
    uint32_t equalities = start_count - start_groups;
    uint32_t stable_count = 0;
    if (local->history && parameters->stability_weight) {
        for (uint32_t i = 0; i < result.object_count; ++i) {
            const assignment_history prior = local->history[i];
            if (!local->span[i] || !prior.present) continue;
            if (!stable_count || prior.previous < result.reference_level)
                result.reference_level = prior.previous;
            ++stable_count;
        }
    }
    if (stable_count) {
        if (variables >= UINT32_MAX) { status = LOCAL_ASSIGNMENT_RANGE; goto cleanup; }
        result.reference = (uint32_t)variables++;
        constraints += 4 * (uint64_t)stable_count;
        variables += 2 * (uint64_t)stable_count;
    }
    status = LOCAL_ASSIGNMENT_RANGE;
    if (variables > UINT32_MAX || constraints > UINT32_MAX) goto cleanup;
#if SIZE_MAX <= UINT32_MAX
    if (variables > SIZE_MAX / sizeof(int64_t) ||
        constraints > SIZE_MAX / sizeof(level_constraint) ||
        (uint64_t)equalities > SIZE_MAX / sizeof(level_equality) ||
        (uint64_t)result.goal_count > SIZE_MAX / sizeof(uint32_t)) goto cleanup;
#endif
    result.numeric.variable_count = (uint32_t)variables;
    result.numeric.constraint_count = (uint32_t)constraints;
    result.numeric.equality_count = equalities;
    status = LOCAL_ASSIGNMENT_NO_MEMORY;
    result.numeric.constraints = constraints
        ? malloc((size_t)constraints * sizeof(*result.numeric.constraints)) : NULL;
    result.numeric.cost = variables ? calloc((size_t)variables, sizeof(*result.numeric.cost)) : NULL;
    result.numeric.equalities = equalities
        ? malloc((size_t)equalities * sizeof(*result.numeric.equalities)) : NULL;
    result.goal_ids = result.goal_count ? malloc((size_t)result.goal_count * sizeof(*result.goal_ids)) : NULL;
    if ((constraints && !result.numeric.constraints) || (variables && !result.numeric.cost) ||
        (equalities && !result.numeric.equalities) || (result.goal_count && !result.goal_ids)) goto cleanup;

    /* Whole-object ordering is independent of objective weights. */
    for (uint32_t e = 0; e < local->order.edge_count; ++e) {
        directed_edge edge = local->order.edges[e];
        result.numeric.constraints[e] = (level_constraint){edge.source, edge.target, local->span[edge.source]};
    }

    /* Two tightenable bounds for each Goal; two constraints per intersection. */
    uint32_t goal = 0, next = local->order.edge_count;
    for (uint32_t begin = 0; begin < node_count;) {
        uint32_t end = begin + 1;
        int64_t minimum = members[begin].level, maximum = minimum;
        while (end < node_count && members[end].goal == members[begin].goal &&
               members[end].object == members[begin].object) {
            if (members[end].level < minimum) minimum = members[end].level;
            if (members[end].level > maximum) maximum = members[end].level;
            ++end;
        }
        if (begin != 0 && members[begin].goal != members[begin - 1].goal) ++goal;
        uint32_t lower = result.object_count + 2 * goal, upper = lower + 1;
        result.goal_ids[goal] = members[begin].goal;
        result.numeric.cost[lower] = -(int64_t)parameters->goal_span_weight;
        result.numeric.cost[upper] = (int64_t)parameters->goal_span_weight;
        result.numeric.constraints[next++] = (level_constraint){lower, members[begin].object, -minimum};
        result.numeric.constraints[next++] = (level_constraint){members[begin].object, upper, maximum};
        begin = end;
    }

    /* Source-node lookups use only the selected sorted IDs, never a global scan. */
    status = LOCAL_ASSIGNMENT_RANGE;
    int64_t weight = (int64_t)parameters->dependency_weight;
    for (uint32_t e = 0; e < local->dependencies.edge_count; ++e) {
        directed_edge edge = local->dependencies.graph.edges[local->dependencies.edge_ids[e]];
        const local_assignment_node *a = &local->nodes[node_position(&local->dependencies, edge.source)];
        const local_assignment_node *b = &local->nodes[node_position(&local->dependencies, edge.target)];
        if (a->object != b->object) {
            if (add_value(&result.numeric.cost[a->object], -weight) ||
                add_value(&result.numeric.cost[b->object], weight)) goto cleanup;
        }
        int64_t fixed;
        /* Both input levels lie in [0, INT64_MAX-1], so their difference fits. */
        if (weighted_value(b->level - a->level, parameters->dependency_weight, &fixed) ||
            add_value(&result.numeric.constant, fixed)) goto cleanup;
    }

    if (result.reference != UINT32_MAX) {
        uint32_t variable = result.reference + 1;
        for (uint32_t i = 0; i < result.object_count; ++i) {
            const assignment_history prior = local->history[i];
            if (!local->span[i] || !prior.present) continue;
            int64_t previous = prior.previous;
            if (result.reference_level < 0 && previous > INT64_MAX + result.reference_level) goto cleanup;
            previous -= result.reference_level;
            /* l <= min(s, z+p), u >= max(s, z+p): minimizing u-l gives
             * abs(s-z-p). No stability-only auxiliaries exist at weight 0. */
            uint32_t lower = variable++, upper = variable++;
            result.numeric.cost[lower] = -(int64_t)parameters->stability_weight;
            result.numeric.cost[upper] = (int64_t)parameters->stability_weight;
            result.numeric.constraints[next++] = (level_constraint){lower, i, 0};
            result.numeric.constraints[next++] = (level_constraint){i, upper, 0};
            result.numeric.constraints[next++] = (level_constraint){lower, result.reference, -previous};
            result.numeric.constraints[next++] = (level_constraint){result.reference, upper, previous};
        }
    }

    /* Retain corrected-start ties and strict order with one row per member
     * after the first. Actual order arcs above retain whole-object spans. */
    uint32_t previous_rep = 0, next_equality = 0;
    for (uint32_t begin = 0; begin < start_count;) {
        uint32_t rep = starts[begin].object, end = begin + 1;
        int64_t rep_origin = local->start_origins ? local->start_origins[rep] : 0;
        if (begin != 0) {
            int64_t previous_origin = local->start_origins ? local->start_origins[previous_rep] : 0;
            int64_t minimum;
            if (subtract_value(rep_origin, previous_origin, &minimum) ||
                add_value(&minimum, 1)) goto cleanup;
            result.numeric.constraints[next++] = (level_constraint){previous_rep, rep, minimum};
        }
        while (end < start_count && starts[end].previous == starts[begin].previous) {
            uint32_t object = starts[end].object;
            int64_t origin = local->start_origins ? local->start_origins[object] : 0;
            int64_t offset;
            if (subtract_value(origin, rep_origin, &offset)) goto cleanup;
            result.numeric.equalities[next_equality++] = (level_equality){rep, object, offset};
            ++end;
        }
        previous_rep = rep;
        begin = end;
    }

    *out = result;
    result = (linear_assignment_problem){0};
    status = LOCAL_ASSIGNMENT_OK;
cleanup:
    free(starts);
    free(members);
    free_linear_assignment_problem(&result);
    return status;
}
