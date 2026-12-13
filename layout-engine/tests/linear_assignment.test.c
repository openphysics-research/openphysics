#ifdef NDEBUG
#error "linear_assignment.test.c requires active assertions"
#endif

#include "../headers/linear_assignment.h"

#include <assert.h>
#include <stdint.h>

static void check_linear_zero(const linear_assignment_problem *problem){
    assert(problem->numeric.variable_count == 0);
    assert(problem->numeric.constraint_count == 0);
    assert(problem->numeric.constraints == NULL && problem->numeric.cost == NULL);
    assert(problem->numeric.constant == 0);
    assert(problem->object_count == 0 && problem->goal_count == 0);
    assert(problem->goal_ids == NULL);
}

static void check_constraints(const level_problem *problem,
                             const level_constraint *expected, uint32_t count){
    assert(problem->constraint_count == count);
    for (uint32_t i = 0; i < count; ++i) {
        assert(problem->constraints[i].source == expected[i].source);
        assert(problem->constraints[i].target == expected[i].target);
        assert(problem->constraints[i].minimum == expected[i].minimum);
    }
}

static const directed_edge reference_edges[] = {
    {4,6}, {0,9}, {1,3}, {4,6}
};
static const uint32_t reference_vertices[] = {1,3,4,6,8};
static const uint32_t reference_edge_ids[] = {0,2,3};
static const uint32_t reference_object_ids[] = {20,4,77};
static const local_assignment_node reference_nodes[] = {
    {0,100,100,0}, {0,7,7,2}, {0,100,100,3},
    {1,100,100,0}, {1,7,7,1}
};
static const directed_edge reference_order[] = {{0,1}};
static const level_constraint reference_constraints[] = {
    {0,1,4}, {3,0,-2}, {0,4,2}, {3,1,-1}, {1,4,1},
    {5,0,0}, {0,6,3}, {5,1,0}, {1,6,0}
};

static local_assignment_status build_reference_local(local_assignment_problem *local){
    const subgraph_view dependencies = {
        (directed_graph_view){10,4,reference_edges}, 5,
        reference_vertices, 3, reference_edge_ids
    };
    return build_local_assignment_problem(
        (directed_graph_view){3,1,reference_order}, reference_object_ids,
        dependencies, reference_nodes, NULL, local);
}

