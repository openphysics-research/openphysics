#ifdef NDEBUG
#error "start_order_assignment.test.c requires active assertions"
#endif

#include "../headers/linear_assignment.h"
#include "../headers/simplex_assignment.h"

#include <assert.h>
#include <stdint.h>

static const uint32_t ids[] = {0,1,2,3,4,5,6,7};
static const uint32_t object_ids[] = {91,7,55,3,82,16,4,29};

static void build_local(uint32_t objects, const directed_edge *order, uint32_t arcs,
                        const local_assignment_node *nodes, uint32_t node_count,
                        const directed_edge *dependencies, uint32_t edge_count,
                        local_assignment_problem *local){
    assert(objects <= 8 && node_count <= 8 && edge_count <= 8);
    assert(build_local_assignment_problem(
        (directed_graph_view){objects,arcs,order}, object_ids,
        (subgraph_view){(directed_graph_view){node_count,edge_count,dependencies},
                        node_count,ids,edge_count,ids},
        nodes, NULL, local) == LOCAL_ASSIGNMENT_OK);
    assert(local->start_history == NULL && local->start_origins == NULL);
}

static void check_zero(const linear_assignment_problem *encoded){
    assert(encoded->numeric.variable_count == 0 && encoded->numeric.constraint_count == 0);
    assert(encoded->numeric.equality_count == 0 && encoded->numeric.equalities == NULL);
    assert(encoded->numeric.constraints == NULL && encoded->numeric.cost == NULL);
    assert(encoded->goal_ids == NULL);
}

static void solve_expected(const local_assignment_problem *local,
                           const layout_parameters *parameters, const int64_t *expected){
    local_assignment_result result = {0};
    assert(assign_levels_simplex(local, parameters, &result) == LOCAL_ASSIGNMENT_OK);
    assert(result.object_count == local->order.vertex_count && result.origin == 0);
    for (uint32_t i = 0; i < result.object_count; ++i) {
        assert(result.offsets[i] == expected[i]);
        assert(result.offsets[i] >= 0 && result.offsets[i] <= INT64_MAX - local->span[i]);
        if (!local->span[i]) assert(result.offsets[i] == 0);
    }
    for (uint32_t e = 0; e < local->order.edge_count; ++e) {
        directed_edge arc = local->order.edges[e];
        assert(result.offsets[arc.target] >= result.offsets[arc.source] + local->span[arc.source]);
    }
    /* Independent pairwise oracle for these small test fixtures. */
    for (uint32_t i = 0; local->start_history && i < result.object_count; ++i) {
        assignment_history a = local->start_history[i];
        if (!local->span[i] || !a.present || a.dirty) continue;
        int64_t start_a = result.offsets[i] - (local->start_origins ? local->start_origins[i] : 0);
        for (uint32_t j = i + 1; j < result.object_count; ++j) {
            assignment_history b = local->start_history[j];
            if (!local->span[j] || !b.present || b.dirty) continue;
            int64_t start_b = result.offsets[j] - (local->start_origins ? local->start_origins[j] : 0);
            if (a.previous == b.previous) assert(start_a == start_b);
            else if (a.previous < b.previous) assert(start_a < start_b);
            else assert(start_a > start_b);
        }
    }
    free_local_assignment_result(&result);
}

