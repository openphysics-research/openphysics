#include "network_simplex_internal.h"

#include <stdlib.h>

#define NONE UINT32_MAX

/* Each value is x[vertex] - x[parent]. Rank keeps finds logarithmic without
 * needing a path-compression scratch buffer. */
typedef struct {
    uint32_t parent;
    int64_t delta;
    unsigned char rank;
} equality_vertex;

typedef struct {
    level_constraint bound;
    uint32_t original;
} indexed_constraint;

static int compare_constraints(const void *left, const void *right){
    const indexed_constraint *a = left, *b = right;
    if (a->bound.source != b->bound.source)
        return a->bound.source < b->bound.source ? -1 : 1;
    if (a->bound.target != b->bound.target)
        return a->bound.target < b->bound.target ? -1 : 1;
    return (a->original > b->original) - (a->original < b->original);
}

/* original_edge starts at NONE. Keep one strongest bound per ordered pair,
 * choosing the earliest original row on ties. Restore original order before
 * solving so numeric row IDs preserve that order for Bland's rule. */
static uint32_t consolidate_constraints(indexed_constraint *rows, uint32_t count,
                                        uint32_t *original_edge, uint32_t original_count,
                                        level_constraint *constraints){
    if (count > 1) qsort(rows, count, sizeof(*rows), compare_constraints);
    for (uint32_t begin = 0; begin < count;) {
        uint32_t end = begin + 1, best = begin;
        while (end < count && rows[end].bound.source == rows[begin].bound.source &&
               rows[end].bound.target == rows[begin].bound.target) {
            if (rows[end].bound.minimum > rows[best].bound.minimum) best = end;
            ++end;
        }
        original_edge[rows[best].original] = best;
        begin = end;
    }
    count = 0;
    for (uint32_t e = 0; e < original_count; ++e) {
        if (original_edge[e] == NONE) continue;
        constraints[count] = rows[original_edge[e]].bound;
        original_edge[e] = count++;
    }
    return count;
}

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

static int multiply(int64_t a, int64_t b, int64_t *out){
    if (a == 0 || b == 0) {
        *out = 0;
        return 0;
    }
    if ((a > 0 && b > 0 && a > INT64_MAX / b) ||
        (a > 0 && b < 0 && b < INT64_MIN / a) ||
        (a < 0 && b > 0 && a < INT64_MIN / b) ||
        (a < 0 && b < 0 && b < INT64_MAX / a)) return 1;
    *out = a * b;
    return 0;
}

static network_simplex_status equality_find(const equality_vertex *vertices,
                                            uint32_t vertex, uint32_t *root,
                                            int64_t *offset){
    int64_t value = 0;
    while (vertices[vertex].parent != vertex) {
        if (add(value, vertices[vertex].delta, &value)) return NETWORK_SIMPLEX_RANGE;
        vertex = vertices[vertex].parent;
    }
    *root = vertex;
    *offset = value;
    return NETWORK_SIMPLEX_OK;
}

static network_simplex_status add_equality(equality_vertex *vertices,
                                           const level_equality *equality,
                                           unsigned char *selected){
    uint32_t source_root, target_root;
    int64_t source_offset, target_offset, difference;
    network_simplex_status status = equality_find(vertices, equality->source,
                                                   &source_root, &source_offset);
    if (status != NETWORK_SIMPLEX_OK) return status;
    status = equality_find(vertices, equality->target, &target_root, &target_offset);
    if (status != NETWORK_SIMPLEX_OK) return status;
    if (source_root == target_root) {
        if (subtract(target_offset, source_offset, &difference)) return NETWORK_SIMPLEX_RANGE;
        return difference == equality->offset ? NETWORK_SIMPLEX_OK : NETWORK_SIMPLEX_INFEASIBLE;
    }

    /* root[target] = root[source] + offset + source_offset - target_offset. */
    if (add(equality->offset, source_offset, &difference) ||
        subtract(difference, target_offset, &difference)) return NETWORK_SIMPLEX_RANGE;
    *selected = 1;
    if (vertices[source_root].rank < vertices[target_root].rank) {
        if (subtract(0, difference, &vertices[source_root].delta)) return NETWORK_SIMPLEX_RANGE;
        vertices[source_root].parent = target_root;
    } else {
        vertices[target_root].parent = source_root;
        vertices[target_root].delta = difference;
        if (vertices[source_root].rank == vertices[target_root].rank)
            ++vertices[source_root].rank;
    }
    return NETWORK_SIMPLEX_OK;
}

