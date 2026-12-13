#ifdef NDEBUG
#error "hierarchical_assignment.test.c requires active assertions"
#endif

#include "../headers/hierarchical_assignment.h"
#include "../headers/simplex_assignment.h"

#include <assert.h>
#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define MAX_CALLS 8
#define MAX_OBJECTS 16
#define MAX_NODES 32
#define MAX_EDGES 32

static void check_add_i64(int64_t a, int64_t b, int64_t *out)
{
    assert(!((b > 0 && a > INT64_MAX - b) ||
              (b < 0 && a < INT64_MIN - b)));
    *out = a + b;
}

typedef struct {
    uint32_t call_count;
    uint32_t fail_call;
    local_assignment_status fail_status;
    uint32_t object_count[MAX_CALLS];
    uint32_t dependency_count[MAX_CALLS];
    uint32_t dependency_edge_count[MAX_CALLS];
    uint32_t order_edge_count[MAX_CALLS];
    directed_graph_view dependency_graph[MAX_CALLS];
    uint32_t object_ids[MAX_CALLS][MAX_OBJECTS];
    uint32_t dependency_vertices[MAX_CALLS][MAX_NODES];
    uint32_t dependency_edges[MAX_CALLS][MAX_EDGES];
    directed_edge order_edges[MAX_CALLS][MAX_EDGES];
    local_assignment_node nodes[MAX_CALLS][MAX_NODES];
    int64_t spans[MAX_CALLS][MAX_OBJECTS];
    assignment_history history[MAX_CALLS][MAX_OBJECTS];
    assignment_history start_history[MAX_CALLS][MAX_OBJECTS];
    unsigned char has_history[MAX_CALLS];
    unsigned char solve;
} trace_state;

static trace_state *active_trace;

static local_assignment_status trace_policy(
    const local_assignment_problem *problem,
    const layout_parameters *parameters,
    local_assignment_result *out)
{
    (void)parameters;
    assert(active_trace != NULL);
    assert(problem != NULL);
    assert(out != NULL);
    assert(active_trace->call_count < MAX_CALLS);
    const uint32_t call = active_trace->call_count++;
    assert(problem->order.vertex_count <= MAX_OBJECTS);
    assert(problem->dependencies.vertex_count <= MAX_NODES);
    assert(problem->dependencies.edge_count <= MAX_EDGES);
    assert(problem->order.edge_count <= MAX_EDGES);

    active_trace->object_count[call] = problem->order.vertex_count;
    active_trace->dependency_count[call] = problem->dependencies.vertex_count;
    active_trace->dependency_edge_count[call] = problem->dependencies.edge_count;
    active_trace->order_edge_count[call] = problem->order.edge_count;
    active_trace->dependency_graph[call] = problem->dependencies.graph;
    active_trace->has_history[call] = problem->history != NULL;
    for (uint32_t i = 0; i < problem->order.vertex_count; ++i) {
        active_trace->object_ids[call][i] = problem->object_ids[i];
        active_trace->spans[call][i] = problem->span[i];
        if (problem->history) active_trace->history[call][i] = problem->history[i];
        if (problem->start_history) active_trace->start_history[call][i] = problem->start_history[i];
    }
    for (uint32_t i = 0; i < problem->dependencies.vertex_count; ++i)
        active_trace->dependency_vertices[call][i] = problem->dependencies.vertex_ids[i];
    for (uint32_t i = 0; i < problem->dependencies.edge_count; ++i)
        active_trace->dependency_edges[call][i] = problem->dependencies.edge_ids[i];
    for (uint32_t i = 0; i < problem->order.edge_count; ++i)
        active_trace->order_edges[call][i] = problem->order.edges[i];
    for (uint32_t i = 0; i < problem->dependencies.vertex_count; ++i)
        active_trace->nodes[call][i] = problem->nodes[i];

    if (active_trace->fail_call == call + 1)
        return active_trace->fail_status;
    if (active_trace->solve) return assign_levels_simplex(problem, parameters, out);

    local_assignment_result result = {0};
    result.object_count = problem->order.vertex_count;
    if (problem->order.vertex_count != 0) {
        result.offsets = calloc(problem->order.vertex_count, sizeof *result.offsets);
        assert(result.offsets != NULL);
    }
    for (uint32_t pass = 0; pass < problem->order.vertex_count; ++pass) {
        for (uint32_t i = 0; i < problem->order.edge_count; ++i) {
            const directed_edge edge = problem->order.edges[i];
            int64_t candidate;
            check_add_i64(result.offsets[edge.source],
                          problem->span[edge.source], &candidate);
            if (result.offsets[edge.target] < candidate)
                result.offsets[edge.target] = candidate;
        }
    }

    /* Earliest starts from zero already satisfy normalization. The test
     * policy uses only tiny DAGs; it is independent of the production solver. */
    for (uint32_t i = 0; i < problem->order.vertex_count; ++i) {
        int64_t end;
        check_add_i64(result.offsets[i], problem->span[i], &end);
    }
    *out = result;
    return LOCAL_ASSIGNMENT_OK;
}

