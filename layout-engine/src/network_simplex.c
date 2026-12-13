#include "../headers/network_simplex.h"
#include "network_simplex_internal.h"

#include <stdlib.h>
#include <string.h>

#define NONE UINT32_MAX

typedef struct {
    uint32_t parent, edge, root;
    uint32_t degree; /* initial indegree, then nonloop outgoing count */
    int64_t sum; /* initial cost sum, then subtree incidence volume, finally component minimum */
} tree_vertex;

typedef struct {
    uint32_t first_child, next_sibling, previous_sibling;
} tree_links;

typedef struct {
    const level_problem *problem;
    network_simplex_result result;
    size_t *offsets;
    uint32_t *incident; /* constraint IDs, twice per constraint */
    tree_vertex *vertices;
    tree_links *links; /* compact child lists, separate from path/initialization fields */
    uint32_t *marks, generation; /* cut and ancestor tags; reset only on generation wrap */
    uint32_t *order; /* initialization/cut queue */
    uint32_t *negative, *position; /* min-heap of negative-flow edge IDs, inverse map */
    uint32_t negative_count;
} simplex_work;

static int add(int64_t a, int64_t b, int64_t *out){
    if ((b > 0 && a > INT64_MAX - b) || (b < 0 && a < INT64_MIN - b)) return 1;
    *out = a + b;
    return 0;
}

static int subtract(int64_t a, int64_t b, int64_t *out){
    if ((b > 0 && a < INT64_MIN + b) || (b < 0 && a > INT64_MAX + b)) return 1;
    *out = a - b;
    return 0;
}

/* The multiplier is a nonnegative dual value at the optimum. */
static int multiply(int64_t value, int64_t multiplier, int64_t *out){
    if (multiplier && (value > INT64_MAX / multiplier || value < INT64_MIN / multiplier)) return 1;
    *out = value * multiplier;
    return 0;
}

static int slack(const simplex_work *work, uint32_t e, int64_t *out){
    level_constraint edge = work->problem->constraints[e];
    int64_t difference;
    return subtract(work->result.levels[edge.target], work->result.levels[edge.source], &difference) ||
           subtract(difference, edge.minimum, out);
}

void free_network_simplex_result(network_simplex_result *result){
    if (result == NULL) return;
    free(result->levels);
    free(result->dual);
    free(result->equality_dual);
    *result = (network_simplex_result){0};
}

/* A topological pass is enough for the encoder's DAG. The relaxation fallback
 * also handles generic numeric inputs with feasible cycles or contradictions. */
static network_simplex_status feasible_levels(simplex_work *work){
    const level_problem *problem = work->problem;
    uint32_t count = 0;
    for (uint32_t e = 0; e < problem->constraint_count; ++e)
        ++work->vertices[problem->constraints[e].target].degree;
    for (uint32_t v = 0; v < problem->variable_count; ++v)
        if (work->vertices[v].degree == 0) work->order[count++] = v;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t v = work->order[i];
        for (size_t j = work->offsets[v]; j < work->offsets[(size_t)v + 1]; ++j) {
            level_constraint edge = problem->constraints[work->incident[j]];
            if (edge.source != v) continue;
            int64_t candidate;
            if (add(work->result.levels[v], edge.minimum, &candidate)) return NETWORK_SIMPLEX_RANGE;
            if (candidate > work->result.levels[edge.target]) work->result.levels[edge.target] = candidate;
            if (--work->vertices[edge.target].degree == 0) work->order[count++] = edge.target;
        }
    }
    if (count == problem->variable_count) return NETWORK_SIMPLEX_OK;

    for (uint32_t pass = 0; pass < problem->variable_count; ++pass) {
        int changed = 0;
        for (uint32_t e = 0; e < problem->constraint_count; ++e) {
            level_constraint edge = problem->constraints[e];
            int64_t candidate;
            if (add(work->result.levels[edge.source], edge.minimum, &candidate)) return NETWORK_SIMPLEX_RANGE;
            if (candidate > work->result.levels[edge.target]) {
                work->result.levels[edge.target] = candidate;
                changed = 1;
            }
        }
        if (!changed) return NETWORK_SIMPLEX_OK;
    }
    return NETWORK_SIMPLEX_INFEASIBLE;
}

