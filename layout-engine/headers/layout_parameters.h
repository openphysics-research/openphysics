#pragma once
#include <stddef.h>
#include <stdint.h>

#include "ordering_limits.h"

enum {
    LAYOUT_DEFAULT_CUT_STRAIGHTNESS_WEIGHT = 4
};

/* Coordinate metrics are layout ticks, not pixels. All encoded metrics are
 * nonnegative signed 64-bit values; the passage metric needs positive node
 * dimensions. The engine reads the node dimensions and, for its default
 * options, the padding and header heights. The request format carries the
 * other fields, which no engine code reads. */
typedef struct {
    int64_t node_width, node_height;
    int64_t node_gap, row_gap;
    int64_t stage_padding, stage_header;
    int64_t goal_padding, goal_header;
    int64_t container_gap;
    uint32_t edge_weight, stage_width_weight, goal_width_weight, stability_weight;
    uint32_t row_span_weight;
    uint32_t plan_limit;
} coordinate_parameters;

coordinate_parameters default_coordinate_parameters(void);

typedef struct {
    uint32_t dependency_weight;
    uint32_t goal_span_weight;
    uint32_t stability_weight;
    uint32_t search_sweeps;
    uint32_t search_candidates;
    coordinate_parameters coordinates;
    uint32_t search_policy;
    uint32_t search_pair_cells;
    uint32_t search_incidence_pairs;
    uint32_t search_graph_arcs;
    uint32_t search_exact_children;
    uint32_t search_exact_bytes;
    uint32_t search_exact_trials;
    uint32_t search_forster_visits;
    uint32_t routing_cut_straightness_weight;
} layout_parameters;

layout_parameters default_layout_parameters(void);
