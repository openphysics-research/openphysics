#ifdef NDEBUG
#error "graph_partition.test.c requires active assertions"
#endif

#include "../headers/graph_partition.h"

#include <assert.h>
#include <stddef.h>
#include <string.h>

static void check_ids(const uint32_t *actual, const uint32_t *expected, uint32_t count){
    for (uint32_t i = 0; i < count; ++i) assert(actual[i] == expected[i]);
}

static void check_zero(const graph_partition *partition){
    assert(partition->graph.vertex_count == 0 && partition->graph.edge_count == 0);
    assert(partition->graph.edges == NULL && partition->part_count == 0);
    assert(partition->part_of == NULL && partition->vertex_offsets == NULL);
    assert(partition->vertices == NULL && partition->internal_edge_offsets == NULL);
    assert(partition->internal_edges == NULL && partition->crossing_edges == NULL);
    assert(partition->crossing_edge_count == 0);
}

static void mixed_partition(void){
    /* Unsorted endpoints, a loop, parallel edges, cycles, and an isolated vertex.
     * Noncontiguous memberships and empty parts expose ID/remapping mistakes.
     */
    const directed_edge edges[] = {
        {4, 1}, {0, 1}, {6, 3}, {2, 2}, {1, 4}, {0, 2},
        {4, 1}, {3, 5}, {2, 0}, {5, 6}, {6, 0}
    };
    const directed_graph_view graph = {8, 11, edges};
    const uint32_t original_map[] = {2, 0, 2, 3, 0, 2, 3, 0};
    uint32_t map[8];
    memcpy(map, original_map, sizeof(map));
    const uint32_t vertex_offsets[] = {0, 3, 3, 6, 8, 8};
    const uint32_t vertices[] = {1, 4, 7, 0, 2, 5, 3, 6};
    const uint32_t edge_offsets[] = {0, 3, 3, 6, 7, 7};
    const uint32_t internal[] = {0, 4, 6, 3, 5, 8, 2};
    const uint32_t crossing[] = {1, 7, 9, 10};
    graph_partition result = {0}, repeated = {0};
    assert(build_graph_partition(graph, 5, map, &result) == 0);
    assert(build_graph_partition(graph, 5, map, &repeated) == 0);
    assert(result.graph.edges == edges && result.graph.vertex_count == 8);
    assert(result.graph.edge_count == 11 && result.part_count == 5);
    assert(result.part_of != map);
    check_ids(map, original_map, 8);
    check_ids(result.part_of, map, 8);
    check_ids(result.vertex_offsets, vertex_offsets, 6);
    check_ids(result.vertices, vertices, 8);
    check_ids(result.internal_edge_offsets, edge_offsets, 6);
    check_ids(result.internal_edges, internal, 7);
    assert(result.crossing_edge_count == 4);
    check_ids(result.crossing_edges, crossing, 4);
    check_ids(repeated.part_of, result.part_of, 8);
    check_ids(repeated.vertex_offsets, result.vertex_offsets, 6);
    check_ids(repeated.vertices, result.vertices, 8);
    check_ids(repeated.internal_edge_offsets, result.internal_edge_offsets, 6);
    check_ids(repeated.internal_edges, result.internal_edges, 7);
    assert(repeated.crossing_edge_count == result.crossing_edge_count);
    check_ids(repeated.crossing_edges, result.crossing_edges, 4);

    /* The copied map survives changes to the caller's temporary map. */
    map[0] = 4;
    assert(result.part_of[0] == 2);
    for (uint32_t p = 0; p < 5; ++p) {
        subgraph_view view = partition_subgraph(&result, p);
        assert(view.graph.edges == edges && view.graph.vertex_count == 8);
        assert(view.graph.edge_count == 11);
        assert(view.vertex_count == vertex_offsets[p + 1] - vertex_offsets[p]);
        assert(view.edge_count == edge_offsets[p + 1] - edge_offsets[p]);
        assert(view.vertex_ids == result.vertices + vertex_offsets[p]);
        assert(view.edge_ids == result.internal_edges + edge_offsets[p]);
        check_ids(view.vertex_ids, vertices + vertex_offsets[p], view.vertex_count);
        check_ids(view.edge_ids, internal + edge_offsets[p], view.edge_count);
    }
    free_graph_partition(&result);
    check_zero(&result);
    /* Freeing one result must leave the other result and borrowed graph usable. */
    check_ids(repeated.vertices, vertices, 8);
    assert(edges[0].source == 4 && edges[0].target == 1);
    free_graph_partition(&repeated);
    free_graph_partition(&result);
}

