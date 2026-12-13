#include "../headers/ordering_preferences.h"
#include "../headers/ordering_limits.h"

#include <stdlib.h>
#include <string.h>

ordering_preference_limits default_ordering_preference_limits(void){
    return (ordering_preference_limits){ORDERING_DEFAULT_PAIR_CELLS,
        ORDERING_DEFAULT_INCIDENCE_PAIRS, ORDERING_DEFAULT_GRAPH_ARCS};
}

void free_local_ordering_costs(local_ordering_costs *costs){
    if (!costs) return;
    free(costs->cost);
    *costs = (local_ordering_costs){0};
}

void free_ordering_preferences(ordering_preferences *preferences){
    if (!preferences) return;
    free(preferences->edges); free(preferences->component_order); free(preferences->order);
    free_scc_result(&preferences->components);
    *preferences = (ordering_preferences){0};
}

local_ordering_status score_local_ordering_costs(const local_ordering_costs *costs, const uint32_t *order,
                                                uint64_t *out){
    uint64_t total = 0;
    uint32_t count = costs->child_count;
    for (uint32_t i = 0; i < count; ++i) for (uint32_t j = i + 1; j < count; ++j) {
        uint64_t value = costs->cost[(size_t)order[i] * count + order[j]];
        if (value > UINT64_MAX - total) return LOCAL_ORDERING_RANGE;
        total += value;
    }
    *out = total;
    return LOCAL_ORDERING_OK;
}

local_ordering_status build_local_ordering_costs(const local_ordering_problem *problem,
                                                ordering_preference_limits limits,
                                                local_ordering_costs *out){
    uint32_t count = problem->child_count, incidences = problem->incidence_count;
    uint64_t cells = (uint64_t)count * count;
    uint64_t pairs = incidences ? (uint64_t)incidences * (incidences - 1) / 2 : 0;
    if (cells > limits.pair_cells || pairs > limits.incidence_pairs) return LOCAL_ORDERING_LIMIT;
    if (cells > SIZE_MAX / sizeof(uint64_t)) return LOCAL_ORDERING_RANGE;
    local_ordering_costs result = {.child_count = count};
    result.cost = cells ? calloc((size_t)cells, sizeof(*result.cost)) : NULL;
    if (cells && !result.cost) return LOCAL_ORDERING_NO_MEMORY;
    local_ordering_status status = LOCAL_ORDERING_RANGE;
    for (uint32_t i = 0; i < incidences; ++i) {
        local_ordering_incidence a = problem->incidences[i];
        for (uint32_t j = i + 1; j < incidences; ++j) {
            local_ordering_incidence b = problem->incidences[j];
            if (a.child == b.child || a.position == b.position) continue;
            uint32_t before = a.position > b.position ? a.child : b.child;
            uint32_t after = a.position > b.position ? b.child : a.child;
            uint64_t weight = (uint64_t)a.weight * b.weight;
            uint64_t *entry = &result.cost[(size_t)before * count + after];
            if (weight > UINT64_MAX - *entry) goto cleanup;
            *entry += weight;
        }
    }
    for (uint32_t a = 0; a < count; ++a) for (uint32_t b = a + 1; b < count; ++b) {
        uint64_t ab = result.cost[(size_t)a * count + b], ba = result.cost[(size_t)b * count + a];
        uint64_t cheaper = ab < ba ? ab : ba;
        if (cheaper > UINT64_MAX - result.lower_bound) goto cleanup;
        result.lower_bound += cheaper;
    }
    status = score_local_ordering_costs(&result, problem->initial_order, &result.initial_cost);
    if (status != LOCAL_ORDERING_OK) goto cleanup;
    *out = result;
    result = (local_ordering_costs){0};
cleanup:
    free_local_ordering_costs(&result);
    return status;
}

/* Kahn traversal on SCC endpoints of the original edges. Parallel cross-SCC
 * arcs remain parallel; no deduplicated quotient or reachability matrix is
 * needed. Use the input seed to choose the initial ready-queue order.
 */
