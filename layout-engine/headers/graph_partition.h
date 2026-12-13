#pragma once
#include "directed_graph.h"

typedef struct {
    directed_graph_view graph;       /* borrowed source topology */
    uint32_t part_count;
    uint32_t *part_of;               /* owned copy: graph.vertex_count entries */
    uint32_t *vertex_offsets;        /* part_count + 1 entries, including empty input */
    uint32_t *vertices;              /* graph.vertex_count source vertex IDs */
    uint32_t *internal_edge_offsets; /* part_count + 1 entries */
    uint32_t *internal_edges;        /* internal_edge_offsets[part_count] edge IDs */
    uint32_t crossing_edge_count;
    uint32_t *crossing_edges;        /* crossing_edge_count source edge IDs */
} graph_partition;

/*
 * Index a supplied partition of a valid graph; no DAG/SCC analysis is done.
 * part_of addresses graph.vertex_count entries; it may be NULL when empty.
 * Each partition ID must be less than part_count. Empty partitions are kept.
 * Members in each slice and crossing_edges are ascending source IDs.
 * Each edge appears exactly once, either internal to a part or crossing parts.
 * Owned zero-length ID arrays are NULL; offset arrays always have a sentinel.
 *
 * out must be non-NULL and zero-initialized. Return 0 on success, 1 on an
 * invalid partition ID, unrepresentable allocation size or allocation failure.
 * Failure leaves out untouched. The caller may release the input part_of
 * after the call; source topology must outlive the result and its views.
 */
int build_graph_partition(directed_graph_view graph, uint32_t part_count,
                          const uint32_t *part_of, graph_partition *out);

/* Constant-time borrowed view. Requires a successful result and part < part_count.
 * Freeing the partition invalidates the returned member lists.
 */
subgraph_view partition_subgraph(const graph_partition *partition, uint32_t part);

/* Release owned arrays and reset the result. Does not free source topology. */
void free_graph_partition(graph_partition *partition);
