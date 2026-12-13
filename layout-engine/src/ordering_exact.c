#include "../headers/ordering_exact.h"
#include "../headers/ordering_limits.h"

#include <stdlib.h>
#include <string.h>

ordering_exact_limits default_ordering_exact_limits(void){
    return (ordering_exact_limits){ORDERING_DEFAULT_EXACT_CHILDREN,
        ORDERING_DEFAULT_EXACT_BYTES, ORDERING_DEFAULT_EXACT_TRIALS};
}

void free_ordering_exact_result(ordering_exact_result *result){
    if (!result) return;
    free(result->order); free(result->components);
    *result = (ordering_exact_result){0};
}

/* Numerical subset DP: children maps local bit positions to matrix IDs.
 * predecessors is indexed by matrix ID and contains local predecessor bits.
 * The caller has established a representable feasible seed cost. All costs
 * are nonnegative, so an overflowing partial path cannot improve that seed.
 * Keep reachability in last[], allowing UINT64_MAX itself to be a valid cost.
 */
static local_ordering_status solve_subset(const local_ordering_costs *costs,
                                          const uint32_t *children, const uint32_t *predecessors,
                                          ordering_exact_limits limits, uint64_t remaining_trials,
                                          ordering_exact_component *report, uint32_t *order){
    uint32_t count = report->count;
    if (count > limits.children || count >= 32) {
        report->stop = ORDERING_EXACT_CHILD_LIMIT;
        return LOCAL_ORDERING_OK;
    }
    uint32_t states = UINT32_C(1) << count;
    uint64_t bytes = (uint64_t)states * (sizeof(uint64_t) + sizeof(uint32_t));
    if (bytes > limits.workspace_bytes || bytes > SIZE_MAX) {
        report->stop = ORDERING_EXACT_MEMORY_LIMIT;
        return LOCAL_ORDERING_OK;
    }
    report->stop = ORDERING_EXACT_WORK_LIMIT;
    if (!remaining_trials) return LOCAL_ORDERING_OK;
    uint64_t *best = malloc((size_t)states * sizeof(*best));
    uint32_t *last = malloc((size_t)states * sizeof(*last));
    if (!best || !last) { free(best); free(last); return LOCAL_ORDERING_NO_MEMORY; }
    report->workspace_bytes = bytes;
    memset(last, 0xff, (size_t)states * sizeof(*last));
    best[0] = 0; last[0] = 0;
    for (uint32_t mask = 0; mask < states; ++mask) {
        if (last[mask] == UINT32_MAX) continue;
        ++report->prefixes;
        for (uint32_t v = 0; v < count; ++v) {
            uint32_t bit = UINT32_C(1) << v;
            if (mask & bit) continue;
            if (report->append_trials == remaining_trials) goto done;
            ++report->append_trials;
            if ((predecessors[children[v]] & mask) != predecessors[children[v]]) continue;
            uint64_t candidate = best[mask];
            int overflow = 0;
            for (uint32_t u = 0; u < count; ++u) if (mask & (UINT32_C(1) << u)) {
                uint64_t value = costs->cost[(size_t)children[u] * costs->child_count + children[v]];
                if (value > UINT64_MAX - candidate) { overflow = 1; break; }
                candidate += value;
            }
            if (overflow) continue;
            uint32_t next = mask | bit;
            if (last[next] == UINT32_MAX || candidate < best[next]) {
                best[next] = candidate;
                last[next] = v;
            }
        }
    }
    report->cost = report->lower_bound = best[states - 1];
    report->stop = ORDERING_EXACT_SOLVED;
    if (report->cost < report->seed_cost) {
        uint32_t mask = states - 1;
        for (uint32_t i = count; i; --i) {
            uint32_t v = last[mask];
            order[i - 1] = children[v];
            mask ^= UINT32_C(1) << v;
        }
    }
done:
    free(best); free(last);
    return LOCAL_ORDERING_OK;
}

