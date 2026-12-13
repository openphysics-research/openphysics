#ifdef NDEBUG
#error "layout_hierarchy.test.c requires active assertions"
#endif

#include "../headers/layout_hierarchy.h"

#include <assert.h>
#include <stddef.h>

static void check_ids(const uint32_t *actual, const uint32_t *expected, uint32_t count){
    for (uint32_t i = 0; i < count; ++i) assert(actual[i] == expected[i]);
}

static void check_edges(const graph_quotient *graph, const directed_edge *expected, uint32_t count){
    assert(graph->edge_count == count);
    for (uint32_t i = 0; i < count; ++i) {
        assert(graph->edges[i].source == expected[i].source);
        assert(graph->edges[i].target == expected[i].target);
    }
}

/* Independent tiny-graph reachability oracle: no condensation may reach itself.
 * Fixed-size closure is test-only; this does not add production reachability storage.
 */
static void check_dag(directed_graph_view graph){
    unsigned char reachable[10][10] = {{0}};
    assert(graph.vertex_count <= 10);
    for (uint32_t e = 0; e < graph.edge_count; ++e) {
        assert(graph.edges[e].source < graph.vertex_count);
        assert(graph.edges[e].target < graph.vertex_count);
        reachable[graph.edges[e].source][graph.edges[e].target] = 1;
    }
    for (uint32_t k = 0; k < graph.vertex_count; ++k)
        for (uint32_t i = 0; i < graph.vertex_count; ++i)
            for (uint32_t j = 0; j < graph.vertex_count; ++j)
                if (reachable[i][k] && reachable[k][j]) reachable[i][j] = 1;
    for (uint32_t v = 0; v < graph.vertex_count; ++v) assert(!reachable[v][v]);
}

/* Every vertex and edge appears once, using IDs in the borrowed source graph. */
static void check_partition(const graph_partition *partition){
    unsigned char vertices[10] = {0}, edges[13] = {0};
    directed_graph_view graph = partition->graph;
    assert(graph.vertex_count <= 10 && graph.edge_count <= 13);
    assert(partition->vertex_offsets[0] == 0 && partition->internal_edge_offsets[0] == 0);
    assert(partition->vertex_offsets[partition->part_count] == graph.vertex_count);
    for (uint32_t p = 0; p < partition->part_count; ++p) {
        subgraph_view view = partition_subgraph(partition, p);
        assert(view.graph.edges == graph.edges);
        for (uint32_t i = 0; i < view.vertex_count; ++i) {
            uint32_t v = view.vertex_ids[i];
            assert(v < graph.vertex_count && !vertices[v]);
            vertices[v] = 1;
            assert(partition->part_of[v] == p);
            if (i) assert(view.vertex_ids[i - 1] < v);
        }
        for (uint32_t i = 0; i < view.edge_count; ++i) {
            uint32_t e = view.edge_ids[i];
            assert(e < graph.edge_count && !edges[e]);
            edges[e] = 1;
            assert(partition->part_of[graph.edges[e].source] == p);
            assert(partition->part_of[graph.edges[e].target] == p);
            if (i) assert(view.edge_ids[i - 1] < e);
        }
    }
    for (uint32_t i = 0; i < partition->crossing_edge_count; ++i) {
        uint32_t e = partition->crossing_edges[i];
        assert(e < graph.edge_count && !edges[e]);
        edges[e] = 1;
        assert(partition->part_of[graph.edges[e].source] != partition->part_of[graph.edges[e].target]);
        if (i) assert(partition->crossing_edges[i - 1] < e);
    }
    for (uint32_t v = 0; v < graph.vertex_count; ++v) assert(vertices[v]);
    for (uint32_t e = 0; e < graph.edge_count; ++e) assert(edges[e]);
}