static void assert_result_zero(const hierarchical_assignment_result *result)
{
    assert(result->node_count == 0);
    assert(result->node_levels == NULL);
    assert(result->span == 0);
    assert(result->stage_scc_count == 0 && result->goal_scc_count == 0);
    assert(result->node_local_levels == NULL);
    assert(result->node_origins == NULL && result->stage_origins == NULL);
    assert(result->goal_origin == 0);
    assert(result->stage_scc_offsets == NULL && result->goal_scc_offsets == NULL);
}

static void assert_scope_common(const trace_state *trace, uint32_t call,
                                const uint32_t *objects, uint32_t object_count,
                                const uint32_t *vertices, uint32_t vertex_count,
                                const uint32_t *edge_ids, uint32_t edge_count,
                                const directed_edge *order_edges,
                                uint32_t order_edge_count,
                                const int64_t *spans)
{
    assert(trace->object_count[call] == object_count);
    assert(trace->dependency_count[call] == vertex_count);
    assert(trace->dependency_edge_count[call] == edge_count);
    assert(trace->order_edge_count[call] == order_edge_count);
    for (uint32_t i = 0; i < object_count; ++i) {
        assert(trace->object_ids[call][i] == objects[i]);
        assert(trace->spans[call][i] == spans[i]);
    }
    for (uint32_t i = 0; i < vertex_count; ++i)
        assert(trace->dependency_vertices[call][i] == vertices[i]);
    for (uint32_t i = 0; i < edge_count; ++i)
        assert(trace->dependency_edges[call][i] == edge_ids[i]);
    for (uint32_t i = 0; i < order_edge_count; ++i) {
        assert(trace->order_edges[call][i].source == order_edges[i].source);
        assert(trace->order_edges[call][i].target == order_edges[i].target);
    }
}

static void assert_nodes(const trace_state *trace, uint32_t call,
                         const uint32_t *vertices, const uint32_t *objects,
                         const int64_t *levels, uint32_t count,
                         const uint32_t *node_stage,
                         const uint32_t *stage_goal)
{
    for (uint32_t i = 0; i < count; ++i) {
        const uint32_t node = vertices[i];
        const local_assignment_node *record = &trace->nodes[call][i];
        assert(record->object == objects[i]);
        assert(record->stage == node_stage[node]);
        assert(record->goal == stage_goal[node_stage[node]]);
        assert(record->level == levels[node]);
    }
}

static layout_hierarchy make_tangle_hierarchy(const directed_edge *edges)
{
    /* Empty Stage 2 separates the two tangled Stage SCC IDs, so the middle
     * order uses source SCC IDs {0,2} but must expose local endpoints {0,1}. */
    static const uint32_t node_stage[] = {0, 3, 1, 4, 0, 3, 0, 5};
    static const uint32_t stage_goal[] = {0, 1, 2, 0, 1, 2};
    layout_hierarchy hierarchy = {0};
    const directed_graph_view graph = {8, 7, edges};
    assert(build_layout_hierarchy(graph, 6, node_stage, 3, stage_goal,
                                  &hierarchy) == 0);
    return hierarchy;
}