static uint32_t component_root(uint32_t *parent, uint32_t vertex){
    uint32_t root = vertex;
    while (parent[root] != root) root = parent[root];
    while (parent[vertex] != vertex) {
        uint32_t next = parent[vertex];
        parent[vertex] = root;
        vertex = next;
    }
    return root;
}

static void join_components(uint32_t *parent, unsigned char *rank,
                            uint32_t left, uint32_t right){
    left = component_root(parent, left);
    right = component_root(parent, right);
    if (left == right) return;
    if (rank[left] < rank[right]) {
        parent[left] = right;
    } else {
        parent[right] = left;
        if (rank[left] == rank[right]) ++rank[left];
    }
}

static int allocations_fit(uint32_t variables, uint32_t constraints,
                           uint32_t equalities){
#if SIZE_MAX <= UINT32_MAX
    return (uint64_t)variables + 1 <= SIZE_MAX / sizeof(size_t) &&
           (uint64_t)variables <= SIZE_MAX / sizeof(equality_vertex) &&
           (uint64_t)variables <= SIZE_MAX / sizeof(uint32_t) &&
           (uint64_t)variables <= SIZE_MAX / sizeof(int64_t) &&
           (uint64_t)variables <= SIZE_MAX / sizeof(unsigned char) &&
           (uint64_t)constraints <= SIZE_MAX / sizeof(level_constraint) &&
           (uint64_t)constraints <= SIZE_MAX / sizeof(indexed_constraint) &&
           (uint64_t)constraints <= SIZE_MAX / sizeof(uint32_t) &&
           (uint64_t)constraints <= SIZE_MAX / sizeof(int64_t) &&
           2 * (uint64_t)equalities <= SIZE_MAX / sizeof(uint32_t) &&
           (uint64_t)equalities <= SIZE_MAX / sizeof(unsigned char) &&
           (uint64_t)equalities <= SIZE_MAX / sizeof(int64_t);
#else
    (void)variables;
    (void)constraints;
    (void)equalities;
    return 1;
#endif
}