/* Only nonroot vertices belong to a parent's child list. */
static void attach_child(simplex_work *work, uint32_t child, uint32_t parent, uint32_t edge){
    work->vertices[child].parent = parent;
    work->vertices[child].edge = edge;
    tree_links *links = &work->links[child];
    links->previous_sibling = NONE;
    links->next_sibling = work->links[parent].first_child;
    if (links->next_sibling != NONE) work->links[links->next_sibling].previous_sibling = child;
    work->links[parent].first_child = child;
}

static void detach_child(simplex_work *work, uint32_t child){
    tree_links *links = &work->links[child];
    if (links->previous_sibling == NONE)
        work->links[work->vertices[child].parent].first_child = links->next_sibling;
    else work->links[links->previous_sibling].next_sibling = links->next_sibling;
    if (links->next_sibling != NONE)
        work->links[links->next_sibling].previous_sibling = links->previous_sibling;
}

/* Cut off the leaving subtree, reroot its inside-to-child path, and attach it
 * through the entering edge. The weak component's original root is unchanged.
 * Incidence volumes change only along these paths. Every volume is bounded
 * by 2E (E is uint32_t), so the signed additions below cannot overflow. */
static void exchange_tree(simplex_work *work, uint32_t child, uint32_t inside,
                          uint32_t outside, uint32_t entering, uint32_t ancestor){
    int64_t volume = work->vertices[child].sum;
    for (uint32_t v = work->vertices[child].parent; v != ancestor; v = work->vertices[v].parent)
        work->vertices[v].sum -= volume;
    for (uint32_t v = outside; v != ancestor; v = work->vertices[v].parent)
        work->vertices[v].sum += volume;
    detach_child(work, child);
    uint32_t v = inside, parent = outside, edge = entering;
    int64_t new_volume = volume;
    for (;;) {
        uint32_t old_parent = work->vertices[v].parent, old_edge = work->vertices[v].edge;
        int64_t old_volume = work->vertices[v].sum;
        if (v != child) detach_child(work, v);
        attach_child(work, v, parent, edge);
        work->vertices[v].sum = new_volume;
        if (v == child) break;
        new_volume = volume - old_volume;
        parent = v;
        v = old_parent;
        edge = old_edge;
    }
}

/* Grow a tight tree in each weak component. Moving the current tree by the
 * least boundary slack preserves feasibility and makes another edge tight. */
static network_simplex_status feasible_forest(simplex_work *work){
    uint32_t n = work->problem->variable_count;
    for (uint32_t v = 0; v < n; ++v) {
        work->vertices[v].root = NONE;
        work->links[v].first_child = NONE;
    }
    for (uint32_t seed = 0; seed < n; ++seed) {
        if (work->vertices[seed].root != NONE) continue;
        work->vertices[seed].root = seed;
        work->vertices[seed].parent = seed;
        work->order[0] = seed;
        uint32_t count = 1;
        for (;;) {
            for (uint32_t i = 0; i < count; ++i) {
                uint32_t v = work->order[i];
                for (size_t j = work->offsets[v]; j < work->offsets[(size_t)v + 1]; ++j) {
                    uint32_t e = work->incident[j];
                    level_constraint edge = work->problem->constraints[e];
                    uint32_t other = edge.source == v ? edge.target : edge.source;
                    if (work->vertices[other].root != NONE) continue;
                    int64_t gap;
                    if (slack(work, e, &gap)) return NETWORK_SIMPLEX_RANGE;
                    if (gap != 0) continue;
                    attach_child(work, other, v, e);
                    work->vertices[other].root = seed;
                    work->order[count++] = other;
                }
            }

            uint32_t best = NONE;
            int64_t distance = 0;
            for (uint32_t i = 0; i < count; ++i) {
                uint32_t v = work->order[i];
                for (size_t j = work->offsets[v]; j < work->offsets[(size_t)v + 1]; ++j) {
                    uint32_t e = work->incident[j];
                    level_constraint edge = work->problem->constraints[e];
                    uint32_t other = edge.source == v ? edge.target : edge.source;
                    if (work->vertices[other].root != NONE) continue;
                    int64_t gap;
                    if (slack(work, e, &gap)) return NETWORK_SIMPLEX_RANGE;
                    if (best == NONE || gap < distance || (gap == distance && e < best)) {
                        best = e;
                        distance = gap;
                    }
                }
            }
            if (best == NONE) break;
            if (work->vertices[work->problem->constraints[best].target].root == seed) distance = -distance;
            for (uint32_t i = 0; i < count; ++i) {
                int64_t *level = &work->result.levels[work->order[i]];
                if (add(*level, distance, level)) return NETWORK_SIMPLEX_RANGE;
            }
        }
    }
    return NETWORK_SIMPLEX_OK;
}

