#include "../headers/ordering_feasibility.h"

#include <stdlib.h>
#include <string.h>

typedef struct {
    ordering_history history;
    uint32_t kind, id, parent, row, chain;
    int independent_chains;
} initial_preference;

static int preferred(uint32_t a, uint32_t b, const initial_preference *preferences){
    const initial_preference *x = &preferences[a], *y = &preferences[b];
    if (!!x->history.present != !!y->history.present) return !!x->history.present;
    /* Chain tags describe independent comparison frames. Use deterministic
     * frame/ID preferences to choose an initial interleaving, then old ranks
     * only inside one frame. This is a seed choice, never a hard relation. */
    if (x->independent_chains) {
        if (x->kind != y->kind) return x->kind < y->kind;
        if (x->parent != y->parent) return x->parent < y->parent;
        if (x->row != y->row) return x->row < y->row;
        if (x->chain != y->chain) return x->chain < y->chain;
    }
    if (x->history.present && x->history.previous != y->history.previous)
        return x->history.previous < y->history.previous;
    if (x->kind != y->kind) return x->kind < y->kind;
    return x->id < y->id;
}

static void push_ready(uint32_t *heap, uint32_t *count, uint32_t vertex,
                       const initial_preference *preferences){
    uint32_t i = (*count)++;
    while (i) {
        uint32_t parent = (i - 1) / 2;
        if (!preferred(vertex, heap[parent], preferences)) break;
        heap[i] = heap[parent];
        i = parent;
    }
    heap[i] = vertex;
}

static uint32_t pop_ready(uint32_t *heap, uint32_t *count,
                          const initial_preference *preferences){
    uint32_t result = heap[0], last = heap[--*count], i = 0;
    while (i < *count / 2) {
        uint32_t child = 2 * i + 1;
        if (child + 1 < *count && preferred(heap[child + 1], heap[child], preferences)) ++child;
        if (!preferred(heap[child], last, preferences)) break;
        heap[i] = heap[child];
        i = child;
    }
    /* An odd heap size has a final parent with two children; an even size
     * has one with just the left child. The condition above includes both.
     */
    if (*count) heap[i] = last;
    return result;
}

ordering_status initial_ordering_vertices(const ordering_constraints *constraints, uint32_t *order){
    uint32_t count = constraints->vertex_count;
    if (!count) return ORDERING_OK;
#if SIZE_MAX <= UINT32_MAX
    if (count > SIZE_MAX / sizeof(initial_preference)) return ORDERING_RANGE;
#endif
    const ordering_problem *problem = constraints->problem;
    uint32_t base = problem->source.goal_count + problem->source.stage_count;
    ordering_status status = ORDERING_NO_MEMORY;
    initial_preference *preferences = calloc(count, sizeof(*preferences));
    uint32_t *offsets = calloc((size_t)count + 1, sizeof(*offsets));
    uint32_t *targets = constraints->relation_count ? malloc((size_t)constraints->relation_count * sizeof(*targets)) : NULL;
    uint32_t *indegree = calloc(count, sizeof(*indegree));
    uint32_t *next = malloc((size_t)count * sizeof(*next));
    uint32_t *heap = malloc((size_t)count * sizeof(*heap));
    if (!preferences || !offsets || (constraints->relation_count && !targets) || !indegree || !next || !heap) goto cleanup;
    for (uint32_t v = 0; v < count; ++v) {
        const ordering_history *history = NULL;
        preferences[v].independent_chains = problem->source.node_history_chains != NULL;
        if (v < problem->source.goal_count) {
            preferences[v].kind = 0; preferences[v].id = v;
            if (problem->source.goals) history = &problem->source.goals[v];
        } else if (v < base) {
            uint32_t stage = v - problem->source.goal_count;
            preferences[v].kind = 1; preferences[v].id = stage;
            preferences[v].parent = problem->source.stage_goal[stage];
            if (problem->source.stages) history = &problem->source.stages[stage];
        } else {
            const ordering_item *item = &problem->items[v - base];
            preferences[v].kind = item->kind == ORDERING_NODE ? 2 : 3;
            preferences[v].id = item->kind == ORDERING_NODE ? item->node : v - base;
            preferences[v].parent = constraints->parent[v];
            preferences[v].row = item->row;
            if (item->kind == ORDERING_NODE && problem->source.node_history_chains)
                preferences[v].chain = problem->source.node_history_chains[item->node];
            if (item->kind == ORDERING_NODE && problem->source.nodes) history = &problem->source.nodes[item->node];
        }
        if (history) preferences[v].history = *history;
    }
    for (uint32_t e = 0; e < constraints->relation_count; ++e) {
        ++offsets[constraints->arcs[e].source + 1];
        ++indegree[constraints->arcs[e].target];
    }
    uint32_t ready = 0;
    for (uint32_t v = 0; v < count; ++v) {
        offsets[v + 1] += offsets[v];
        next[v] = offsets[v];
        if (!indegree[v]) push_ready(heap, &ready, v, preferences);
    }
    for (uint32_t e = 0; e < constraints->relation_count; ++e)
        targets[next[constraints->arcs[e].source]++] = constraints->arcs[e].target;
    uint32_t emitted = 0;
    while (ready) {
        uint32_t v = pop_ready(heap, &ready, preferences);
        order[emitted++] = v;
        for (uint32_t e = offsets[v]; e < offsets[v + 1]; ++e) {
            uint32_t target = targets[e];
            if (!--indegree[target]) push_ready(heap, &ready, target, preferences);
        }
    }
    status = emitted == count ? ORDERING_OK : ORDERING_INFEASIBLE;
cleanup:
    free(preferences); free(offsets); free(targets);
    free(indegree); free(next); free(heap);
    return status;
}