static void growth_and_shrink_do_not_order_whole_tied_objects(void){
    const directed_edge order[] = {{0,1}};
    const directed_edge dependencies[] = {{0,2}};
    const assignment_history history[] = {{0,1,0},{2,1,0},{0,1,0}};
    const layout_parameters parameters = {.dependency_weight=2,.goal_span_weight=3,.stability_weight=100};
    const int64_t spans[] = {2,6,1};
    for (uint32_t trial = 0; trial < 3; ++trial) {
        /* A and independent C share their old start; C is taller than A.
         * B depends on A only, so growth/shrink moves B by A's current span. */
        const local_assignment_node nodes[] = {
            {0,0,7,0},{0,0,7,spans[trial]-1},{1,1,7,0},
            {2,2,9,0},{2,2,9,9}
        };
        local_assignment_problem local = {0};
        linear_assignment_problem fresh = {0}, retained = {0};
        build_local(3, order, 1, nodes, 5, dependencies, 1, &local);
        assert(build_linear_assignment_problem(&local, &parameters, &fresh) == LOCAL_ASSIGNMENT_OK);
        local.start_history = history;
        assert(build_linear_assignment_problem(&local, &parameters, &retained) == LOCAL_ASSIGNMENT_OK);
        assert(retained.numeric.variable_count == fresh.numeric.variable_count);
        assert(retained.numeric.constraint_count == fresh.numeric.constraint_count + 1);
        assert(retained.numeric.equality_count == 1 && fresh.numeric.equality_count == 0);
        assert(retained.numeric.constant == fresh.numeric.constant);
        for (uint32_t i = 0; i < fresh.numeric.variable_count; ++i)
            assert(retained.numeric.cost[i] == fresh.numeric.cost[i]);
        for (uint32_t i = 0; i < fresh.numeric.constraint_count; ++i) {
            assert(retained.numeric.constraints[i].source == fresh.numeric.constraints[i].source);
            assert(retained.numeric.constraints[i].target == fresh.numeric.constraints[i].target);
            assert(retained.numeric.constraints[i].minimum == fresh.numeric.constraints[i].minimum);
        }
        assert(retained.numeric.constraints[0].minimum == spans[trial]);
        level_constraint strict = retained.numeric.constraints[fresh.numeric.constraint_count];
        assert(strict.source == 0 && strict.target == 1 && strict.minimum == 1);
        level_equality tie = retained.numeric.equalities[0];
        assert(tie.source == 0 && tie.target == 2 && tie.offset == 0);
        solve_expected(&local, &parameters, (int64_t[]){0,spans[trial],0});
        free_linear_assignment_problem(&fresh);
        free_linear_assignment_problem(&retained);
        free_local_assignment_problem(&local);
    }
}

static void retained_order_overrides_fresh_objective_preference(void){
    const local_assignment_node nodes[] = {{0,0,1,0},{0,0,0,4},{1,1,0,0}};
    const assignment_history history[] = {{10,1,0},{0,1,0}};
    const layout_parameters parameters = {.goal_span_weight=1};
    local_assignment_problem local = {0};
    build_local(2, NULL, 0, nodes, 3, NULL, 0, &local);
    /* The shared Goal prefers B at A+4 in a fresh solve. */
    solve_expected(&local, &parameters, (int64_t[]){0,4});
    local.start_history = history;
    /* Old B-before-A order is hard, with a one-unit minimum gap. */
    solve_expected(&local, &parameters, (int64_t[]){1,0});
    free_local_assignment_problem(&local);
}

static void new_dirty_and_empty_objects_are_free(void){
    const directed_edge order[] = {{0,1}};
    const local_assignment_node nodes[] = {
        {0,0,0,0},{0,0,7,1},{0,0,0,2},{1,1,0,0},{2,2,7,0}
    };
    assignment_history history[] = {{0,1,0},{10,1,0},{0,0,1},{0,0,0}};
    const int64_t origins[] = {0,0,INT64_MIN,INT64_MAX};
    const layout_parameters parameters = {.goal_span_weight=1};
    local_assignment_problem local = {0};
    linear_assignment_problem encoded = {0};
    build_local(4, order, 1, nodes, 5, NULL, 0, &local);
    local.start_history = history;
    local.start_origins = origins;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_OK);
    assert(encoded.numeric.equality_count == 0 && encoded.numeric.constraint_count == 10);
    solve_expected(&local, &parameters, (int64_t[]){0,3,1,0});
    /* Dirty prior values and origins cannot constrain an existing object. */
    history[2] = (assignment_history){10,1,1};
    solve_expected(&local, &parameters, (int64_t[]){0,3,1,0});
    free_linear_assignment_problem(&encoded);
    free_local_assignment_problem(&local);
}

