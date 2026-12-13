#include "../headers/passage_graph.h"

#include <stdint.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    int64_t row;
    uint32_t phase;
} event_key;

typedef struct {
    uint32_t left, right;
    uint32_t left_rank, right_rank;
    uint32_t low, high;
    uint32_t cell;
} gap_run;

typedef struct {
    uint32_t from, to, scope;
    uint32_t at, left, right, low, high;
} local_link;

typedef struct {
    uint32_t object, scope;
    uint32_t from, to;
    passage_side side;
    uint32_t low[2], high[2];
    uint32_t at, lo, hi;
} gate_record;

typedef struct {
    uint32_t low, high, ref;
    unsigned char node;
} boundary_run;

typedef struct {
    uint32_t dart;
    passage_side side;
    uint32_t low, high;
    uint32_t interface;
} region_incidence;

static passage_status checked_bytes(uint64_t count, size_t element,
                                    size_t *bytes){
    if (count > SIZE_MAX / element) return PASSAGE_RANGE;
    *bytes = (size_t)count * element;
    return PASSAGE_OK;
}

static passage_status grow_array(void **array, uint32_t *capacity,
                                 uint32_t need, size_t element){
    uint64_t next;
    size_t bytes;
    void *grown;

    if (need <= *capacity) return PASSAGE_OK;
    next = *capacity ? *capacity : 8;
    while (next < need) {
        if (next > UINT32_MAX / 2u) {
            next = UINT32_MAX;
            break;
        }
        next *= 2;
    }
    if (next > UINT32_MAX) return PASSAGE_RANGE;
    if (checked_bytes(next, element, &bytes) != PASSAGE_OK)
        return PASSAGE_RANGE;
    grown = realloc(*array, bytes);
    if (!grown) return PASSAGE_NO_MEMORY;
    *array = grown;
    *capacity = (uint32_t)next;
    return PASSAGE_OK;
}

static passage_status append_bytes(void **array, uint32_t *count,
                                    uint32_t *capacity, const void *value,
                                    size_t element){
    passage_status status;
    if (*count == UINT32_MAX) return PASSAGE_RANGE;
    status = grow_array(array, capacity, *count + 1, element);
    if (status != PASSAGE_OK) return status;
    memcpy((unsigned char *)*array + (size_t)*count * element,
           value, element);
    ++*count;
    return PASSAGE_OK;
}

static uint32_t object_node(uint32_t node){ return node; }

static uint32_t object_stage(uint32_t node_count, uint32_t stage){
    return node_count + stage;
}

static uint32_t object_goal(uint32_t node_count, uint32_t stage_count,
                            uint32_t goal){
    return node_count + stage_count + goal;
}

static uint32_t scope_child_count(const passage_graph *graph, uint32_t scope){
    const passage_object *object = &graph->objects[scope];
    uint32_t count = 0;
    for (uint32_t i = object->child_begin; i < object->child_end; ++i) {
        uint32_t child = graph->children[i];
        if (graph->objects[child].begin != PASSAGE_NONE) ++count;
    }
    return count;
}

static uint32_t active_rank(const passage_graph *graph, uint32_t scope,
                            uint32_t child){
    const passage_object *object = &graph->objects[scope];
    uint32_t rank = 0;
    for (uint32_t i = object->child_begin; i < object->child_end; ++i) {
        uint32_t candidate = graph->children[i];
        if (graph->objects[candidate].begin == PASSAGE_NONE) continue;
        if (candidate == child) return rank;
        ++rank;
    }
    return PASSAGE_NONE;
}

static void gap_range(uint32_t child_count, uint32_t left_rank,
                      uint32_t right_rank, uint32_t *low, uint32_t *high){
    *low = 2 * left_rank;
    *high = right_rank == child_count + 1
        ? 2 * child_count + 1 : 2 * right_rank - 1;
}

static int compare_event_keys(const void *left, const void *right){
    const event_key *a = left;
    const event_key *b = right;
    if (a->row != b->row) return a->row < b->row ? -1 : 1;
    if (a->phase != b->phase) return a->phase < b->phase ? -1 : 1;
    return 0;
}

static int compare_u32(const void *left, const void *right){
    uint32_t a = *(const uint32_t *)left;
    uint32_t b = *(const uint32_t *)right;
    return a < b ? -1 : a > b ? 1 : 0;
}

static int event_key_equal(const event_key *a, const event_key *b){
    return a->row == b->row && a->phase == b->phase;
}

static uint32_t find_event(const event_key *keys, uint32_t count,
                           int64_t row, uint32_t phase){
    event_key needle = {row, phase};
    uint32_t low = 0, high = count;
    while (low < high) {
        uint32_t middle = low + (high - low) / 2;
        int comparison = compare_event_keys(&keys[middle], &needle);
        if (comparison < 0) low = middle + 1;
        else high = middle;
    }
    return low < count && event_key_equal(&keys[low], &needle)
        ? low : PASSAGE_NONE;
}

static passage_status append_cell(passage_graph *graph, uint32_t *capacity,
                                  uint32_t scope, uint32_t left,
                                  uint32_t right, uint32_t begin,
                                  uint32_t end, uint32_t *cell){
    passage_cell value = {
        .scope = scope, .left = left, .right = right,
        .begin = begin, .end = end
    };
    passage_status status = append_bytes((void **)&graph->cells,
        &graph->cell_count, capacity, &value, sizeof(value));
    if (status == PASSAGE_OK) *cell = graph->cell_count - 1;
    return status;
}