/* Project one ordered containment tree into all rows. Every leaf is visited
 * once and appended to its row. Recursion depth is fixed by Goal/Stage/leaf.
 */
static void emit_children(const ordering_problem *problem, uint32_t parent,
                          const uint32_t *offsets, const uint32_t *children,
                          uint32_t *row_next, ordering_state *state){
    uint32_t base = problem->source.goal_count + problem->source.stage_count;
    for (uint32_t i = offsets[parent]; i < offsets[parent + 1]; ++i) {
        uint32_t child = children[i];
        if (child < base) emit_children(problem, child, offsets, children, row_next, state);
        else {
            uint32_t item = child - base;
            state->items[row_next[problem->items[item].row]++] = item;
        }
    }
}

ordering_status initial_ordering_state(const ordering_constraints *constraints,
                                       ordering_state *out){
    const ordering_problem *problem = constraints->problem;
    uint32_t count = constraints->vertex_count;
    uint32_t root = problem->source.goal_count + problem->source.stage_count;
    if ((uint64_t)root + 2 > SIZE_MAX / sizeof(uint32_t)) return ORDERING_RANGE;
    ordering_status status = ORDERING_NO_MEMORY;
    uint32_t *order = count ? malloc((size_t)count * sizeof(*order)) : NULL;
    uint32_t *children = count ? malloc((size_t)count * sizeof(*children)) : NULL;
    uint32_t *offsets = calloc((size_t)root + 2, sizeof(*offsets));
    /* Reused as child cursors, then Stage cursors, then row cursors. */
    uint32_t *next = malloc(((size_t)count + 1) * sizeof(*next));
    ordering_state result = {.problem = problem};
    if ((count && (!order || !children)) || !offsets || !next) goto cleanup;
    status = initial_ordering_vertices(constraints, order);
    if (status != ORDERING_OK) goto cleanup;
    status = ORDERING_NO_MEMORY;
    result.goals = problem->source.goal_count ? malloc((size_t)problem->source.goal_count * sizeof(*result.goals)) : NULL;
    result.stages = problem->source.stage_count ? malloc((size_t)problem->source.stage_count * sizeof(*result.stages)) : NULL;
    result.items = problem->item_count ? malloc((size_t)problem->item_count * sizeof(*result.items)) : NULL;
    if ((problem->source.goal_count && !result.goals) || (problem->source.stage_count && !result.stages) ||
        (problem->item_count && !result.items)) goto cleanup;
    for (uint32_t v = 0; v < count; ++v) {
        uint32_t parent = constraints->parent[v] == UINT32_MAX ? root : constraints->parent[v];
        ++offsets[parent + 1];
    }
    for (uint32_t p = 0; p <= root; ++p) {
        offsets[p + 1] += offsets[p]; next[p] = offsets[p];
    }
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t v = order[i];
        uint32_t parent = constraints->parent[v] == UINT32_MAX ? root : constraints->parent[v];
        children[next[parent]++] = v;
    }
    if (problem->source.goal_count) memcpy(next, problem->stage_offsets,
                                           (size_t)problem->source.goal_count * sizeof(*next));
    uint32_t goal = 0;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t v = order[i];
        if (v < problem->source.goal_count) result.goals[goal++] = v;
        else if (v < root) result.stages[next[constraints->parent[v]]++] = v - problem->source.goal_count;
    }
    if (problem->row_count) memcpy(next, problem->row_offsets, (size_t)problem->row_count * sizeof(*next));
    emit_children(problem, root, offsets, children, next, &result);
    *out = result;
    result = (ordering_state){0};
    status = ORDERING_OK;
