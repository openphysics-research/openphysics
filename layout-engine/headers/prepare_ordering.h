#pragma once

#include "ordering.h"

/* Counted preparation for individual-edge helpers. Owns the
 * two row arrays; borrows source exactly as ordering_problem does. Immutable
 * after construction. No expanded item/connection arrays have been allocated.
 */
typedef struct {
    ordering_source source;
    uint32_t row_count, item_count, connection_count;
    int64_t *row_levels;            /* row_count used entries (capacity V) */
    uint32_t *node_rows;            /* V source-node IDs -> occupied row index */
} ordering_expansion;

/* Sort occupied node levels, retaining their exact int64 values.
 * Numeric empty gaps do not contribute. Parallel edges remain separate.
 * Require valid source maps and a DAG, as in ordering.h;
 * reject non-increasing endpoint levels. Counts must fit the downstream
 * ordering/constraint representation. out is zero-initialized; failure leaves
 * it untouched.
 *
 * Each long edge gets independent first and last interior singleton helpers,
 * and one interval helper for any remaining middle rows, at most three helpers.
 * Coincident rows are merged. A helper's stored row is its first active row;
 * connections join consecutive pieces. The span-aware index interprets their
 * activity intervals. */
ordering_status plan_ordering_expansion(const ordering_source *source,
                                         ordering_expansion *out);
void free_ordering_expansion(ordering_expansion *expansion);

/* Build the counted problem. Every helper belongs to the endpoints' lowest
 * common authored container: Stage, Goal, or root. No SCC
 * containers or left/right relations are inferred from dependency edges.
 *
 * Node item IDs are [0,V), equal to node IDs. Helpers follow in edge-ID order,
 * then increasing row order. Connections follow each chain in the same order.
 * members[e] = e; each helper/connection for edge e uses slice [e,e+1).
 * Optional supplied relations use these IDs and the planned row indices.
 * Horizontal history is borrowed unchanged, including independent child dirt.
 *
 * expansion must be successfully planned and unmodified, with source arrays
 * unchanged. Output owns its prepared arrays; expansion may be freed on return.
 * Source arrays must still outlive the output. out/failure rules as above.
 */
ordering_status prepare_ordering(const ordering_expansion *expansion,
                                  uint32_t relation_count,
                                  const ordering_relation *relations,
                                  ordering_problem *out);