static passage_status append_link(local_link **links, uint32_t *count,
                                  uint32_t *capacity, local_link value){
    return append_bytes((void **)links, count, capacity, &value,
                        sizeof(value));
}

static passage_status append_gate(gate_record **gates, uint32_t *count,
                                  uint32_t *capacity, gate_record value){
    return append_bytes((void **)gates, count, capacity, &value,
                        sizeof(value));
}

static passage_status validate_source(const passage_source *source){
    const horizontal_order_result *order;
    if (!source || !source->order) return PASSAGE_INVALID;
    order = source->order;
    if (order->node_count != source->graph.vertex_count &&
        source->graph.vertex_count != 0) return PASSAGE_INVALID;
    if (order->goal_count && (!order->goals || !order->stage_offsets))
        return PASSAGE_INVALID;
    if (order->stage_count && (!order->stages || !source->stage_goal))
        return PASSAGE_INVALID;
    if (order->row_count && (!order->row_levels || !order->row_offsets))
        return PASSAGE_INVALID;
    if (order->node_count && (!order->nodes || !source->node_stage))
        return PASSAGE_INVALID;
    if (order->row_offsets && order->row_offsets[order->row_count] !=
        order->node_count) return PASSAGE_INVALID;
    for (uint32_t row = 0; row < order->row_count; ++row) {
        if (order->row_offsets[row] > order->row_offsets[row + 1] ||
            order->row_offsets[row + 1] > order->node_count)
            return PASSAGE_INVALID;
    }
    for (uint32_t goal = 0; goal < order->goal_count; ++goal) {
        if (order->stage_offsets[goal] > order->stage_offsets[goal + 1] ||
            order->stage_offsets[goal + 1] > order->stage_count)
            return PASSAGE_INVALID;
    }
    for (uint32_t i = 0; i < order->node_count; ++i) {
        if (order->nodes[i] >= order->node_count ||
            source->node_stage[order->nodes[i]] >= order->stage_count)
            return PASSAGE_INVALID;
    }
    for (uint32_t i = 0; i < order->stage_count; ++i) {
        if (order->stages[i] >= order->stage_count ||
            source->stage_goal[order->stages[i]] >= order->goal_count)
            return PASSAGE_INVALID;
    }
    for (uint32_t i = 0; i < order->goal_count; ++i)
        if (order->goals[i] >= order->goal_count) return PASSAGE_INVALID;
    for (uint32_t node = 0; node < order->node_count; ++node) {
        for (uint32_t other = 0; other < node; ++other) {
            if (order->nodes[node] == order->nodes[other])
                return PASSAGE_INVALID;
        }
    }
    return PASSAGE_OK;
}

static passage_status make_objects(passage_graph *graph){
    const horizontal_order_result *order = graph->source.order;
    uint32_t nodes = order->node_count;
    uint32_t stages = order->stage_count;
    uint32_t goals = order->goal_count;
    uint32_t root = graph->root;
    uint32_t child_cursor = 0;

    for (uint32_t node = 0; node < nodes; ++node) {
        passage_object *object = &graph->objects[object_node(node)];
        *object = (passage_object){
            .kind = PASSAGE_NODE, .id = node,
            .parent = object_stage(nodes, graph->source.node_stage[node]),
            .begin = PASSAGE_NONE, .end = PASSAGE_NONE
        };
    }
    for (uint32_t stage = 0; stage < stages; ++stage) {
        passage_object *object = &graph->objects[object_stage(nodes, stage)];
        *object = (passage_object){
            .kind = PASSAGE_STAGE, .id = stage,
            .parent = object_goal(nodes, stages,
                                  graph->source.stage_goal[stage]),
            .begin = PASSAGE_NONE, .end = PASSAGE_NONE
        };
    }
    for (uint32_t goal = 0; goal < goals; ++goal) {
        passage_object *object = &graph->objects[object_goal(nodes, stages,
                                                              goal)];
        *object = (passage_object){
            .kind = PASSAGE_GOAL, .id = goal, .parent = root,
            .begin = PASSAGE_NONE, .end = PASSAGE_NONE
        };
    }
    graph->objects[root] = (passage_object){
        .kind = PASSAGE_ROOT, .id = 0, .parent = PASSAGE_NONE,
        .begin = PASSAGE_NONE, .end = PASSAGE_NONE
    };

    for (uint32_t stage = 0; stage < stages; ++stage) {
        passage_object *object = &graph->objects[object_stage(nodes, stage)];
        object->child_begin = child_cursor;
        for (uint32_t row = 0; row < order->row_count; ++row) {
            for (uint32_t i = order->row_offsets[row];
                 i < order->row_offsets[row + 1]; ++i) {
                uint32_t node = order->nodes[i];
                if (graph->source.node_stage[node] != stage) continue;
                graph->children[child_cursor++] = object_node(node);
            }
        }
        object->child_end = child_cursor;
    }
    for (uint32_t goal = 0; goal < goals; ++goal) {
        passage_object *object = &graph->objects[object_goal(nodes, stages,
                                                              goal)];
        object->child_begin = child_cursor;
        for (uint32_t i = order->stage_offsets[goal];
             i < order->stage_offsets[goal + 1]; ++i) {
            uint32_t stage = order->stages[i];
            graph->children[child_cursor++] = object_stage(nodes, stage);
        }
        object->child_end = child_cursor;
    }
    graph->objects[root].child_begin = child_cursor;
    for (uint32_t i = 0; i < goals; ++i) {
        uint32_t goal = order->goals[i];
        graph->children[child_cursor++] = object_goal(nodes, stages, goal);
    }
    graph->objects[root].child_end = child_cursor;
    return child_cursor == graph->child_count ? PASSAGE_OK : PASSAGE_RANGE;
}