static void origins_translate_the_comparison_frame(void){
    const directed_edge order[] = {{0,1}};
    const directed_edge dependencies[] = {{0,2}};
    const local_assignment_node nodes[] = {
        {0,0,7,0},{0,0,7,1},{1,1,7,0},{2,2,9,0},{2,2,9,9}
    };
    assignment_history history[] = {{7,1,0},{100,1,0},{7,1,0}};
    int64_t origins[] = {-2,5,3};
    const layout_parameters parameters = {.dependency_weight=2,.goal_span_weight=3};
    local_assignment_problem local = {0};
    linear_assignment_problem encoded = {0};
    build_local(3, order, 1, nodes, 5, dependencies, 1, &local);
    local.start_history = history;
    local.start_origins = origins;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_OK);
    assert(encoded.numeric.equalities[0].offset == 5);
    assert(encoded.numeric.constraints[encoded.numeric.constraint_count - 1].minimum == 8);
    solve_expected(&local, &parameters, (int64_t[]){0,8,5});
    free_linear_assignment_problem(&encoded);
    /* Common previous and origin shifts preserve the corrected comparisons. */
    for (uint32_t i = 0; i < 3; ++i) {
        history[i].previous -= 1000;
        origins[i] -= 20;
    }
    solve_expected(&local, &parameters, (int64_t[]){0,8,5});
    free_local_assignment_problem(&local);

    /* Corrected starts can retain A-before-B while the current variable
     * frame places B before A; the translated minimum can be negative. */
    const local_assignment_node shifted_nodes[] = {{0,0,0,0},{1,1,1,0},{1,1,0,4}};
    const assignment_history shifted_history[] = {{0,1,0},{10,1,0}};
    const int64_t shifted_origins[] = {5,0};
    build_local(2, NULL, 0, shifted_nodes, 3, NULL, 0, &local);
    local.start_history = shifted_history;
    local.start_origins = shifted_origins;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_OK);
    assert(encoded.numeric.constraints[encoded.numeric.constraint_count - 1].minimum == -4);
    solve_expected(&local, &parameters, (int64_t[]){4,0});
    free_linear_assignment_problem(&encoded);
    free_local_assignment_problem(&local);
}

static void deletion_does_not_pin_surviving_numeric_gaps(void){
    const local_assignment_node before_nodes[] = {{0,0,0,0},{1,1,1,0},{2,2,2,0}};
    const assignment_history before_history[] = {{-20,1,0},{10,1,0},{100,1,0}};
    const layout_parameters parameters = {0};
    local_assignment_problem local = {0};
    build_local(3, NULL, 0, before_nodes, 3, NULL, 0, &local);
    local.start_history = before_history;
    solve_expected(&local, &parameters, (int64_t[]){0,1,2});
    free_local_assignment_problem(&local);

    /* The old first object is deleted. Survivors can normalize to zero,
     * retaining their order after a shared comparison-frame rebase. */
    const local_assignment_node after_nodes[] = {{0,1,1,0},{1,2,2,0}};
    const assignment_history after_history[] = {{10,1,0},{100,1,0}};
    const int64_t origins[] = {-10,-10};
    build_local(2, NULL, 0, after_nodes, 2, NULL, 0, &local);
    local.start_history = after_history;
    local.start_origins = origins;
    solve_expected(&local, &parameters, (int64_t[]){0,1});
    free_local_assignment_problem(&local);
}

static void sorted_groups_use_linear_rows_and_local_representatives(void){
    const local_assignment_node nodes[] = {
        {0,0,0,0},{1,1,1,0},{2,2,2,0},{3,3,3,0},{4,4,4,0}
    };
    const assignment_history history[] = {{7,1,0},{-4,1,0},{7,1,0},{11,1,0},{-4,1,0}};
    const int64_t origins[] = {0,0,3,2,1};
    const layout_parameters parameters = {0};
    local_assignment_problem local = {0};
    linear_assignment_problem encoded = {0};
    build_local(5, NULL, 0, nodes, 5, NULL, 0, &local);
    local.start_history = history;
    local.start_origins = origins;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_OK);
    assert(encoded.numeric.constraint_count == 12 && encoded.numeric.equality_count == 2);
    level_constraint first = encoded.numeric.constraints[10], second = encoded.numeric.constraints[11];
    assert(first.source == 1 && first.target == 0 && first.minimum == 1);
    assert(second.source == 0 && second.target == 3 && second.minimum == 3);
    level_equality first_tie = encoded.numeric.equalities[0], second_tie = encoded.numeric.equalities[1];
    assert(first_tie.source == 1 && first_tie.target == 4 && first_tie.offset == 1);
    assert(second_tie.source == 0 && second_tie.target == 2 && second_tie.offset == 3);
    solve_expected(&local, &parameters, (int64_t[]){1,0,4,4,1});
    free_linear_assignment_problem(&encoded);
    check_zero(&encoded);
    free_local_assignment_problem(&local);
}

