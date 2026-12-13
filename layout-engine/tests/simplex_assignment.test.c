#ifdef NDEBUG
#error "simplex_assignment.test.c requires active assertions"
#endif

#include "../headers/simplex_assignment.h"

#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static void check_result_zero(const local_assignment_result *result){
    assert(result->object_count == 0 && result->offsets == NULL);
}

static int add_i64(int64_t a, int64_t b, int64_t *out){
    if ((b > 0 && a > INT64_MAX - b) ||
        (b < 0 && a < INT64_MIN - b)) return 0;
    *out = a + b;
    return 1;
}

static void check_offset_contract(const local_assignment_problem *local,
                                 const local_assignment_result *result){
    assert(result->object_count == local->order.vertex_count);
    int have_nonempty = 0;
    int64_t minimum = INT64_MAX;
    for (uint32_t object = 0; object < result->object_count; ++object) {
        if (local->span[object] == 0) {
            assert(result->offsets[object] == 0);
        } else {
            assert(result->offsets[object] >= 0);
            if (result->offsets[object] < minimum) minimum = result->offsets[object];
            have_nonempty = 1;
        }
        int64_t end;
        assert(add_i64(result->offsets[object], local->span[object], &end));
    }
    if (have_nonempty) assert(minimum == 0);
    for (uint32_t edge = 0; edge < local->order.edge_count; ++edge) {
        directed_edge arc = local->order.edges[edge];
        assert(result->offsets[arc.target] >=
               result->offsets[arc.source] + local->span[arc.source]);
    }
}

static const directed_edge mixed_edges[] = {
    {0,1}, {0,2}, {2,3}, {3,4}, {4,5}, {1,5}, {1,5}
};
static const uint32_t mixed_vertices[] = {0,1,2,3,4,5};
static const uint32_t mixed_edge_ids[] = {0,1,2,3,4,5,6};
static const uint32_t mixed_object_ids[] = {10,11,12,13};
static const local_assignment_node mixed_nodes[] = {
    {0,0,0,0}, {1,1,0,0}, {2,2,1,0},
    {2,3,0,1}, {2,2,1,2}, {3,4,1,0}
};
static const directed_edge mixed_order[] = {
    {0,1}, {0,2}, {1,3}, {2,3}
};

static local_assignment_status build_mixed_local(
    local_assignment_problem *local, const directed_edge *edges,
    const uint32_t *vertices, const uint32_t *edge_ids,
    const uint32_t *object_ids, const local_assignment_node *nodes,
    const directed_edge *order){
    const subgraph_view dependencies = {
        (directed_graph_view){6,7,edges}, 6, vertices, 7, edge_ids
    };
    return build_local_assignment_problem(
        (directed_graph_view){4,4,order}, object_ids, dependencies, nodes, NULL, local);
}

static int64_t mixed_direct_score(uint32_t dependency_weight,
                                  uint32_t goal_weight,
                                  const int64_t *starts){
    int64_t score = 0;
    for (uint32_t e = 0; e < 7; ++e) {
        directed_edge edge = mixed_edges[e];
        const local_assignment_node *source = &mixed_nodes[edge.source];
        const local_assignment_node *target = &mixed_nodes[edge.target];
        int64_t source_level = starts[source->object] + source->level;
        int64_t target_level = starts[target->object] + target->level;
        score += (int64_t)dependency_weight * (target_level - source_level);
    }
    for (uint32_t goal = 0; goal < 2; ++goal) {
        int64_t minimum = INT64_MAX, maximum = INT64_MIN;
        for (uint32_t node = 0; node < 6; ++node) {
            if (mixed_nodes[node].goal != goal) continue;
            int64_t level = starts[mixed_nodes[node].object] + mixed_nodes[node].level;
            if (level < minimum) minimum = level;
            if (level > maximum) maximum = level;
        }
        score += (int64_t)goal_weight * (maximum - minimum);
    }
    return score;
}