/* Fill a heap hole and repair its order in either direction. Keys are stable
 * constraint IDs, not flow magnitudes: this preserves the Bland leaving rule. */
static void heap_place(simplex_work *work, uint32_t position, uint32_t edge){
    while (position > 0) {
        uint32_t parent = (position - 1) / 2, other = work->negative[parent];
        if (other < edge) break;
        work->negative[position] = other;
        work->position[other] = position;
        position = parent;
    }
    while (position < work->negative_count / 2) {
        uint32_t child = 2 * position + 1;
        if (child + 1 < work->negative_count && work->negative[child + 1] < work->negative[child])
            ++child;
        uint32_t other = work->negative[child];
        if (edge < other) break;
        work->negative[position] = other;
        work->position[other] = position;
        position = child;
    }
    work->negative[position] = edge;
    work->position[edge] = position;
}

static void set_flow(simplex_work *work, uint32_t edge, int64_t flow){
    work->result.dual[edge] = flow;
    uint32_t position = work->position[edge];
    if (flow < 0 && position == NONE) {
        uint32_t last = work->negative_count++;
        heap_place(work, last, edge);
    } else if (flow >= 0 && position != NONE) {
        uint32_t replacement = work->negative[--work->negative_count];
        work->position[edge] = NONE;
        if (position < work->negative_count) heap_place(work, position, replacement);
    }
}

/* Sum costs from leaves inward. The signed subtree cost is the unique flow
 * on its parent edge solving incoming-outgoing = cost. */
static network_simplex_status initial_flows(simplex_work *work){
    uint32_t n = work->problem->variable_count, count = 0, scanned = 0;
    for (uint32_t v = 0; v < n; ++v) {
        work->vertices[v].sum = work->problem->cost[v];
        if (work->vertices[v].parent == v) work->order[count++] = v;
    }
    while (scanned < count) {
        uint32_t v = work->order[scanned++];
        for (uint32_t child = work->links[v].first_child; child != NONE;
             child = work->links[child].next_sibling)
            work->order[count++] = child;
    }
    for (uint32_t i = n; i > 0; --i) {
        uint32_t v = work->order[i - 1];
        tree_vertex *vertex = &work->vertices[v];
        if (vertex->parent == v) continue;
        int64_t flow = vertex->sum;
        if (work->problem->constraints[vertex->edge].source == v && subtract(0, flow, &flow))
            return NETWORK_SIMPLEX_RANGE;
        set_flow(work, vertex->edge, flow);
        int64_t *parent_sum = &work->vertices[vertex->parent].sum;
        if (add(*parent_sum, vertex->sum, parent_sum)) return NETWORK_SIMPLEX_RANGE;
    }
    return NETWORK_SIMPLEX_OK;
}

static int compare_edge_id(const void *a, const void *b){
    uint32_t left = *(const uint32_t *)a, right = *(const uint32_t *)b;
    return (left > right) - (left < right);
}

/* Preserve the original initial-forest scan order; partition incidence only
 * after that forest and its flows exist. Each row becomes outgoing | incoming.
 * Sort each range by ID so a zero-slack tie bound can stop its scan early.
 * Self constraints stay in the incoming range (both copies); cut membership
 * rejects them. Excluding loops from the outgoing count bounds it by E. */