static passage_status make_events(passage_graph *graph){
    const horizontal_order_result *order = graph->source.order;
    uint32_t nonroot = graph->object_count - 1;
    uint32_t key_count = 2;
    event_key *keys = NULL;
    uint32_t key_capacity = 0;
    uint32_t *first = NULL, *last = NULL;
    unsigned char *has = NULL;
    passage_status status;

    if ((uint64_t)nonroot * 2u + 2u > UINT32_MAX) return PASSAGE_RANGE;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)nonroot > SIZE_MAX / sizeof(*first)) return PASSAGE_RANGE;
#endif
    first = malloc((size_t)nonroot * sizeof(*first));
    last = malloc((size_t)nonroot * sizeof(*last));
    has = calloc((size_t)nonroot, sizeof(*has));
    if ((nonroot && (!first || !last || !has))) {
        free(first); free(last); free(has);
        return PASSAGE_NO_MEMORY;
    }
    for (uint32_t i = 0; i < nonroot; ++i) first[i] = UINT32_MAX;
    for (uint32_t row = 0; row < order->row_count; ++row) {
        for (uint32_t i = order->row_offsets[row];
             i < order->row_offsets[row + 1]; ++i) {
            uint32_t node = order->nodes[i];
            uint32_t stage = graph->source.node_stage[node];
            uint32_t goal = graph->source.stage_goal[stage];
            uint32_t objects[3] = {
                object_node(node), object_stage(order->node_count, stage),
                object_goal(order->node_count, order->stage_count, goal)
            };
            for (unsigned j = 0; j < 3; ++j) {
                uint32_t object = objects[j];
                if (!has[object]) {
                    first[object] = row;
                    last[object] = row;
                    has[object] = 1;
                } else {
                    if (row < first[object]) first[object] = row;
                    if (row > last[object]) last[object] = row;
                }
            }
        }
    }
    key_count = 0;
    status = append_bytes((void **)&keys, &key_count, &key_capacity,
                          &(event_key){-1, 0}, sizeof(event_key));
    if (status != PASSAGE_OK) goto cleanup;
    status = append_bytes((void **)&keys, &key_count, &key_capacity,
                          &(event_key){(int64_t)order->row_count, 0},
                          sizeof(event_key));
    if (status != PASSAGE_OK) goto cleanup;
    for (uint32_t object = 0; object < nonroot; ++object) {
        uint32_t phase;
        if (!has[object]) continue;
        phase = object < order->node_count ? 3u
            : object < order->node_count + order->stage_count ? 2u : 1u;
        status = append_bytes((void **)&keys, &key_count, &key_capacity,
            &(event_key){(int64_t)first[object], phase}, sizeof(event_key));
        if (status != PASSAGE_OK) goto cleanup;
        status = append_bytes((void **)&keys, &key_count, &key_capacity,
            &(event_key){(int64_t)last[object], 7u - phase},
            sizeof(event_key));
        if (status != PASSAGE_OK) goto cleanup;
    }
    qsort(keys, key_count, sizeof(*keys), compare_event_keys);
    {
        uint32_t unique = 0;
        for (uint32_t i = 0; i < key_count; ++i) {
            if (unique == 0 || !event_key_equal(&keys[i], &keys[unique - 1]))
                keys[unique++] = keys[i];
        }
        key_count = unique;
    }
    {
        size_t event_bytes;
        if (checked_bytes(key_count, sizeof(*graph->events), &event_bytes) != PASSAGE_OK) {
            status = PASSAGE_RANGE;
            goto cleanup;
        }
        graph->events = calloc(1, event_bytes);
    }
    if (!graph->events) { status = PASSAGE_NO_MEMORY; goto cleanup; }
    graph->event_count = key_count;
    for (uint32_t i = 0; i < key_count; ++i) {
        graph->events[i] = (passage_event){keys[i].row, keys[i].phase};
    }
    for (uint32_t object = 0; object < nonroot; ++object) {
        uint32_t phase;
        if (!has[object]) continue;
        phase = object < order->node_count ? 3u
            : object < order->node_count + order->stage_count ? 2u : 1u;
        graph->objects[object].begin = find_event(keys, key_count,
                                                  (int64_t)first[object], phase);
        graph->objects[object].end = find_event(keys, key_count,
                                                (int64_t)last[object],
                                                7u - phase);
    }
    graph->objects[graph->root].begin = find_event(keys, key_count, -1, 0);
    graph->objects[graph->root].end = find_event(keys, key_count,
                                                  (int64_t)order->row_count, 0);
    if (graph->objects[graph->root].begin == PASSAGE_NONE ||
        graph->objects[graph->root].end == PASSAGE_NONE) {
        status = PASSAGE_RANGE;
        goto cleanup;
    }
    status = PASSAGE_OK;
