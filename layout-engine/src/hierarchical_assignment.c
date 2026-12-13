#include "../headers/hierarchical_assignment.h"
#include "../headers/start_order_dirt.h"

#include <stdlib.h>

void free_hierarchical_assignment_result(hierarchical_assignment_result *result){
    if (result == NULL) return;
    free(result->node_levels);
    free(result->node_local_levels);
    free(result->stage_scc_offsets);
    free(result->goal_scc_offsets);
    free(result->node_origins);
    free(result->stage_origins);
    *result = (hierarchical_assignment_result){0};
}

/* positions is reusable source-object-ID -> local-position scratch. Only
 * selected objects are written/read; no enclosing-graph clear is needed.
 * node_objects maps original nodes to source object IDs, or NULL for nodes
 * as their own objects. levels holds completed child maps on entry and the
 * composed scope map on return. The two selections have ascending source IDs.
 */
static local_assignment_status assign_scope(
    const layout_hierarchy *hierarchy, subgraph_view objects,
    subgraph_view dependencies, const uint32_t *node_objects,
    uint32_t *positions, int64_t *levels, int64_t *retained_offsets,
    const assignment_history *source_history, const int64_t *child_origins,
    int64_t *origin, unsigned char *selected_dirt, uint32_t *released, uint32_t *fixed, uint32_t *optimized,
    const layout_parameters *parameters, local_assignment_policy policy, int retain_start_order){
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)dependencies.vertex_count > SIZE_MAX / sizeof(local_assignment_node) ||
        ((source_history || selected_dirt || retain_start_order) && (uint64_t)objects.vertex_count > SIZE_MAX / sizeof(assignment_history)) ||
        (uint64_t)objects.edge_count > SIZE_MAX / sizeof(directed_edge)) return LOCAL_ASSIGNMENT_RANGE;