static void main_encoding_and_ownership(void){
    const layout_parameters parameters = {.dependency_weight=2,.goal_span_weight=3};
    directed_edge input_edges[] = {{4,6}, {0,9}, {1,3}, {4,6}};
    uint32_t input_vertices[] = {1,3,4,6,8};
    uint32_t input_edge_ids[] = {0,2,3};
    uint32_t input_object_ids[] = {20,4,77};
    local_assignment_node input_nodes[] = {
        {0,100,100,0}, {0,7,7,2}, {0,100,100,3},
        {1,100,100,0}, {1,7,7,1}
    };
    directed_edge input_order[] = {{0,1}};
    const subgraph_view dependencies = {
        (directed_graph_view){10,4,input_edges}, 5,
        input_vertices, 3, input_edge_ids
    };
    const int64_t expected_cost[] = {-4,4,0,-3,3,-3,3};
    const uint32_t expected_goals[] = {7,100};
    local_assignment_problem local = {0};
    linear_assignment_problem problem = {0};

    assert(build_local_assignment_problem((directed_graph_view){3,1,input_order},
                                          input_object_ids, dependencies,
                                          input_nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(local.span[0] == 4 && local.span[1] == 2 && local.span[2] == 0);
    assert(build_linear_assignment_problem(&local, &parameters, &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.object_count == 3 && problem.goal_count == 2);
    assert(problem.numeric.variable_count == 7 && problem.numeric.constraint_count == 9);
    check_constraints(&problem.numeric, reference_constraints, 9);
    for (uint32_t i = 0; i < 7; ++i) assert(problem.numeric.cost[i] == expected_cost[i]);
    assert(problem.numeric.constant == -8);
    for (uint32_t i = 0; i < 2; ++i) assert(problem.goal_ids[i] == expected_goals[i]);
    assert((const void *)problem.numeric.constraints != (const void *)input_order);
    assert((const void *)problem.numeric.cost != (const void *)local.span);
    assert((const void *)problem.goal_ids != (const void *)input_object_ids);

    /* The numeric problem owns every encoded array and remains valid after
     * the borrowed local preparation is released. */
    free_local_assignment_problem(&local);
    for (uint32_t i = 0; i < 4; ++i) input_edges[i] = (directed_edge){9,9};
    for (uint32_t i = 0; i < 5; ++i) {
        input_vertices[i] = UINT32_MAX;
        input_nodes[i] = (local_assignment_node){9,9,9,9};
    }
    for (uint32_t i = 0; i < 3; ++i) input_object_ids[i] = UINT32_MAX;
    for (uint32_t i = 0; i < 3; ++i) input_edge_ids[i] = UINT32_MAX;
    input_order[0] = (directed_edge){9,9};
    check_constraints(&problem.numeric, reference_constraints, 9);
    assert(problem.numeric.cost[0] == -4 && problem.goal_ids[1] == 100);
    free_linear_assignment_problem(&problem);
    check_linear_zero(&problem);
    free_linear_assignment_problem(&problem);
}

static void zero_and_maximum_weights(void){
    local_assignment_problem local = {0};
    linear_assignment_problem problem = {0};

    assert(build_reference_local(&local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    check_constraints(&problem.numeric, reference_constraints, 9);
    for (uint32_t i = 0; i < 7; ++i) assert(problem.numeric.cost[i] == 0);
    assert(problem.numeric.constant == 0);
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);

    const uint32_t max = UINT32_MAX;
    const int64_t weight = (int64_t)max;
    assert(build_reference_local(&local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=max,.goal_span_weight=max},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    check_constraints(&problem.numeric, reference_constraints, 9);
    assert(problem.numeric.cost[0] == -2 * weight);
    assert(problem.numeric.cost[1] == 2 * weight && problem.numeric.cost[2] == 0);
    assert(problem.numeric.cost[3] == -weight && problem.numeric.cost[4] == weight);
    assert(problem.numeric.cost[5] == -weight && problem.numeric.cost[6] == weight);
    assert(problem.numeric.constant == -4 * weight);
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);
}

static const local_assignment_node *node_for_id(
    const local_assignment_problem *local, uint32_t id){
    for (uint32_t i = 0; i < local->dependencies.vertex_count; ++i)
        if (local->dependencies.vertex_ids[i] == id) return &local->nodes[i];
    assert(0 && "selected dependency endpoint is absent");
    return NULL;
}

static void goal_extrema(const local_assignment_problem *local,
                         const int64_t *offsets, uint32_t goal,
                         int64_t *minimum, int64_t *maximum){
    int found = 0;
    *minimum = INT64_MAX;
    *maximum = INT64_MIN;
    for (uint32_t i = 0; i < local->dependencies.vertex_count; ++i) {
        const local_assignment_node *node = &local->nodes[i];
        if (node->goal != goal) continue;
        int64_t level = offsets[node->object] + node->level;
        if (level < *minimum) *minimum = level;
        if (level > *maximum) *maximum = level;
        found = 1;
    }
    assert(found);
}

static int constraints_hold(const level_problem *problem, const int64_t *values){
    for (uint32_t i = 0; i < problem->constraint_count; ++i) {
        const level_constraint *constraint = &problem->constraints[i];
        if (values[constraint->target] - values[constraint->source] < constraint->minimum)
            return 0;
    }
    return 1;
}

static int64_t encoded_score(const level_problem *problem, const int64_t *values){
    int64_t score = problem->constant;
    for (uint32_t i = 0; i < problem->variable_count; ++i)
        score += problem->cost[i] * values[i];
    return score;
}

static int64_t reference_score(const local_assignment_problem *local,
                              const layout_parameters *parameters,
                              const int64_t *offsets){
    int64_t score = 0;
    for (uint32_t i = 0; i < local->dependencies.edge_count; ++i) {
        uint32_t edge_id = local->dependencies.edge_ids[i];
        directed_edge edge = local->dependencies.graph.edges[edge_id];
        const local_assignment_node *source = node_for_id(local, edge.source);
        const local_assignment_node *target = node_for_id(local, edge.target);
        int64_t delta = offsets[target->object] + target->level -
                        offsets[source->object] - source->level;
        score += (int64_t)parameters->dependency_weight * delta;
    }
    for (uint32_t goal = 0; goal < 2; ++goal) {
        uint32_t authored = goal == 0 ? 7 : 100;
        int64_t minimum, maximum;
        goal_extrema(local, offsets, authored, &minimum, &maximum);
        score += (int64_t)parameters->goal_span_weight * (maximum - minimum);
    }
    return score;
}

static void objective_and_bounded_grid(void){
    const layout_parameters parameters = {.dependency_weight=2,.goal_span_weight=3};
    local_assignment_problem local = {0};
    linear_assignment_problem problem = {0};
    assert(build_reference_local(&local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &parameters, &problem) == LOCAL_ASSIGNMENT_OK);

    const int64_t tight[] = {0,4,0,2,5,0,4};
    const int64_t starts[] = {0,4,0};
    assert(constraints_hold(&problem.numeric, tight));
    assert(reference_score(&local, &parameters, starts) == 29);
    assert(encoded_score(&problem.numeric, tight) == 29);

    /* Bounds may be slack and remain feasible; the independent node oracle
     * continues to use actual Goal extrema. */
    const int64_t slack[] = {0,4,0,1,6,-1,5};
    assert(constraints_hold(&problem.numeric, slack));
    assert(encoded_score(&problem.numeric, slack) == 41);
    const int64_t too_high_lower[] = {0,4,0,3,5,0,4};
    const int64_t too_low_upper[] = {0,4,0,2,4,0,4};
    assert(!constraints_hold(&problem.numeric, too_high_lower));
    assert(!constraints_hold(&problem.numeric, too_low_upper));

    const int64_t shifted[] = {2,6,2,4,7,2,6};
    const int64_t shifted_starts[] = {2,6,2};
    assert(constraints_hold(&problem.numeric, shifted));
    assert(encoded_score(&problem.numeric, shifted) == 29);
    assert(reference_score(&local, &parameters, shifted_starts) == 29);

    /* On this bounded nonnegative grid, the only hard feasibility condition is
     * the supplied whole-object order. Exact Goal extrema make both scores
     * agree without solving or enumerating alternative graphs. */
    const layout_parameters grid_parameters[] = {
        {.dependency_weight=2,.goal_span_weight=3}, {.dependency_weight=0,.goal_span_weight=3}, {.dependency_weight=2,.goal_span_weight=0}, {.dependency_weight=0,.goal_span_weight=0}
    };
    free_linear_assignment_problem(&problem);
    for (uint32_t p = 0; p < sizeof(grid_parameters) / sizeof(grid_parameters[0]); ++p) {
        assert(build_linear_assignment_problem(&local, &grid_parameters[p],
                                               &problem) == LOCAL_ASSIGNMENT_OK);
        check_constraints(&problem.numeric, reference_constraints, 9);
        for (int64_t first = 0; first <= 2; ++first) {
            for (int64_t second = 0; second <= 8; ++second) {
                int64_t offsets[] = {first, second, 0};
                int64_t minimum7, maximum7, minimum100, maximum100;
                goal_extrema(&local, offsets, 7, &minimum7, &maximum7);
                goal_extrema(&local, offsets, 100, &minimum100, &maximum100);
                int64_t variables[] = {first, second, 0, minimum7, maximum7,
                                       minimum100, maximum100};
                int feasible = second >= first + local.span[0];
                assert(constraints_hold(&problem.numeric, variables) == feasible);
                assert(encoded_score(&problem.numeric, variables) ==
                       reference_score(&local, &grid_parameters[p], offsets));
            }
        }
        free_linear_assignment_problem(&problem);
    }

    /* With alpha zero, loosening the auxiliary Goal bounds does not alter the
     * encoded score, although the same hard constraints remain present. */
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=2,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    const int64_t zero_weight_tight[] = {0,4,0,2,5,0,4};
    const int64_t zero_weight_loose[] = {0,4,0,-9,9,-9,9};
    assert(constraints_hold(&problem.numeric, zero_weight_tight));
    assert(constraints_hold(&problem.numeric, zero_weight_loose));
    assert(encoded_score(&problem.numeric, zero_weight_tight) ==
           encoded_score(&problem.numeric, zero_weight_loose));
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);
}

static void shared_goal_and_empty_counts(void){
    const uint32_t object_ids[] = {31,47};
    const uint32_t vertices[] = {0,1};
    const local_assignment_node nodes[] = {{0,0,9,0}, {1,0,9,0}};
    const subgraph_view dependencies = {
        (directed_graph_view){2,0,NULL}, 2, vertices, 0, NULL
    };
    local_assignment_problem local = {0};
    linear_assignment_problem problem = {0};

    assert(build_local_assignment_problem((directed_graph_view){0}, NULL,
                                          (subgraph_view){0}, NULL, NULL,
                                          &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local,
                                          &(layout_parameters){.dependency_weight=UINT32_MAX,.goal_span_weight=UINT32_MAX},
                                          &problem) == LOCAL_ASSIGNMENT_OK);
    check_linear_zero(&problem);
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);

    assert(build_local_assignment_problem((directed_graph_view){2,0,NULL}, object_ids,
                                          dependencies, nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=5},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.object_count == 2 && problem.goal_count == 1);
    assert(problem.numeric.variable_count == 4 && problem.numeric.constraint_count == 4);
    const level_constraint shared_constraints[] = {
        {2,0,0}, {0,3,0}, {2,1,0}, {1,3,0}
    };
    check_constraints(&problem.numeric, shared_constraints, 4);
    assert(problem.numeric.cost[0] == 0 && problem.numeric.cost[1] == 0);
    assert(problem.numeric.cost[2] == -5 && problem.numeric.cost[3] == 5);
    assert(problem.goal_ids[0] == 9);
    const int64_t coupled[] = {0,4,0,4};
    assert(constraints_hold(&problem.numeric, coupled));
    assert(encoded_score(&problem.numeric, coupled) == 20);
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);

    const uint32_t empty_ids[] = {3,5,8};
    assert(build_local_assignment_problem((directed_graph_view){3,0,NULL}, empty_ids,
                                          (subgraph_view){0}, NULL, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=UINT32_MAX,.goal_span_weight=UINT32_MAX},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.object_count == 3 && problem.goal_count == 0);
    assert(problem.numeric.variable_count == 3 && problem.numeric.constraint_count == 0);
    assert(problem.numeric.cost[0] == 0 && problem.numeric.cost[1] == 0 &&
           problem.numeric.cost[2] == 0 && problem.numeric.constant == 0);
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);
    check_linear_zero(&problem);
    free_linear_assignment_problem(NULL);
    free_local_assignment_problem(NULL);
}

