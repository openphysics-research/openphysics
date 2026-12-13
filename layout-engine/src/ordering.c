#include "../headers/ordering.h"

#include <stdlib.h>
#include <string.h>

/* Sizes are checked once when the immutable problem is constructed. */
static void *copy_array(const void *source, size_t count, size_t size){
    if (!count) return NULL;
    void *copy = malloc(count * size);
    if (copy) memcpy(copy, source, count * size);
    return copy;
}

void free_ordering_problem(ordering_problem *problem){
    if (!problem) return;
    free(problem->row_levels);
    free(problem->items);
    free(problem->connections);
    free(problem->members);
    free(problem->relations);
    free(problem->stage_offsets);
    free(problem->stage_ids);
    free(problem->row_offsets);
    free(problem->row_items);
    *problem = (ordering_problem){0};
}

static int valid_scope(ordering_scope scope, const ordering_source *source){
    switch (scope.kind) {
        case ORDERING_ROOT: return scope.id == 0;
        case ORDERING_GOAL: return scope.id < source->goal_count;
        case ORDERING_STAGE: return scope.id < source->stage_count;
    }
    return 0;
}

ordering_status build_ordering_problem(const ordering_source *source,
                                       const ordering_preparation *prepared,
                                       ordering_problem *out){
    if (source->dag.vertex_count > prepared->item_count) return ORDERING_INVALID;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)source->goal_count + 1 > SIZE_MAX / sizeof(uint32_t) ||
        source->stage_count > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)prepared->row_count + 1 > SIZE_MAX / sizeof(int64_t) ||
        prepared->item_count > SIZE_MAX / sizeof(ordering_item) ||
        prepared->connection_count > SIZE_MAX / sizeof(ordering_connection) ||
        prepared->member_count > SIZE_MAX / sizeof(uint32_t) ||
        prepared->relation_count > SIZE_MAX / sizeof(ordering_relation)) return ORDERING_RANGE;
