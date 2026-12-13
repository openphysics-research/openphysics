#include "../headers/graph_quotient.h"

#include <stdlib.h>

typedef struct {
    uint32_t source;
    uint32_t target;
    uint32_t edge;
} projected_edge;

static int compare_projected_edges(const void *left, const void *right){
    const projected_edge *a = left, *b = right;
    if (a->source != b->source) return a->source < b->source ? -1 : 1;
    if (a->target != b->target) return a->target < b->target ? -1 : 1;
    return (a->edge > b->edge) - (a->edge < b->edge);
}

void free_graph_quotient(graph_quotient *quotient){
    if (quotient == NULL) return;
    free(quotient->edges);
    free(quotient->member_offsets);
    free(quotient->members);
    *quotient = (graph_quotient){0};
}

int build_graph_quotient(const graph_partition *partition, graph_quotient *out){
    uint32_t count = partition->crossing_edge_count;
#if SIZE_MAX <= UINT32_MAX
    /* Projected records are larger than edge/member entries; offsets add a sentinel. */
    if ((uint64_t)count > SIZE_MAX / sizeof(projected_edge) ||
        (uint64_t)count + 1 > SIZE_MAX / sizeof(uint32_t)) return 1;
#endif

    int status = 1;
    graph_quotient result = {.vertex_count = partition->part_count};
    projected_edge *projected = count ? malloc((size_t)count * sizeof(*projected)) : NULL;
    if (count && !projected) goto cleanup;

    /* Project only crossing edges, leaving the source graph and partition intact. */
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t e = partition->crossing_edges[i];
        directed_edge edge = partition->graph.edges[e];
        projected[i] = (projected_edge){
            partition->part_of[edge.source], partition->part_of[edge.target], e
        };
    }
    if (count > 1) qsort(projected, count, sizeof(*projected), compare_projected_edges);

    /* Count distinct pairs to allocate the exact output sizes. */
    for (uint32_t i = 0; i < count; ++i) {
        if (i == 0 || projected[i].source != projected[i - 1].source ||
            projected[i].target != projected[i - 1].target) ++result.edge_count;
    }
    result.edges = result.edge_count
        ? malloc((size_t)result.edge_count * sizeof(*result.edges)) : NULL;
    result.member_offsets = malloc(((size_t)result.edge_count + 1) * sizeof(*result.member_offsets));
    result.members = count ? malloc((size_t)count * sizeof(*result.members)) : NULL;
    if ((result.edge_count && !result.edges) || !result.member_offsets ||
        (count && !result.members)) goto cleanup;

    uint32_t q = 0;
    for (uint32_t i = 0; i < count; ++i) {
        if (i == 0 || projected[i].source != projected[i - 1].source ||
            projected[i].target != projected[i - 1].target) {
            result.edges[q] = (directed_edge){projected[i].source, projected[i].target};
            result.member_offsets[q++] = i;
        }
        result.members[i] = projected[i].edge;
    }
    result.member_offsets[result.edge_count] = count;

    *out = result;
    result = (graph_quotient){0};
    status = 0;
cleanup:
    free(projected);
    free_graph_quotient(&result);
    return status;
}

directed_graph_view quotient_graph_view(const graph_quotient *quotient){
    return (directed_graph_view){quotient->vertex_count, quotient->edge_count, quotient->edges};
}
