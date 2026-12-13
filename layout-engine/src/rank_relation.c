#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include "../headers/rank_relation.h"

void free_rank_relation(rank_relation *result){
    if (result == NULL) return;
    free_scc_result(&result->components);
    free(result->feedback);
    free(result->arcs);
    free(result->internal_edge_offsets);
    free(result->internal_edges);
    *result = (rank_relation){0};
}

/* Is goal reachable from start using only the currently retained semantic arcs? */
static int retained_path(const graph_data *graph, const uint32_t *offsets,
                         const uint32_t *edge_ids, const uint8_t *feedback,
                         uint32_t start, uint32_t goal,
                         uint8_t *seen, uint32_t *stack){
    memset(seen, 0, graph->nodeArrLen * sizeof(*seen));
    size_t count = 0;
    stack[count++] = start;
    seen[start] = 1;
    while (count != 0) {
        uint32_t v = stack[--count];
        if (v == goal) return 1;
        for (uint32_t i = offsets[v]; i < offsets[v + 1]; ++i) {
            uint32_t e = edge_ids[i];
            if (feedback[e]) continue;
            uint32_t w = graph->edgeArr[e].top;
            if (!seen[w]) {
                seen[w] = 1;
                stack[count++] = w;
            }
        }
    }
    return 0;
}

int build_rank_relation(const graph_data *graph, rank_relation *out){
    if (graph == NULL || out == NULL ||
            (graph->edgeArrLen != 0 && graph->edgeArr == NULL)) return 1;
    uint32_t n = graph->nodeArrLen;
    uint32_t m = graph->edgeArrLen;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)n + 1 > SIZE_MAX / sizeof(uint32_t) ||
            (uint64_t)m > SIZE_MAX / sizeof(directed_edge)) return 1;