static void check_tangle_trace(const trace_state *trace,
                               const directed_edge *source_edges)
{
    static const uint32_t node_stage[] = {0, 3, 1, 4, 0, 3, 0, 5};
    static const uint32_t stage_goal[] = {0, 1, 2, 0, 1, 2};
    static const uint32_t objects0[] = {0, 2, 4, 6};
    static const uint32_t objects1[] = {1, 3, 5};
    static const uint32_t object2[] = {7};
    static const uint32_t all_nodes7[] = {0, 1, 2, 3, 4, 5, 6};
    static const uint32_t all_nodes8[] = {0, 1, 2, 3, 4, 5, 6, 7};
    static const uint32_t edges0[] = {0, 1, 2};
    static const uint32_t edges1[] = {4, 5};
    static const uint32_t all_edges7[] = {0, 1, 2, 3, 4, 5};
    static const uint32_t all_edges8[] = {0, 1, 2, 3, 4, 5, 6};
    static const directed_edge order0[] = {{0, 1}, {0, 1}, {1, 2}};
    static const directed_edge order1[] = {{0, 1}, {1, 2}};
    static const directed_edge order2[] = {{0, 1}};
    static const int64_t unit_spans[] = {1, 1, 1, 1};
    static const int64_t unit_spans3[] = {1, 1, 1};
    static const int64_t unit_span1[] = {1};
    static const int64_t child_spans[] = {3, 3};
    static const int64_t goal_span[] = {0,1};
    static const int64_t root_spans[] = {6, 1};
    static const int64_t inner_levels[] = {0, 0, 0, 0, 0, 0, 0, 0};
    static const int64_t middle_levels[] = {0, 0, 1, 1, 2, 2, 0, 0};
    static const int64_t root_input_levels[] = {0, 3, 1, 4, 2, 5, 0, 0};
    static const uint32_t object_map[] = {0, 1, 0, 1, 0, 1, 0};

    assert(trace->call_count == 7);
    for (uint32_t i = 0; i < trace->call_count; ++i) {
        assert(trace->dependency_graph[i].edges == source_edges);
        assert(trace->dependency_graph[i].vertex_count == 8);
        assert(trace->dependency_graph[i].edge_count == 7);
    }
    assert_scope_common(trace, 0, objects0, 4, objects0, 4, edges0, 3,
                        order0, 3, unit_spans);
    assert_nodes(trace, 0, objects0, (uint32_t[]){0, 1, 2, 3}, inner_levels,
                 4, node_stage, stage_goal);
    assert_scope_common(trace, 1, NULL, 0, NULL, 0, NULL, 0, NULL, 0, NULL);
    assert_scope_common(trace, 2, objects1, 3, objects1, 3, edges1, 2,
                        order1, 2, unit_spans3);
    assert_nodes(trace, 2, objects1, (uint32_t[]){0, 1, 2}, inner_levels,
                 3, node_stage, stage_goal);
    assert_scope_common(trace, 3, object2, 1, object2, 1, NULL, 0,
                        NULL, 0, unit_span1);
    assert_nodes(trace, 3, object2, (uint32_t[]){0}, inner_levels,
                 1, node_stage, stage_goal);
    assert_scope_common(trace, 4, (uint32_t[]){0, 2}, 2, all_nodes7, 7,
                        all_edges7, 6, order2, 1, child_spans);
    assert_nodes(trace, 4, all_nodes7, object_map, middle_levels, 7,
                 node_stage, stage_goal);
    assert_scope_common(trace, 5, (uint32_t[]){1,3}, 2, (uint32_t[]){7}, 1,
                        NULL, 0, NULL, 0, goal_span);
    assert_nodes(trace, 5, (uint32_t[]){7}, (uint32_t[]){1}, middle_levels,
                 1, node_stage, stage_goal);
    assert_scope_common(trace, 6, (uint32_t[]){0, 1}, 2, all_nodes8, 8,
                        all_edges8, 7, order2, 1, root_spans);
    assert_nodes(trace, 6, all_nodes8,
                 (uint32_t[]){0, 0, 0, 0, 0, 0, 0, 1}, root_input_levels, 8,
                 node_stage, stage_goal);
}

static void assert_node_order(const directed_edge *edges, uint32_t edge_count,
                              uint32_t vertex_count, const int64_t *levels)
{
    for (uint32_t i = 0; i < edge_count; ++i) {
        assert(edges[i].source < vertex_count);
        assert(edges[i].target < vertex_count);
        assert(levels[edges[i].source] < levels[edges[i].target]);
    }
}

static void check_failure(const layout_hierarchy *hierarchy,
                          const layout_parameters *parameters,
                          uint32_t fail_call, local_assignment_status failure)
{
    trace_state trace = {0};
    trace.fail_call = fail_call;
    trace.fail_status = failure;
    active_trace = &trace;
    hierarchical_assignment_result result = {0};
    assert(assign_start_ordered_hierarchical_levels(hierarchy, parameters, trace_policy, NULL,
                                      &result, NULL) == failure);
    assert_result_zero(&result);
    assert(trace.call_count == fail_call);
    active_trace = NULL;
}

