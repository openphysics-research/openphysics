#include "../headers/ordering_constraints.h"

#include <stdlib.h>
#include <string.h>

typedef struct {
    uint32_t vertex, parent, row, chain, previous;
} clean_member;

static int compare_clean(const void *left, const void *right){
    const clean_member *a = left, *b = right;
    if (a->parent != b->parent) return a->parent < b->parent ? -1 : 1;
    if (a->row != b->row) return a->row < b->row ? -1 : 1;
    if (a->chain != b->chain) return a->chain < b->chain ? -1 : 1;
    if (a->previous != b->previous) return a->previous < b->previous ? -1 : 1;
    return (a->vertex > b->vertex) - (a->vertex < b->vertex);
}

void free_ordering_constraints(ordering_constraints *constraints){
    if (!constraints) return;
    free(constraints->parent);
    free(constraints->relations);
    free(constraints->arcs);
    *constraints = (ordering_constraints){0};
}

ordering_status build_ordering_constraints(const ordering_problem *problem,
                                           ordering_constraints *out){
    const ordering_source *source = &problem->source;
    uint64_t count = (uint64_t)source->goal_count + source->stage_count + problem->item_count;
    if (count >= UINT32_MAX || count > SIZE_MAX / sizeof(clean_member)) return ORDERING_RANGE;
    uint32_t base = source->goal_count + source->stage_count;
    ordering_constraints result = {.problem = problem, .vertex_count = (uint32_t)count};
    ordering_status status = ORDERING_NO_MEMORY;
    clean_member *clean = count ? malloc((size_t)count * sizeof(*clean)) : NULL;
    result.parent = count ? malloc((size_t)count * sizeof(*result.parent)) : NULL;
    if (count && (!clean || !result.parent)) goto cleanup;

    uint32_t clean_count = 0;
    status = ORDERING_INVALID;
    for (uint32_t v = 0; v < result.vertex_count; ++v) {
        const ordering_history *history = NULL;
        uint32_t row = UINT32_MAX, chain = 0;
        if (v < source->goal_count) {
            result.parent[v] = UINT32_MAX;
            if (source->goals) history = &source->goals[v];
        } else if (v < base) {
            uint32_t stage = v - source->goal_count;
            result.parent[v] = source->stage_goal[stage];
            if (source->stages) history = &source->stages[stage];
        } else {
            const ordering_item *item = &problem->items[v - base];
            ordering_scope scope = item->parent;
            result.parent[v] = scope.kind == ORDERING_ROOT ? UINT32_MAX
                : scope.kind == ORDERING_GOAL ? scope.id : source->goal_count + scope.id;
            row = item->row;
            if (item->kind == ORDERING_NODE) {
                if (source->nodes) history = &source->nodes[item->node];
                if (source->node_history_chains) chain = source->node_history_chains[item->node];
            }
        }
        if (history && !history->dirty) {
            if (!history->present) goto cleanup;
            clean[clean_count++] = (clean_member){v, result.parent[v], row, chain, history->previous};
        }
    }
    if (clean_count > 1) qsort(clean, clean_count, sizeof(*clean), compare_clean);
    uint64_t relation_count = problem->relation_count;
    for (uint32_t i = 1; i < clean_count; ++i) {
        if (clean[i].parent != clean[i - 1].parent || clean[i].row != clean[i - 1].row ||
            clean[i].chain != clean[i - 1].chain) continue;
        if (clean[i].previous == clean[i - 1].previous) goto cleanup;
        ++relation_count;
    }
    status = ORDERING_RANGE;
    if (relation_count > UINT32_MAX || relation_count > SIZE_MAX / sizeof(ordering_relation)) goto cleanup;
    result.relation_count = (uint32_t)relation_count;
    result.relations = relation_count ? malloc((size_t)relation_count * sizeof(*result.relations)) : NULL;
    result.arcs = relation_count ? malloc((size_t)relation_count * sizeof(*result.arcs)) : NULL;
    status = ORDERING_NO_MEMORY;
    if (relation_count && (!result.relations || !result.arcs)) goto cleanup;
    if (problem->relation_count) memcpy(result.relations, problem->relations,
                                       (size_t)problem->relation_count * sizeof(*result.relations));
    uint32_t next = problem->relation_count;
    for (uint32_t i = 1; i < clean_count; ++i) {
        if (clean[i].parent != clean[i - 1].parent || clean[i].row != clean[i - 1].row ||
            clean[i].chain != clean[i - 1].chain) continue;
        uint32_t a = clean[i - 1].vertex, b = clean[i].vertex;
        ordering_relation relation;
        if (b < source->goal_count) relation = (ordering_relation){ORDERING_GOALS, 0, a, b};
        else if (b < base) relation = (ordering_relation){ORDERING_STAGES, clean[i].parent,
                                                         a - source->goal_count, b - source->goal_count};
        else relation = (ordering_relation){ORDERING_ROW, clean[i].row, a - base, b - base};
        result.relations[next++] = relation;
    }

    for (uint32_t i = 0; i < result.relation_count; ++i) {
        const ordering_relation *relation = &result.relations[i];
        uint32_t a = relation->before, b = relation->after;
        if (relation->kind == ORDERING_STAGES) { a += source->goal_count; b += source->goal_count; }
        if (relation->kind == ORDERING_ROW) {
            a += base; b += base;
            /* Tree depth is at most three: Goal, Stage, leaf. First equalize
             * depths, then ascend together to a common parent. No reachability
             * table or comparison of every pair of leaves is needed.
             */
            unsigned depth_a = 0, depth_b = 0;
            for (uint32_t v = a; v != UINT32_MAX; v = result.parent[v]) ++depth_a;
            for (uint32_t v = b; v != UINT32_MAX; v = result.parent[v]) ++depth_b;
            while (depth_a > depth_b) { a = result.parent[a]; --depth_a; }
            while (depth_b > depth_a) { b = result.parent[b]; --depth_b; }
            while (result.parent[a] != result.parent[b]) {
                a = result.parent[a]; b = result.parent[b];
            }
        }
        result.arcs[i] = (directed_edge){a, b};
    }
    *out = result;
    result = (ordering_constraints){0};
    status = ORDERING_OK;
cleanup:
    free(clean);
    free_ordering_constraints(&result);
    return status;
}
