#ifdef NDEBUG
#error "incremental_assignment.test.c requires active assertions"
#endif
#include "../headers/hierarchical_assignment.h"
#include "../headers/simplex_assignment.h"
#include "../headers/linear_assignment.h"

#include <assert.h>
#include <string.h>

static local_assignment_status assign_nodes(uint32_t count, uint32_t edge_count,
    const directed_edge *edges, const assignment_history *history,
    const layout_parameters *parameters, local_assignment_result *result){
    assert(count <= 8 && edge_count <= 8);
    uint32_t ids[8], edge_ids[8];
    local_assignment_node nodes[8];
    for (uint32_t i = 0; i < count; ++i) {
        ids[i] = i;
        nodes[i] = (local_assignment_node){i,0,0,0};
    }
    for (uint32_t i = 0; i < edge_count; ++i) edge_ids[i] = i;
    directed_graph_view graph = {count,edge_count,edges};
    subgraph_view dependencies = {graph,count,ids,edge_count,edge_ids};
    local_assignment_problem problem = {0};
    local_assignment_status status = build_local_assignment_problem(graph,ids,dependencies,nodes,history,&problem);
    if (status == LOCAL_ASSIGNMENT_OK) status = assign_levels_simplex(&problem,parameters,result);
    free_local_assignment_problem(&problem);
    return status;
}

static void stability_rebases_child_placements(void){
    const directed_edge edges[] = {{0,1},{1,2}};
    const uint32_t node_stage[] = {0,0,1}, stage_goal[] = {0,0};
    layout_hierarchy hierarchy = {0};
    assert(build_layout_hierarchy((directed_graph_view){3,2,edges},2,node_stage,1,stage_goal,&hierarchy) == 0);
    const layout_parameters parameters = {.dependency_weight=1,.goal_span_weight=1,.stability_weight=4};
    const assignment_history nodes[] = {{0,0,1},{5,1,1},{0,1,1}};
    const assignment_history stages[] = {{0,1,1},{6,1,1}}, goals[] = {{0,1,1}};
    const hierarchical_assignment_history history = {nodes,stages,goals};
    hierarchical_assignment_result result = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy,&parameters,assign_levels_simplex,&history,&result, NULL) == LOCAL_ASSIGNMENT_OK);
    assert(result.node_origins[0] == 4 && result.node_origins[1] == 0);
    assert(result.stage_origins[0] == 4 && result.goal_origin == 4);
    assert(result.stage_scc_offsets[0] == 0 && result.stage_scc_offsets[1] == 2);
    assert(result.node_levels[1]+result.goal_origin == 5);
    assert(result.node_levels[2]+result.goal_origin == 6);
    assert(nodes[1].previous == 5 && stages[1].previous == 6);

    /* The new canonical snapshot is reusable verbatim on the next invocation. */
    assignment_history next_nodes[3], next_stages[2], next_goals[1];
    for (uint32_t i=0;i<3;++i) next_nodes[i]=(assignment_history){result.node_local_levels[i],1,0};
    for (uint32_t i=0;i<2;++i) next_stages[i]=(assignment_history){result.stage_scc_offsets[i],1,0};
    next_goals[0]=(assignment_history){result.goal_scc_offsets[0],1,0};
    const hierarchical_assignment_history next={next_nodes,next_stages,next_goals};
    hierarchical_assignment_result repeated={0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy,&parameters,assign_levels_simplex,&next,&repeated, NULL)==LOCAL_ASSIGNMENT_OK);
    assert(repeated.goal_origin==0);
    assert(memcmp(result.node_levels,repeated.node_levels,3*sizeof(int64_t))==0);
    free_hierarchical_assignment_result(&repeated);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);
}

static void empty_scopes_with_history(void){
    const uint32_t node_stage[] = {1}, stage_goal[] = {0,0,1};
    layout_hierarchy hierarchy = {0};
    assert(build_layout_hierarchy((directed_graph_view){1,0,NULL},3,node_stage,2,stage_goal,&hierarchy) == 0);
    const layout_parameters parameters = {.dependency_weight=1,.goal_span_weight=1,.stability_weight=4};
    const assignment_history nodes[] = {{5,1,0}};
    const assignment_history stages[] = {{0,1,0},{8,1,0},{0,1,0}};
    const assignment_history goals[] = {{9,1,0},{0,1,0}};
    const hierarchical_assignment_history history = {nodes,stages,goals};
    hierarchical_assignment_result result = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy,&parameters,assign_levels_simplex,&history,&result, NULL) == LOCAL_ASSIGNMENT_OK);
    assert(result.node_levels[0] == 0 && result.goal_origin == 22);
    assert(result.node_origins[1] == 5 && result.stage_origins[0] == 13);
    assert(result.stage_scc_offsets[0] == 0 && result.stage_scc_offsets[2] == 0);
    assert(result.goal_scc_offsets[1] == 0 && result.stage_origins[1] == 0);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);
}