static void prepare_search(simplex_work *work){
    uint32_t n = work->problem->variable_count;
    for (uint32_t v = 0; v < n; ++v) {
        size_t split = work->offsets[v], end = work->offsets[(size_t)v + 1];
        work->vertices[v].sum = (int64_t)(end - split);
        while (split < end) {
            uint32_t e = work->incident[split];
            level_constraint edge = work->problem->constraints[e];
            if (edge.source == v && edge.target != v) ++split;
            else {
                work->incident[split] = work->incident[--end];
                work->incident[end] = e;
            }
        }
        work->vertices[v].degree = (uint32_t)(split - work->offsets[v]);
        size_t start = work->offsets[v], finish = work->offsets[(size_t)v + 1];
        if (split - start > 1)
            qsort(work->incident + start, split - start, sizeof(*work->incident), compare_edge_id);
        if (finish - split > 1)
            qsort(work->incident + split, finish - split, sizeof(*work->incident), compare_edge_id);
    }
    /* initial_flows left a parent-before-child traversal in order. */
    for (uint32_t i = n; i > 0; --i) {
        uint32_t v = work->order[i - 1], parent = work->vertices[v].parent;
        if (v != parent) work->vertices[parent].sum += work->vertices[v].sum;
    }
}

/* Reserve distinct tags for this cut and the two ancestor walks. */
static uint32_t next_marks(simplex_work *work){
    if (work->generation > UINT32_MAX - 3) {
        memset(work->marks, 0, (size_t)work->problem->variable_count * sizeof(*work->marks));
        work->generation = 0;
    }
    uint32_t first = work->generation + 1;
    work->generation += 3;
    return first;
}

/* Alternating upward walks meet at the lowest common ancestor. A walk which
 * reaches the root waits for the other one. This visits O(path length) vertices
 * even with very unequal depths, without maintaining depths after rerooting. */
static uint32_t common_ancestor(simplex_work *work, uint32_t a, uint32_t b, uint32_t tag){
    for (;;) {
        if (work->marks[a] == tag + 1) return a;
        work->marks[a] = tag;
        a = work->vertices[a].parent;
        if (work->marks[b] == tag) return b;
        work->marks[b] = tag + 1;
        b = work->vertices[b].parent;
    }
}

static network_simplex_status update_path(simplex_work *work, uint32_t v, uint32_t ancestor,
                                        int64_t amount, int toward_child){
    for (; v != ancestor; v = work->vertices[v].parent) {
        uint32_t e = work->vertices[v].edge;
        int64_t flow;
        int forward = (work->problem->constraints[e].target == v) == toward_child;
        if (forward ? add(work->result.dual[e], amount, &flow) :
                      subtract(work->result.dual[e], amount, &flow)) return NETWORK_SIMPLEX_RANGE;
        set_flow(work, e, flow);
    }
    return NETWORK_SIMPLEX_OK;
}

/* Send -dual[leaving] around the entering edge's fundamental cycle. This zeros
 * the leaving flow and preserves incoming-outgoing at every vertex. Only cycle
 * edges change; other basis flows and all other nonbasis zeros remain valid. */
static network_simplex_status update_flows(simplex_work *work, uint32_t leaving,
                                            uint32_t entering, uint32_t ancestor){
    int64_t amount;
    if (subtract(0, work->result.dual[leaving], &amount)) return NETWORK_SIMPLEX_RANGE;
    level_constraint edge = work->problem->constraints[entering];
    network_simplex_status status = update_path(work, edge.source, ancestor, amount, 1);
    if (status != NETWORK_SIMPLEX_OK) return status;
    status = update_path(work, edge.target, ancestor, amount, 0);
    if (status != NETWORK_SIMPLEX_OK) return status;
    set_flow(work, entering, amount);
    return NETWORK_SIMPLEX_OK;
}