cleanup:
    free(keys); free(first); free(last); free(has);
    if (status != PASSAGE_OK) {
        free(graph->events); graph->events = NULL; graph->event_count = 0;
    }
    return status;
}

static int same_gap(const gap_run *a, const gap_run *b){
    return a->left == b->left && a->right == b->right;
}

static passage_status build_scope(passage_graph *graph, uint32_t scope,
                                  local_link **links, uint32_t *link_count,
                                  uint32_t *link_capacity,
                                  uint32_t *cell_capacity){
    passage_object *scope_object = &graph->objects[scope];
    uint32_t active_count = scope_child_count(graph, scope);
    uint32_t *children = NULL, child_cursor = 0;
    uint64_t event_count64 = 2u + 2u * (uint64_t)active_count;
    uint32_t event_count;
    uint32_t *scope_events = NULL;
    uint32_t scope_event_count = 0;
    gap_run *previous = NULL, *current = NULL;
    uint32_t previous_count = 0;
    passage_status status = PASSAGE_OK;

    scope_object->cell_begin = graph->cell_count;
    scope_object->cell_end = graph->cell_count;
    if (scope_object->begin == PASSAGE_NONE) return PASSAGE_OK;
    if (event_count64 > UINT32_MAX) return PASSAGE_RANGE;
    if (active_count > (UINT32_MAX - 1u) / 2u) return PASSAGE_RANGE;
    event_count = (uint32_t)event_count64;
    if (event_count < 2)
        return PASSAGE_RANGE;
    {
        size_t child_bytes, event_bytes, gap_bytes;
        if (checked_bytes(active_count, sizeof(*children), &child_bytes) != PASSAGE_OK ||
            checked_bytes(event_count, sizeof(*scope_events), &event_bytes) != PASSAGE_OK ||
            checked_bytes((uint64_t)active_count + 1, sizeof(*previous),
                          &gap_bytes) != PASSAGE_OK) {
            status = PASSAGE_RANGE;
            goto cleanup;
        }
        children = active_count ? malloc(child_bytes) : NULL;
        scope_events = malloc(event_bytes);
        previous = malloc(gap_bytes);
        current = malloc(gap_bytes);
    }
    if ((active_count && !children) || !scope_events || !previous || !current) {
        status = PASSAGE_NO_MEMORY;
        goto cleanup;
    }
    for (uint32_t i = scope_object->child_begin;
         i < scope_object->child_end; ++i) {
        uint32_t child = graph->children[i];
        if (graph->objects[child].begin != PASSAGE_NONE)
            children[child_cursor++] = child;
    }
    scope_events[scope_event_count++] = scope_object->begin;
    scope_events[scope_event_count++] = scope_object->end;
    for (uint32_t i = 0; i < active_count; ++i) {
        scope_events[scope_event_count++] = graph->objects[children[i]].begin;
        scope_events[scope_event_count++] = graph->objects[children[i]].end;
    }
    qsort(scope_events, scope_event_count, sizeof(*scope_events), compare_u32);
    {
        uint32_t unique = 0;
        for (uint32_t i = 0; i < scope_event_count; ++i) {
            if (unique == 0 || scope_events[i] != scope_events[unique - 1])
                scope_events[unique++] = scope_events[i];
        }
        scope_event_count = unique;
    }
    for (uint32_t band = 0; band + 1 < scope_event_count; ++band) {
        uint32_t low_event = scope_events[band];
        uint32_t high_event = scope_events[band + 1];
        uint32_t current_count = 0;
        /* Rebuild the gap sequence from the active obstacle sequence. */
        {
            uint32_t gap_count = 0;
            uint32_t previous_active = PASSAGE_NONE;
            uint32_t previous_active_rank = 0;
            for (uint32_t i = 0; i < active_count; ++i) {
                const passage_object *child = &graph->objects[children[i]];
                if (child->begin > low_event || high_event > child->end)
                    continue;
                current[gap_count].left = previous_active;
                current[gap_count].right = children[i];
                current[gap_count].left_rank = previous_active == PASSAGE_NONE
                    ? 0 : previous_active_rank;
                current[gap_count].right_rank = i + 1;
                ++gap_count;
                previous_active = children[i];
                previous_active_rank = i + 1;
            }
            current[gap_count].left = previous_active;
            current[gap_count].right = PASSAGE_NONE;
            current[gap_count].left_rank = previous_active == PASSAGE_NONE
                ? 0 : previous_active_rank;
            current[gap_count].right_rank = active_count + 1;
            ++gap_count;
            current_count = gap_count;
        }
        for (uint32_t i = 0; i < current_count; ++i) {
            gap_range(active_count, current[i].left_rank,
                      current[i].right_rank, &current[i].low,
                      &current[i].high);
            current[i].cell = PASSAGE_NONE;
        }
        /* Existing pairs are a common subsequence of the two ordered gap runs. */
        {
            uint32_t previous_index = 0;
            for (uint32_t i = 0; i < current_count; ++i) {
                while (previous_index < previous_count &&
                       previous[previous_index].left_rank <
                       current[i].left_rank)
                    ++previous_index;
                if (previous_index < previous_count &&
                    same_gap(&previous[previous_index], &current[i]))
                    current[i].cell = previous[previous_index].cell;
                if (current[i].cell == PASSAGE_NONE) {
                    status = append_cell(graph, cell_capacity,
                        scope, current[i].left, current[i].right, low_event,
                        high_event, &current[i].cell);
                    if (status != PASSAGE_OK) goto cleanup;
                } else {
                    graph->cells[current[i].cell].end = high_event;
                }
            }
        }
        /* Merge the two sorted symbolic interval lists. */
        {
            uint32_t i = 0, j = 0;
            while (i < previous_count && j < current_count) {
                uint32_t overlap_low = previous[i].low > current[j].low
                    ? previous[i].low : current[j].low;
                uint32_t overlap_high = previous[i].high < current[j].high
                    ? previous[i].high : current[j].high;
                if (overlap_low < overlap_high &&
                    previous[i].cell != current[j].cell) {
                    const gap_run *old = &previous[i];
                    const gap_run *next = &current[j];
                    uint32_t left = old->left_rank >= next->left_rank
                        ? old->left : next->left;
                    uint32_t right = old->right_rank <= next->right_rank
                        ? old->right : next->right;
                    uint32_t left_rank = old->left_rank >= next->left_rank
                        ? old->left_rank : next->left_rank;
                    uint32_t right_rank = old->right_rank <= next->right_rank
                        ? old->right_rank : next->right_rank;
                    local_link link = {
                        .from = old->cell, .to = next->cell,
                        .scope = scope, .at = low_event,
                        .left = left, .right = right
                    };
                    gap_range(active_count, left_rank, right_rank,
                              &link.low, &link.high);
                    status = append_link(links, link_count, link_capacity,
                                         link);
                    if (status != PASSAGE_OK) goto cleanup;
                }
                {
                    uint32_t old_high = previous[i].high;
                    uint32_t new_high = current[j].high;
                    if (old_high <= new_high) ++i;
                    if (new_high <= old_high) ++j;
                }
            }
        }
        {
            gap_run *swap = previous;
            previous = current;
            current = swap;
            previous_count = current_count;
        }
    }
    scope_object->cell_end = graph->cell_count;
cleanup:
    free(children); free(scope_events); free(previous); free(current);
    return status;
}