static void check_zero(const layout_hierarchy *hierarchy){
    const graph_partition *partitions[] = {
        &hierarchy->nodes_by_stage, &hierarchy->nodes_by_goal,
        &hierarchy->stages_by_scc, &hierarchy->goals_by_scc,
        &hierarchy->stage_sccs_by_goal_scc, &hierarchy->nodes_by_stage_scc
    };
    const graph_quotient *quotients[] = {
        &hierarchy->stage_graph, &hierarchy->goal_graph,
        &hierarchy->stage_condensation, &hierarchy->goal_condensation
    };
    assert(hierarchy->stage_goal == NULL);
    for (size_t i = 0; i < sizeof(partitions) / sizeof(partitions[0]); ++i) {
        const graph_partition *p = partitions[i];
        assert(p->graph.vertex_count == 0 && p->graph.edge_count == 0 && p->graph.edges == NULL);
        assert(p->part_count == 0 && p->part_of == NULL && p->vertices == NULL);
        assert(p->vertex_offsets == NULL && p->internal_edge_offsets == NULL);
        assert(p->internal_edges == NULL && p->crossing_edges == NULL && p->crossing_edge_count == 0);
    }
    for (size_t i = 0; i < sizeof(quotients) / sizeof(quotients[0]); ++i) {
        const graph_quotient *q = quotients[i];
        assert(q->vertex_count == 0 && q->edge_count == 0);
        assert(q->edges == NULL && q->member_offsets == NULL && q->members == NULL);
    }
}

static void tangled_and_separated_parts(void){
    /* Stage SCCs {0,1}, {2}, {3,4}, {5}, {6}. The first crosses Goals 0/1.
     * Those Goals form one SCC, followed by Goal 2; Goal 3 has an empty Stage,
     * and Goal 4 has no Stages. Parallel input edges test provenance multiplicity.
     */
    const directed_edge edges[] = {
        {0,1}, {1,3}, {3,2}, {2,8}, {8,5}, {5,6}, {6,9},
        {9,7}, {0,4}, {4,2}, {1,4}, {3,5}, {0,1}
    };
    uint32_t node_stage[] = {0,1,2,0,1,3,4,4,6,3};
    uint32_t stage_goal[] = {0,1,0,2,2,3,1};
    const uint32_t expected_stage_goal[] = {0,1,0,2,2,3,1};
    const uint32_t expected_node_stage[] = {0,1,2,0,1,3,4,4,6,3};
    const uint32_t node_goal[] = {0,1,0,0,1,2,2,2,1,2};
    const uint32_t stage_scc[] = {0,0,1,2,2,3,4}, goal_scc[] = {0,0,1,2,3};
    const uint32_t stage_scc_goal[] = {0,0,1,2,0}, node_scc[] = {0,0,1,0,0,2,2,2,4,2};
    const directed_edge stage_edges[] = {{0,1},{0,2},{0,3},{1,0},{1,2},{2,6},{3,4},{4,3},{6,3}};
    const uint32_t stage_offsets[] = {0,3,4,5,6,7,8,10,11,12};
    const uint32_t stage_members[] = {0,8,12,2,11,1,9,3,5,7,6,4};
    const directed_edge goal_edges[] = {{0,1},{0,2},{1,0},{1,2}};
    const uint32_t goal_offsets[] = {0,4,5,7,8}, goal_members[] = {0,3,8,12,11,1,9,4};
    const directed_edge stage_arcs[] = {{0,1},{0,2},{1,4},{4,2}}, goal_arcs[] = {{0,1}};
    const uint32_t stage_arc_offsets[] = {0,2,3,4,5}, stage_arc_members[] = {1,4,2,5,8};
    const uint32_t goal_arc_offsets[] = {0,2}, goal_arc_members[] = {1,3};
    const directed_graph_view dag = {10,13,edges};
    layout_hierarchy h = {0};
    assert(build_layout_hierarchy(dag, 7, node_stage, 5, stage_goal, &h) == 0);
    /* The original DAG stays borrowed; the input parent arrays may be reused. */
    for (uint32_t i = 0; i < 10; ++i) node_stage[i] = UINT32_MAX;
    for (uint32_t i = 0; i < 7; ++i) stage_goal[i] = UINT32_MAX;
    check_ids(h.stage_goal, expected_stage_goal, 7);
    check_ids(h.nodes_by_stage.part_of, expected_node_stage, 10);
    check_ids(h.nodes_by_goal.part_of, node_goal, 10);
    check_ids(h.stages_by_scc.part_of, stage_scc, 7);
    check_ids(h.goals_by_scc.part_of, goal_scc, 5);
    check_ids(h.stage_sccs_by_goal_scc.part_of, stage_scc_goal, 5);
    check_ids(h.nodes_by_stage_scc.part_of, node_scc, 10);

    check_edges(&h.stage_graph, stage_edges, 9);
    check_ids(h.stage_graph.member_offsets, stage_offsets, 10);
    check_ids(h.stage_graph.members, stage_members, 12);
    check_edges(&h.goal_graph, goal_edges, 4);
    check_ids(h.goal_graph.member_offsets, goal_offsets, 5);
    check_ids(h.goal_graph.members, goal_members, 8);
    check_edges(&h.stage_condensation, stage_arcs, 4);
    check_ids(h.stage_condensation.member_offsets, stage_arc_offsets, 5);
    check_ids(h.stage_condensation.members, stage_arc_members, 5);
    check_edges(&h.goal_condensation, goal_arcs, 1);
    check_ids(h.goal_condensation.member_offsets, goal_arc_offsets, 2);
    check_ids(h.goal_condensation.members, goal_arc_members, 2);
    assert(h.stage_graph.vertex_count == 7 && h.goal_graph.vertex_count == 5);
    assert(h.stage_condensation.vertex_count == 5 && h.goal_condensation.vertex_count == 4);

    const uint32_t child_offsets[] = {0,3,4,5,5}, children[] = {0,1,4,2,3};
    const uint32_t child_edge_offsets[] = {0,2,2,2,2}, child_edges[] = {0,2}, child_crossing[] = {1,3};
    const uint32_t node_offsets[] = {0,4,5,9,9,10}, nodes[] = {0,1,3,4,2,5,6,7,9,8};
    const uint32_t node_edge_offsets[] = {0,5,5,8,8,8}, internal[] = {0,1,8,10,12,5,6,7};
    const uint32_t crossing[] = {2,3,4,9,11};
    check_ids(h.stage_sccs_by_goal_scc.vertex_offsets, child_offsets, 5);
    check_ids(h.stage_sccs_by_goal_scc.vertices, children, 5);
    check_ids(h.stage_sccs_by_goal_scc.internal_edge_offsets, child_edge_offsets, 5);
    check_ids(h.stage_sccs_by_goal_scc.internal_edges, child_edges, 2);
    assert(h.stage_sccs_by_goal_scc.crossing_edge_count == 2);
    check_ids(h.stage_sccs_by_goal_scc.crossing_edges, child_crossing, 2);
    check_ids(h.nodes_by_stage_scc.vertex_offsets, node_offsets, 6);
    check_ids(h.nodes_by_stage_scc.vertices, nodes, 10);
    check_ids(h.nodes_by_stage_scc.internal_edge_offsets, node_edge_offsets, 6);
    check_ids(h.nodes_by_stage_scc.internal_edges, internal, 8);
    assert(h.nodes_by_stage_scc.crossing_edge_count == 5);
    check_ids(h.nodes_by_stage_scc.crossing_edges, crossing, 5);

    const graph_partition *partitions[] = {&h.nodes_by_stage, &h.nodes_by_goal,
        &h.stages_by_scc, &h.goals_by_scc, &h.stage_sccs_by_goal_scc, &h.nodes_by_stage_scc};
    for (size_t i = 0; i < sizeof(partitions) / sizeof(partitions[0]); ++i) check_partition(partitions[i]);
    assert(h.nodes_by_stage.graph.edges == edges && h.nodes_by_goal.graph.edges == edges);
    assert(h.nodes_by_stage_scc.graph.edges == edges);
    assert(h.stages_by_scc.graph.edges == h.stage_graph.edges);
    assert(h.goals_by_scc.graph.edges == h.goal_graph.edges);
    assert(h.stage_sccs_by_goal_scc.graph.edges == h.stage_condensation.edges);
    check_dag(dag);
    check_dag(quotient_graph_view(&h.stage_condensation));
    check_dag(quotient_graph_view(&h.goal_condensation));
    free_layout_hierarchy(&h);
    check_zero(&h);
    free_layout_hierarchy(&h);
    check_dag(dag);
}