static network_simplex_status pivot(simplex_work *work, uint32_t child){
    uint32_t leaving = work->vertices[child].edge;
    int subtree_increase = work->problem->constraints[leaving].target == child;
    uint32_t root = work->vertices[child].root;
    int complement = work->vertices[child].sum > work->vertices[root].sum - work->vertices[child].sum;
    int increase = subtree_increase != complement;
    uint32_t tag = next_marks(work), count = 1;
    uint32_t seed = complement ? root : child;
    work->order[0] = seed;
    work->marks[seed] = tag;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t v = work->order[i];
        for (uint32_t next = work->links[v].first_child; next != NONE;
             next = work->links[next].next_sibling) {
            if (next == child) continue; /* omit the cut branch when walking its complement */
            work->marks[next] = tag;
            work->order[count++] = next;
        }
    }
    uint32_t entering = NONE, candidate_limit = NONE;
    int64_t distance = 0;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t v = work->order[i];
        size_t split = work->offsets[v] + work->vertices[v].degree;
        size_t begin = increase ? work->offsets[v] : split;
        size_t end = increase ? split : work->offsets[(size_t)v + 1];
        for (size_t j = begin; j < end; ++j) {
            uint32_t e = work->incident[j];
            /* Once zero slack wins, only a lower ID can improve it. The
             * remainder of this sorted range cannot beat candidate_limit. */
            if (e >= candidate_limit) break;
            level_constraint edge = work->problem->constraints[e];
            uint32_t other = increase ? edge.target : edge.source;
            if (work->marks[other] == tag) continue;
            int64_t gap;
            if (slack(work, e, &gap)) return NETWORK_SIMPLEX_RANGE;
            if (entering == NONE || gap < distance || (gap == distance && e < entering)) {
                entering = e;
                distance = gap;
                if (gap == 0) candidate_limit = e;
            }
        }
    }
    if (entering == NONE) return NETWORK_SIMPLEX_UNBOUNDED;
    if (work->result.pivots == UINT64_MAX) return NETWORK_SIMPLEX_RANGE;
    ++work->result.pivots;
    if (distance == 0) ++work->result.degenerate_pivots;
    if (!increase) distance = -distance;
    if (distance) {
        for (uint32_t i = 0; i < count; ++i) {
            uint32_t v = work->order[i];
            if (add(work->result.levels[v], distance, &work->result.levels[v])) return NETWORK_SIMPLEX_RANGE;
        }
    }
    level_constraint edge = work->problem->constraints[entering];
    uint32_t inside = subtree_increase ? edge.source : edge.target;
    uint32_t outside = subtree_increase ? edge.target : edge.source;
    uint32_t ancestor = common_ancestor(work, inside, outside, tag + 1);
    network_simplex_status status = update_flows(work, leaving, entering, ancestor);
    if (status != NETWORK_SIMPLEX_OK) return status;
    exchange_tree(work, child, inside, outside, entering, ancestor);
    return NETWORK_SIMPLEX_OK;
}

network_simplex_status solve_network_simplex_inequalities(const level_problem *problem,
                                                          network_simplex_result *out){
    uint32_t n = problem->variable_count, m = problem->constraint_count;
    simplex_work work = {.problem = problem, .result = {
        .variable_count = n, .constraint_count = m, .objective = problem->constant
    }};
    if (n == 0) {
        *out = work.result;
        return NETWORK_SIMPLEX_OK;
    }
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)n + 1 > SIZE_MAX / sizeof(size_t) ||
        (uint64_t)n > SIZE_MAX / sizeof(tree_vertex) ||
        (uint64_t)n > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)n > SIZE_MAX / sizeof(int64_t) ||
        2 * (uint64_t)m > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)m > SIZE_MAX / sizeof(int64_t)) return NETWORK_SIMPLEX_RANGE;
