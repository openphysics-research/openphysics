#pragma once
#include "passage_coordinates.h"
#include "metric_solver.h"

/* Borrowed stable authored identities, indexed by the producer's source IDs.
 * Lengths are graph.source.graph.vertex_count, graph.source.order.stage_count,
 * graph.source.order.goal_count and graph.source.graph.edge_count. Strings
 * are nonempty and unique within each kind, already checked at the input seam.
 * Wires may be NULL: identity then uses ordered endpoint identities and the
 * occurrence among parallel connections in the original edge array.
 */
typedef struct {
    const char *const *nodes;
    const char *const *stages;
    const char *const *goals;
    const char *const *wires;
} passage_authored_identities;

typedef struct {
    uint32_t variable_count;
    metric_key *variables; /* owned, one nonzero key per metric variable */
    uint32_t region_count, wire_count, external_count;
    metric_key *regions, *wires; /* owned semantic keys for one-generation reuse */
    uint32_t reused_regions, reused_local_coordinates;
} passage_metric_identities;

#ifdef __cplusplus
extern "C" {
#endif

/* Consume matching, intact passage producer results and a metric problem built
 * from them. IDs, slices and readable array lengths follow producer contracts;
 * this operation does not revalidate their topology. Identity arrays are NULL
 * only at zero length, except optional wires. No input pointer is retained.
 * out is non-NULL and zero-initialized; failure leaves it untouched.
 *
 * Keys are numerical correspondence hints, never geometric history or pins.
 * Boundary aliases choose the minimum owner key. Slots use interface + wire;
 * local coordinates use a unique incident-wire star, otherwise the exact local
 * mesh topology and vertex ordinal. Absolute-value auxiliaries use their input
 * coordinate pair and repeated-pair occurrence. Changing these ordinals may
 * change correspondence; the numerical backend still solves the current model.
 * Every hash begins with the `OPPMKEY2` namespace tag.
 *
 * Fresh work is linear in producer arrays except sorting each vertex's
 * incident segments; strict topology hashing is performed only for meshes
 * with ambiguous stars. Results retain semantic region/wire keys for one
 * generation of exact local reuse. Hits still scan their complete local key
 * inputs but skip per-vertex hashing, sorting and temporary star allocation.
 */
passage_status build_passage_metric_identities(const passage_graph *graph,
    const passage_wire_order *order, const passage_rectangles *rectangles,
    const passage_metric_problem *problem,
    const passage_authored_identities *identities,
    passage_metric_identities *out);
/* Optional exact reuse from one intact preceding generation. The previous
 * rectangles, metric and identities must match each other and remain live for
 * this call; no pointer to them is retained. Region keys select candidates,
 * but reuse requires exact comparison of all local key inputs, including
 * semantic wire and external-coordinate keys. A miss builds keys normally.
 * Output owns independent arrays, and the previous owner remains unchanged.
 */
passage_status build_passage_metric_identities_after(const passage_graph *graph,
    const passage_wire_order *order, const passage_rectangles *rectangles,
    const passage_metric_problem *problem,
    const passage_authored_identities *identities,
    const passage_rectangles *previous_rectangles,
    const passage_metric_problem *previous_problem,
    const passage_metric_identities *previous_identities,
    passage_metric_identities *out);
void free_passage_metric_identities(passage_metric_identities *identities);

#ifdef __cplusplus
}
#endif
