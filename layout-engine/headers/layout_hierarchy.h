#pragma once
#include "graph_quotient.h"

/*
 * Prepared inputs for hierarchical level assignment. All arrays are owned,
 * except the original node DAG edges borrowed by the three node partitions.
 * Other partition graph views borrow owned quotient/condensation edge arrays.
 * Keep the result unchanged until freeing it; copying it does not clone ownership.
 */
typedef struct {
    uint32_t *stage_goal; /* nodes_by_stage.part_count authored parent Goal IDs */

    graph_partition nodes_by_stage; /* node -> Stage, over the complete node DAG */
    graph_partition nodes_by_goal;  /* node -> Goal, over the complete node DAG */
    graph_quotient stage_graph;
    graph_quotient goal_graph;

    graph_partition stages_by_scc; /* Stage -> Stage SCC; source is stage_graph */
    graph_partition goals_by_scc;  /* Goal -> Goal SCC; source is goal_graph */
    graph_quotient stage_condensation;
    graph_quotient goal_condensation;

    /* The recursive child graphs, with internal/crossing source edge IDs. */
    graph_partition stage_sccs_by_goal_scc; /* source is stage_condensation */
    graph_partition nodes_by_stage_scc;    /* source is the original node DAG */
} layout_hierarchy;

/*
 * Take a valid node DAG and readable authored parent arrays: node_stage has
 * node_dag.vertex_count entries, stage_goal has stage_count entries. Empty
 * arrays may be NULL. DAG validity is a caller precondition; this operation
 * does not repeat cycle removal or node SCC analysis. All Stage/Goal vertices
 * remain, including empty containers. SCC IDs follow scc_compute's ordering.
 *
 * Copies the input maps; the caller may release them after return. The node
 * DAG's edge array must outlive the result and all borrowed subgraph views.
 * Quotient members refer to node DAG edge IDs; condensation members refer to
 * their corresponding quotient edge IDs (not directly to node edges).
 *
 * out must be non-NULL and zero-initialized. Returns 0 on success, 1 on invalid
 * parent IDs, inconsistent SCC containment, or allocation/size failure.
 * Failure frees partial work and leaves out untouched.
 */
int build_layout_hierarchy(directed_graph_view node_dag,
                           uint32_t stage_count, const uint32_t *node_stage,
                           uint32_t goal_count, const uint32_t *stage_goal,
                           layout_hierarchy *out);

/* Release owned arrays and reset the result; the borrowed node DAG survives. */
void free_layout_hierarchy(layout_hierarchy *hierarchy);