static void test_trace_composition_and_failure(void)
{
    directed_edge edges[] = {
        {0, 2}, {0, 2}, {2, 4}, {4, 1}, {1, 3}, {3, 5}, {6, 7}
    };
    const layout_parameters parameters = {.dependency_weight=0,.goal_span_weight= 0};
    layout_hierarchy hierarchy = make_tangle_hierarchy(edges);

    trace_state first_trace = {0};
    active_trace = &first_trace;
    hierarchical_assignment_result first = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy, &parameters, trace_policy, NULL,
                                      &first, NULL) == LOCAL_ASSIGNMENT_OK);
    active_trace = NULL;
    check_tangle_trace(&first_trace, edges);
    static const int64_t expected[] = {0, 3, 1, 4, 2, 5, 0, 6};
    assert(first.node_count == 8);
    assert(first.span == 7);
    assert(memcmp(first.node_levels, expected, sizeof expected) == 0);
    assert(first.stage_scc_count == 4 && first.goal_scc_count == 2);
    assert(memcmp(first.node_local_levels, (int64_t[]){0,0,1,1,2,2,0,0},
                  sizeof expected) == 0);
    assert(memcmp(first.stage_scc_offsets, (int64_t[]){0,0,3,0}, 4 * sizeof(int64_t)) == 0);
    assert(memcmp(first.goal_scc_offsets, (int64_t[]){0,6}, 2 * sizeof(int64_t)) == 0);
    assert_node_order(edges, 7, 8, first.node_levels);
    /* Hierarchy adds comparisons absent from node reachability: node 6 is
     * before nodes 1/3/5 by Stage SCC order; all seven precede node 7 by Goal
     * SCC order, though node 7's only direct dependency is node 6. */
    assert(first.node_levels[6] < first.node_levels[1]);
    for (uint32_t node = 0; node < 7; ++node)
        assert(first.node_levels[node] < first.node_levels[7]);

    trace_state second_trace = {0};
    active_trace = &second_trace;
    hierarchical_assignment_result second = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy, &parameters, trace_policy, NULL,
                                      &second, NULL) == LOCAL_ASSIGNMENT_OK);
    active_trace = NULL;
    assert(memcmp(second.node_levels, first.node_levels,
                  first.node_count * sizeof *first.node_levels) == 0);
    assert(second.node_levels != first.node_levels);
    assert(second.span == first.span);
    check_failure(&hierarchy, &parameters, 1, LOCAL_ASSIGNMENT_INVALID);
    check_failure(&hierarchy, &parameters, 5, LOCAL_ASSIGNMENT_NO_MEMORY);
    check_failure(&hierarchy, &parameters, 7, LOCAL_ASSIGNMENT_RANGE);
    free_layout_hierarchy(&hierarchy);
    for (uint32_t edge = 0; edge < 7; ++edge) edges[edge] = (directed_edge){7,7};
    assert(memcmp(first.node_levels, expected, sizeof expected) == 0);
    assert(memcmp(second.node_levels, expected, sizeof expected) == 0);
    free_hierarchical_assignment_result(&first);
    free_hierarchical_assignment_result(&second);
    assert_result_zero(&first);
    assert_result_zero(&second);
}