static int64_t absolute(int64_t value){ return value < 0 ? -value : value; }

static void stability_score_oracle(void){
    const directed_edge edges[] = {{0,1},{1,2}};
    assignment_history history[] = {{0,1,1},{3,1,1},{5,1,1}};
    for (uint32_t weight = 0; weight <= 4; ++weight) {
        layout_parameters parameters = {.dependency_weight=1,.goal_span_weight=1,.stability_weight=weight};
        local_assignment_result result = {0};
        assert(assign_nodes(3,2,edges,history,&parameters,&result) == LOCAL_ASSIGNMENT_OK);
        int64_t a = result.origin, b = a + result.offsets[1], c = a + result.offsets[2];
        int64_t score = 2*(c-a) + weight*(absolute(a)+absolute(b-3)+absolute(c-5));
        int64_t best = INT64_MAX;
        /* Independently enumerate absolute placements, including their common
         * origin. An optimum lies within the prior extent: outside it,
         * translating toward the extent cannot increase any objective term. */
        for (int64_t x = 0; x <= 3; ++x)
            for (int64_t y = x+1; y <= 4; ++y)
                for (int64_t z = y+1; z <= 5; ++z) {
                    int64_t candidate = 2*(z-x) + weight*(absolute(x)+absolute(y-3)+absolute(z-5));
                    if (candidate < best) best = candidate;
                }
        assert(score == best);
        if (weight == 4) assert(result.origin == 0 && result.offsets[1] == 3 && result.offsets[2] == 5);
        free_local_assignment_result(&result);
    }
    /* A free reference preserves all-dirty history at sufficient weight,
     * and shifting the entire prior frame only shifts the returned origin. */
    const layout_parameters stable = {.dependency_weight=1,.goal_span_weight=1,.stability_weight=4};
    for (int64_t shift = 0; shift <= 1000; shift += 1000) {
        local_assignment_result result = {0};
        assert(assign_nodes(3,2,edges,history,&stable,&result) == LOCAL_ASSIGNMENT_OK);
        assert(result.origin == shift);
        assert(memcmp(result.offsets,(int64_t[]){0,3,5},3*sizeof(int64_t)) == 0);
        free_local_assignment_result(&result);
        for (uint32_t i=0;i<3;++i) history[i].previous += 1000;
    }
    /* A new predecessor has no displacement term even at positive weight. */
    assignment_history before[] = {{0,0,1},{0,1,1}};
    local_assignment_result result = {0};
    assert(assign_nodes(2,1,edges,before,&stable,&result) == LOCAL_ASSIGNMENT_OK);
    assert(result.origin == -1 && result.offsets[1] == 1);
    free_local_assignment_result(&result);
}

static void zero_stability_keeps_numeric_input(void){
    uint32_t ids[] = {0,1}, edge_ids[] = {0};
    directed_edge edge[] = {{0,1}};
    local_assignment_node nodes[] = {{0,0,0,0},{1,0,0,0}};
    assignment_history history[] = {{5,1,1},{9,1,1}};
    directed_graph_view graph = {2,1,edge};
    subgraph_view dependencies = {graph,2,ids,1,edge_ids};
    local_assignment_problem local = {0};
    linear_assignment_problem first = {0}, second = {0};
    layout_parameters parameters = {.dependency_weight=1,.goal_span_weight=1};
    assert(build_local_assignment_problem(graph,ids,dependencies,nodes,NULL,&local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local,&parameters,&first) == LOCAL_ASSIGNMENT_OK);
    local.history = history;
    assert(build_linear_assignment_problem(&local,&parameters,&second) == LOCAL_ASSIGNMENT_OK);
    assert(first.reference == UINT32_MAX && second.reference == UINT32_MAX);
    assert(first.numeric.variable_count == second.numeric.variable_count);
    assert(first.numeric.constraint_count == second.numeric.constraint_count);
    assert(first.numeric.constant == second.numeric.constant);
    assert(memcmp(first.numeric.cost,second.numeric.cost,first.numeric.variable_count*sizeof(int64_t)) == 0);
    for (uint32_t e=0;e<first.numeric.constraint_count;++e) {
        level_constraint a=first.numeric.constraints[e], b=second.numeric.constraints[e];
        assert(a.source==b.source && a.target==b.target && a.minimum==b.minimum);
    }
    free_linear_assignment_problem(&first);
    free_linear_assignment_problem(&second);
    free_local_assignment_problem(&local);
}

int main(void){
    stability_rebases_child_placements();
    empty_scopes_with_history();
    stability_score_oracle();
    zero_stability_keeps_numeric_input();
    return 0;
}
