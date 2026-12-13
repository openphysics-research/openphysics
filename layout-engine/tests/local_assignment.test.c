#ifdef NDEBUG
#error "local_assignment.test.c requires active assertions"
#endif

#include "../headers/local_assignment.h"
#include "../headers/layout_hierarchy.h"

#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static void check_problem_zero(const local_assignment_problem *problem){
    assert(problem->order.vertex_count == 0 && problem->order.edge_count == 0);
    assert(problem->order.edges == NULL && problem->object_ids == NULL);
    assert(problem->dependencies.graph.vertex_count == 0);
    assert(problem->dependencies.graph.edge_count == 0);
    assert(problem->dependencies.graph.edges == NULL);
    assert(problem->dependencies.vertex_count == 0 && problem->dependencies.vertex_ids == NULL);
    assert(problem->dependencies.edge_count == 0 && problem->dependencies.edge_ids == NULL);
    assert(problem->nodes == NULL && problem->span == NULL);
}

static void check_records(const local_assignment_problem *problem,
                          const local_assignment_node *expected){
    for (uint32_t i = 0; i < problem->dependencies.vertex_count; ++i) {
        assert(problem->nodes[i].object == expected[i].object);
        assert(problem->nodes[i].stage == expected[i].stage);
        assert(problem->nodes[i].goal == expected[i].goal);
        assert(problem->nodes[i].level == expected[i].level);
    }
}