static void empty_inputs(void){
    for (uint32_t parts = 0; parts <= 3; ++parts) {
        graph_partition result = {0};
        assert(build_graph_partition((directed_graph_view){0}, parts, NULL, &result) == 0);
        assert(result.part_count == parts);
        assert(result.part_of == NULL && result.vertices == NULL);
        assert(result.internal_edges == NULL && result.crossing_edges == NULL);
        assert(result.crossing_edge_count == 0);
        for (uint32_t p = 0; p <= parts; ++p) {
            assert(result.vertex_offsets[p] == 0 && result.internal_edge_offsets[p] == 0);
        }
        for (uint32_t p = 0; p < parts; ++p) {
            subgraph_view view = partition_subgraph(&result, p);
            assert(view.vertex_count == 0 && view.edge_count == 0);
            assert(view.vertex_ids == NULL && view.edge_ids == NULL);
        }
        free_graph_partition(&result);
        check_zero(&result);
    }

    uint32_t map[] = {1, 0, 1};
    graph_partition result = {0};
    assert(build_graph_partition((directed_graph_view){3, 0, NULL}, 2, map, &result) == 0);
    const uint32_t expected[] = {1, 0, 2};
    check_ids(result.vertices, expected, 3);
    assert(result.vertex_offsets[1] == 1 && result.vertex_offsets[2] == 3);
    assert(result.internal_edges == NULL && result.crossing_edges == NULL);
    assert(partition_subgraph(&result, 1).edge_count == 0);
    assert(partition_subgraph(&result, 1).edge_ids == NULL);
    free_graph_partition(&result);
}

static void all_internal_or_crossing(void){
    const directed_edge edges[] = {{0, 1}, {1, 2}, {0, 2}};
    const directed_graph_view graph = {3, 3, edges};
    const uint32_t edge_ids[] = {0, 1, 2};
    uint32_t map[] = {0, 0, 0};
    graph_partition result = {0};
    assert(build_graph_partition(graph, 1, map, &result) == 0);
    assert(result.internal_edge_offsets[1] == 3);
    check_ids(result.internal_edges, edge_ids, 3);
    assert(result.crossing_edge_count == 0 && result.crossing_edges == NULL);
    free_graph_partition(&result);

    map[0] = 2; map[1] = 1; map[2] = 0;
    assert(build_graph_partition(graph, 3, map, &result) == 0);
    const uint32_t expected_vertices[] = {2, 1, 0};
    check_ids(result.vertices, expected_vertices, 3);
    assert(result.internal_edge_offsets[3] == 0 && result.internal_edges == NULL);
    assert(result.crossing_edge_count == 3);
    check_ids(result.crossing_edges, edge_ids, 3);
    free_graph_partition(&result);
}

static void invalid_maps(void){
    const directed_graph_view graph = {3, 0, NULL};
    uint32_t map[] = {0, 1, 2};
    graph_partition result = {0};
    assert(build_graph_partition(graph, 2, map, &result) == 1);
    check_zero(&result);
    map[2] = UINT32_MAX;
    assert(build_graph_partition(graph, 3, map, &result) == 1);
    check_zero(&result);
    assert(build_graph_partition(graph, 0, map, &result) == 1);
    check_zero(&result);
}

int main(void){
    mixed_partition();
    empty_inputs();
    all_internal_or_crossing();
    invalid_maps();
    return 0;
}
