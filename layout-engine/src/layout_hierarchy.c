#include "../headers/layout_hierarchy.h"
#include "../headers/scc.h"

#include <stdlib.h>

void free_layout_hierarchy(layout_hierarchy *hierarchy){
    if (hierarchy == NULL) return;
    free_graph_partition(&hierarchy->nodes_by_stage_scc);
    free_graph_partition(&hierarchy->stage_sccs_by_goal_scc);
    free_graph_quotient(&hierarchy->goal_condensation);
    free_graph_quotient(&hierarchy->stage_condensation);
    free_graph_partition(&hierarchy->goals_by_scc);
    free_graph_partition(&hierarchy->stages_by_scc);
    free_graph_quotient(&hierarchy->goal_graph);
    free_graph_quotient(&hierarchy->stage_graph);
    free_graph_partition(&hierarchy->nodes_by_goal);
    free_graph_partition(&hierarchy->nodes_by_stage);
    free(hierarchy->stage_goal);
    *hierarchy = (layout_hierarchy){0};
}

/* The partition retains the SCC map/members and adds edge membership. */
static int condense_graph(directed_graph_view graph, graph_partition *scc_partition,
                          graph_quotient *condensation){
    scc_result scc = {0};
    int status = 1;
    if (scc_compute(graph.vertex_count, graph.edge_count, graph.edges, &scc) != 0) goto cleanup;
    if (build_graph_partition(graph, scc.component_count, scc.component_of, scc_partition) != 0) goto cleanup;
    if (build_graph_quotient(scc_partition, condensation) != 0) goto cleanup;
    status = 0;
cleanup:
    free_scc_result(&scc);
    return status;
}

int build_layout_hierarchy(directed_graph_view node_dag,
                           uint32_t stage_count, const uint32_t *node_stage,
                           uint32_t goal_count, const uint32_t *stage_goal,
                           layout_hierarchy *out){
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)stage_count > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)node_dag.vertex_count > SIZE_MAX / sizeof(uint32_t)) return 1;
#endif
    layout_hierarchy result = {0};
    int status = 1;
    uint32_t *node_map = node_dag.vertex_count
        ? malloc((size_t)node_dag.vertex_count * sizeof(*node_map)) : NULL;
    uint32_t *stage_scc_goal = NULL;
    result.stage_goal = stage_count ? malloc((size_t)stage_count * sizeof(*result.stage_goal)) : NULL;
    if ((node_dag.vertex_count && !node_map) || (stage_count && !result.stage_goal)) goto cleanup;

    /* Keep the authored map, including Stages with no nodes. */
    for (uint32_t stage = 0; stage < stage_count; ++stage) {
        if (stage_goal[stage] >= goal_count) goto cleanup;
        result.stage_goal[stage] = stage_goal[stage];
    }
    if (build_graph_partition(node_dag, stage_count, node_stage, &result.nodes_by_stage) != 0) goto cleanup;
    for (uint32_t node = 0; node < node_dag.vertex_count; ++node) {
        node_map[node] = result.stage_goal[result.nodes_by_stage.part_of[node]];
    }
    if (build_graph_partition(node_dag, goal_count, node_map, &result.nodes_by_goal) != 0) goto cleanup;
    if (build_graph_quotient(&result.nodes_by_stage, &result.stage_graph) != 0) goto cleanup;
    if (build_graph_quotient(&result.nodes_by_goal, &result.goal_graph) != 0) goto cleanup;

    if (condense_graph(quotient_graph_view(&result.stage_graph),
                       &result.stages_by_scc, &result.stage_condensation) != 0) goto cleanup;
    if (condense_graph(quotient_graph_view(&result.goal_graph),
                       &result.goals_by_scc, &result.goal_condensation) != 0) goto cleanup;

    /* Every Stage SCC lies in one Goal SCC. Choose a representative, then
     * check every Stage against that assignment in a separate linear pass.
     */
    uint32_t stage_scc_count = result.stages_by_scc.part_count;
    stage_scc_goal = stage_scc_count ? malloc((size_t)stage_scc_count * sizeof(*stage_scc_goal)) : NULL;
    if (stage_scc_count && !stage_scc_goal) goto cleanup;
    for (uint32_t scc = 0; scc < stage_scc_count; ++scc) {
        uint32_t stage = result.stages_by_scc.vertices[result.stages_by_scc.vertex_offsets[scc]];
        stage_scc_goal[scc] = result.goals_by_scc.part_of[result.stage_goal[stage]];
    }
    for (uint32_t stage = 0; stage < stage_count; ++stage) {
        uint32_t goal_scc = result.goals_by_scc.part_of[result.stage_goal[stage]];
        if (stage_scc_goal[result.stages_by_scc.part_of[stage]] != goal_scc) goto cleanup;
    }
    if (build_graph_partition(quotient_graph_view(&result.stage_condensation),
                              result.goals_by_scc.part_count, stage_scc_goal,
                              &result.stage_sccs_by_goal_scc) != 0) goto cleanup;

    /* Reuse the node-sized scratch map for the finest recursive partition. */
    for (uint32_t node = 0; node < node_dag.vertex_count; ++node) {
        node_map[node] = result.stages_by_scc.part_of[result.nodes_by_stage.part_of[node]];
    }
    if (build_graph_partition(node_dag, stage_scc_count, node_map, &result.nodes_by_stage_scc) != 0) goto cleanup;

    *out = result;
    result = (layout_hierarchy){0};
    status = 0;
cleanup:
    free(stage_scc_goal);
    free(node_map);
    free_layout_hierarchy(&result);
    return status;
}
