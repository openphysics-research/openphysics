#include "../headers/graph_partition.h"

#include <stddef.h>
#include <stdlib.h>

void free_graph_partition(graph_partition *partition){
    if (partition == NULL) return;
    free(partition->part_of);
    free(partition->vertex_offsets);
    free(partition->vertices);
    free(partition->internal_edge_offsets);
    free(partition->internal_edges);
    free(partition->crossing_edges);
    *partition = (graph_partition){0};
}

int build_graph_partition(directed_graph_view graph, uint32_t part_count,
                          const uint32_t *part_of, graph_partition *out){
#if SIZE_MAX <= UINT32_MAX
    /* All owned/work arrays contain uint32_t; offsets need one extra entry. */
    if ((uint64_t)part_count + 1 > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)graph.vertex_count > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)graph.edge_count > SIZE_MAX / sizeof(uint32_t)) return 1;
#endif

    int status = 1;
    graph_partition result = {.graph = graph, .part_count = part_count};
    uint32_t *next = part_count ? malloc((size_t)part_count * sizeof(*next)) : NULL;
    result.vertex_offsets = calloc((size_t)part_count + 1, sizeof(*result.vertex_offsets));
    result.internal_edge_offsets = calloc((size_t)part_count + 1, sizeof(*result.internal_edge_offsets));
    result.part_of = graph.vertex_count ? malloc((size_t)graph.vertex_count * sizeof(*result.part_of)) : NULL;
    result.vertices = graph.vertex_count ? malloc((size_t)graph.vertex_count * sizeof(*result.vertices)) : NULL;
    if ((part_count && !next) || !result.vertex_offsets || !result.internal_edge_offsets ||
        (graph.vertex_count && (!result.part_of || !result.vertices))) goto cleanup;

    /* Count members and retain the supplied map. */
    for (uint32_t v = 0; v < graph.vertex_count; ++v) {
        uint32_t p = part_of[v];
        if (p >= part_count) goto cleanup;
        result.part_of[v] = p;
        ++result.vertex_offsets[p + 1];
    }
    for (uint32_t e = 0; e < graph.edge_count; ++e) {
        uint32_t p = result.part_of[graph.edges[e].source];
        uint32_t q = result.part_of[graph.edges[e].target];
        if (p == q) ++result.internal_edge_offsets[p + 1];
        else ++result.crossing_edge_count;
    }

    /* Counts become slice boundaries; one cursor per part fills the slices. */
    for (uint32_t p = 0; p < part_count; ++p) {
        result.vertex_offsets[p + 1] += result.vertex_offsets[p];
        result.internal_edge_offsets[p + 1] += result.internal_edge_offsets[p];
        next[p] = result.vertex_offsets[p];
    }
    uint32_t internal_count = result.internal_edge_offsets[part_count];
    result.internal_edges = internal_count ? malloc((size_t)internal_count * sizeof(*result.internal_edges)) : NULL;
    result.crossing_edges = result.crossing_edge_count
        ? malloc((size_t)result.crossing_edge_count * sizeof(*result.crossing_edges)) : NULL;
    if ((internal_count && !result.internal_edges) ||
        (result.crossing_edge_count && !result.crossing_edges)) goto cleanup;

    for (uint32_t v = 0; v < graph.vertex_count; ++v) {
        uint32_t p = result.part_of[v];
        result.vertices[next[p]++] = v;
    }
    for (uint32_t p = 0; p < part_count; ++p) next[p] = result.internal_edge_offsets[p];
    uint32_t crossing = 0;
    for (uint32_t e = 0; e < graph.edge_count; ++e) {
        uint32_t p = result.part_of[graph.edges[e].source];
        uint32_t q = result.part_of[graph.edges[e].target];
        if (p == q) result.internal_edges[next[p]++] = e;
        else result.crossing_edges[crossing++] = e;
    }

    *out = result;
    result = (graph_partition){0};
    status = 0;
cleanup:
    free(next);
    free_graph_partition(&result);
    return status;
}

subgraph_view partition_subgraph(const graph_partition *partition, uint32_t part){
    uint32_t v = partition->vertex_offsets[part];
    uint32_t e = partition->internal_edge_offsets[part];
    return (subgraph_view){
        .graph = partition->graph,
        .vertex_count = partition->vertex_offsets[part + 1] - v,
        .vertex_ids = partition->vertices ? partition->vertices + v : NULL,
        .edge_count = partition->internal_edge_offsets[part + 1] - e,
        .edge_ids = partition->internal_edges ? partition->internal_edges + e : NULL
    };
}