#endif
    ordering_status status = ORDERING_NO_MEMORY;
    ordering_problem result = {
        .source = *source, .row_count = prepared->row_count,
        .item_count = prepared->item_count, .connection_count = prepared->connection_count,
        .member_count = prepared->member_count, .relation_count = prepared->relation_count
    };
    uint32_t cursor_count = source->goal_count > prepared->row_count
        ? source->goal_count : prepared->row_count;
    uint32_t *next = cursor_count ? malloc((size_t)cursor_count * sizeof(*next)) : NULL;
    unsigned char *seen = source->dag.vertex_count ? calloc(source->dag.vertex_count, 1) : NULL;
    result.row_levels = copy_array(prepared->row_levels, prepared->row_count, sizeof(*result.row_levels));
    result.items = copy_array(prepared->items, prepared->item_count, sizeof(*result.items));
    result.connections = copy_array(prepared->connections, prepared->connection_count, sizeof(*result.connections));
    result.members = copy_array(prepared->members, prepared->member_count, sizeof(*result.members));
    result.relations = copy_array(prepared->relations, prepared->relation_count, sizeof(*result.relations));
    result.stage_offsets = calloc((size_t)source->goal_count + 1, sizeof(*result.stage_offsets));
    result.stage_ids = source->stage_count ? malloc((size_t)source->stage_count * sizeof(*result.stage_ids)) : NULL;
    result.row_offsets = calloc((size_t)prepared->row_count + 1, sizeof(*result.row_offsets));
    result.row_items = prepared->item_count ? malloc((size_t)prepared->item_count * sizeof(*result.row_items)) : NULL;
    if ((cursor_count && !next) || (source->dag.vertex_count && !seen) ||
        (prepared->row_count && !result.row_levels) ||
        (prepared->item_count && (!result.items || !result.row_items)) ||
        (prepared->connection_count && !result.connections) ||
        (prepared->member_count && !result.members) ||
        (prepared->relation_count && !result.relations) ||
        (source->stage_count && !result.stage_ids) ||
        !result.stage_offsets || !result.row_offsets) goto cleanup;

    status = ORDERING_INVALID;
    for (uint32_t r = 1; r < result.row_count; ++r) {
        if (result.row_levels[r - 1] >= result.row_levels[r]) goto cleanup;
    }
    for (uint32_t m = 0; m < result.member_count; ++m) {
        if (result.members[m] >= source->dag.edge_count) goto cleanup;
    }
    uint32_t node_count = 0;
    for (uint32_t i = 0; i < result.item_count; ++i) {
        const ordering_item *item = &result.items[i];
        if (item->row >= result.row_count || !valid_scope(item->parent, source)) goto cleanup;
        if (item->kind == ORDERING_NODE) {
            if (item->node >= source->dag.vertex_count || seen[item->node] ||
                item->parent.kind != ORDERING_STAGE ||
                item->parent.id != source->node_stage[item->node] ||
                result.row_levels[item->row] != source->node_levels[item->node] ||
                item->member_begin != 0 || item->member_end != 0) goto cleanup;
            seen[item->node] = 1;
            ++node_count;
        } else if (item->kind == ORDERING_HELPER) {
            if (item->member_begin >= item->member_end || item->member_end > result.member_count) goto cleanup;
        } else goto cleanup;
        ++result.row_offsets[item->row + 1];
    }
    if (node_count != source->dag.vertex_count) goto cleanup;
    for (uint32_t e = 0; e < result.connection_count; ++e) {
        const ordering_connection *edge = &result.connections[e];
        if (edge->source >= result.item_count || edge->target >= result.item_count ||
            edge->member_begin >= edge->member_end || edge->member_end > result.member_count) goto cleanup;
    }
    for (uint32_t i = 0; i < result.relation_count; ++i) {
        const ordering_relation *relation = &result.relations[i];
        uint32_t a = relation->before, b = relation->after;
        switch (relation->kind) {
            case ORDERING_GOALS:
                if (relation->domain != 0 || a >= source->goal_count || b >= source->goal_count) goto cleanup;
                break;
            case ORDERING_STAGES:
                if (relation->domain >= source->goal_count || a >= source->stage_count || b >= source->stage_count ||
                    source->stage_goal[a] != relation->domain || source->stage_goal[b] != relation->domain) goto cleanup;
                break;
            case ORDERING_ROW:
                if (relation->domain >= result.row_count || a >= result.item_count || b >= result.item_count ||
                    result.items[a].row != relation->domain || result.items[b].row != relation->domain) goto cleanup;
                break;
            default: goto cleanup;
        }
    }

    /* Count, prefix-sum, then fill: O(Goals + Stages + rows + items). */
    for (uint32_t s = 0; s < source->stage_count; ++s) ++result.stage_offsets[source->stage_goal[s] + 1];
    for (uint32_t g = 0; g < source->goal_count; ++g) {
        result.stage_offsets[g + 1] += result.stage_offsets[g];
        next[g] = result.stage_offsets[g];
    }
    for (uint32_t s = 0; s < source->stage_count; ++s) result.stage_ids[next[source->stage_goal[s]]++] = s;
    for (uint32_t r = 0; r < result.row_count; ++r) {
        if (!result.row_offsets[r + 1]) goto cleanup; /* no invented empty rows */
        result.row_offsets[r + 1] += result.row_offsets[r];
        next[r] = result.row_offsets[r];
    }
    for (uint32_t i = 0; i < result.item_count; ++i) result.row_items[next[result.items[i].row]++] = i;

    *out = result;
    result = (ordering_problem){0};
    status = ORDERING_OK;
cleanup:
    free(next);
    free(seen);
    free_ordering_problem(&result);
    return status;
}

void free_ordering_state(ordering_state *state){
    if (!state) return;
    free(state->goals);
    free(state->stages);
    free(state->items);
    *state = (ordering_state){0};
}

static ordering_status copy_state_arrays(const ordering_problem *problem,
                                         const uint32_t *goals, const uint32_t *stages,
                                         const uint32_t *items, ordering_state *out){
    ordering_state result = {
        .problem = problem,
        .goals = copy_array(goals, problem->source.goal_count, sizeof(*result.goals)),
        .stages = copy_array(stages, problem->source.stage_count, sizeof(*result.stages)),
        .items = copy_array(items, problem->item_count, sizeof(*result.items))
    };
    if ((problem->source.goal_count && !result.goals) ||
        (problem->source.stage_count && !result.stages) ||
        (problem->item_count && !result.items)) {
        free_ordering_state(&result);
        return ORDERING_NO_MEMORY;
    }
    *out = result;
    return ORDERING_OK;
}

