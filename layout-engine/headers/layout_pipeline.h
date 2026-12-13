#pragma once
#include "rank_relation.h"
#include "layout_history.h"
#include "passage_coordinates.h"

typedef struct {
    layout_parameters assignment;
    passage_route_parameters routing;
    passage_metric_parameters metric;
    /* Request-format mode field; the runner accepts only 1: retained vertical
     * start order, full rerouting, free coordinates. The previous numerical
     * basis remains a solver hint. */
    int retain_vertical_start_order;
} layout_pipeline_options;
/* Additive levels, endpoint-span helpers during Forster search, then
 * authored-only passage construction. Exact search is the other accepted
 * search policy. Node sizes come from assignment.coordinates; passage
 * spacing/headers/objective come from metric. The defaults copy coordinate
 * padding/headers into metric. */
layout_pipeline_options default_layout_pipeline_options(void);

typedef enum {
    LAYOUT_ANALYSIS,
    LAYOUT_LEVELS,
    LAYOUT_ORDER,
    LAYOUT_PASSAGES,
    LAYOUT_PATHS,
    LAYOUT_WIRE_ORDER,
    LAYOUT_SUBDIVISION,
    LAYOUT_SHAPE,
    LAYOUT_RECTANGLES,
    LAYOUT_METRIC,
    LAYOUT_SOLVE,
    LAYOUT_PHASE_COUNT
} layout_pipeline_phase;
const char *layout_pipeline_phase_name(layout_pipeline_phase phase);
typedef struct {
    layout_pipeline_phase phase;
    int status;
} layout_pipeline_error;

/* One heap-stable generation. All arrays are owned; internal views borrow only
 * other members of this owner. Do not copy/move this struct. A successful next
 * generation retains no pointers to the previous one or to caller input arrays.
 * Keep it intact while computing a successor. Publication is the caller's job. */
typedef struct {
    layout_pipeline_options options;
    rank_relation rank;
    layout_hierarchy hierarchy;
    hierarchical_assignment_result levels;
    hierarchical_assignment_dirt level_dirt; /* selected vertical permissions */
    horizontal_order_result order;
    int order_fixed;
    directed_edge *semantic_edges;
    coordinate_size *node_sizes;
    passage_graph passages;
    passage_routes routes;
    passage_wire_order wires;
    passage_subdivision subdivision;
    passage_shape shape;
    passage_rectangles rectangles;
    passage_metric_problem metric;
    passage_geometry geometry;
} layout_pipeline_result;

/* Optional numerical backend, called exactly once after the metric is
 * complete. It must certify the full LP using build_passage_geometry.
 * A native-backend caller owns its retained basis separately; it is a numerical
 * hint, not placement history. NULL selects the existing C solver. */
typedef passage_status (*layout_metric_solver)(void *context, const passage_graph *graph,
                                               const passage_wire_order *wires,
                                               const passage_rectangles *rectangles,
                                               const passage_metric_problem *metric,
                                               passage_geometry *out);

/* current is a valid imported/fixture graph. previous and changes are either
 * both NULL (fresh) or a successful prior result and the matching authored edit
 * correspondence for these generations. Topology/identity validity is the import
 * seam's responsibility. Options are already loaded. Changed options affect free
 * placements; they do not implicitly release clean history. History retains
 * start comparisons; it pins no numeric level and no coordinate. To drop all
 * history, use a fresh call. Source graph dirt is not a placement permission
 * mask here.
 *
 * Owns candidate output on success; *out is initially NULL. Failure frees the
 * candidate and leaves previous and *out unchanged, reporting the failed phase
 * and that producer's status. No fallback/retry/implicit all-dirty restart. */
int build_layout_pipeline(const graph_data *current, const layout_pipeline_result *previous,
                          const layout_changes *changes, const layout_pipeline_options *options,
                          layout_metric_solver solve, void *solver_context,
                          layout_pipeline_result **out, layout_pipeline_error *error);
void free_layout_pipeline(layout_pipeline_result *result);
