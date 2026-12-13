#pragma once
#include "passage_shape.h"
#include "coordinate_assignment.h"
#include "network_simplex.h"

/* Integer metric ticks. Defaults use eight ticks per unit, so half
 * port pitches and centers remain exact. All tuning constants live here. */
typedef struct {
    int64_t passage_width, passage_height, event_gap, opening, wire_gap;
    int64_t wire_wall_gap; /* Interior wall clearance and interface end margins. */
    int64_t outer_width_weight, outer_height_weight, container_width_weight;
    int64_t alignment_weight, wire_length_weight, node_center_weight;
    int64_t wire_straightness_weight, cut_straightness_weight;
    int64_t stage_padding, stage_header, goal_padding, goal_header;
} passage_metric_parameters;
passage_metric_parameters default_passage_metric_parameters(void);

typedef struct {
    level_problem linear;
    uint32_t object_count, point_count, disk_count;
    uint32_t *object_sides; /* 4 per object: left,right,bottom,top variable IDs */
    uint32_t *point_offsets; /* disk_count+1, mesh vertex slices */
    uint32_t *point_variables; /* 2 per point: x,y variable IDs */
    /* Inequality slices, disk_count+1. Each wire segment emits two soft
     * perpendicular bounds then positive length. A nontrivial cut emits the
     * same soft bounds when cut alignment is enabled. Real boundaries emit
     * only positive length here and additionally a perpendicular equality.
     * Rows before these slices also include interior wire clearance from
     * region walls, alongside boundary/port/objective bounds. */
    uint32_t *segment_constraints;
    uint32_t *segment_equalities; /* same disk slices in linear.equalities */
    unsigned char soft_cut_alignment; /* determines optional diagnostic rows */
} passage_metric_problem;
typedef struct {
    uint32_t object_count, point_count;
    coordinate_rect *objects; /* zero for empty containers; graph retains presence */
    coordinate_point *points; /* same disk/vertex slices as metric_problem */
    network_simplex_result solver;
} passage_geometry;

/* Fresh-layout metric encoder. Graph, wire order and rectangles are matching
 * valid outputs of the preceding passage producers; their IDs, CSR slices and
 * readable arrays obey those producer contracts. This is not a deserializer.
 * All constructors take a non-NULL zero-initialized out and leave it untouched
 * on failure. Selected segment directions retain positive longitudinal length;
 * wire axis alignment is a preference, so solved wire pieces may be slanted.
 * Real boundaries retain hard axis alignment; artificial cuts have no axis
 * equality, but prefer alignment with independently weighted perpendicular
 * displacement (zero cut weight omits the term). Wire-incident vertices away
 * from real region boundaries clear all four walls by at least wire_wall_gap;
 * signed-progress paths may imply some of those bounds when wire_wall_gap <=
 * wire_gap. Interface end margins use wire_wall_gap; adjacent port pitch and
 * positive segment progress retain wire_gap. All ports share coordinate
 * variables on both sides. The objective sums the weighted terms of
 * passage_metric_parameters, among them wire and cut perpendicular-displacement
 * penalties. Absolute differences use an
 * auxiliary common upper bound, allowing
 * the existing difference-constraint network simplex to solve exactly.
 * Supplied node sizes are positive. Nodes on one occupied
 * row have the same height (the symbolic node-close event is shared), and
 * node dimensions and wire_gap must be even to represent centered bundles exactly.
 * No history/dirty records are consumed or inferred in this fresh-layout API.
 */
passage_status build_passage_metric_problem(const passage_graph *graph,
    const passage_wire_order *order, const passage_rectangles *rectangles,
    const coordinate_size *node_sizes, const passage_metric_parameters *parameters,
    passage_metric_problem *out);
void free_passage_metric_problem(passage_metric_problem *problem);
/* Decode a segment bound for diagnostics. part is 0/1 for wire/cut soft
 * bounds or a real-boundary equality's forward/reverse witness, and 2 for
 * positive length. Rows from linear.constraint_count on name equality
 * witnesses: constraint_count+2*i is equality i forward, +1 its reverse.
 * Returns zero for bounds from other emission sites. */
int passage_metric_segment(const passage_metric_problem *problem,
    const passage_rectangles *rectangles, uint32_t row,
    uint32_t *region, uint32_t *segment, uint32_t *part);
/* problem is the intact metric output. Both solvers and the shared decoder
 * consume that LP. */
passage_status solve_passage_coordinates(const passage_graph *graph,
    const passage_metric_problem *problem, passage_geometry *out);
/* Check an independently solved original metric certificate and materialize
 * its geometry. Success transfers solved's arrays into out and zeroes solved.
 * Failure leaves both owners untouched. This is the shared decoder for the
 * existing C solver and the persisted-basis backend. */
passage_status build_passage_geometry(const passage_graph *graph,
    const passage_metric_problem *problem, network_simplex_result *solved,
    passage_geometry *out);
void free_passage_geometry(passage_geometry *geometry);