static void mixed_goals_and_weight_tradeoff(void){
    const layout_parameters choices[] = {{.dependency_weight=3,.goal_span_weight=1}, {.dependency_weight=1,.goal_span_weight=3}};
    const int64_t expected_starts[][4] = {{0,3,1,4}, {0,2,1,4}};
    const int64_t expected_scores[] = {33,25};
    const local_assignment_policy policy = assign_levels_simplex;
    for (uint32_t choice = 0; choice < 2; ++choice) {
        local_assignment_problem local = {0};
        local_assignment_result result = {0};
        assert(build_mixed_local(&local, mixed_edges, mixed_vertices,
                                 mixed_edge_ids, mixed_object_ids, mixed_nodes,
                                 mixed_order) == LOCAL_ASSIGNMENT_OK);
        assert(local.span[0] == 1 && local.span[1] == 1 &&
               local.span[2] == 3 && local.span[3] == 1);
        assert(policy(&local, &choices[choice], &result) == LOCAL_ASSIGNMENT_OK);
        check_offset_contract(&local, &result);
        for (uint32_t object = 0; object < 4; ++object)
            assert(result.offsets[object] == expected_starts[choice][object]);
        assert(mixed_direct_score(choices[choice].dependency_weight,
                                  choices[choice].goal_span_weight,
                                  result.offsets) == expected_scores[choice]);
        free_local_assignment_result(&result);
        check_result_zero(&result);
        free_local_assignment_problem(&local);
    }
}

static void unequal_spans_and_empty_object(void){
    const uint32_t object_ids[] = {20,21,22,23};
    const uint32_t vertices[14] = {
        0,1,2,3,4,5,6,7,8,9,10,11,12,13
    };
    local_assignment_node nodes[14] = {
        {0,0,0,0}, {0,0,0,1}, {0,0,0,2}, {1,1,1,0},
        {2,2,2,0}, {2,2,2,1}, {2,2,2,2}, {2,2,2,3},
        {2,2,2,4}, {2,2,2,5}, {2,2,2,6}, {2,2,2,7},
        {2,2,2,8}, {2,2,2,9}
    };
    const directed_edge order[] = {{0,1}};
    const subgraph_view dependencies = {
        (directed_graph_view){14,0,NULL}, 14, vertices, 0, NULL
    };
    local_assignment_problem local = {0};
    local_assignment_result result = {0};
    assert(build_local_assignment_problem((directed_graph_view){4,1,order}, object_ids,
                                          dependencies, nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0}, &result) == LOCAL_ASSIGNMENT_OK);
    check_offset_contract(&local, &result);
    assert(result.offsets[0] == 0 && result.offsets[1] == 3 &&
           result.offsets[2] == 0 && result.offsets[3] == 0);
    free_local_assignment_result(&result);
    free_local_assignment_problem(&local);
}

static void empty_and_deterministic_ownership(void){
    local_assignment_problem local = {0};
    local_assignment_result result = {0};
    assert(build_local_assignment_problem((directed_graph_view){0}, NULL,
                                          (subgraph_view){0}, NULL, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0}, &result) == LOCAL_ASSIGNMENT_OK);
    check_result_zero(&result);
    free_local_assignment_result(&result);
    free_local_assignment_problem(&local);

    const uint32_t empty_ids[] = {4,8,15};
    assert(build_local_assignment_problem((directed_graph_view){3,0,NULL}, empty_ids,
                                          (subgraph_view){0}, NULL, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=UINT32_MAX,.goal_span_weight=UINT32_MAX},
                                 &result) == LOCAL_ASSIGNMENT_OK);
    assert(result.object_count == 3);
    for (uint32_t object = 0; object < 3; ++object) assert(result.offsets[object] == 0);
    free_local_assignment_result(&result);
    free_local_assignment_problem(&local);

    directed_edge edges[7], order[4];
    uint32_t vertices[6], edge_ids[7], object_ids[4];
    local_assignment_node nodes[6];
    memcpy(edges, mixed_edges, sizeof(edges));
    memcpy(order, mixed_order, sizeof(order));
    memcpy(vertices, mixed_vertices, sizeof(vertices));
    memcpy(edge_ids, mixed_edge_ids, sizeof(edge_ids));
    memcpy(object_ids, mixed_object_ids, sizeof(object_ids));
    memcpy(nodes, mixed_nodes, sizeof(nodes));
    assert(build_mixed_local(&local, edges, vertices, edge_ids, object_ids, nodes, order) ==
           LOCAL_ASSIGNMENT_OK);
    local_assignment_result first = {0}, second = {0};
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=3,.goal_span_weight=1}, &first) == LOCAL_ASSIGNMENT_OK);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=3,.goal_span_weight=1}, &second) == LOCAL_ASSIGNMENT_OK);
    const int64_t expected[] = {0,3,1,4};
    assert(first.offsets != second.offsets);
    assert(first.offsets != local.span && second.offsets != local.span);
    for (uint32_t object = 0; object < 4; ++object) {
        assert(first.offsets[object] == second.offsets[object]);
        assert(first.offsets[object] == expected[object]);
    }
    free_local_assignment_problem(&local);
    for (uint32_t i = 0; i < 7; ++i) edges[i] = (directed_edge){9,9};
    for (uint32_t i = 0; i < 4; ++i) {
        order[i] = (directed_edge){9,9};
        object_ids[i] = UINT32_MAX;
    }
    for (uint32_t i = 0; i < 6; ++i) {
        vertices[i] = UINT32_MAX;
        nodes[i] = (local_assignment_node){9,9,9,9};
    }
    for (uint32_t i = 0; i < 7; ++i) edge_ids[i] = UINT32_MAX;
    for (uint32_t object = 0; object < 4; ++object) {
        assert(first.offsets[object] == second.offsets[object]);
        assert(first.offsets[object] == expected[object]);
    }
    free_local_assignment_result(&first);
    free_local_assignment_result(&second);
    check_result_zero(&first);
    check_result_zero(&second);
}

