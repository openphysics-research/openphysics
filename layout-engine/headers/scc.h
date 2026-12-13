#pragma once
#include "directed_graph.h"

/* Vertex indices are local to the graph supplied to scc_compute. */
typedef struct {
    uint32_t vertex_count;
    uint32_t component_count;
    uint32_t *component_of; /* vertex_count entries */
    uint32_t *offsets;      /* component_count + 1 entries, unless empty */
    uint32_t *members;      /* vertex_count entries */
} scc_result;

/*
 * Components are ordered by smallest member; each member slice is ascending.
 * Input edges may include loops/duplicates and need not be sorted.
 * Returns 0 on success, 1 on invalid endpoints or allocation failure.
 * out must be zero-initialized; failure leaves it untouched.
 */
int scc_compute(uint32_t vertex_count, uint32_t edge_count,
                const directed_edge *edges, scc_result *out);
void free_scc_result(scc_result *result);