static passage_side opposite_side(passage_side side){
    switch (side) {
        case PASSAGE_BOTTOM: return PASSAGE_TOP;
        case PASSAGE_RIGHT: return PASSAGE_LEFT;
        case PASSAGE_TOP: return PASSAGE_BOTTOM;
        case PASSAGE_LEFT: return PASSAGE_RIGHT;
    }
    return PASSAGE_BOTTOM;
}

static int horizontal_side(passage_side side){
    return side == PASSAGE_BOTTOM || side == PASSAGE_TOP;
}

static passage_status append_boundary_run(boundary_run **runs,
                                           uint32_t *count, uint32_t *capacity,
                                           boundary_run value){
    return append_bytes((void **)runs, count, capacity, &value,
                        sizeof(value));
}

static passage_status make_boundary_runs(const passage_graph *graph,
    uint32_t object_id, passage_side side, int interior,
    boundary_run **out_runs, uint32_t *out_count){
    const passage_object *object = &graph->objects[object_id];
    const passage_object *scope_object;
    const passage_cell *cells;
    uint32_t cell_count;
    uint32_t capacity = 0;
    boundary_run *runs = NULL;
    passage_status status = PASSAGE_OK;

    *out_runs = NULL; *out_count = 0;
    if (object->begin == PASSAGE_NONE) return PASSAGE_OK;
    if (interior && object->kind == PASSAGE_NODE) {
        boundary_run run = {
            .low = horizontal_side(side) ? 0 : object->begin,
            .high = horizontal_side(side) ? 1 : object->end,
            .ref = object_id, .node = 1
        };
        status = append_boundary_run(&runs, out_count, &capacity, run);
        *out_runs = runs;
        return status;
    }
    scope_object = &graph->objects[interior ? object_id : object->parent];
    cells = graph->cells + scope_object->cell_begin;
    cell_count = scope_object->cell_end - scope_object->cell_begin;
    if (horizontal_side(side)) {
        uint32_t at = side == PASSAGE_BOTTOM ? object->begin : object->end;
        uint32_t child_rank = PASSAGE_NONE;
        uint32_t scope_id = interior ? object_id : object->parent;
        uint32_t active_children = scope_child_count(graph, scope_id);
        if (!interior) {
            child_rank = active_rank(graph, object->parent, object_id);
            if (child_rank == PASSAGE_NONE) { status = PASSAGE_INVALID; goto done; }
        }
        for (uint32_t i = 0; i < cell_count; ++i) {
            const passage_cell *cell = &cells[i];
            int event_overlap = interior
                ? (side == PASSAGE_BOTTOM ? cell->begin == at
                                           : cell->end == at)
                : (side == PASSAGE_BOTTOM
                    ? cell->begin < at && at <= cell->end
                    : cell->begin <= at && at < cell->end);
            int face_overlap = 1;
            if (!interior) {
                uint32_t low, high;
                uint32_t rank_left = cell->left == PASSAGE_NONE ? 0
                    : active_rank(graph, object->parent, cell->left) + 1;
                uint32_t rank_right = cell->right == PASSAGE_NONE
                    ? active_children + 1
                    : active_rank(graph, object->parent, cell->right) + 1;
                gap_range(active_children, rank_left, rank_right, &low, &high);
                face_overlap = low < 2 * child_rank + 1 &&
                               2 * child_rank + 2 < high;
            }
            if (!event_overlap || !face_overlap) continue;
            status = append_boundary_run(&runs, out_count, &capacity,
                (boundary_run){0, 1, scope_object->cell_begin + i, 0});
            if (status != PASSAGE_OK) goto done;
        }
    } else {
        for (uint32_t i = 0; i < cell_count; ++i) {
            const passage_cell *cell = &cells[i];
            int match;
            if (interior) {
                match = side == PASSAGE_LEFT
                    ? cell->left == PASSAGE_NONE
                    : cell->right == PASSAGE_NONE;
            } else {
                match = side == PASSAGE_LEFT
                    ? cell->right == object_id
                    : cell->left == object_id;
            }
            if (!match) continue;
            status = append_boundary_run(&runs, out_count, &capacity,
                (boundary_run){cell->begin, cell->end,
                    scope_object->cell_begin + i, 0});
            if (status != PASSAGE_OK) goto done;
        }
        for (uint32_t i = 1; i < *out_count; ++i) {
            boundary_run value = runs[i];
            uint32_t j = i;
            while (j > 0 &&
                   (runs[j - 1].low > value.low ||
                    (runs[j - 1].low == value.low &&
                     (runs[j - 1].high > value.high ||
                      (runs[j - 1].high == value.high &&
                       runs[j - 1].ref > value.ref))))) {
                runs[j] = runs[j - 1];
                --j;
            }
            runs[j] = value;
        }
    }
done:
    *out_runs = runs;
    return status;
}