static void test_empty_scopes(void)
{
    static const uint32_t stage_goal[] = {2, 0};
    const directed_graph_view graph = {0, 0, NULL};
    const layout_parameters parameters = {.dependency_weight=0,.goal_span_weight= 0};
    layout_hierarchy hierarchy = {0};
    assert(build_layout_hierarchy(graph, 2, NULL, 3, stage_goal,
                                  &hierarchy) == 0);
    trace_state trace = {0};
    active_trace = &trace;
    hierarchical_assignment_result result = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy, &parameters, trace_policy, NULL,
                                      &result, NULL) == LOCAL_ASSIGNMENT_OK);
    active_trace = NULL;
    assert(result.node_count == 0);
    assert(result.node_levels == NULL);
    assert(result.span == 0);
    assert(trace.call_count == 6); /* two Stage SCCs, three Goal SCCs, root */
    for (uint32_t i = 0; i < trace.call_count; ++i) {
        assert(trace.dependency_count[i] == 0);
        assert(trace.dependency_edge_count[i] == 0);
        assert(trace.order_edge_count[i] == 0);
    }
    assert(trace.object_count[5] == 3);
    free_hierarchical_assignment_result(&result);

    /* Runtime requests dirt diagnostics. Its cold empty scopes bypass the
     * callback but still retain zero offsets and count each fixed scope. */
    hierarchical_assignment_dirt dirt = {0};
    trace = (trace_state){0};
    active_trace = &trace;
    assert(assign_start_ordered_hierarchical_levels(&hierarchy, &parameters,
            trace_policy, NULL, &result, &dirt) == LOCAL_ASSIGNMENT_OK);
    active_trace = NULL;
    assert(trace.call_count == 0);
    assert(dirt.fixed_scopes[0] == 2 && dirt.fixed_scopes[1] == 3 && dirt.fixed_scopes[2] == 1);
    assert(!dirt.optimized_scopes[0] && !dirt.optimized_scopes[1] && !dirt.optimized_scopes[2]);
    assert(!dirt.released_nodes && !dirt.released_stage_sccs && !dirt.released_goal_sccs);
    for (uint32_t i = 0; i < result.stage_scc_count; ++i) {
        assert(result.stage_scc_offsets[i] == 0 && result.node_origins[i] == 0);
        assert(dirt.stage_sccs[i] == 1);
    }
    for (uint32_t i = 0; i < result.goal_scc_count; ++i) {
        assert(result.goal_scc_offsets[i] == 0 && result.stage_origins[i] == 0);
        assert(dirt.goal_sccs[i] == 1);
    }
    assert(result.goal_origin == 0);
    free_hierarchical_assignment_dirt(&dirt);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);

    assert(build_layout_hierarchy(graph, 0, NULL, 0, NULL, &hierarchy) == 0);
    trace = (trace_state){0};
    active_trace = &trace;
    assert(assign_start_ordered_hierarchical_levels(&hierarchy, &parameters, trace_policy, NULL, &result, NULL) == LOCAL_ASSIGNMENT_OK);
    active_trace = NULL;
    assert_result_zero(&result);
    assert(trace.call_count == 1 && trace.object_count[0] == 0);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);
}

static void test_history_remapping(void)
{
    const directed_edge edges[] = {{0,2},{0,2},{2,4},{4,1},{1,3},{3,5},{6,7}};
    layout_hierarchy hierarchy = make_tangle_hierarchy(edges);
    assignment_history nodes[8], stages[4], goals[2];
    for (uint32_t i = 0; i < 8; ++i) nodes[i] = (assignment_history){100+i,1,(unsigned char)(i%2)};
    for (uint32_t i = 0; i < 4; ++i) stages[i] = (assignment_history){200+i,1,1};
    for (uint32_t i = 0; i < 2; ++i) goals[i] = (assignment_history){300+i,1,0};
    const hierarchical_assignment_history history = {nodes,stages,goals};
    const layout_parameters parameters = {0};
    trace_state trace = {.solve = 1};
    active_trace = &trace;
    hierarchical_assignment_result result = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy,&parameters,trace_policy,&history,&result, NULL) == LOCAL_ASSIGNMENT_OK);
    active_trace = NULL;
    for (uint32_t call = 0; call < trace.call_count; ++call) {
        const assignment_history *source = call < 4 ? nodes : call < 6 ? stages : goals;
        for (uint32_t i = 0; i < trace.object_count[call]; ++i) {
            uint32_t id = trace.object_ids[call][i];
            assert(trace.has_history[call]);
            assert(trace.history[call][i].previous == source[id].previous);
            assert(trace.history[call][i].present == source[id].present);
            assert(trace.history[call][i].dirty == source[id].dirty);
            assert(trace.start_history[call][i].previous == source[id].previous);
            assert(trace.start_history[call][i].present == source[id].present);
            assert(trace.start_history[call][i].dirty == source[id].dirty);
        }
    }
    assert(nodes[0].previous == 100 && goals[0].dirty == 0);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);
}

static void test_simplex_nested_tangle(void)
{
    static const directed_edge edges[] = {
        {0, 2}, {0, 2}, {2, 4}, {4, 1}, {1, 3}, {3, 5}, {6, 7}
    };
    const layout_parameters parameters = {.dependency_weight=1,.goal_span_weight= 1};
    layout_hierarchy hierarchy = make_tangle_hierarchy(edges);
    hierarchical_assignment_result result = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy, &parameters,
                                      assign_levels_simplex, NULL, &result, NULL) ==
           LOCAL_ASSIGNMENT_OK);
    static const int64_t expected[] = {0, 3, 1, 4, 2, 5, 0, 6};
    assert(result.node_count == 8);
    assert(result.span == 7);
    assert(memcmp(result.node_levels, expected, sizeof expected) == 0);
    assert_node_order(edges, 7, 8, result.node_levels);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);
}

