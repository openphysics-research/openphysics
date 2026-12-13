#include "../headers/layout_parameters.h"

#include <assert.h>

static void assert_coordinates_equal(const coordinate_parameters *left,
                                     const coordinate_parameters *right){
    assert(left->node_width == right->node_width);
    assert(left->node_height == right->node_height);
    assert(left->node_gap == right->node_gap);
    assert(left->row_gap == right->row_gap);
    assert(left->stage_padding == right->stage_padding);
    assert(left->stage_header == right->stage_header);
    assert(left->goal_padding == right->goal_padding);
    assert(left->goal_header == right->goal_header);
    assert(left->container_gap == right->container_gap);
    assert(left->edge_weight == right->edge_weight);
    assert(left->stage_width_weight == right->stage_width_weight);
    assert(left->goal_width_weight == right->goal_width_weight);
    assert(left->stability_weight == right->stability_weight);
    assert(left->row_span_weight == right->row_span_weight);
    assert(left->plan_limit == right->plan_limit);
}

int main(void){
    const coordinate_parameters coordinate_defaults = default_coordinate_parameters();
    const layout_parameters defaults = default_layout_parameters();
    assert(defaults.dependency_weight == 1U && defaults.goal_span_weight == 1U
           && defaults.stability_weight == 0U && defaults.search_sweeps == 8U
           && defaults.search_candidates == 4096U
           && defaults.search_policy == ORDERING_POLICY_FORSTER
           && defaults.search_pair_cells == ORDERING_DEFAULT_PAIR_CELLS
           && defaults.search_incidence_pairs == ORDERING_DEFAULT_INCIDENCE_PAIRS
           && defaults.search_graph_arcs == ORDERING_DEFAULT_GRAPH_ARCS
           && defaults.search_exact_children == ORDERING_DEFAULT_EXACT_CHILDREN
           && defaults.search_exact_bytes == ORDERING_DEFAULT_EXACT_BYTES
           && defaults.search_exact_trials == ORDERING_DEFAULT_EXACT_TRIALS
           && defaults.search_forster_visits == ORDERING_DEFAULT_FORSTER_VISITS
           && defaults.routing_cut_straightness_weight == 4U);
    assert_coordinates_equal(&defaults.coordinates, &coordinate_defaults);
    assert(defaults.coordinates.plan_limit == 64U);
    return 0;
}