#endif
    rank_relation result = {.node_count = n, .edge_count = m};
    result.arcs = m ? calloc(m, sizeof(*result.arcs)) : NULL;
    result.feedback = m ? calloc(m, sizeof(*result.feedback)) : NULL;
    if (m && (!result.arcs || !result.feedback)) {
        free_rank_relation(&result);
        return 1;
    }
    for (uint32_t e = 0; e < m; ++e) {
        if (graph->edgeArr[e].bottom == graph->edgeArr[e].top) {
            free_rank_relation(&result);
            return 1;
        }
        result.arcs[e] = (directed_edge){graph->edgeArr[e].bottom,
                                        graph->edgeArr[e].top};
    }
    if (scc_compute(n, m, result.arcs, &result.components)) {
        free_rank_relation(&result);
        return 1;
    }
    if (n == 0) {
        *out = result;
        return 0;
    }

    int status = 1;
    uint32_t *in_degree = calloc(n, sizeof(*in_degree));
    uint32_t *out_degree = calloc(n, sizeof(*out_degree));
    uint32_t *position = calloc(n, sizeof(*position));
    uint32_t *stack = calloc(n, sizeof(*stack));
    uint8_t *remaining = calloc(n, sizeof(*remaining));
    uint8_t *seen = calloc(n, sizeof(*seen));
    uint32_t *adj_offsets = calloc((size_t)n + 1, sizeof(*adj_offsets));
    uint32_t *adj_edges = NULL;
    uint32_t components = result.components.component_count;
    result.internal_edge_offsets = calloc((size_t)components + 1,
                                           sizeof(*result.internal_edge_offsets));
    if (!in_degree || !out_degree || !position || !stack || !remaining ||
            !seen || !adj_offsets ||
            !result.internal_edge_offsets) goto cleanup;

    /* Build SCC-internal outgoing incidence and the exact edge inventory. */
    for (uint32_t e = 0; e < m; ++e) {
        uint32_t source = graph->edgeArr[e].bottom;
        uint32_t target = graph->edgeArr[e].top;
        uint32_t c = result.components.component_of[source];
        if (c == result.components.component_of[target]) {
            ++adj_offsets[source + 1];
            ++result.internal_edge_offsets[c + 1];
            ++out_degree[source];
            ++in_degree[target];
        }
    }
    for (uint32_t c = 0; c < components; ++c) {
        result.internal_edge_offsets[c + 1] += result.internal_edge_offsets[c];
        stack[c] = result.internal_edge_offsets[c];
    }
    uint32_t internal_count = result.internal_edge_offsets[components];
    result.internal_edges = internal_count ?
        calloc(internal_count, sizeof(*result.internal_edges)) : NULL;
    adj_edges = internal_count ? calloc(internal_count, sizeof(*adj_edges)) : NULL;
    if (internal_count && (!result.internal_edges || !adj_edges)) goto cleanup;
    for (uint32_t v = 0; v < n; ++v) {
        adj_offsets[v + 1] += adj_offsets[v];
        position[v] = adj_offsets[v];
        remaining[v] = 1;
    }
    for (uint32_t e = 0; e < m; ++e) {
        uint32_t source = graph->edgeArr[e].bottom;
        uint32_t target = graph->edgeArr[e].top;
        uint32_t c = result.components.component_of[source];
        if (c == result.components.component_of[target]) {
            adj_edges[position[source]++] = e;
            result.internal_edges[stack[c]++] = e;
        }
    }

    /* ELS inside each cyclic SCC. Scanning members makes every tie explicit. */
    for (uint32_t c = 0; c < components; ++c) {
        uint32_t begin = result.components.offsets[c];
        uint32_t end = result.components.offsets[c + 1];
        if (end - begin < 2) continue;
        uint32_t left = begin;
        uint32_t right = end;
        while (left < right) {
            uint32_t sink = UINT32_MAX, source = UINT32_MAX, best = UINT32_MAX;
            int64_t best_score = INT64_MIN;
            for (uint32_t i = begin; i < end; ++i) {
                uint32_t v = result.components.members[i];
                if (!remaining[v]) continue;
                if (out_degree[v] == 0 && sink == UINT32_MAX) sink = v;
                if (in_degree[v] == 0 && source == UINT32_MAX) source = v;
                int64_t score = (int64_t)out_degree[v] - in_degree[v];
                if (score > best_score) {
                    best = v;
                    best_score = score;
                }
            }
            uint32_t v = sink != UINT32_MAX ? sink :
                         source != UINT32_MAX ? source : best;
            position[v] = sink != UINT32_MAX ? --right : left++;
            remaining[v] = 0;
            for (uint32_t i = result.internal_edge_offsets[c];
                    i < result.internal_edge_offsets[c + 1]; ++i) {
                OPedge edge = graph->edgeArr[result.internal_edges[i]];
                if (edge.bottom == v && remaining[edge.top]) --in_degree[edge.top];
                if (edge.top == v && remaining[edge.bottom]) --out_degree[edge.bottom];
            }
        }
        for (uint32_t i = result.internal_edge_offsets[c];
                i < result.internal_edge_offsets[c + 1]; ++i) {
            uint32_t e = result.internal_edges[i];
            OPedge edge = graph->edgeArr[e];
            result.feedback[e] = (uint8_t)(position[edge.bottom] > position[edge.top]);
        }
    }

    /* A only grows: once restoring an edge closes a cycle, it always will. */
    for (uint32_t e = 0; e < m; ++e) {
        if (result.feedback[e] && !retained_path(graph, adj_offsets, adj_edges,
                result.feedback, graph->edgeArr[e].top, graph->edgeArr[e].bottom,
                seen, stack)) result.feedback[e] = 0;
    }
    for (uint32_t e = 0; e < m; ++e) {
        if (result.feedback[e]) {
            result.arcs[e].source = graph->edgeArr[e].top;
            result.arcs[e].target = graph->edgeArr[e].bottom;
        }
    }
    *out = result;
    result = (rank_relation){0};
    status = 0;

cleanup:
    free(in_degree);
    free(out_degree);
    free(position);
    free(stack);
    free(remaining);
    free(seen);
    free(adj_offsets);
    free(adj_edges);
    free_rank_relation(&result);
    return status;
}