static void test_simplex_unequal_independent_children(void)
{
    /* A has span 3, B follows A, and C is an independent span-10 child.
     * B must start at 3, not after a uniform height-10 band containing A/C. */
    directed_edge edges[12];
    edges[0] = (directed_edge){0, 1};
    edges[1] = (directed_edge){1, 2};
    edges[2] = (directed_edge){2, 3};
    for (uint32_t i = 0; i < 9; ++i)
        edges[i + 3] = (directed_edge){i + 4, i + 5};
    uint32_t node_stage[14];
    for (uint32_t i = 0; i < 3; ++i)
        node_stage[i] = 0;
    node_stage[3] = 1;
    for (uint32_t i = 4; i < 14; ++i)
        node_stage[i] = 2;
    static const uint32_t stage_goal[] = {0, 0, 0};
    const directed_graph_view graph = {14, 12, edges};
    const layout_parameters parameters = {.dependency_weight=0,.goal_span_weight= 0};
    layout_hierarchy hierarchy = {0};
    assert(build_layout_hierarchy(graph, 3, node_stage, 1, stage_goal,
                                  &hierarchy) == 0);
    hierarchical_assignment_result result = {0};
    assert(assign_start_ordered_hierarchical_levels(&hierarchy, &parameters,
                                      assign_levels_simplex, NULL, &result, NULL) ==
           LOCAL_ASSIGNMENT_OK);
    assert(result.node_count == 14);
    assert(result.span == 10);
    for (uint32_t i = 0; i < 4; ++i)
        assert(result.node_levels[i] == (int64_t)i);
    for (uint32_t i = 4; i < 14; ++i)
        assert(result.node_levels[i] == (int64_t)(i - 4));
    assert_node_order(edges, 12, 14, result.node_levels);
    assert(result.node_levels[3] == 3 && result.node_levels[13] == 9);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);
}

static uint32_t boundary_calls;

static local_assignment_status spread_pair_policy(
    const local_assignment_problem *problem, const layout_parameters *parameters,
    local_assignment_result *out)
{
    assert(parameters->dependency_weight == 9 && parameters->goal_span_weight == 13);
    assert(problem->dependencies.vertex_count == 2);
    ++boundary_calls;
    local_assignment_result result = {.object_count = problem->order.vertex_count};
    assert(result.object_count == 1 || result.object_count == 2);
    result.offsets = calloc(result.object_count, sizeof(*result.offsets));
    assert(result.offsets != NULL);
    if (result.object_count == 2) {
        assert(problem->span[0] == 1 && problem->span[1] == 1);
        assert(problem->nodes[0].level == 0 && problem->nodes[1].level == 0);
        result.offsets[1] = INT64_MAX - 1;
    } else {
        assert(problem->span[0] == INT64_MAX);
        assert(problem->nodes[0].level == 0 && problem->nodes[1].level == INT64_MAX - 1);
    }
    *out = result;
    return LOCAL_ASSIGNMENT_OK;
}

static void test_policy_substitution_and_span_boundary(void)
{
    /* This conforming alternative deliberately leaves a huge gap. Parents
     * must preserve it, and output storage must depend on node count, not span. */
    const directed_edge edge[] = {{0,1}};
    const uint32_t node_stage[] = {0,0}, stage_goal[] = {0};
    const layout_parameters parameters = {.dependency_weight=9,.goal_span_weight=13};
    layout_hierarchy hierarchy = {0};
    hierarchical_assignment_result result = {0};
    assert(build_layout_hierarchy((directed_graph_view){2,1,edge},1,node_stage,1,stage_goal,&hierarchy) == 0);
    boundary_calls = 0;
    assert(assign_start_ordered_hierarchical_levels(&hierarchy,&parameters,spread_pair_policy, NULL,&result, NULL) == LOCAL_ASSIGNMENT_OK);
    assert(boundary_calls == 3);
    assert(result.node_count == 2 && result.span == INT64_MAX);
    assert(result.node_levels[0] == 0 && result.node_levels[1] == INT64_MAX - 1);
    free_hierarchical_assignment_result(&result);
    free_layout_hierarchy(&hierarchy);
}

int main(void)
{
    test_trace_composition_and_failure();
    test_empty_scopes();
    test_history_remapping();
    test_simplex_nested_tangle();
    test_simplex_unequal_independent_children();
    test_policy_substitution_and_span_boundary();
    free_hierarchical_assignment_result(NULL);
    return 0;
}