static void range_and_invalid_inputs_leave_outputs_untouched(void){
    const local_assignment_node nodes[] = {{0,0,0,0},{1,1,1,0}};
    assignment_history history[] = {{INT64_MIN,1,0},{INT64_MAX,1,0}};
    const layout_parameters parameters = {0};
    local_assignment_problem local = {0};
    linear_assignment_problem encoded = {0};
    local_assignment_result result = {0};
    build_local(2, NULL, 0, nodes, 2, NULL, 0, &local);
    local.start_history = history;
    /* Previous magnitudes need only be compared, never subtracted. */
    solve_expected(&local, &parameters, (int64_t[]){0,1});
    const int64_t too_large_minimum[] = {0,INT64_MAX};
    local.start_origins = too_large_minimum;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_RANGE);
    check_zero(&encoded);
    assert(assign_levels_simplex(&local, &parameters, &result) == LOCAL_ASSIGNMENT_RANGE);
    assert(result.offsets == NULL && result.object_count == 0);
    const int64_t too_negative_minimum[] = {INT64_MAX,INT64_MIN};
    local.start_origins = too_negative_minimum;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_RANGE);
    check_zero(&encoded);
    history[1].previous = history[0].previous;
    const int64_t too_large_equality[] = {INT64_MIN,0};
    local.start_origins = too_large_equality;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_RANGE);
    check_zero(&encoded);
    assert(assign_levels_simplex(&local, &parameters, &result) == LOCAL_ASSIGNMENT_RANGE);
    assert(result.offsets == NULL && result.object_count == 0);
    const int64_t minimum_equality[] = {0,INT64_MIN};
    local.start_origins = minimum_equality;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_OK);
    /* A native equality can store MIN without computing its negation. */
    assert(encoded.numeric.equalities[0].offset == INT64_MIN);
    free_linear_assignment_problem(&encoded);
    local.start_origins = NULL;
    history[1].present = 0;
    assert(build_linear_assignment_problem(&local, &parameters, &encoded) == LOCAL_ASSIGNMENT_INVALID);
    check_zero(&encoded);
    assert(assign_levels_simplex(&local, &parameters, &result) == LOCAL_ASSIGNMENT_INVALID);
    assert(result.offsets == NULL && result.object_count == 0);
    free_local_assignment_problem(&local);
}

static void conflicting_history_returns_infeasible_without_fallback(void){
    const directed_edge order[] = {{0,1}};
    const local_assignment_node nodes[] = {{0,0,0,0},{1,1,1,0}};
    assignment_history history[] = {{5,1,0},{5,1,0}};
    const layout_parameters parameters = {0};
    local_assignment_problem local = {0};
    local_assignment_result result = {0};
    build_local(2, order, 1, nodes, 2, NULL, 0, &local);
    solve_expected(&local, &parameters, (int64_t[]){0,1});
    local.start_history = history;
    assert(assign_levels_simplex(&local, &parameters, &result) == LOCAL_ASSIGNMENT_INFEASIBLE);
    assert(result.offsets == NULL && result.object_count == 0);
    history[0].previous = 6;
    assert(assign_levels_simplex(&local, &parameters, &result) == LOCAL_ASSIGNMENT_INFEASIBLE);
    assert(result.offsets == NULL && result.object_count == 0);
    free_local_assignment_problem(&local);

    /* Stability targets can disagree with a retained tie. Their displacement
     * cost does not turn the previous numeric gap into a hard constraint. */
    const assignment_history numeric_history[] = {{-7,1,0},{-4,1,0}};
    history[0].previous = history[1].previous;
    build_local(2, NULL, 0, nodes, 2, NULL, 0, &local);
    local.history = numeric_history;
    local.start_history = history;
    const layout_parameters stable = {.stability_weight = 4};
    assert(assign_levels_simplex(&local, &stable, &result) == LOCAL_ASSIGNMENT_OK);
    assert(result.offsets[0] == 0 && result.offsets[1] == 0);
    assert(result.origin >= -7 && result.origin <= -4);
    free_local_assignment_result(&result);
    free_local_assignment_problem(&local);
}

int main(void){
    growth_and_shrink_do_not_order_whole_tied_objects();
    retained_order_overrides_fresh_objective_preference();
    new_dirty_and_empty_objects_are_free();
    origins_translate_the_comparison_frame();
    deletion_does_not_pin_surviving_numeric_gaps();
    sorted_groups_use_linear_rows_and_local_representatives();
    range_and_invalid_inputs_leave_outputs_untouched();
    conflicting_history_returns_infeasible_without_fallback();
    return 0;
}