static passage_status build_gates(passage_graph *graph, gate_record **gates,
                                  uint32_t *gate_count,
                                  uint32_t *gate_capacity){
    const passage_side sides[] = {
        PASSAGE_LEFT, PASSAGE_RIGHT, PASSAGE_BOTTOM, PASSAGE_TOP
    };
    passage_status status = PASSAGE_OK;
    for (uint32_t object = 0; object < graph->object_count - 1; ++object) {
        const passage_object *child = &graph->objects[object];
        if (child->begin == PASSAGE_NONE) continue;
        for (uint32_t side_index = 0; side_index < 4; ++side_index) {
            passage_side side = sides[side_index];
            boundary_run *in_runs = NULL, *out_runs = NULL;
            uint32_t in_count = 0, out_count = 0;
            status = make_boundary_runs(graph, object, side, 1,
                                        &in_runs, &in_count);
            if (status != PASSAGE_OK) { free(in_runs); goto cleanup; }
            status = make_boundary_runs(graph, object, side, 0,
                                        &out_runs, &out_count);
            if (status != PASSAGE_OK) { free(in_runs); free(out_runs); goto cleanup; }
            uint32_t i = 0, j = 0;
            while (i < in_count && j < out_count) {
                uint32_t low = in_runs[i].low > out_runs[j].low
                    ? in_runs[i].low : out_runs[j].low;
                uint32_t high = in_runs[i].high < out_runs[j].high
                    ? in_runs[i].high : out_runs[j].high;
                if (low < high) {
                    gate_record gate = {
                        .object = object, .scope = child->parent,
                        .from = in_runs[i].ref, .to = out_runs[j].ref,
                        .side = side, .at = PASSAGE_NONE,
                        .lo = PASSAGE_NONE, .hi = PASSAGE_NONE
                    };
                    if (in_runs[i].node) {
                        gate.from = in_runs[i].ref;
                    } else {
                        gate.from = graph->source.order->node_count + in_runs[i].ref;
                    }
                    gate.to = graph->source.order->node_count + out_runs[j].ref;
                    if (horizontal_side(side)) {
                        uint32_t inner_low = 0, inner_high = 1;
                        uint32_t outer_rank = active_rank(graph, child->parent,
                                                          object);
                        if (child->kind != PASSAGE_NODE) {
                            uint32_t width = scope_child_count(graph, object);
                            inner_high = 2 * width + 1;
                        }
                        if (outer_rank == PASSAGE_NONE) {
                            status = PASSAGE_INVALID; break;
                        }
                        gate.low[0] = inner_low;
                        gate.high[0] = inner_high;
                        gate.low[1] = 2 * outer_rank + 1;
                        gate.high[1] = 2 * outer_rank + 2;
                        gate.at = side == PASSAGE_BOTTOM
                            ? child->begin : child->end;
                    } else {
                        gate.low[0] = gate.low[1] = low;
                        gate.high[0] = gate.high[1] = high;
                        gate.lo = low; gate.hi = high;
                    }
                    status = append_gate(gates, gate_count, gate_capacity, gate);
                    if (status != PASSAGE_OK) break;
                }
                {
                    uint32_t in_high = in_runs[i].high;
                    uint32_t out_high = out_runs[j].high;
                    if (in_high <= out_high) ++i;
                    if (out_high <= in_high) ++j;
                }
            }
            free(in_runs); free(out_runs);
            if (status != PASSAGE_OK) goto cleanup;
        }
    }
cleanup:
    return status;
}

