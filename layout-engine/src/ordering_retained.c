#include "../headers/ordering_retained.h"
#include <stdlib.h>

typedef struct {
    int64_t row;
    uint32_t parent, stage, chain, rank, id;
} ranked_object;

static int compare_rank(const void *a, const void *b) {
    const ranked_object *x = a, *y = b;
#define CMP(field)                                                                                 \
    if (x->field != y->field) return x->field < y->field ? -1 : 1
    CMP(row);
    CMP(parent);
    CMP(stage);
    CMP(chain);
    CMP(rank);
    CMP(id);
#undef CMP
    return 0;
}

static int pinned(const ordering_history *history, uint32_t count) {
    if (count && !history) return 0;
    for (uint32_t i = 0; i < count; ++i)
        if (!history[i].present || history[i].dirty) return 0;
    return 1;
}

ordering_status retain_horizontal_order(const ordering_source *s, horizontal_order_result *out,
                                        int *fixed) {
    *fixed = 0;
    uint32_t n = s->dag.vertex_count, stages = s->stage_count, goals = s->goal_count;
    if (!pinned(s->nodes, n) || !pinned(s->stages, stages) || !pinned(s->goals, goals))
        return ORDERING_OK;
    uint32_t capacity = n > stages ? n : stages;
    if (goals > capacity) capacity = goals;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)capacity > SIZE_MAX / sizeof(ranked_object) ||
        (uint64_t)n + 1 > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)goals + 1 > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)n > SIZE_MAX / sizeof(int64_t))
        return ORDERING_RANGE;
#endif
    horizontal_order_result r = {.node_count = n, .stage_count = stages, .goal_count = goals};
    ranked_object *objects = capacity ? malloc((size_t)capacity * sizeof(*objects)) : NULL;
    r.goals = goals ? malloc((size_t)goals * sizeof(*r.goals)) : NULL;
    r.stages = stages ? malloc((size_t)stages * sizeof(*r.stages)) : NULL;
    r.nodes = n ? malloc((size_t)n * sizeof(*r.nodes)) : NULL;
    r.row_levels = n ? malloc((size_t)n * sizeof(*r.row_levels)) : NULL;
    r.stage_offsets = calloc((size_t)goals + 1, sizeof(*r.stage_offsets));
    r.row_offsets = calloc((size_t)n + 1, sizeof(*r.row_offsets));
    if ((capacity && !objects) || (goals && !r.goals) || (stages && !r.stages) ||
        (n && (!r.nodes || !r.row_levels)) || !r.stage_offsets || !r.row_offsets) {
        free(objects);
        free_horizontal_order(&r);
        return ORDERING_NO_MEMORY;
    }
    for (uint32_t i = 0; i < goals; ++i)
        objects[i] = (ranked_object){.rank = s->goals[i].previous, .id = i};
    if (goals > 1) qsort(objects, goals, sizeof(*objects), compare_rank);
    for (uint32_t i = 0; i < goals; ++i) r.goals[i] = objects[i].id;

    for (uint32_t i = 0; i < stages; ++i) {
        objects[i] =
            (ranked_object){.parent = s->stage_goal[i], .rank = s->stages[i].previous, .id = i};
        ++r.stage_offsets[s->stage_goal[i] + 1];
    }
    for (uint32_t i = 0; i < goals; ++i) r.stage_offsets[i + 1] += r.stage_offsets[i];
    if (stages > 1) qsort(objects, stages, sizeof(*objects), compare_rank);
    for (uint32_t i = 0; i < stages; ++i) r.stages[i] = objects[i].id;

    for (uint32_t i = 0; i < n; ++i) {
        uint32_t stage = s->node_stage[i], goal = s->stage_goal[stage];
        objects[i] = (ranked_object){.row = s->node_levels[i],
            .parent = s->goals[goal].previous, .stage = s->stages[stage].previous,
            .chain = s->node_history_chains ? s->node_history_chains[i] : 0,
            .rank = s->nodes[i].previous, .id = i};
    }
    if (n > 1) qsort(objects, n, sizeof(*objects), compare_rank);
    for (uint32_t i = 1; s->node_history_chains && i < n; ++i)
        if (objects[i].row == objects[i - 1].row &&
            s->node_stage[objects[i].id] == s->node_stage[objects[i - 1].id] &&
            objects[i].chain != objects[i - 1].chain) {
            free(objects);
            free_horizontal_order(&r);
            return ORDERING_OK;
        }
    for (uint32_t i = 0; i < n; ++i) {
        if (!i || objects[i].row != objects[i - 1].row) {
            r.row_levels[r.row_count] = objects[i].row;
            r.row_offsets[r.row_count++] = i;
        }
        r.nodes[i] = objects[i].id;
    }
    r.row_offsets[r.row_count] = n;
    free(objects);
    *out = r;
    *fixed = 1;
    return ORDERING_OK;
}