static void internal_product_boundaries(void){
    const uint32_t object_ids[] = {9};
    const uint32_t vertices[] = {0,1};
    const uint32_t edge_ids[] = {0};
    const directed_edge edges[] = {{0,1}};
    const subgraph_view dependencies = {
        (directed_graph_view){2,1,edges}, 2, vertices, 1, edge_ids
    };
    const local_assignment_node nodes[] = {
        {0,0,0,0}, {0,0,0,INT64_MAX - 1}
    };
    local_assignment_problem local = {0};
    linear_assignment_problem problem = {0};
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, object_ids,
                                          dependencies, nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(local.span[0] == INT64_MAX);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=1,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.numeric.constant == INT64_MAX - 1);
    free_linear_assignment_problem(&problem);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=0,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.numeric.constant == 0);
    free_linear_assignment_problem(&problem);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=2,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_RANGE);
    check_linear_zero(&problem);
    free_local_assignment_problem(&local);
}

static void negative_and_sum_boundaries(void){
    const int64_t large_level = INT64_C(1) << 62;
    const uint32_t object_ids[] = {1,2};
    const uint32_t vertices[] = {0,1,2};
    const uint32_t edge_ids[] = {0};
    const directed_edge edge[] = {{1,2}};
    const subgraph_view dependencies = {
        (directed_graph_view){3,1,edge}, 3, vertices, 1, edge_ids
    };
    local_assignment_node nodes[] = {
        {0,0,0,0}, {0,0,0,large_level}, {1,0,0,0}
    };
    const directed_edge order[] = {{0,1}};
    local_assignment_problem local = {0};
    linear_assignment_problem problem = {0};
    assert(build_local_assignment_problem((directed_graph_view){2,1,order}, object_ids,
                                          dependencies, nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=2,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.numeric.constant == INT64_MIN);
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);
    nodes[1].level = large_level + 1;
    assert(build_local_assignment_problem((directed_graph_view){2,1,order}, object_ids,
                                          dependencies, nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=2,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_RANGE);
    check_linear_zero(&problem);
    free_local_assignment_problem(&local);

    const int64_t half = INT64_MAX / 2;
    const uint32_t one_id[] = {0,1};
    const uint32_t parallel_ids[] = {0,1};
    const directed_edge parallel_edges[] = {{0,1}, {0,1}};
    const subgraph_view parallel_dependencies = {
        (directed_graph_view){2,2,parallel_edges}, 2, one_id, 2, parallel_ids
    };
    nodes[0] = (local_assignment_node){0,0,0,0};
    nodes[1] = (local_assignment_node){0,0,0,half};
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, one_id,
                                          parallel_dependencies, nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=1,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_OK);
    assert(problem.numeric.constant == INT64_MAX - 1);
    free_linear_assignment_problem(&problem);
    free_local_assignment_problem(&local);
    nodes[1].level = half + 1;
    assert(build_local_assignment_problem((directed_graph_view){1,0,NULL}, one_id,
                                          parallel_dependencies, nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=1,.goal_span_weight=0},
                                           &problem) == LOCAL_ASSIGNMENT_RANGE);
    check_linear_zero(&problem);
    free_local_assignment_problem(&local);
}

int main(void){
    main_encoding_and_ownership();
    zero_and_maximum_weights();
    objective_and_bounded_grid();
    shared_goal_and_empty_counts();
    internal_product_boundaries();
    negative_and_sum_boundaries();
    return 0;
}