static void individual_objects_and_provenance(void){
    const directed_edge original_edges[] = {{1,4}, {1,4}, {4,7}};
    const uint32_t dependency_vertices[] = {1,4,7};
    const uint32_t dependency_edges[] = {0,1,2};
    const directed_edge precedence_edges[] = {{0,1}, {1,2}};
    const uint32_t object_ids[] = {1,4,7};
    const local_assignment_node expected[] = {
        {0,10,20,0}, {1,11,21,0}, {2,12,22,0}
    };
    local_assignment_node nodes[3];
    memcpy(nodes, expected, sizeof(nodes));
    const directed_graph_view original = {8,3,original_edges};
    const directed_graph_view order = {3,2,precedence_edges};
    const subgraph_view dependencies = {
        original, 3, dependency_vertices, 3, dependency_edges
    };
    local_assignment_problem problem = {0};

    assert(build_local_assignment_problem(order, object_ids, dependencies,
                                          nodes, NULL, &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.order.edges == precedence_edges);
    assert(problem.object_ids == object_ids);
    assert(problem.dependencies.graph.edges == original_edges);
    assert(problem.dependencies.vertex_ids == dependency_vertices);
    assert(problem.dependencies.edge_ids == dependency_edges);
    assert(problem.nodes == nodes);
    assert(problem.span[0] == 1 && problem.span[1] == 1 && problem.span[2] == 1);
    check_records(&problem, expected);
    /* The two original parallel edges remain distinct in dependencies; order
     * contains their deduplicated local precedence only once. */
    assert(problem.dependencies.edge_count == 3 && problem.order.edge_count == 2);
    assert(problem.dependencies.edge_ids[0] == 0 && problem.dependencies.edge_ids[1] == 1);
    assert(problem.order.edges[0].source == 0 && problem.order.edges[0].target == 1);
    free_local_assignment_problem(&problem);
    check_problem_zero(&problem);
    free_local_assignment_problem(&problem);
}

static void fixed_spans_and_order_boundary(void){
    const directed_edge precedence[] = {{0,1}};
    const uint32_t object_ids[] = {10,20,30,40};
    const uint32_t vertices[] = {
        0,1,2,3,4,5,6,7,8,9,10,11,12,13
    };
    const directed_edge edges[] = {
        {0,1}, {1,2}, {2,3}, {4,5}, {5,6}, {6,7},
        {7,8}, {8,9}, {9,10}, {10,11}, {11,12}, {12,13}
    };
    const uint32_t edge_ids[] = {0,1,2,3,4,5,6,7,8,9,10,11};
    const local_assignment_node nodes[] = {
        {0,0,0,0}, {0,0,0,1}, {0,0,0,2},
        {1,1,1,0},
        {2,2,2,0}, {2,2,2,1}, {2,2,2,2}, {2,2,2,3}, {2,2,2,4},
        {2,2,2,5}, {2,2,2,6}, {2,2,2,7}, {2,2,2,8}, {2,2,2,9}
    };
    const subgraph_view dependencies = {
        (directed_graph_view){14,12,edges}, 14, vertices, 12, edge_ids
    };
    local_assignment_problem problem = {0};

    assert(build_local_assignment_problem((directed_graph_view){4,1,precedence},
                                          object_ids, dependencies, nodes, NULL,
                                          &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.object_ids == object_ids && problem.nodes == nodes);
    assert(problem.span[0] == 3 && problem.span[1] == 1);
    assert(problem.span[2] == 10 && problem.span[3] == 0);
    /* A -> B carries the minimum-gap boundary span(A), while tall C is
     * independent and the empty object remains an isolated zero-span object. */
    assert(problem.order.edges[0].source == 0 && problem.order.edges[0].target == 1);
    assert(problem.span[problem.order.edges[0].source] == 3);
    free_local_assignment_problem(&problem);
    check_problem_zero(&problem);
}

static void hierarchy_children_and_extrema(void){
    const directed_edge edges[] = {{0,1}, {1,2}, {2,3}, {3,4}, {4,5}};
    const uint32_t node_stage[] = {0,1,0,2,3,2};
    const uint32_t stage_goal[] = {0,1,0,1};
    const int64_t levels[] = {0,1,3,0,1,2};
    const uint32_t all_nodes[] = {0,1,2,3,4,5};
    const uint32_t all_edges[] = {0,1,2,3,4};
    layout_hierarchy hierarchy = {0};

    assert(build_layout_hierarchy((directed_graph_view){6,5,edges}, 4,
                                  node_stage, 2, stage_goal, &hierarchy) == 0);
    assert(hierarchy.stage_condensation.vertex_count == 2);
    assert(hierarchy.stage_condensation.edge_count == 1);
    assert(hierarchy.goals_by_scc.part_count == 1);
    subgraph_view goals = partition_subgraph(&hierarchy.goals_by_scc, 0);
    assert(goals.vertex_count == 2 && goals.vertex_ids[0] == 0 && goals.vertex_ids[1] == 1);
    subgraph_view children = partition_subgraph(&hierarchy.stage_sccs_by_goal_scc, 0);
    assert(children.vertex_count == 2 && children.edge_count == 1);
    /* This call contains the entire condensation, so source IDs are already
     * dense local positions and its existing edge array can be borrowed. */
    assert(children.vertex_ids[0] == 0 && children.vertex_ids[1] == 1);
    assert(children.graph.edges == hierarchy.stage_condensation.edges);
    for (uint32_t child = 0; child < children.vertex_count; ++child) {
        subgraph_view stages = partition_subgraph(&hierarchy.stages_by_scc,
                                                  children.vertex_ids[child]);
        assert(stages.vertex_count == 2);
        assert(stage_goal[stages.vertex_ids[0]] != stage_goal[stages.vertex_ids[1]]);
    }
    subgraph_view first_nodes = partition_subgraph(&hierarchy.nodes_by_stage_scc,
                                                   children.vertex_ids[0]);
    subgraph_view second_nodes = partition_subgraph(&hierarchy.nodes_by_stage_scc,
                                                    children.vertex_ids[1]);
    assert(first_nodes.vertex_count == 3 && first_nodes.vertex_ids[0] == 0 &&
           first_nodes.vertex_ids[1] == 1 && first_nodes.vertex_ids[2] == 2);
    assert(second_nodes.vertex_count == 3 && second_nodes.vertex_ids[0] == 3 &&
           second_nodes.vertex_ids[1] == 4 && second_nodes.vertex_ids[2] == 5);

    local_assignment_node nodes[6];
    for (uint32_t i = 0; i < 6; ++i) {
        uint32_t node = all_nodes[i], stage = node_stage[node];
        nodes[i] = (local_assignment_node){
            hierarchy.nodes_by_stage_scc.part_of[node],
            stage, stage_goal[stage], levels[node]
        };
    }
    local_assignment_problem problem = {0};
    const subgraph_view dependencies = {
        (directed_graph_view){6,5,edges}, 6,
        all_nodes, 5, all_edges
    };
    assert(build_local_assignment_problem(children.graph, children.vertex_ids,
                                          dependencies, nodes, NULL, &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.order.edges == children.graph.edges);
    assert(problem.object_ids == children.vertex_ids);
    assert(problem.dependencies.vertex_ids == all_nodes);
    assert(problem.dependencies.edge_ids == all_edges && problem.nodes == nodes);
    assert(problem.span[0] == 4 && problem.span[1] == 3);
    for (uint32_t object = 0; object < 2; ++object) {
        for (uint32_t goal = 0; goal < 2; ++goal) {
            int64_t minimum = INT64_MAX, maximum = -1;
            for (uint32_t i = 0; i < 6; ++i) {
                const local_assignment_node *node = &problem.nodes[i];
                if (node->object == object && node->goal == goal) {
                    if (node->level < minimum) minimum = node->level;
                    if (node->level > maximum) maximum = node->level;
                }
            }
            if (object == 0 && goal == 0) assert(minimum == 0 && maximum == 3);
            if (object == 0 && goal == 1) assert(minimum == 1 && maximum == 1);
            if (object == 1 && goal == 0) assert(minimum == 0 && maximum == 2);
            if (object == 1 && goal == 1) assert(minimum == 1 && maximum == 1);
        }
    }
    free_local_assignment_problem(&problem);
    free_layout_hierarchy(&hierarchy);
}

static void empty_and_invalid_inputs(void){
    local_assignment_problem problem = {0};
    assert(build_local_assignment_problem((directed_graph_view){0}, NULL,
                                          (subgraph_view){0}, NULL, NULL,
                                          &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.span == NULL && problem.nodes == NULL);
    free_local_assignment_problem(&problem);
    check_problem_zero(&problem);

    const uint32_t empty_ids[] = {4,8,15};
    assert(build_local_assignment_problem((directed_graph_view){3,0,NULL}, empty_ids,
                                          (subgraph_view){0}, NULL, NULL,
                                          &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.object_ids == empty_ids && problem.span[0] == 0 &&
           problem.span[1] == 0 && problem.span[2] == 0);
    free_local_assignment_problem(&problem);

    const uint32_t one_vertex[] = {0};
    const local_assignment_node bad_object[] = {{2,0,0,0}};
    const local_assignment_node negative[] = {{0,0,0,-1}};
    const local_assignment_node no_anchor[] = {{0,0,0,1}};
    const subgraph_view one_record = {
        (directed_graph_view){1,0,NULL}, 1, one_vertex, 0, NULL
    };
    assert(build_local_assignment_problem((directed_graph_view){2,0,NULL}, empty_ids,
                                          one_record, bad_object, NULL, &problem) == LOCAL_ASSIGNMENT_INVALID);
    check_problem_zero(&problem);
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, empty_ids,
                                          one_record, negative, NULL, &problem) == LOCAL_ASSIGNMENT_INVALID);
    check_problem_zero(&problem);
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, empty_ids,
                                          one_record, no_anchor, NULL, &problem) == LOCAL_ASSIGNMENT_INVALID);
    check_problem_zero(&problem);

    const directed_edge nonisolated[] = {{0,1}};
    assert(build_local_assignment_problem((directed_graph_view){2,1,nonisolated}, empty_ids,
                                          (subgraph_view){0}, NULL, NULL, &problem) == LOCAL_ASSIGNMENT_INVALID);
    check_problem_zero(&problem);

    const local_assignment_node too_large[] = {{0,0,0,INT64_MAX}};
    const local_assignment_node largest[] = {{0,0,0,0}, {0,0,0,INT64_MAX - 1}};
    const uint32_t two_vertices[] = {0,1};
    const subgraph_view two_records = {
        (directed_graph_view){2,0,NULL}, 2, two_vertices, 0, NULL
    };
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, empty_ids,
                                          one_record, too_large, NULL, &problem) == LOCAL_ASSIGNMENT_RANGE);
    check_problem_zero(&problem);
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, empty_ids,
                                          two_records, largest, NULL, &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.span[0] == INT64_MAX);
    free_local_assignment_problem(&problem);
    check_problem_zero(&problem);
}

