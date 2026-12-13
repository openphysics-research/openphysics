#include "../headers/layout_parameters.h"
#include "../headers/ordering_search.h"
#include "../headers/ordering_policy.h"

#include <assert.h>

int main(void){
    const layout_parameters parameters = default_layout_parameters();
    const ordering_search_options search = default_ordering_search_options();
    const ordering_policy_options policy = default_ordering_policy_options();

    assert(parameters.search_sweeps == search.sweep_limit);
    assert(parameters.search_candidates == search.candidate_limit);
    assert(parameters.search_policy == ORDERING_POLICY_FORSTER);
    assert(parameters.search_pair_cells == policy.preferences.pair_cells);
    assert(parameters.search_incidence_pairs == policy.preferences.incidence_pairs);
    assert(parameters.search_graph_arcs == policy.preferences.graph_arcs);
    assert(parameters.search_exact_children == policy.exact.children);
    assert(parameters.search_exact_bytes == policy.exact.workspace_bytes);
    assert(parameters.search_exact_trials == policy.exact.append_trials);
    assert(parameters.search_forster_visits == policy.forster_visits);
    return 0;
}
