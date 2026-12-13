#pragma once

#include "ordering.h"

/* Borrow the immutable problem; own the resolved relations and their sibling
 * graph. Vertex IDs are Goals [0,G), Stages [G,G+S), items [G+S,G+S+I).
 * parent contains these same IDs, or UINT32_MAX for children of root.
 * Each arc compares two children of the same parent. For a row relation,
 * lift both leaves to the children of their lowest common parent. This also
 * retains helper-mediated constraints on shared container orders.
 * arcs[k] is the lifted form of relations[k]; duplicates/self arcs are kept.
 */
typedef struct {
    const ordering_problem *problem;
    uint32_t vertex_count, relation_count;
    uint32_t *parent;
    ordering_relation *relations;   /* supplied first, then clean-history chains */
    directed_edge *arcs;
} ordering_constraints;

/* Compile supplied history, without selecting or propagating dirt. Preserve
 * relative order by chaining consecutive clean siblings in previous order;
 * dirty/new siblings may be inserted anywhere those constraints permit.
 * Nodes are compared only within the same Stage, row and optional history-chain
 * tag. Independently inherited chains can interleave without reversing either
 * subsequence. Container and child history are independent. Prior ordinals of
 * clean siblings in one comparison frame must be distinct,
 * and clean entries must have history; otherwise return ORDERING_INVALID.
 * Dirty history is only an initialization preference, never a hard relation.
 *
 * problem must be a successfully built immutable problem. Its source/history
 * must remain unchanged. out is non-NULL and zero-initialized; failure leaves
 * it untouched. Cyclic constraints are retained for feasibility to report.
 * The combined vertex count must be less than UINT32_MAX (reserved root ID).
 */
ordering_status build_ordering_constraints(const ordering_problem *problem,
                                           ordering_constraints *out);
void free_ordering_constraints(ordering_constraints *constraints);