local_ordering_status solve_ordering_exact(const local_ordering_costs *costs,
                                          const ordering_preferences *preferences,
                                          ordering_exact_limits limits,
                                          ordering_exact_result *out){
    uint32_t count = preferences->child_count;
    const scc_result *scc = &preferences->components;
    if (count != costs->child_count) return LOCAL_ORDERING_INVALID;
    if ((uint64_t)count * sizeof(uint32_t) > SIZE_MAX ||
        (uint64_t)scc->component_count * sizeof(ordering_exact_component) > SIZE_MAX) return LOCAL_ORDERING_RANGE;
    ordering_exact_result result = {.child_count = count, .component_count = scc->component_count,
        .cost = preferences->cost, .lower_bound = costs->lower_bound};
    result.order = count ? malloc((size_t)count * sizeof(*result.order)) : NULL;
    result.components = result.component_count ? calloc(result.component_count, sizeof(*result.components)) : NULL;
    uint32_t *position = count ? malloc((size_t)count * sizeof(*position)) : NULL;
    uint32_t *predecessors = count ? calloc(count, sizeof(*predecessors)) : NULL;
    local_ordering_status status = LOCAL_ORDERING_NO_MEMORY;
    if ((count && (!result.order || !position || !predecessors)) ||
        (result.component_count && !result.components)) goto cleanup;
    if (count) memcpy(result.order, preferences->order, (size_t)count * sizeof(*result.order));
    uint32_t begin = 0;
    for (uint32_t i = 0; i < result.component_count; ++i) {
        uint32_t c = preferences->component_order[i];
        ordering_exact_component *report = &result.components[c];
        report->begin = begin;
        report->count = scc->offsets[c + 1] - scc->offsets[c];
        for (uint32_t j = 0; j < report->count; ++j) position[preferences->order[begin + j]] = j;
        begin += report->count;
    }
    /* Index hard arcs once across all SCCs. Cross-SCC precedences are already
     * satisfied by the supplied condensation order; large SCCs are skipped. */
    for (uint32_t e = 0; e < preferences->hard_count; ++e) {
        directed_edge edge = preferences->edges[e];
        uint32_t c = scc->component_of[edge.source];
        if (c == scc->component_of[edge.target] && result.components[c].count < 32 &&
            result.components[c].count <= limits.children)
            predecessors[edge.target] |= UINT32_C(1) << position[edge.source];
    }
    for (uint32_t i = 0; i < result.component_count; ++i) {
        ordering_exact_component *report = &result.components[preferences->component_order[i]];
        const uint32_t *children = preferences->order + report->begin;
        for (uint32_t a = 0; a < report->count; ++a) for (uint32_t b = a + 1; b < report->count; ++b) {
            uint64_t ab = costs->cost[(size_t)children[a] * count + children[b]];
            uint64_t ba = costs->cost[(size_t)children[b] * count + children[a]];
            report->seed_cost += ab;
            report->lower_bound += ab < ba ? ab : ba;
        }
        report->cost = report->seed_cost;
        uint64_t pair_bound = report->lower_bound;
        if (report->count > 1) {
            status = solve_subset(costs, children, predecessors, limits, limits.append_trials - result.append_trials,
                                  report, result.order + report->begin);
            if (status != LOCAL_ORDERING_OK) goto cleanup;
        }
        result.cost -= report->seed_cost - report->cost;
        result.lower_bound += report->lower_bound - pair_bound;
        result.append_trials += report->append_trials;
        if (report->workspace_bytes > result.peak_workspace_bytes) result.peak_workspace_bytes = report->workspace_bytes;
        result.unresolved_count += report->stop != ORDERING_EXACT_TRIVIAL && report->stop != ORDERING_EXACT_SOLVED;
    }
    result.optimal = result.unresolved_count == 0;
    *out = result;
    result = (ordering_exact_result){0};
    status = LOCAL_ORDERING_OK;
cleanup:
    free(position); free(predecessors);
    free_ordering_exact_result(&result);
    return status;
}
