#include "fixtures.h"

#include <stdlib.h>
#include <string.h>

static int count_bytes(uint32_t count, size_t element_size,
                       size_t *bytes){
    if (bytes == NULL) {
        return 1;
    }
    if (count != 0U && (size_t)count > SIZE_MAX / element_size) {
        return 1;
    }
    *bytes = (size_t)count * element_size;
    return 0;
}

static void *zero_array(uint32_t count, size_t element_size){
    size_t bytes = 0U;

    if (count_bytes(count, element_size, &bytes) != 0 || bytes == 0U) {
        return NULL;
    }
    return calloc(1U, bytes);
}

static int valid_edge_list(uint32_t nodes, uint32_t edge_count,
                           const directed_edge *edges){
    if (edge_count != 0U && edges == NULL) {
        return 1;
    }

    for (uint32_t i = 0U; i < edge_count; ++i) {
        if (edges[i].source >= nodes || edges[i].target >= nodes ||
            edges[i].source == edges[i].target) {
            return 1;
        }
    }
    return 0;
}

static int edge_precedes(const directed_edge *left,
                         const directed_edge *right){
    return left->target < right->target ||
           (left->target == right->target && left->source < right->source);
}

static void sort_imported_edges(uint32_t edge_count,
                                directed_edge *edges){
    for (uint32_t i = 1U; i < edge_count; ++i) {
        directed_edge current = edges[i];
        uint32_t j = i;

        while (j != 0U && edge_precedes(&current, &edges[j - 1U])) {
            edges[j] = edges[j - 1U];
            --j;
        }
        edges[j] = current;
    }
}

int fixture_graph(uint32_t nodes, uint32_t stages, uint32_t goals,
                  const uint32_t *node_parents,
                  const uint32_t *stage_parents,
                  uint32_t edges, const directed_edge *edge_list,
                  graph_data *out){
    graph_data graph = {0};
    directed_edge *canonical_edges = NULL;

    if (out == NULL || (nodes != 0U && node_parents == NULL) ||
        (stages != 0U && stage_parents == NULL) ||
        valid_edge_list(nodes, edges, edge_list) != 0) {
        return 1;
    }

    for (uint32_t i = 0U; i < nodes; ++i) {
        if (node_parents[i] >= stages) {
            return 1;
        }
    }
    for (uint32_t i = 0U; i < stages; ++i) {
        if (stage_parents[i] >= goals) {
            return 1;
        }
    }

    graph.format_version = 1U;
    graph.generation = 1U;
    graph.nodeArrLen = nodes;
    graph.stageArrLen = stages;
    graph.goalArrLen = goals;
    graph.edgeArrLen = edges;
    graph.nodeArr = zero_array(nodes, sizeof(*graph.nodeArr));
    graph.stageArr = zero_array(stages, sizeof(*graph.stageArr));
    graph.edgeArr = zero_array(edges, sizeof(*graph.edgeArr));
    if ((nodes != 0U && graph.nodeArr == NULL) ||
        (stages != 0U && graph.stageArr == NULL) ||
        (edges != 0U && graph.edgeArr == NULL)) {
        goto fail;
    }
    canonical_edges = zero_array(edges, sizeof(*canonical_edges));
    if (edges != 0U && canonical_edges == NULL) {
        goto fail;
    }
    if (edges != 0U) {
        memcpy(canonical_edges, edge_list,
               (size_t)edges * sizeof(*canonical_edges));
        sort_imported_edges(edges, canonical_edges);
        for (uint32_t i = 1U; i < edges; ++i) {
            if (canonical_edges[i - 1U].source == canonical_edges[i].source &&
                canonical_edges[i - 1U].target == canonical_edges[i].target) {
                goto fail;
            }
        }
    }

    for (uint32_t i = 0U; i < nodes; ++i) {
        graph.nodeArr[i].parent_stage = node_parents[i];
    }
    for (uint32_t i = 0U; i < stages; ++i) {
        graph.stageArr[i].parent_goal = stage_parents[i];
    }
    for (uint32_t i = 0U; i < edges; ++i) {
        uint32_t source = canonical_edges[i].source;
        uint32_t target = canonical_edges[i].target;
        graph.edgeArr[i].top = target;
        graph.edgeArr[i].bottom = source;
    }

    free(canonical_edges);
    *out = graph;
    return 0;

fail:
    free(canonical_edges);
    free_graph_data(&graph);
    return 1;
}