static passage_status make_interfaces(passage_graph *graph,
                                      const local_link *links,
                                      uint32_t link_count,
                                      const gate_record *gates,
                                      uint32_t gate_count){
    uint64_t total = (uint64_t)link_count + gate_count;
    size_t interface_bytes;
    if (total > UINT32_MAX) return PASSAGE_RANGE;
    if (checked_bytes(total, sizeof(*graph->interfaces), &interface_bytes) != PASSAGE_OK)
        return PASSAGE_RANGE;
    if (total) {
        graph->interfaces = calloc(1, interface_bytes);
        if (!graph->interfaces) return PASSAGE_NO_MEMORY;
    }
    graph->interface_count = (uint32_t)total;
    for (uint32_t i = 0; i < link_count; ++i) {
        const local_link *link = &links[i];
        passage_interface *interface = &graph->interfaces[i];
        uint32_t node_count = graph->source.order->node_count;
        *interface = (passage_interface){
            .from = node_count + link->from,
            .to = node_count + link->to,
            .object = PASSAGE_NONE, .scope = link->scope,
            .side = {PASSAGE_TOP, PASSAGE_BOTTOM},
            .low = {link->low, link->low},
            .high = {link->high, link->high},
            .at = link->at, .left = link->left, .right = link->right,
            .lo = PASSAGE_NONE, .hi = PASSAGE_NONE
        };
    }
    for (uint32_t i = 0; i < gate_count; ++i) {
        const gate_record *gate = &gates[i];
        passage_interface *interface = &graph->interfaces[link_count + i];
        passage_side other = opposite_side(gate->side);
        *interface = (passage_interface){
            .from = gate->from, .to = gate->to,
            .object = gate->object, .scope = gate->scope,
            .side = {gate->side, other},
            .low = {gate->low[0], gate->low[1]},
            .high = {gate->high[0], gate->high[1]},
            .at = gate->at, .left = PASSAGE_NONE, .right = PASSAGE_NONE,
            .lo = gate->lo, .hi = gate->hi
        };
    }
    return PASSAGE_OK;
}

static int compare_incidence(const region_incidence *a,
                             const region_incidence *b){
    if (a->side != b->side) return a->side < b->side ? -1 : 1;
    if (a->side == PASSAGE_BOTTOM || a->side == PASSAGE_RIGHT) {
        if (a->low != b->low) return a->low < b->low ? -1 : 1;
    } else if (a->high != b->high) {
        return a->high > b->high ? -1 : 1;
    }
    return 0;
}

static passage_status make_embedding(passage_graph *graph){
    uint64_t region_count64 = (uint64_t)graph->source.order->node_count +
                               graph->cell_count;
    uint64_t dart_count64 = (uint64_t)graph->interface_count * 2u;
    region_incidence *incidences = NULL;
    uint32_t *counts = NULL, *cursor = NULL;
    size_t incidence_bytes, dart_bytes;
    size_t offset_bytes, region_bytes;
    passage_status status = PASSAGE_OK;
    if (region_count64 > UINT32_MAX || dart_count64 > UINT32_MAX)
        return PASSAGE_RANGE;
    graph->region_count = (uint32_t)region_count64;
    if (checked_bytes((uint64_t)graph->region_count + 1,
                      sizeof(*graph->region_offsets), &offset_bytes) != PASSAGE_OK ||
        checked_bytes(graph->region_count, sizeof(*counts), &region_bytes) != PASSAGE_OK)
        return PASSAGE_RANGE;
    graph->region_offsets = calloc(1, offset_bytes);
    counts = graph->region_count ? calloc(1, region_bytes) : NULL;
    cursor = graph->region_count ? malloc(region_bytes) : NULL;
    if (checked_bytes(dart_count64, sizeof(*incidences), &incidence_bytes) != PASSAGE_OK) {
        status = PASSAGE_RANGE;
        goto cleanup;
    }
    if (checked_bytes(dart_count64, sizeof(*graph->region_darts), &dart_bytes) != PASSAGE_OK) {
        status = PASSAGE_RANGE;
        goto cleanup;
    }
    incidences = dart_count64 ? malloc(incidence_bytes) : NULL;
    if (!graph->region_offsets || (graph->region_count && (!counts || !cursor)) ||
        (dart_count64 && !incidences)) { status = PASSAGE_NO_MEMORY; goto cleanup; }
    for (uint32_t i = 0; i < graph->interface_count; ++i) {
        const passage_interface *interface = &graph->interfaces[i];
        if (interface->from >= graph->region_count ||
            interface->to >= graph->region_count) {
            status = PASSAGE_RANGE; goto cleanup;
        }
        ++counts[interface->from]; ++counts[interface->to];
    }
    for (uint32_t region = 0; region < graph->region_count; ++region) {
        if (graph->region_offsets[region] > UINT32_MAX - counts[region]) {
            status = PASSAGE_RANGE; goto cleanup;
        }
        graph->region_offsets[region + 1] =
            graph->region_offsets[region] + counts[region];
        cursor[region] = graph->region_offsets[region];
    }
    if (dart_count64) {
        graph->region_darts = malloc(dart_bytes);
        if (!graph->region_darts) { status = PASSAGE_NO_MEMORY; goto cleanup; }
    }
    for (uint32_t i = 0; i < graph->interface_count; ++i) {
        const passage_interface *interface = &graph->interfaces[i];
        incidences[cursor[interface->from]++] = (region_incidence){
            .dart = 2 * i, .side = interface->side[0],
            .low = interface->low[0], .high = interface->high[0],
            .interface = i
        };
        incidences[cursor[interface->to]++] = (region_incidence){
            .dart = 2 * i + 1, .side = interface->side[1],
            .low = interface->low[1], .high = interface->high[1],
            .interface = i
        };
    }
    for (uint32_t region = 0; region < graph->region_count; ++region) {
        uint32_t begin = graph->region_offsets[region];
        uint32_t end = graph->region_offsets[region + 1];
        for (uint32_t i = begin + 1; i < end; ++i) {
            region_incidence value = incidences[i];
            uint32_t j = i;
            while (j > begin && compare_incidence(&value, &incidences[j - 1]) < 0) {
                incidences[j] = incidences[j - 1];
                --j;
            }
            incidences[j] = value;
        }
        for (uint32_t i = begin; i < end; ++i)
            graph->region_darts[i] = incidences[i].dart;
    }
cleanup:
    free(incidences); free(counts); free(cursor);
    if (status != PASSAGE_OK) {
        free(graph->region_offsets); graph->region_offsets = NULL;
        free(graph->region_darts); graph->region_darts = NULL;
        graph->region_count = 0;
    }
    return status;
}