static void range_propagation_and_composed_span(void){
    const uint32_t one_id[] = {0};
    const uint32_t two_vertices[] = {0,1};
    const directed_edge internal_edge[] = {{0,1}};
    const uint32_t internal_id[] = {0};
    local_assignment_node maximum_nodes[] = {
        {0,0,0,0}, {0,0,0,INT64_MAX - 1}
    };
    const subgraph_view internal_dependencies = {
        (directed_graph_view){2,1,internal_edge}, 2, two_vertices, 1, internal_id
    };
    local_assignment_problem local = {0};
    local_assignment_result result = {0};
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, one_id,
                                          internal_dependencies, maximum_nodes, NULL, &local) ==
           LOCAL_ASSIGNMENT_OK);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0}, &result) ==
           LOCAL_ASSIGNMENT_OK);
    assert(result.object_count == 1 && result.offsets[0] == 0 && local.span[0] == INT64_MAX);
    free_local_assignment_result(&result);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=2,.goal_span_weight=0}, &result) ==
           LOCAL_ASSIGNMENT_RANGE);
    check_result_zero(&result);
    free_local_assignment_problem(&local);

    const uint32_t two_ids[] = {0,1};
    const uint32_t composed_vertices[] = {0,1,2};
    local_assignment_node composed_nodes[] = {
        {0,0,0,0}, {0,0,0,INT64_MAX - 1}, {1,0,0,0}
    };
    const directed_edge composed_order[] = {{0,1}};
    assert(build_local_assignment_problem((directed_graph_view){2,1,composed_order},
                                          two_ids,
                                          (subgraph_view){
                                              (directed_graph_view){3,0,NULL}, 3,
                                              composed_vertices, 0, NULL
                                          }, composed_nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    /* The numeric order constraint is valid at MAX, but B's span would end at
     * MAX+1 after normalization, so the adapter must reject composition. */
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0}, &result) ==
           LOCAL_ASSIGNMENT_RANGE);
    check_result_zero(&result);
    free_local_assignment_problem(&local);

    composed_nodes[1].level = INT64_MAX - 2;
    assert(build_local_assignment_problem((directed_graph_view){2,1,composed_order},
                                          two_ids,
                                          (subgraph_view){
                                              (directed_graph_view){3,0,NULL}, 3,
                                              composed_vertices, 0, NULL
                                          }, composed_nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0}, &result) ==
           LOCAL_ASSIGNMENT_OK);
    check_offset_contract(&local, &result);
    assert(result.offsets[0] == 0 && result.offsets[1] == INT64_MAX - 1);
    free_local_assignment_result(&result);
    free_local_assignment_problem(&local);

    const directed_edge long_chain[] = {{0,1}, {1,2}};
    const uint32_t three_ids[] = {0,1,2};
    const uint32_t long_vertices[] = {0,1,2,3};
    const local_assignment_node three_nodes[] = {
        {0,0,0,0}, {0,0,0,INT64_MAX - 1}, {1,0,0,0}, {2,0,0,0}
    };
    assert(build_local_assignment_problem((directed_graph_view){3,2,long_chain},
                                          three_ids,
                                          (subgraph_view){
                                              (directed_graph_view){4,0,NULL}, 4,
                                              long_vertices, 0, NULL
                                          }, three_nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(assign_levels_simplex(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0}, &result) ==
           LOCAL_ASSIGNMENT_RANGE);
    check_result_zero(&result);
    free_local_assignment_problem(&local);
}

int main(void){
    mixed_goals_and_weight_tradeoff();
    unequal_spans_and_empty_object();
    empty_and_deterministic_ownership();
    range_propagation_and_composed_span();
    return 0;
}
