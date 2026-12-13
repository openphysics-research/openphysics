#ifdef NDEBUG
#error "graph_quotient.test.c requires active assertions"
#endif

#include "../headers/graph_quotient.h"
#include "../headers/scc.h"

#include <assert.h>
#include <stddef.h>

static void check_ids(const uint32_t *actual, const uint32_t *expected, uint32_t count){
    for (uint32_t i = 0; i < count; ++i) assert(actual[i] == expected[i]);
}

static void check_edges(const directed_edge *actual, const directed_edge *expected, uint32_t count){
    for (uint32_t i = 0; i < count; ++i) {
        assert(actual[i].source == expected[i].source);
        assert(actual[i].target == expected[i].target);
    }
}

static void check_zero(const graph_quotient *quotient){
    assert(quotient->vertex_count == 0 && quotient->edge_count == 0);
    assert(quotient->edges == NULL && quotient->member_offsets == NULL);
    assert(quotient->members == NULL);
}

static void grouped_edges(void){
    /* Interleaved projected pairs, an empty part, internal edges, a loop,
     * reciprocal quotient edges, and both exact and projected duplicates.
     */
    const directed_edge edges[] = {
        {0, 1}, {1, 3}, {4, 0}, {2, 3}, {3, 4}, {4, 4},
        {0, 1}, {5, 1}, {4, 0}, {3, 2}, {0, 2}
    };
    const uint32_t map[] = {2, 0, 2, 0, 1, 1};
    const uint32_t crossing[] = {0, 2, 3, 4, 6, 7, 8, 9};
    const directed_edge expected_edges[] = {{0, 1}, {0, 2}, {1, 0}, {1, 2}, {2, 0}};
    const uint32_t offsets[] = {0, 1, 2, 3, 5, 8};
    const uint32_t members[] = {4, 9, 7, 2, 8, 0, 3, 6};
    graph_partition partition = {0};
    graph_quotient result = {0}, repeated = {0};
    assert(build_graph_partition((directed_graph_view){6, 11, edges}, 4, map, &partition) == 0);
    assert(build_graph_quotient(&partition, &result) == 0);
    assert(build_graph_quotient(&partition, &repeated) == 0);
    assert(result.vertex_count == 4 && result.edge_count == 5);
    check_edges(result.edges, expected_edges, 5);
    check_ids(result.member_offsets, offsets, 6);
    check_ids(result.members, members, 8);
    assert(repeated.vertex_count == result.vertex_count && repeated.edge_count == result.edge_count);
    check_edges(repeated.edges, result.edges, 5);
    check_ids(repeated.member_offsets, result.member_offsets, 6);
    check_ids(repeated.members, result.members, 8);

    /* The sorted output neither reorders input lists nor borrows their storage. */
    check_ids(partition.crossing_edges, crossing, 8);
    check_ids(partition.part_of, map, 6);
    assert(result.edges != edges && result.members != partition.crossing_edges);
    free_graph_partition(&partition);
    free_graph_quotient(&repeated);
    check_zero(&repeated);
    check_edges(result.edges, expected_edges, 5);
    check_ids(result.members, members, 8);
    directed_graph_view view = quotient_graph_view(&result);
    assert(view.vertex_count == 4 && view.edge_count == 5 && view.edges == result.edges);
    free_graph_quotient(&result);
    check_zero(&result);
    free_graph_quotient(&result);
}

static void empty_and_single_edge(void){
    for (uint32_t parts = 0; parts <= 3; ++parts) {
        graph_partition partition = {0};
        graph_quotient result = {0};
        assert(build_graph_partition((directed_graph_view){0}, parts, NULL, &partition) == 0);
        assert(build_graph_quotient(&partition, &result) == 0);
        assert(result.vertex_count == parts && result.edge_count == 0);
        assert(result.edges == NULL && result.members == NULL);
        assert(result.member_offsets != NULL && result.member_offsets[0] == 0);
        free_graph_quotient(&result);
        free_graph_partition(&partition);
    }

    const directed_edge edges[] = {{0, 1}, {1, 1}};
    uint32_t map[] = {2, 2};
    graph_partition partition = {0};
    graph_quotient result = {0};
    assert(build_graph_partition((directed_graph_view){2, 2, edges}, 3, map, &partition) == 0);
    assert(build_graph_quotient(&partition, &result) == 0);
    assert(result.vertex_count == 3 && result.edge_count == 0);
    assert(result.edges == NULL && result.members == NULL && result.member_offsets[0] == 0);
    free_graph_quotient(&result);
    free_graph_partition(&partition);

    map[1] = 0;
    assert(build_graph_partition((directed_graph_view){2, 2, edges}, 3, map, &partition) == 0);
    assert(build_graph_quotient(&partition, &result) == 0);
    assert(result.vertex_count == 3 && result.edge_count == 1);
    assert(result.edges[0].source == 2 && result.edges[0].target == 0);
    assert(result.member_offsets[0] == 0 && result.member_offsets[1] == 1);
    assert(result.members[0] == 0);
    free_graph_quotient(&result);
    free_graph_partition(&partition);
}

static void dag_with_cyclic_quotient(void){
    const directed_edge edges[] = {{0, 1}, {2, 3}};
    const uint32_t map[] = {0, 1, 1, 0};
    const directed_edge expected[] = {{0, 1}, {1, 0}};
    graph_partition partition = {0};
    graph_quotient result = {0};
    assert(build_graph_partition((directed_graph_view){4, 2, edges}, 2, map, &partition) == 0);
    assert(build_graph_quotient(&partition, &result) == 0);
    assert(result.vertex_count == 2 && result.edge_count == 2);
    check_edges(result.edges, expected, 2);
    assert(result.member_offsets[0] == 0 && result.member_offsets[1] == 1);
    assert(result.member_offsets[2] == 2 && result.members[0] == 0 && result.members[1] == 1);
    free_graph_quotient(&result);
    free_graph_partition(&partition);
}

static void scc_condensation(void){
    /* SCCs {0,1}, {2,3}, {4}, {5}; two distinct inputs support the first arc. */
    const directed_edge edges[] = {{0, 1}, {1, 0}, {1, 2}, {0, 2}, {2, 3}, {3, 2}, {3, 4}};
    const directed_graph_view graph = {6, 7, edges};
    const directed_edge expected[] = {{0, 1}, {1, 2}};
    const uint32_t offsets[] = {0, 2, 3}, members[] = {2, 3, 6};
    scc_result scc = {0}, condensed_scc = {0};
    graph_partition partition = {0};
    graph_quotient result = {0};
    assert(scc_compute(graph.vertex_count, graph.edge_count, graph.edges, &scc) == 0);
    assert(scc.component_count == 4);
    assert(build_graph_partition(graph, scc.component_count, scc.component_of, &partition) == 0);
    assert(build_graph_quotient(&partition, &result) == 0);
    assert(result.vertex_count == 4 && result.edge_count == 2);
    check_edges(result.edges, expected, 2);
    check_ids(result.member_offsets, offsets, 3);
    check_ids(result.members, members, 3);
    directed_graph_view view = quotient_graph_view(&result);
    assert(scc_compute(view.vertex_count, view.edge_count, view.edges, &condensed_scc) == 0);
    assert(condensed_scc.component_count == 4);
    free_scc_result(&condensed_scc);
    free_graph_quotient(&result);
    free_graph_partition(&partition);
    free_scc_result(&scc);
}

int main(void){
    grouped_edges();
    empty_and_single_edge();
    dag_with_cyclic_quotient();
    scc_condensation();
    return 0;
}
