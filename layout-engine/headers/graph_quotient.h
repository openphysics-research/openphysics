#pragma once
#include "graph_partition.h"

typedef struct {
    uint32_t vertex_count;     /* input part_count; includes empty parts */
    uint32_t edge_count;
    directed_edge *edges;      /* unique part pairs, sorted source/target */
    uint32_t *member_offsets;  /* edge_count + 1 entries, even when empty */
    uint32_t *members;         /* member_offsets[edge_count] source edge IDs */
} graph_quotient;

/*
 * Collapse a valid, completed graph_partition. Quotient vertex IDs are its
 * partition IDs. Only crossing edges contribute; the result has no self-edges
 * but may have directed cycles, even when the source graph is a DAG.
 * Each source crossing edge ID occurs exactly once in members, grouped by
 * quotient edge and ascending within each group. Parallel edges retain their
 * distinct source IDs. No SCC computation or graph validation is repeated.
 *
 * out must be non-NULL and zero-initialized. Return 0 on success, 1 on an
 * unrepresentable allocation size or allocation failure; failure leaves out
 * untouched. The result owns all its arrays and borrows no input storage.
 * Source edge IDs refer to partition->graph; retain that graph separately if
 * they will be used to look up source endpoints. Zero-length arrays are NULL,
 * except member_offsets, which always has its terminal entry.
 */
int build_graph_quotient(const graph_partition *partition, graph_quotient *out);

/* Borrow the owned topology. The quotient must outlive the returned view. */
directed_graph_view quotient_graph_view(const graph_quotient *quotient);

/* Release owned arrays and reset the result. */
void free_graph_quotient(graph_quotient *quotient);