cleanup:
    free(order); free(children); free(offsets); free(next);
    free_ordering_state(&result);
    return status;
}

ordering_status check_ordering_feasibility(const ordering_constraints *constraints,
                                          const ordering_state *state){
    const ordering_problem *problem = constraints->problem;
    if (state->problem != problem) return ORDERING_INVALID;
    uint32_t goals = problem->source.goal_count, base = goals + problem->source.stage_count;
    uint32_t *position = constraints->vertex_count ? malloc((size_t)constraints->vertex_count * sizeof(*position)) : NULL;
    if (constraints->vertex_count && !position) return ORDERING_NO_MEMORY;
    for (uint32_t i = 0; i < goals; ++i) position[state->goals[i]] = i;
    for (uint32_t i = 0; i < problem->source.stage_count; ++i) position[goals + state->stages[i]] = i;
    for (uint32_t i = 0; i < problem->item_count; ++i) position[base + state->items[i]] = i;
    ordering_status status = ORDERING_INFEASIBLE;
    for (uint32_t i = 0; i < constraints->relation_count; ++i) {
        const ordering_relation *relation = &constraints->relations[i];
        uint32_t offset = relation->kind == ORDERING_GOALS ? 0 : relation->kind == ORDERING_STAGES ? goals : base;
        if (position[offset + relation->before] >= position[offset + relation->after]) goto cleanup;
    }
    for (uint32_t r = 0; r < problem->row_count; ++r) {
        uint32_t last_goal = UINT32_MAX, last_stage = UINT32_MAX;
        int goal_closed = 0, stage_closed = 0;
        for (uint32_t i = problem->row_offsets[r]; i < problem->row_offsets[r + 1]; ++i) {
            ordering_scope parent = problem->items[state->items[i]].parent;
            if (parent.kind == ORDERING_ROOT) { goal_closed = 1; continue; }
            uint32_t goal = parent.kind == ORDERING_GOAL ? parent.id : problem->source.stage_goal[parent.id];
            uint32_t goal_position = position[goal];
            if (goal_position != last_goal) {
                if (last_goal != UINT32_MAX && goal_position < last_goal) goto cleanup;
                last_goal = goal_position; last_stage = UINT32_MAX;
                goal_closed = 0; stage_closed = 0;
            } else if (goal_closed) goto cleanup;
            if (parent.kind == ORDERING_GOAL) { stage_closed = 1; continue; }
            uint32_t stage_position = position[goals + parent.id];
            if (stage_position != last_stage) {
                if (last_stage != UINT32_MAX && stage_position < last_stage) goto cleanup;
                last_stage = stage_position; stage_closed = 0;
            } else if (stage_closed) goto cleanup;
        }
    }
    status = ORDERING_OK;
cleanup:
    free(position);
    return status;
}