network_simplex_status solve_network_simplex_equalities(const level_problem *problem,
                                                        network_simplex_result *out){
    const uint32_t n = problem->variable_count;
    const uint32_t m = problem->constraint_count;
    const uint32_t q = problem->equality_count;
    equality_vertex *vertices = NULL;
    unsigned char *selected = NULL;
    uint32_t *representative = NULL, *component = NULL, *original_edge = NULL;
    int64_t *offset = NULL, *reduced_cost = NULL;
    level_constraint *reduced_constraints = NULL;
    indexed_constraint *rows = NULL;
    size_t *forest_offsets = NULL;
    uint32_t *forest_incident = NULL;
    uint32_t *tree_parent = NULL, *tree_edge = NULL, *order = NULL;
    uint32_t *full_parent = NULL;
    unsigned char *full_rank = NULL;
    int64_t *minimum = NULL, *balance = NULL;
    level_problem reduced = {0};
    network_simplex_result reduced_result = {0};
    network_simplex_result result = {
        .variable_count = n, .constraint_count = m, .equality_count = q
    };
    network_simplex_status status = NETWORK_SIMPLEX_NO_MEMORY;

    if (!allocations_fit(n, m, q)) return NETWORK_SIMPLEX_RANGE;
    vertices = n ? calloc(n, sizeof(*vertices)) : NULL;
    selected = q ? calloc(q, sizeof(*selected)) : NULL;
    representative = n ? malloc((size_t)n * sizeof(*representative)) : NULL;
    component = n ? malloc((size_t)n * sizeof(*component)) : NULL;
    offset = n ? malloc((size_t)n * sizeof(*offset)) : NULL;
    original_edge = m ? malloc((size_t)m * sizeof(*original_edge)) : NULL;
    reduced_constraints = m ? malloc((size_t)m * sizeof(*reduced_constraints)) : NULL;
    rows = m ? malloc((size_t)m * sizeof(*rows)) : NULL;
    if ((n && (!vertices || !representative || !component || !offset)) ||
        (q && !selected) || (m && (!original_edge || !reduced_constraints || !rows))) goto cleanup;

    for (uint32_t v = 0; v < n; ++v) {
        vertices[v].parent = v;
        representative[v] = NONE;
    }
    for (uint32_t e = 0; e < q; ++e) {
        status = add_equality(vertices, &problem->equalities[e], &selected[e]);
        if (status != NETWORK_SIMPLEX_OK) goto cleanup;
    }

    uint32_t component_count = 0;
    for (uint32_t v = 0; v < n; ++v) {
        uint32_t root;
        status = equality_find(vertices, v, &root, &offset[v]);
        if (status != NETWORK_SIMPLEX_OK) goto cleanup;
        if (representative[root] == NONE) representative[root] = component_count++;
        component[v] = representative[root];
    }
    reduced_cost = component_count ? calloc(component_count, sizeof(*reduced_cost)) : NULL;
    if (component_count && !reduced_cost) {
        status = NETWORK_SIMPLEX_NO_MEMORY;
        goto cleanup;
    }
    reduced.constant = problem->constant;
    for (uint32_t v = 0; v < n; ++v) {
        int64_t term;
        if (multiply(problem->cost[v], offset[v], &term) ||
            add(reduced.constant, term, &reduced.constant) ||
            add(reduced_cost[component[v]], problem->cost[v], &reduced_cost[component[v]])) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
    }

    uint32_t reduced_count = 0;
    for (uint32_t e = 0; e < m; ++e) {
        const level_constraint *constraint = &problem->constraints[e];
        original_edge[e] = NONE;
        int64_t adjusted;
        if (subtract(constraint->minimum, offset[constraint->target], &adjusted) ||
            add(adjusted, offset[constraint->source], &adjusted)) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
        if (component[constraint->source] == component[constraint->target]) {
            if (adjusted > 0) {
                status = NETWORK_SIMPLEX_INFEASIBLE;
                goto cleanup;
            }
            continue;
        }
        rows[reduced_count++] = (indexed_constraint){
            {component[constraint->source], component[constraint->target], adjusted}, e
        };
    }
    reduced_count = consolidate_constraints(rows, reduced_count, original_edge, m,
                                             reduced_constraints);
    free(rows);
    rows = NULL;
    reduced.variable_count = component_count;
    reduced.constraint_count = reduced_count;
    reduced.constraints = reduced_constraints;
    reduced.cost = reduced_cost;
    reduced_constraints = NULL;
    reduced_cost = NULL;
    status = solve_network_simplex_inequalities(&reduced, &reduced_result);
    if (status != NETWORK_SIMPLEX_OK) goto cleanup;

    result.levels = n ? malloc((size_t)n * sizeof(*result.levels)) : NULL;
    result.dual = m ? calloc(m, sizeof(*result.dual)) : NULL;
    result.equality_dual = q ? calloc(q, sizeof(*result.equality_dual)) : NULL;
    if ((n && !result.levels) || (m && !result.dual) || (q && !result.equality_dual)) {
        status = NETWORK_SIMPLEX_NO_MEMORY;
        goto cleanup;
    }
    result.pivots = reduced_result.pivots;
    result.degenerate_pivots = reduced_result.degenerate_pivots;
    for (uint32_t v = 0; v < n; ++v)
        if (add(reduced_result.levels[component[v]], offset[v], &result.levels[v])) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
    /* Only the selected original row receives flow. Discarded parallel bounds
     * retain zero dual; copying the flow to each copy would break balance. */
    for (uint32_t e = 0; e < m; ++e)
        if (original_edge[e] != NONE) result.dual[e] = reduced_result.dual[original_edge[e]];

    /* The core normalizes representatives. Equal offsets can move the lowest
     * original vertex, so normalize once more by full equality/inequality
     * components after expansion. */
    full_parent = component_count ? malloc((size_t)component_count * sizeof(*full_parent)) : NULL;
    full_rank = component_count ? calloc(component_count, sizeof(*full_rank)) : NULL;
    minimum = component_count ? malloc((size_t)component_count * sizeof(*minimum)) : NULL;
    if (component_count && (!full_parent || !full_rank || !minimum)) {
        status = NETWORK_SIMPLEX_NO_MEMORY;
        goto cleanup;
    }
    for (uint32_t c = 0; c < component_count; ++c) full_parent[c] = c;
    for (uint32_t e = 0; e < m; ++e)
        join_components(full_parent, full_rank, component[problem->constraints[e].source],
                        component[problem->constraints[e].target]);
    for (uint32_t c = 0; c < component_count; ++c) minimum[c] = INT64_MAX;
    for (uint32_t v = 0; v < n; ++v) {
        uint32_t root = component_root(full_parent, component[v]);
        if (result.levels[v] < minimum[root]) minimum[root] = result.levels[v];
    }
    for (uint32_t v = 0; v < n; ++v) {
        uint32_t root = component_root(full_parent, component[v]);
        if (subtract(result.levels[v], minimum[root], &result.levels[v])) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
    }

    /* Recover equality flows on the selected equality forest. Reduced duals
     * already balance each substituted component; tree flows distribute that
     * balance back to the original variables. */
    forest_offsets = calloc((size_t)n + 1, sizeof(*forest_offsets));
    forest_incident = q ? malloc(2 * (size_t)q * sizeof(*forest_incident)) : NULL;
    tree_parent = n ? malloc((size_t)n * sizeof(*tree_parent)) : NULL;
    tree_edge = n ? malloc((size_t)n * sizeof(*tree_edge)) : NULL;
    order = n ? malloc((size_t)n * sizeof(*order)) : NULL;
    balance = n ? calloc(n, sizeof(*balance)) : NULL;
    if (!forest_offsets || (q && !forest_incident) ||
        (n && (!tree_parent || !tree_edge || !order || !balance))) {
        status = NETWORK_SIMPLEX_NO_MEMORY;
        goto cleanup;
    }
    for (uint32_t e = 0; e < q; ++e) {
        if (!selected[e]) continue;
        ++forest_offsets[(size_t)problem->equalities[e].source + 1];
        ++forest_offsets[(size_t)problem->equalities[e].target + 1];
    }
    for (uint32_t v = 0; v < n; ++v) forest_offsets[(size_t)v + 1] += forest_offsets[v];
    for (uint32_t e = 0; e < q; ++e) {
        if (!selected[e]) continue;
        forest_incident[forest_offsets[problem->equalities[e].source]++] = e;
        forest_incident[forest_offsets[problem->equalities[e].target]++] = e;
    }
    for (uint32_t v = n; v > 0; --v) forest_offsets[v] = forest_offsets[v - 1];
    forest_offsets[0] = 0;
    for (uint32_t v = 0; v < n; ++v) tree_parent[v] = NONE;
    uint32_t count = 0;
    for (uint32_t seed = 0; seed < n; ++seed) {
        if (tree_parent[seed] != NONE) continue;
        tree_parent[seed] = seed;
        uint32_t scanned = count;
        order[count++] = seed;
        while (scanned < count) {
            uint32_t vertex = order[scanned++];
            for (size_t i = forest_offsets[vertex]; i < forest_offsets[(size_t)vertex + 1]; ++i) {
                uint32_t e = forest_incident[i];
                const level_equality *equality = &problem->equalities[e];
                uint32_t other = equality->source == vertex ? equality->target : equality->source;
                if (tree_parent[other] != NONE) continue;
                tree_parent[other] = vertex;
                tree_edge[other] = e;
                order[count++] = other;
            }
        }
    }
    for (uint32_t e = 0; e < m; ++e) {
        int64_t next;
        if (add(balance[problem->constraints[e].target], result.dual[e], &next)) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
        balance[problem->constraints[e].target] = next;
        if (subtract(balance[problem->constraints[e].source], result.dual[e], &next)) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
        balance[problem->constraints[e].source] = next;
    }
    for (uint32_t v = 0; v < n; ++v)
        if (subtract(problem->cost[v], balance[v], &balance[v])) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
    for (uint32_t i = n; i > 0; --i) {
        uint32_t vertex = order[i - 1];
        if (tree_parent[vertex] == vertex) {
            if (balance[vertex] != 0) {
                status = NETWORK_SIMPLEX_RANGE;
                goto cleanup;
            }
            continue;
        }
        uint32_t e = tree_edge[vertex];
        int64_t flow = balance[vertex];
        if (problem->equalities[e].source == vertex && subtract(0, flow, &flow)) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
        result.equality_dual[e] = flow;
        if (add(balance[tree_parent[vertex]], balance[vertex], &balance[tree_parent[vertex]])) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
    }

    result.objective = problem->constant;
    for (uint32_t e = 0; e < m; ++e) {
        int64_t term;
        if (multiply(problem->constraints[e].minimum, result.dual[e], &term) ||
            add(result.objective, term, &result.objective)) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
    }
    for (uint32_t e = 0; e < q; ++e) {
        int64_t term;
        if (multiply(problem->equalities[e].offset, result.equality_dual[e], &term) ||
            add(result.objective, term, &result.objective)) {
            status = NETWORK_SIMPLEX_RANGE;
            goto cleanup;
        }
    }
    *out = result;
    result = (network_simplex_result){0};
    status = NETWORK_SIMPLEX_OK;

cleanup:
    free(vertices);
    free(selected);
    free(representative);
    free(component);
    free(offset);
    free(original_edge);
    free(reduced_constraints);
    free(rows);
    free(reduced_cost);
    free(forest_offsets);
    free(forest_incident);
    free(tree_parent);
    free(tree_edge);
    free(order);
    free(full_parent);
    free(full_rank);
    free(minimum);
    free(balance);
    free_level_problem(&reduced);
    free_network_simplex_result(&reduced_result);
    free_network_simplex_result(&result);
    return status;
}
