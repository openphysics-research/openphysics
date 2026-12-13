#include <stddef.h>
#include <stdlib.h>
#include "../headers/scc.h"

void free_scc_result(scc_result *result){
    if (result == NULL) return;
    free(result->component_of);
    free(result->offsets);
    free(result->members);
    *result = (scc_result){0};
}

int scc_compute(uint32_t vertex_count, uint32_t edge_count,
                const directed_edge *edges, scc_result *out){
    if (out == NULL || (edge_count != 0 && edges == NULL)) return 1;
    for (uint32_t e = 0; e < edge_count; ++e) {
        if (edges[e].source >= vertex_count || edges[e].target >= vertex_count)
            return 1;
    }
    if (vertex_count == 0) {
        *out = (scc_result){0};
        return 0;
    }
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)vertex_count + 1 > SIZE_MAX / sizeof(size_t) ||
            (uint64_t)edge_count > SIZE_MAX / sizeof(uint32_t)) return 1;
#endif

    int status = 1;
    scc_result result = {.vertex_count = vertex_count};
    size_t *offsets = calloc((size_t)vertex_count + 1, sizeof(*offsets));
    size_t *next = calloc(vertex_count, sizeof(*next));
    uint32_t *neighbors = edge_count ? calloc(edge_count, sizeof(*neighbors)) : NULL;
    uint32_t *index = calloc(vertex_count, sizeof(*index));
    uint32_t *low = calloc(vertex_count, sizeof(*low));
    uint32_t *stack = calloc(vertex_count, sizeof(*stack));
    uint32_t *dfs = calloc(vertex_count, sizeof(*dfs));
    uint8_t *on_stack = calloc(vertex_count, sizeof(*on_stack));
    uint32_t *canonical = calloc(vertex_count, sizeof(*canonical));
    result.component_of = calloc(vertex_count, sizeof(*result.component_of));
    result.members = calloc(vertex_count, sizeof(*result.members));
    if (!offsets || !next || (edge_count && !neighbors) || !index || !low ||
            !stack || !dfs || !on_stack || !canonical ||
            !result.component_of || !result.members) goto cleanup;

    /* CSR adjacency preserves the caller's edge order within each source. */
    for (uint32_t e = 0; e < edge_count; ++e) ++offsets[edges[e].source + 1];
    for (uint32_t v = 0; v < vertex_count; ++v) {
        offsets[v + 1] += offsets[v];
        next[v] = offsets[v];
        index[v] = UINT32_MAX;
        canonical[v] = UINT32_MAX;
    }
    for (uint32_t e = 0; e < edge_count; ++e)
        neighbors[next[edges[e].source]++] = edges[e].target;
    for (uint32_t v = 0; v < vertex_count; ++v) next[v] = offsets[v];

    /* Iterative Tarjan: dfs replaces call frames; stack holds unsettled SCCs. */
    uint32_t serial = 0;
    size_t stack_len = 0;
    size_t depth = 0;
    for (uint32_t root = 0; root < vertex_count; ++root) {
        if (index[root] != UINT32_MAX) continue;
        index[root] = low[root] = serial++;
        stack[stack_len++] = root;
        on_stack[root] = 1;
        dfs[depth++] = root;
        while (depth != 0) {
            uint32_t v = dfs[depth - 1];
            if (next[v] < offsets[v + 1]) {
                uint32_t w = neighbors[next[v]++];
                if (index[w] == UINT32_MAX) {
                    index[w] = low[w] = serial++;
                    stack[stack_len++] = w;
                    on_stack[w] = 1;
                    dfs[depth++] = w;
                } else if (on_stack[w] && index[w] < low[v]) {
                    low[v] = index[w];
                }
                continue;
            }
            if (low[v] == index[v]) {
                uint32_t w;
                do {
                    w = stack[--stack_len];
                    on_stack[w] = 0;
                    result.component_of[w] = result.component_count;
                } while (w != v);
                ++result.component_count;
            }
            --depth;
            if (depth != 0 && low[v] < low[dfs[depth - 1]])
                low[dfs[depth - 1]] = low[v];
        }
    }

    /* First encounter in ascending vertex order gives the smallest member. */
    uint32_t component = 0;
    for (uint32_t v = 0; v < vertex_count; ++v) {
        uint32_t raw = result.component_of[v];
        if (canonical[raw] == UINT32_MAX) canonical[raw] = component++;
        result.component_of[v] = canonical[raw];
    }
    result.offsets = calloc((size_t)result.component_count + 1,
                             sizeof(*result.offsets));
    if (!result.offsets) goto cleanup;
    for (uint32_t v = 0; v < vertex_count; ++v)
        ++result.offsets[result.component_of[v] + 1];
    for (uint32_t c = 0; c < result.component_count; ++c) {
        result.offsets[c + 1] += result.offsets[c];
        next[c] = result.offsets[c];
    }
    for (uint32_t v = 0; v < vertex_count; ++v)
        result.members[next[result.component_of[v]]++] = v;
    *out = result;
    result = (scc_result){0};
    status = 0;

cleanup:
    free(offsets);
    free(next);
    free(neighbors);
    free(index);
    free(low);
    free(stack);
    free(dfs);
    free(on_stack);
    free(canonical);
    free_scc_result(&result);
    return status;
}
