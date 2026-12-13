#include "../headers/layout_parameters.h"

coordinate_parameters default_coordinate_parameters(void){
    return (coordinate_parameters){
        .node_width = 144, .node_height = 48,
        .node_gap = 24, .row_gap = 48,
        .stage_padding = 12, .stage_header = 24,
        .goal_padding = 24, .goal_header = 32,
        .container_gap = 24,
        .edge_weight = 1, .stage_width_weight = 1, .goal_width_weight = 1,
        .stability_weight = 0, .row_span_weight = 1, .plan_limit = 64
    };
}

layout_parameters default_layout_parameters(void){
    return (layout_parameters){
        .dependency_weight = 1U, .goal_span_weight = 1U,
        .stability_weight = 0U, .search_sweeps = 8U,
        .search_candidates = 4096U,
        .search_policy = ORDERING_POLICY_FORSTER,
        .search_pair_cells = ORDERING_DEFAULT_PAIR_CELLS,
        .search_incidence_pairs = ORDERING_DEFAULT_INCIDENCE_PAIRS,
        .search_graph_arcs = ORDERING_DEFAULT_GRAPH_ARCS,
        .search_exact_children = ORDERING_DEFAULT_EXACT_CHILDREN,
        .search_exact_bytes = ORDERING_DEFAULT_EXACT_BYTES,
        .search_exact_trials = ORDERING_DEFAULT_EXACT_TRIALS,
        .search_forster_visits = ORDERING_DEFAULT_FORSTER_VISITS,
        .routing_cut_straightness_weight = LAYOUT_DEFAULT_CUT_STRAIGHTNESS_WEIGHT,
        .coordinates = default_coordinate_parameters()
    };
}