void free_passage_graph(passage_graph *graph){
    if (!graph) return;
    free(graph->objects);
    free(graph->events);
    free(graph->children);
    free(graph->node_rows);
    free(graph->cells);
    free(graph->interfaces);
    free(graph->region_offsets);
    free(graph->region_darts);
    *graph = (passage_graph){0};
}

passage_status build_passage_graph(const passage_source *source,
                                   passage_graph *out){
    const horizontal_order_result *order;
    passage_graph result = {0};
    local_link *links = NULL;
    gate_record *gates = NULL;
    uint32_t link_count = 0, link_capacity = 0;
    uint32_t gate_count = 0, gate_capacity = 0;
    uint32_t cell_capacity = 0;
    uint64_t object_count64, child_count64;
    size_t bytes;
    passage_status status;

    if (!out) return PASSAGE_INVALID;
    status = validate_source(source);
    if (status != PASSAGE_OK) return status;
    order = source->order;
    object_count64 = (uint64_t)order->node_count + order->stage_count +
                     order->goal_count + 1u;
    child_count64 = (uint64_t)order->node_count + order->stage_count +
                    order->goal_count;
    if (object_count64 > UINT32_MAX || child_count64 > UINT32_MAX)
        return PASSAGE_RANGE;
    if (checked_bytes(object_count64, sizeof(*result.objects), &bytes) != PASSAGE_OK)
        return PASSAGE_RANGE;
    result.source = *source;
    result.object_count = (uint32_t)object_count64;
    result.root = result.object_count - 1;
    result.child_count = (uint32_t)child_count64;
    {
        size_t child_bytes, row_bytes;
        if (checked_bytes(child_count64, sizeof(*result.children), &child_bytes) != PASSAGE_OK ||
            checked_bytes(order->node_count, sizeof(*result.node_rows), &row_bytes) != PASSAGE_OK) {
            status = PASSAGE_RANGE;
            goto cleanup;
        }
        result.objects = calloc(1, bytes);
        result.children = child_count64 ? malloc(child_bytes) : NULL;
        result.node_rows = order->node_count ? malloc(row_bytes) : NULL;
    }
    if (!result.objects || (child_count64 && !result.children) ||
        (order->node_count && !result.node_rows)) {
        status = PASSAGE_NO_MEMORY; goto cleanup;
    }
    for (uint32_t node = 0; node < order->node_count; ++node)
        result.node_rows[node] = PASSAGE_NONE;
    for (uint32_t row = 0; row < order->row_count; ++row) {
        for (uint32_t i = order->row_offsets[row];
             i < order->row_offsets[row + 1]; ++i)
            result.node_rows[order->nodes[i]] = row;
    }
    for (uint32_t node = 0; node < order->node_count; ++node)
        if (result.node_rows[node] == PASSAGE_NONE) {
            status = PASSAGE_INVALID; goto cleanup;
        }
    status = make_objects(&result);
    if (status != PASSAGE_OK) goto cleanup;
    status = make_events(&result);
    if (status != PASSAGE_OK) goto cleanup;
    for (uint32_t object = order->node_count;
         object < result.object_count; ++object) {
        status = build_scope(&result, object, &links, &link_count,
                             &link_capacity, &cell_capacity);
        if (status != PASSAGE_OK) goto cleanup;
    }
    status = build_gates(&result, &gates, &gate_count, &gate_capacity);
    if (status != PASSAGE_OK) goto cleanup;
    status = make_interfaces(&result, links, link_count, gates, gate_count);
    if (status != PASSAGE_OK) goto cleanup;
    status = make_embedding(&result);
    if (status != PASSAGE_OK) goto cleanup;
    free(links); free(gates);
    *out = result;
    return PASSAGE_OK;
cleanup:
    free(links); free(gates);
    free_passage_graph(&result);
    return status;
}