static void goal_cycle_with_stage_order(void){
    /* Alternating Goals G,H,G,H along a chain: one Goal SCC, four Stage SCCs.
     * Restricting Stages to each individual Goal would lose the inner order.
     */
    const directed_edge edges[] = {{0,1},{1,2},{2,3}};
    const uint32_t node_stage[] = {0,1,2,3}, stage_goal[] = {0,1,0,1};
    const uint32_t ids[] = {0,1,2}, map[] = {0,0,0,0};
    layout_hierarchy h = {0};
    assert(build_layout_hierarchy((directed_graph_view){4,3,edges}, 4, node_stage, 2, stage_goal, &h) == 0);
    assert(h.goals_by_scc.part_count == 1 && h.stages_by_scc.part_count == 4);
    check_edges(&h.stage_condensation, edges, 3);
    check_ids(h.stage_sccs_by_goal_scc.part_of, map, 4);
    subgraph_view children = partition_subgraph(&h.stage_sccs_by_goal_scc, 0);
    assert(children.vertex_count == 4 && children.edge_count == 3);
    check_ids(children.edge_ids, ids, 3);
    assert(h.stage_sccs_by_goal_scc.crossing_edge_count == 0);
    assert(h.nodes_by_stage_scc.crossing_edge_count == 3);
    check_ids(h.nodes_by_stage_scc.crossing_edges, ids, 3);
    for (uint32_t p = 0; p < 4; ++p) {
        subgraph_view leaf = partition_subgraph(&h.nodes_by_stage_scc, p);
        assert(leaf.vertex_count == 1 && leaf.vertex_ids[0] == p && leaf.edge_count == 0);
    }
    free_layout_hierarchy(&h);
}

