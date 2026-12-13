#pragma once
#include "data_structures.h"
#include "scc.h"

typedef struct {
    uint32_t node_count;
    uint32_t edge_count;
    scc_result components;
    uint8_t *feedback;     /* edge_count entries: 0 or 1 */
    directed_edge *arcs;   /* one rank arc per original edge index */
    uint32_t *internal_edge_offsets; /* component_count + 1, unless empty */
    uint32_t *internal_edges;        /* ascending edge IDs in each SCC */
} rank_relation;

/*
 * Reads active nodes/edges only. Graph edges must be unique, loop-free, and
 * in imported (top, bottom) order; these are input preconditions established
 * by import or fixture construction.
 * Semantic direction remains in graph->edgeArr; arcs are a separate result.
 * Returns 0 on success, 1 on missing required pointers, invalid endpoints,
 * self-dependencies, or allocation failure. Does not revalidate ordering.
 * out must be zero-initialized; failure leaves it untouched.
 */
int build_rank_relation(const graph_data *graph, rank_relation *out);
void free_rank_relation(rank_relation *result);
