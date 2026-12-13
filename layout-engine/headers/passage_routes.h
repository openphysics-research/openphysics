#pragma once
#include "passage_graph.h"

/* Inputs are matching, intact producer results, with readable arrays and valid
 * IDs/CSR slices. out is non-NULL and zero-initialized; failure leaves it
 * untouched. Free functions release owned arrays and reset the record. */

typedef struct {
    uint32_t vertical_reversal, horizontal_reversal, quarter_turn;
    /* Nonzero: lower endpoint uses TOP, upper endpoint BOTTOM. Non-self
     * connected nodes must have distinct rows. Zero permits all sides. */
    unsigned char top_bottom_only;
} passage_route_parameters;
passage_route_parameters default_passage_route_parameters(void);

/* The unique source -> LCA -> target containment chain. Ranks outside the
 * chain are NONE. Reuse the buffers only with the same intact graph. */
typedef struct {
    uint32_t *ranks, *source_chain, *target_chain;
    uint32_t source_scope_count, target_scope_count;
} passage_route_chain;
passage_status build_passage_route_chain(const passage_graph *graph,
    uint32_t source, uint32_t target, passage_route_chain *chain);
void free_passage_route_chain(passage_route_chain *chain);
int passage_route_gate_allowed(const passage_graph *graph, const uint32_t *ranks,
    uint32_t source, uint32_t target, const passage_route_parameters *parameters,
    uint32_t interface_id, int native);

typedef struct {
    uint32_t wire_count, step_count;
    uint32_t *offsets, *darts; /* per-wire interface crossings, directed from source */
    uint64_t *cost; /* includes desired vertical direction at both ends */
    uint64_t states_settled, transitions;
} passage_routes;

/* Independent finite-history Dijkstra. Container interfaces are directed along
 * the unique source -> LCA -> target containment chain. Other containers are
 * closed. The default mask fixes endpoint sides by vertical row order;
 * interior reversals remain a soft cost. No per-wire helpers, obstacle
 * coordinates or other routes enter the search. Costs include crossing normals
 * and a forced N/S leg between disjoint vertical-wall event bands; overlapping
 * bands add no such leg.
 * Histories retain the incoming dart and last sign on each axis. Horizontal
 * ordinal bands do not establish physical x order across different rows.
 * Removes any closed subwalk in an optimal state path, then rescores it.
 * Edge-array indices are stable wire IDs, including parallel connections. */
passage_status route_passage_wires(const passage_graph *graph,
    const passage_route_parameters *parameters, passage_routes *out);
void free_passage_routes(passage_routes *routes);

typedef struct {
    uint32_t interface_count, incidence_count;
    uint32_t *offsets, *wires; /* interface slices, CCW at its from region */
} passage_wire_order;

/* Ordered-bundles vertex elimination/reconstruction.
 * Reading a slice at the to region reverses it. Node regions are terminals;
 * passage regions are eliminated. Original paths and embedding stay fixed. */
passage_status order_passage_wires(const passage_graph *graph,
    const passage_routes *routes, passage_wire_order *out);
void free_passage_wire_order(passage_wire_order *order);