ordering_status build_ordering_state(const ordering_problem *problem,
                                     const uint32_t *goals, const uint32_t *stages,
                                     const uint32_t *items, ordering_state *out){
    uint32_t count = problem->source.goal_count;
    if (problem->source.stage_count > count) count = problem->source.stage_count;
    if (problem->item_count > count) count = problem->item_count;
    unsigned char *seen = count ? calloc(count, 1) : NULL;
    if (count && !seen) return ORDERING_NO_MEMORY;
    ordering_status status = ORDERING_INVALID;
    for (uint32_t i = 0; i < problem->source.goal_count; ++i) {
        if (goals[i] >= problem->source.goal_count || seen[goals[i]]) goto cleanup;
        seen[goals[i]] = 1;
    }
    if (count) memset(seen, 0, count);
    for (uint32_t g = 0; g < problem->source.goal_count; ++g) {
        for (uint32_t i = problem->stage_offsets[g]; i < problem->stage_offsets[g + 1]; ++i) {
            uint32_t s = stages[i];
            if (s >= problem->source.stage_count || seen[s] || problem->source.stage_goal[s] != g) goto cleanup;
            seen[s] = 1;
        }
    }
    if (count) memset(seen, 0, count);
    for (uint32_t r = 0; r < problem->row_count; ++r) {
        for (uint32_t i = problem->row_offsets[r]; i < problem->row_offsets[r + 1]; ++i) {
            uint32_t item = items[i];
            if (item >= problem->item_count || seen[item] || problem->items[item].row != r) goto cleanup;
            seen[item] = 1;
        }
    }
    status = copy_state_arrays(problem, goals, stages, items, out);
cleanup:
    free(seen);
    return status;
}

void free_horizontal_order(horizontal_order_result *result){
    if (!result) return;
    free(result->goals);
    free(result->stage_offsets);
    free(result->stages);
    free(result->row_levels);
    free(result->row_offsets);
    free(result->nodes);
    *result = (horizontal_order_result){0};
}

ordering_status project_horizontal_order(const ordering_state *state,
                                         horizontal_order_result *out){
    const ordering_problem *problem = state->problem;
    horizontal_order_result result = {
        .goal_count = problem->source.goal_count,
        .stage_count = problem->source.stage_count,
        .node_count = problem->source.dag.vertex_count
    };
    /* Count authored rows first so allocation follows retained output size. */
    for (uint32_t r = 0; r < problem->row_count; ++r) {
        for (uint32_t i = problem->row_offsets[r]; i < problem->row_offsets[r + 1]; ++i) {
            if (problem->items[state->items[i]].kind == ORDERING_NODE) {
                ++result.row_count;
                break;
            }
        }
    }
    result.goals = copy_array(state->goals, result.goal_count, sizeof(*result.goals));
    result.stage_offsets = copy_array(problem->stage_offsets, (size_t)result.goal_count + 1, sizeof(*result.stage_offsets));
    result.stages = copy_array(state->stages, result.stage_count, sizeof(*result.stages));
    result.row_levels = result.row_count ? malloc((size_t)result.row_count * sizeof(*result.row_levels)) : NULL;
    result.row_offsets = malloc(((size_t)result.row_count + 1) * sizeof(*result.row_offsets));
    result.nodes = result.node_count ? malloc((size_t)result.node_count * sizeof(*result.nodes)) : NULL;
    if ((result.goal_count && !result.goals) || !result.stage_offsets ||
        (result.stage_count && !result.stages) || (result.row_count && !result.row_levels) ||
        !result.row_offsets || (result.node_count && !result.nodes)) {
        free_horizontal_order(&result);
        return ORDERING_NO_MEMORY;
    }
    uint32_t row = 0, node = 0;
    result.row_offsets[0] = 0;
    for (uint32_t r = 0; r < problem->row_count; ++r) {
        uint32_t begin = node;
        for (uint32_t i = problem->row_offsets[r]; i < problem->row_offsets[r + 1]; ++i) {
            const ordering_item *item = &problem->items[state->items[i]];
            if (item->kind == ORDERING_NODE) result.nodes[node++] = item->node;
        }
        if (node != begin) {
            result.row_levels[row] = problem->row_levels[r];
            result.row_offsets[++row] = node;
        }
    }
    *out = result;
    return ORDERING_OK;
}