#endif
    local_assignment_problem problem = {0};
    local_assignment_result assignment = {0};
    local_assignment_status status = LOCAL_ASSIGNMENT_NO_MEMORY;
    local_assignment_node *nodes = dependencies.vertex_count
        ? malloc((size_t)dependencies.vertex_count * sizeof(*nodes)) : NULL;
    directed_edge *local_edges = NULL;
    assignment_history *history = (source_history || selected_dirt || retain_start_order) && objects.vertex_count
        ? malloc((size_t)objects.vertex_count * sizeof(*history)) : NULL;
    assignment_history *start_history = retain_start_order && objects.vertex_count
        ? malloc((size_t)objects.vertex_count * sizeof(*start_history)) : NULL;
    int64_t *start_origins = start_history && child_origins
        ? malloc((size_t)objects.vertex_count * sizeof(*start_origins)) : NULL;
    if ((source_history || selected_dirt || retain_start_order) && objects.vertex_count && !history) goto cleanup;
    if (retain_start_order && objects.vertex_count &&
        (!start_history || (child_origins && !start_origins))) goto cleanup;
    if (dependencies.vertex_count && !nodes) goto cleanup;

    for (uint32_t i = 0; i < objects.vertex_count; ++i) {
        positions[objects.vertex_ids[i]] = i;
        if (history) {
            history[i] = source_history ? source_history[objects.vertex_ids[i]]
                                        : (assignment_history){.dirty = 1};
            if (start_history) {
                start_history[i] = history[i];
                if (start_origins) start_origins[i] = child_origins[objects.vertex_ids[i]];
            }
            if (history[i].present && child_origins) {
                int64_t shift = child_origins[objects.vertex_ids[i]];
                int64_t previous = history[i].previous;
                if ((shift > 0 && previous > INT64_MAX - shift) ||
                    (shift < 0 && previous < INT64_MIN - shift)) {
                    status = LOCAL_ASSIGNMENT_RANGE;
                    goto cleanup;
                }
                history[i].previous += shift;
            }
        }
    }

    /* A full graph already has local numbering. Only extracted subgraphs
     * need copied endpoints; original dependency edges always stay borrowed. */
    directed_graph_view order = objects.graph;
    if (objects.vertex_count != order.vertex_count || objects.edge_count != order.edge_count) {
        local_edges = objects.edge_count
            ? malloc((size_t)objects.edge_count * sizeof(*local_edges)) : NULL;
        if (objects.edge_count && !local_edges) goto cleanup;
        for (uint32_t e = 0; e < objects.edge_count; ++e) {
            directed_edge edge = objects.graph.edges[objects.edge_ids[e]];
            local_edges[e] = (directed_edge){positions[edge.source], positions[edge.target]};
        }
        order = (directed_graph_view){objects.vertex_count, objects.edge_count, local_edges};
    }

    for (uint32_t i = 0; i < dependencies.vertex_count; ++i) {
        uint32_t node = dependencies.vertex_ids[i];
        uint32_t object = node_objects ? node_objects[node] : node;
        uint32_t stage = hierarchy->nodes_by_stage.part_of[node];
        nodes[i] = (local_assignment_node){
            positions[object], stage, hierarchy->stage_goal[stage], levels[node]
        };
    }
    status = build_local_assignment_problem(order, objects.vertex_ids, dependencies, nodes, history, &problem);
    if (status != LOCAL_ASSIGNMENT_OK) goto cleanup;
    if (retain_start_order) {
        problem.start_history = start_history;
        problem.start_origins = start_origins;
        uint32_t count = 0;
        status = select_start_order_dirt(&problem, start_history, start_history, &count);
        if (status != LOCAL_ASSIGNMENT_OK) goto cleanup;
        *released += count;
        for (uint32_t i = 0; i < objects.vertex_count; ++i) {
            if (selected_dirt)
                selected_dirt[objects.vertex_ids[i]] = start_history[i].dirty;
        }
    } else if (selected_dirt) {
        /* Fresh objects have no retained comparisons to release. */
        for (uint32_t i = 0; i < objects.vertex_count; ++i)
            selected_dirt[objects.vertex_ids[i]] = 1;
    }
    if (!retain_start_order && fixed && !dependencies.vertex_count) {
        /* A fresh scope of empty children has only zero offsets and origin. */
        assignment.object_count = objects.vertex_count;
        assignment.offsets = objects.vertex_count
            ? calloc(objects.vertex_count, sizeof(*assignment.offsets)) : NULL;
        if (objects.vertex_count && !assignment.offsets) {
            status = LOCAL_ASSIGNMENT_NO_MEMORY;
            goto cleanup;
        }
        ++*fixed;
    } else {
        status = policy(&problem, parameters, &assignment);
        if (status == LOCAL_ASSIGNMENT_OK && optimized) ++*optimized;
    }
    if (status != LOCAL_ASSIGNMENT_OK) goto cleanup;

    for (uint32_t i = 0; i < objects.vertex_count; ++i)
        retained_offsets[objects.vertex_ids[i]] = assignment.offsets[i];
    *origin = assignment.origin;

    /* The policy guarantees offset + span fits; each internal level is
     * strictly less than its child's span. Composition therefore fits too. */
    for (uint32_t i = 0; i < dependencies.vertex_count; ++i)
        levels[dependencies.vertex_ids[i]] = nodes[i].level + assignment.offsets[nodes[i].object];

cleanup:
    free_local_assignment_result(&assignment);
    free_local_assignment_problem(&problem);
    free(local_edges);
    free(nodes);
    free(history);
    free(start_history);
    free(start_origins);
    return status;
}