static local_ordering_status order_components(const local_ordering_problem *problem,
                                              ordering_preferences *preferences){
    const scc_result *scc = &preferences->components;
    uint32_t count = scc->component_count;
    if (!count) return LOCAL_ORDERING_OK;
    local_ordering_status status = LOCAL_ORDERING_NO_MEMORY;
    uint32_t *offsets = calloc((size_t)count + 1, sizeof(*offsets));
    uint32_t *next = malloc((size_t)count * sizeof(*next));
    uint32_t *indegree = calloc(count, sizeof(*indegree));
    uint32_t *targets = preferences->edge_count ? malloc((size_t)preferences->edge_count * sizeof(*targets)) : NULL;
    unsigned char *queued = calloc(count, 1);
    if (!offsets || !next || !indegree || (preferences->edge_count && !targets) || !queued) goto cleanup;
    for (uint32_t e = 0; e < preferences->edge_count; ++e) {
        uint32_t source = scc->component_of[preferences->edges[e].source];
        uint32_t target = scc->component_of[preferences->edges[e].target];
        if (source == target) continue;
        ++offsets[source + 1]; ++indegree[target];
    }
    for (uint32_t c = 0; c < count; ++c) {
        offsets[c + 1] += offsets[c]; next[c] = offsets[c];
    }
    for (uint32_t e = 0; e < preferences->edge_count; ++e) {
        uint32_t source = scc->component_of[preferences->edges[e].source];
        uint32_t target = scc->component_of[preferences->edges[e].target];
        if (source != target) targets[next[source]++] = target;
    }
    uint32_t ready = 0;
    for (uint32_t i = 0; i < problem->child_count; ++i) {
        uint32_t c = scc->component_of[problem->initial_order[i]];
        if (!indegree[c] && !queued[c]) {
            preferences->component_order[ready++] = c;
            queued[c] = 1;
        }
    }
    for (uint32_t i = 0; i < ready; ++i) {
        uint32_t c = preferences->component_order[i];
        for (uint32_t e = offsets[c]; e < offsets[c + 1]; ++e)
            if (!--indegree[targets[e]]) preferences->component_order[ready++] = targets[e];
    }
    /* SCC condensation is a DAG by construction. Give each SCC an output
     * slice, then fill all slices in one seed traversal, retaining interiors. */
    uint32_t begin = 0;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t c = preferences->component_order[i];
        next[c] = begin;
        begin += scc->offsets[c + 1] - scc->offsets[c];
    }
    for (uint32_t i = 0; i < problem->child_count; ++i) {
        uint32_t child = problem->initial_order[i];
        preferences->order[next[scc->component_of[child]]++] = child;
    }
    status = LOCAL_ORDERING_OK;
cleanup:
    free(offsets); free(next); free(indegree); free(targets); free(queued);
    return status;
}

local_ordering_status build_ordering_preferences(const local_ordering_problem *problem,
                                                 const local_ordering_costs *costs,
                                                 ordering_preference_limits limits,
                                                 ordering_preferences *out){
    uint32_t count = problem->child_count;
    if (count != costs->child_count) return LOCAL_ORDERING_INVALID;
    uint64_t edges = problem->precedence_count;
    for (uint32_t a = 0; a < count; ++a) for (uint32_t b = a + 1; b < count; ++b)
        edges += costs->cost[(size_t)a * count + b] != costs->cost[(size_t)b * count + a];
    if (edges > limits.graph_arcs) return LOCAL_ORDERING_LIMIT;
    if (edges > SIZE_MAX / sizeof(directed_edge) ||
        (uint64_t)count + 1 > SIZE_MAX / sizeof(size_t)) return LOCAL_ORDERING_RANGE;
    ordering_preferences result = {.child_count = count, .edge_count = (uint32_t)edges,
        .hard_count = problem->precedence_count};
    result.edges = edges ? malloc((size_t)edges * sizeof(*result.edges)) : NULL;
    result.order = count ? malloc((size_t)count * sizeof(*result.order)) : NULL;
    local_ordering_status status = LOCAL_ORDERING_NO_MEMORY;
    if ((edges && !result.edges) || (count && !result.order)) goto cleanup;
    if (result.hard_count) memcpy(result.edges, problem->precedences, (size_t)result.hard_count * sizeof(*result.edges));
    uint32_t next = result.hard_count;
    for (uint32_t a = 0; a < count; ++a) for (uint32_t b = a + 1; b < count; ++b) {
        uint64_t ab = costs->cost[(size_t)a * count + b], ba = costs->cost[(size_t)b * count + a];
        if (ab != ba) result.edges[next++] = ab < ba ? (directed_edge){a,b} : (directed_edge){b,a};
    }
    /* Endpoints and allocation sizes are already established. The remaining
     * failure from the shared Tarjan implementation is allocation failure. */
    if (scc_compute(count, result.edge_count, result.edges, &result.components)) goto cleanup;
    uint32_t components = result.components.component_count;
    result.component_order = components ? malloc((size_t)components * sizeof(*result.component_order)) : NULL;
    if (components && !result.component_order) goto cleanup;
    for (uint32_t c = 0; c < components; ++c) {
        uint32_t size = result.components.offsets[c + 1] - result.components.offsets[c];
        result.nontrivial_count += size > 1;
        if (size > result.largest_component) result.largest_component = size;
    }
    result.optimal = components == count;
    status = order_components(problem, &result);
    if (status != LOCAL_ORDERING_OK) goto cleanup;
    if (result.optimal && costs->initial_cost == costs->lower_bound) {
        for (uint32_t i = 0; i < count; ++i) {
            result.order[i] = problem->initial_order[i];
            result.component_order[i] = result.components.component_of[result.order[i]];
        }
    }
    status = score_local_ordering_costs(costs, result.order, &result.cost);
    if (status != LOCAL_ORDERING_OK) goto cleanup;
    *out = result;
    result = (ordering_preferences){0};
cleanup:
    free_ordering_preferences(&result);
    return status;
}