static void singleton_container(void){
    /* The node DAG's internal order survives even when both quotients have no edges. */
    const directed_edge edges[] = {{2,0},{0,1}};
    const uint32_t node_stage[] = {0,0,0}, stage_goal[] = {0}, ids[] = {0,1};
    layout_hierarchy h = {0};
    assert(build_layout_hierarchy((directed_graph_view){3,2,edges}, 1, node_stage, 1, stage_goal, &h) == 0);
    assert(h.stage_graph.edge_count == 0 && h.goal_graph.edge_count == 0);
    subgraph_view leaf = partition_subgraph(&h.nodes_by_stage_scc, 0);
    assert(leaf.vertex_count == 3 && leaf.edge_count == 2 && leaf.graph.edges == edges);
    check_ids(leaf.edge_ids, ids, 2);
    free_layout_hierarchy(&h);
}

static void empty_containers(void){
    const uint32_t stage_goal[] = {2,0,2}, offsets[] = {0,1,1,3,3}, stages[] = {1,0,2};
    layout_hierarchy h = {0};
    assert(build_layout_hierarchy((directed_graph_view){0}, 3, NULL, 4, stage_goal, &h) == 0);
    assert(h.stage_condensation.vertex_count == 3 && h.goal_condensation.vertex_count == 4);
    check_ids(h.stage_sccs_by_goal_scc.part_of, stage_goal, 3);
    check_ids(h.stage_sccs_by_goal_scc.vertex_offsets, offsets, 5);
    check_ids(h.stage_sccs_by_goal_scc.vertices, stages, 3);
    assert(h.nodes_by_stage_scc.part_count == 3);
    for (uint32_t c = 0; c < 3; ++c) assert(partition_subgraph(&h.nodes_by_stage_scc, c).vertex_count == 0);
    free_layout_hierarchy(&h);

    assert(build_layout_hierarchy((directed_graph_view){0}, 0, NULL, 3, NULL, &h) == 0);
    assert(h.goal_condensation.vertex_count == 3 && h.stage_condensation.vertex_count == 0);
    assert(h.stage_sccs_by_goal_scc.part_count == 3 && h.stage_goal == NULL);
    free_layout_hierarchy(&h);
    assert(build_layout_hierarchy((directed_graph_view){0}, 0, NULL, 0, NULL, &h) == 0);
    assert(h.goal_condensation.vertex_count == 0 && h.stage_condensation.vertex_count == 0);
    assert(h.nodes_by_stage_scc.vertex_offsets[0] == 0);
    assert(h.goal_condensation.member_offsets[0] == 0 && h.stage_condensation.member_offsets[0] == 0);
    free_layout_hierarchy(&h);
    check_zero(&h);
}

static void invalid_parent_maps(void){
    const uint32_t bad_node_stage[] = {1}, node_stage[] = {0};
    const uint32_t stage_goal[] = {0}, bad_stage_goal[] = {0,1};
    layout_hierarchy h = {0};
    assert(build_layout_hierarchy((directed_graph_view){1,0,NULL}, 1, bad_node_stage, 1, stage_goal, &h) != 0);
    check_zero(&h);
    /* Reject the invalid parent of an empty Stage too. */
    assert(build_layout_hierarchy((directed_graph_view){1,0,NULL}, 2, node_stage, 1, bad_stage_goal, &h) != 0);
    check_zero(&h);
    free_layout_hierarchy(&h);
}

int main(void){
    tangled_and_separated_parts();
    goal_cycle_with_stage_order();
    singleton_container();
    empty_containers();
    invalid_parent_maps();
    return 0;
}