local_assignment_status assign_start_ordered_hierarchical_levels(
    const layout_hierarchy *hierarchy, const layout_parameters *parameters,
    local_assignment_policy policy, const hierarchical_assignment_history *history,
    hierarchical_assignment_result *out, hierarchical_assignment_dirt *dirt_out){
    int retain_start_order = history && (history->nodes || history->stage_sccs || history->goal_sccs);
    directed_graph_view node_dag = hierarchy->nodes_by_stage.graph;
    uint32_t stage_scc_count = hierarchy->stages_by_scc.part_count;
    uint32_t goal_scc_count = hierarchy->goals_by_scc.part_count;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)node_dag.vertex_count > SIZE_MAX / sizeof(int64_t) ||
        (uint64_t)stage_scc_count > SIZE_MAX / sizeof(int64_t) ||
        (uint64_t)goal_scc_count > SIZE_MAX / sizeof(int64_t)) return LOCAL_ASSIGNMENT_RANGE;
#endif
    /* The existing hierarchy already established allocation-size support for
     * uint32_t arrays at all these counts, including partition sentinels. */
    uint32_t position_count = node_dag.vertex_count;
    if (stage_scc_count > position_count) position_count = stage_scc_count;
    if (goal_scc_count > position_count) position_count = goal_scc_count;
    uint32_t identity_count = node_dag.vertex_count;
    if (goal_scc_count > identity_count) identity_count = goal_scc_count;
    if (node_dag.edge_count > identity_count) identity_count = node_dag.edge_count;

    hierarchical_assignment_result result = {
        .node_count = node_dag.vertex_count,
        .stage_scc_count = stage_scc_count, .goal_scc_count = goal_scc_count
    };
    hierarchical_assignment_dirt dirt = {0};
    graph_partition nodes_by_goal_scc = {0};
    local_assignment_status status = LOCAL_ASSIGNMENT_NO_MEMORY;
    result.node_levels = result.node_count ? calloc(result.node_count, sizeof(*result.node_levels)) : NULL;
    result.node_local_levels = result.node_count ? calloc(result.node_count, sizeof(*result.node_local_levels)) : NULL;
    result.stage_scc_offsets = stage_scc_count ? calloc(stage_scc_count, sizeof(*result.stage_scc_offsets)) : NULL;
    result.goal_scc_offsets = goal_scc_count ? calloc(goal_scc_count, sizeof(*result.goal_scc_offsets)) : NULL;
    result.node_origins = stage_scc_count ? calloc(stage_scc_count, sizeof(*result.node_origins)) : NULL;
    result.stage_origins = goal_scc_count ? calloc(goal_scc_count, sizeof(*result.stage_origins)) : NULL;
    uint32_t *positions = position_count ? malloc((size_t)position_count * sizeof(*positions)) : NULL;
    uint32_t *identity = identity_count ? malloc((size_t)identity_count * sizeof(*identity)) : NULL;
    if ((result.node_count && (!result.node_levels || !result.node_local_levels)) ||
        (stage_scc_count && (!result.stage_scc_offsets || !result.node_origins)) ||
        (goal_scc_count && (!result.goal_scc_offsets || !result.stage_origins)) ||
        (position_count && !positions) ||
        (identity_count && !identity)) goto cleanup;
    if (dirt_out) {
        dirt.nodes = result.node_count ? malloc(result.node_count) : NULL;
        dirt.stage_sccs = stage_scc_count ? malloc(stage_scc_count) : NULL;
        dirt.goal_sccs = goal_scc_count ? malloc(goal_scc_count) : NULL;
        if ((result.node_count && !dirt.nodes) || (stage_scc_count && !dirt.stage_sccs) ||
            (goal_scc_count && !dirt.goal_sccs)) goto cleanup;
    }
    for (uint32_t i = 0; i < identity_count; ++i) identity[i] = i;

    /* Compose the node -> Goal SCC map once. The partition copies it, so the
     * same scratch can then serve all local object remappings. Its valid map
     * and previously supported array sizes leave only allocation failure. */
    for (uint32_t node = 0; node < result.node_count; ++node) {
        uint32_t stage_scc = hierarchy->nodes_by_stage_scc.part_of[node];
        positions[node] = hierarchy->stage_sccs_by_goal_scc.part_of[stage_scc];
    }
    if (build_graph_partition(node_dag, goal_scc_count, positions, &nodes_by_goal_scc) != 0) goto cleanup;

    /* First complete each Stage SCC's node map. Node objects start at zero. */
    for (uint32_t scc = 0; scc < stage_scc_count; ++scc) {
        subgraph_view nodes = partition_subgraph(&hierarchy->nodes_by_stage_scc, scc);
        status = assign_scope(hierarchy, nodes, nodes, NULL, positions, result.node_levels,
                              result.node_local_levels, history ? history->nodes : NULL,
                              NULL, &result.node_origins[scc], dirt.nodes, &dirt.released_nodes,
                              dirt_out ? &dirt.fixed_scopes[0] : NULL,
                              dirt_out ? &dirt.optimized_scopes[0] : NULL,
                              parameters, policy, retain_start_order);
        if (status != LOCAL_ASSIGNMENT_OK) goto cleanup;
    }

    /* Then move fixed Stage SCC maps within each enclosing Goal SCC. */
    for (uint32_t scc = 0; scc < goal_scc_count; ++scc) {
        subgraph_view objects = partition_subgraph(&hierarchy->stage_sccs_by_goal_scc, scc);
        subgraph_view nodes = partition_subgraph(&nodes_by_goal_scc, scc);
        status = assign_scope(hierarchy, objects, nodes, hierarchy->nodes_by_stage_scc.part_of,
                              positions, result.node_levels, result.stage_scc_offsets,
                              history ? history->stage_sccs : NULL, result.node_origins,
                              &result.stage_origins[scc], dirt.stage_sccs, &dirt.released_stage_sccs,
                              dirt_out ? &dirt.fixed_scopes[1] : NULL,
                              dirt_out ? &dirt.optimized_scopes[1] : NULL,
                              parameters, policy, retain_start_order);
        if (status != LOCAL_ASSIGNMENT_OK) goto cleanup;
    }

    /* Finally move fixed Goal SCC maps. Full-graph selections share one
     * identity array; node, edge, and SCC IDs still belong to their own spaces. */
    directed_graph_view goal_order = quotient_graph_view(&hierarchy->goal_condensation);
    subgraph_view objects = {goal_order, goal_scc_count, identity, goal_order.edge_count, identity};
    subgraph_view nodes = {node_dag, node_dag.vertex_count, identity, node_dag.edge_count, identity};
    status = assign_scope(hierarchy, objects, nodes, nodes_by_goal_scc.part_of,
                          positions, result.node_levels, result.goal_scc_offsets,
                          history ? history->goal_sccs : NULL, result.stage_origins,
                          &result.goal_origin, dirt.goal_sccs, &dirt.released_goal_sccs,
                          dirt_out ? &dirt.fixed_scopes[2] : NULL,
                          dirt_out ? &dirt.optimized_scopes[2] : NULL,
                          parameters, policy, retain_start_order);
    if (status != LOCAL_ASSIGNMENT_OK) goto cleanup;

    status = compose_node_levels(hierarchy, result.goal_scc_offsets, result.stage_scc_offsets,
                                result.node_local_levels,
                                result.node_levels, &result.span);
    if (status != LOCAL_ASSIGNMENT_OK) goto cleanup;
    *out = result;
    if (dirt_out) {
        *dirt_out = dirt;
        dirt = (hierarchical_assignment_dirt){0};
    }
    result = (hierarchical_assignment_result){0};
cleanup:
    free(identity);
    free(positions);
    free_graph_partition(&nodes_by_goal_scc);
    free_hierarchical_assignment_result(&result);
    free_hierarchical_assignment_dirt(&dirt);
    return status;
}

void free_hierarchical_assignment_dirt(hierarchical_assignment_dirt *dirt){
    if (!dirt) return;
    free(dirt->nodes);
    free(dirt->stage_sccs);
    free(dirt->goal_sccs);
    *dirt = (hierarchical_assignment_dirt){0};
}