static void result_cleanup(void){
    local_assignment_result result = {.object_count = 1, .offsets = calloc(1, sizeof(*result.offsets))};
    assert(result.offsets != NULL);
    result.offsets[0] = 37;
    free_local_assignment_result(&result);
    assert(result.object_count == 0 && result.offsets == NULL);
    free_local_assignment_result(&result);
    free_local_assignment_problem(NULL);
    free_local_assignment_result(NULL);
}

static void supplied_history(void){
    const uint32_t id[] = {0};
    const local_assignment_node node[] = {{0,0,0,0}};
    const directed_graph_view order = {1,0,NULL};
    const subgraph_view dependencies = {order,1,id,0,NULL};
    assignment_history history[] = {{7,1,0}};
    local_assignment_problem problem = {0};
    assert(build_local_assignment_problem(order,id,dependencies,node,history,&problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.history == history && problem.history[0].previous == 7);
    free_local_assignment_problem(&problem);
    assert(history[0].previous == 7 && history[0].dirty == 0);
    history[0].present = 0;
    assert(build_local_assignment_problem(order,id,dependencies,node,history,&problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.history == history && !problem.history[0].present);
    free_local_assignment_problem(&problem);
    history[0].dirty = 1;
    assert(build_local_assignment_problem(order,id,dependencies,node,history,&problem) == LOCAL_ASSIGNMENT_OK);
    free_local_assignment_problem(&problem);
}

int main(void){
    individual_objects_and_provenance();
    fixed_spans_and_order_boundary();
    hierarchy_children_and_extrema();
    empty_and_invalid_inputs();
    result_cleanup();
    supplied_history();
    return 0;
}
