#pragma once
#include <stdint.h>

typedef struct {
    uint32_t source;
    uint32_t target;
} directed_edge;

/* Borrowed topology: endpoints are in [0, vertex_count); edge IDs index edges.
 * The edge array must remain alive and unchanged while its views are used.
 * Loops, parallel edges and arbitrary edge order are allowed.
 */
typedef struct {
    uint32_t vertex_count;
    uint32_t edge_count;
    const directed_edge *edges; /* edge_count entries; may be NULL when empty */
} directed_graph_view;

/* Borrowed selection. IDs refer to graph, not to positions in these lists.
 * Vertex/edge IDs are unique within each list; selected edges have both
 * endpoints selected. A selection need not include every edge between its
 * vertices. The partition builder returns induced subgraphs, which do.
 * ID arrays must remain alive and unchanged; empty lists may be NULL.
 */
typedef struct {
    directed_graph_view graph;
    uint32_t vertex_count;
    const uint32_t *vertex_ids;
    uint32_t edge_count;
    const uint32_t *edge_ids;
} subgraph_view;