#endif
    network_simplex_status status = NETWORK_SIMPLEX_NO_MEMORY;
    work.offsets = calloc((size_t)n + 1, sizeof(*work.offsets));
    work.incident = m ? malloc(2 * (size_t)m * sizeof(*work.incident)) : NULL;
    work.vertices = calloc(n, sizeof(*work.vertices));
    work.links = calloc(n, sizeof(*work.links));
    work.marks = calloc(n, sizeof(*work.marks));
    work.order = malloc((size_t)n * sizeof(*work.order));
    work.negative = malloc((size_t)n * sizeof(*work.negative));
    work.position = m ? malloc((size_t)m * sizeof(*work.position)) : NULL;
    work.result.levels = calloc(n, sizeof(*work.result.levels));
    work.result.dual = m ? calloc(m, sizeof(*work.result.dual)) : NULL;
    if (!work.offsets || !work.vertices || !work.links || !work.marks || !work.order || !work.negative || !work.result.levels ||
        (m && (!work.incident || !work.position || !work.result.dual))) goto cleanup;

    for (uint32_t e = 0; e < m; ++e) {
        work.position[e] = NONE;
        ++work.offsets[(size_t)problem->constraints[e].source + 1];
        ++work.offsets[(size_t)problem->constraints[e].target + 1];
    }
    for (uint32_t v = 0; v < n; ++v) work.offsets[(size_t)v + 1] += work.offsets[v];
    /* Use row starts as insertion cursors, then restore the CSR boundaries. */
    for (uint32_t e = 0; e < m; ++e) {
        work.incident[work.offsets[problem->constraints[e].source]++] = e;
        work.incident[work.offsets[problem->constraints[e].target]++] = e;
    }
    for (uint32_t v = n; v > 0; --v) work.offsets[v] = work.offsets[v - 1];
    work.offsets[0] = 0;

    status = feasible_levels(&work);
    if (status != NETWORK_SIMPLEX_OK) goto cleanup;
    status = feasible_forest(&work);
    if (status != NETWORK_SIMPLEX_OK) goto cleanup;
    status = initial_flows(&work);
    if (status != NETWORK_SIMPLEX_OK) goto cleanup;
    for (uint32_t v = 0; v < n; ++v) {
        if (work.vertices[v].parent == v && work.vertices[v].sum != 0) {
            status = NETWORK_SIMPLEX_UNBOUNDED;
            goto cleanup;
        }
    }
    prepare_search(&work);
    while (work.negative_count) {
        uint32_t leaving = work.negative[0];
        level_constraint edge = problem->constraints[leaving];
        uint32_t child = work.vertices[edge.source].parent == edge.target &&
                         work.vertices[edge.source].edge == leaving ? edge.source : edge.target;
        status = pivot(&work, child);
        if (status != NETWORK_SIMPLEX_OK) goto cleanup;
    }

    status = NETWORK_SIMPLEX_RANGE;
    for (uint32_t v = 0; v < n; ++v)
        if (work.vertices[v].root == v) work.vertices[v].sum = work.result.levels[v];
    for (uint32_t v = 0; v < n; ++v) {
        int64_t *minimum = &work.vertices[work.vertices[v].root].sum;
        if (work.result.levels[v] < *minimum) *minimum = work.result.levels[v];
    }
    for (uint32_t v = 0; v < n; ++v)
        if (subtract(work.result.levels[v], work.vertices[work.vertices[v].root].sum,
                     &work.result.levels[v])) goto cleanup;
    for (uint32_t e = 0; e < m; ++e) {
        int64_t term;
        if (multiply(problem->constraints[e].minimum, work.result.dual[e], &term) ||
            add(work.result.objective, term, &work.result.objective)) goto cleanup;
    }
    *out = work.result;
    work.result = (network_simplex_result){0};
    status = NETWORK_SIMPLEX_OK;
cleanup:
    free(work.offsets);
    free(work.incident);
    free(work.vertices);
    free(work.links);
    free(work.marks);
    free(work.order);
    free(work.negative);
    free(work.position);
    free_network_simplex_result(&work.result);
    return status;
}

network_simplex_status solve_network_simplex(const level_problem *problem,
                                             network_simplex_result *out){
    if (problem->equality_count)
        return solve_network_simplex_equalities(problem, out);
    return solve_network_simplex_inequalities(problem, out);
}
