#pragma once

#include "directed_graph.h"

typedef enum {
    LOCAL_ORDERING_OK = 0,
    LOCAL_ORDERING_LIMIT,
    LOCAL_ORDERING_RANGE,
    LOCAL_ORDERING_NO_MEMORY,
    LOCAL_ORDERING_INVALID
} local_ordering_status;

typedef struct {
    uint32_t child, position, weight;
} local_ordering_incidence;

/* Borrowed one-sided ordering problem. Children are indivisible blocks whose
 * interiors are fixed; positions index one fixed opposite row, left to right.
 * Incidences retain multiplicity: equal positions share an endpoint and do not
 * cross. Weights are positive; crossing two incidences costs their product.
 * Empty incidence lists are allowed, including for children absent from the
 * moving row. No hierarchy, physical coordinates or source IDs are needed.
 *
 * Precedences are mandatory child-before-child arcs, with endpoints in range.
 * initial_order is a feasible permutation of all children, NOT extra arcs.
 * Arrays remain alive and unchanged while the view is used. Counts may be
 * zero, with NULL arrays. No pair-cost matrix or solver result is built here.
 */
typedef struct {
    uint32_t child_count, position_count, incidence_count, precedence_count;
    const local_ordering_incidence *incidences;
    const directed_edge *precedences;
    const uint32_t *initial_order;
} local_ordering_problem;
