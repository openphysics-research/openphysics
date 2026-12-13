#ifdef NDEBUG
#error "network_simplex.test.c requires active assertions"
#endif

#include "../headers/network_simplex.h"
#include "../headers/linear_assignment.h"

#include <assert.h>
#include <stdint.h>
#include <stdlib.h>

static int add_i64(int64_t a, int64_t b, int64_t *out){
    if ((b > 0 && a > INT64_MAX - b) ||
        (b < 0 && a < INT64_MIN - b)) return 0;
    *out = a + b;
    return 1;
}

static int sub_i64(int64_t a, int64_t b, int64_t *out){
    if ((b > 0 && a < INT64_MIN + b) ||
        (b < 0 && a > INT64_MAX + b)) return 0;
    *out = a - b;
    return 1;
}

static int mul_i64(int64_t a, int64_t b, int64_t *out){
    if (a == 0 || b == 0) {
        *out = 0;
        return 1;
    }
    if ((a > 0 && b > 0 && a > INT64_MAX / b) ||
        (a > 0 && b < 0 && b < INT64_MIN / a) ||
        (a < 0 && b > 0 && a < INT64_MIN / b) ||
        (a < 0 && b < 0 && a < INT64_MAX / b)) return 0;
    *out = a * b;
    return 1;
}

static int difference_ge(int64_t target, int64_t source, int64_t minimum){
    if (minimum >= 0) {
        if (source > INT64_MAX - minimum) return 0;
    } else if (source < INT64_MIN - minimum) {
        return 1;
    }
    return target >= source + minimum;
}

static void check_result_zero(const network_simplex_result *result){
    assert(result->variable_count == 0 && result->constraint_count == 0 &&
           result->equality_count == 0);
    assert(result->levels == NULL && result->dual == NULL && result->equality_dual == NULL);
    assert(result->objective == 0 && result->pivots == 0);
    assert(result->degenerate_pivots == 0);
}

static uint32_t root_of(uint32_t *parent, uint32_t vertex){
    while (parent[vertex] != vertex) {
        parent[vertex] = parent[parent[vertex]];
        vertex = parent[vertex];
    }
    return vertex;
}

static void join_components(uint32_t *parent, uint32_t left, uint32_t right){
    left = root_of(parent, left);
    right = root_of(parent, right);
    if (left != right) parent[right] = left;
}

/* Independent primal/dual certificate, including normalization by the full
 * weak graph rather than only the rows carrying inequality dual mass. */
static void check_certificate(const level_problem *problem,
                              const network_simplex_result *result){
    assert(result->variable_count == problem->variable_count);
    assert(result->constraint_count == problem->constraint_count);
    assert(result->equality_count == problem->equality_count);
    assert(!problem->equality_count || result->equality_dual);
    int64_t *flow = problem->variable_count
        ? calloc(problem->variable_count, sizeof(*flow)) : NULL;
    uint32_t *parent = problem->variable_count
        ? malloc((size_t)problem->variable_count * sizeof(*parent)) : NULL;
    int64_t *minimum = problem->variable_count
        ? malloc((size_t)problem->variable_count * sizeof(*minimum)) : NULL;
    assert(!problem->variable_count || (flow && parent && minimum));
    for (uint32_t v = 0; v < problem->variable_count; ++v) {
        parent[v] = v;
        minimum[v] = result->levels[v];
    }
    for (uint32_t e = 0; e < problem->constraint_count; ++e) {
        const level_constraint *constraint = &problem->constraints[e];
        assert(difference_ge(result->levels[constraint->target],
                             result->levels[constraint->source],
                             constraint->minimum));
        assert(result->dual[e] >= 0);
        join_components(parent, constraint->source, constraint->target);
        int64_t incoming;
        assert(add_i64(flow[constraint->target], result->dual[e], &incoming));
        flow[constraint->target] = incoming;
        assert(sub_i64(flow[constraint->source], result->dual[e], &incoming));
        flow[constraint->source] = incoming;
        if (result->dual[e] > 0) {
            int64_t difference;
            assert(sub_i64(result->levels[constraint->target],
                           result->levels[constraint->source], &difference));
            assert(difference == constraint->minimum);
        }
    }
    for (uint32_t e = 0; e < problem->equality_count; ++e) {
        const level_equality *equality = &problem->equalities[e];
        int64_t difference, incoming;
        assert(sub_i64(result->levels[equality->target], result->levels[equality->source],
                       &difference));
        assert(difference == equality->offset);
        join_components(parent, equality->source, equality->target);
        assert(add_i64(flow[equality->target], result->equality_dual[e], &incoming));
        flow[equality->target] = incoming;
        assert(sub_i64(flow[equality->source], result->equality_dual[e], &incoming));
        flow[equality->source] = incoming;
    }
    for (uint32_t v = 0; v < problem->variable_count; ++v) {
        assert(flow[v] == problem->cost[v]);
        uint32_t component = root_of(parent, v);
        if (result->levels[v] < minimum[component]) minimum[component] = result->levels[v];
    }
    for (uint32_t v = 0; v < problem->variable_count; ++v)
        assert(minimum[root_of(parent, v)] == 0);

    int64_t primal = problem->constant, dual_objective = problem->constant;
    for (uint32_t v = 0; v < problem->variable_count; ++v) {
        int64_t term;
        assert(mul_i64(problem->cost[v], result->levels[v], &term));
        assert(add_i64(primal, term, &primal));
    }
    for (uint32_t e = 0; e < problem->constraint_count; ++e) {
        int64_t term;
        assert(mul_i64(problem->constraints[e].minimum, result->dual[e], &term));
        assert(add_i64(dual_objective, term, &dual_objective));
    }
    for (uint32_t e = 0; e < problem->equality_count; ++e) {
        int64_t term;
        assert(mul_i64(problem->equalities[e].offset, result->equality_dual[e], &term));
        assert(add_i64(dual_objective, term, &dual_objective));
    }
    assert(primal == result->objective);
    assert(dual_objective == result->objective);
    free(flow);
    free(parent);
    free(minimum);
}

static void solve_and_check(const level_problem *problem, int64_t objective,
                            network_simplex_result *result){
    assert(solve_network_simplex(problem, result) == NETWORK_SIMPLEX_OK);
    check_certificate(problem, result);
    assert(result->objective == objective);
}

static void known_signed_parallel_case(void){
    const level_constraint constraints[] = {
        {0,1,2}, {0,1,3}, {1,0,-4}, {0,0,0}, {1,1,-1}
    };
    const int64_t cost[] = {-1,1};
    const level_problem problem = {2,5,(level_constraint *)constraints,
                                   (int64_t *)cost,-7,0,NULL};
    network_simplex_result result = {0};
    solve_and_check(&problem, -4, &result);
    assert(result.levels[0] == 0 && result.levels[1] == 3);
    free_network_simplex_result(&result);
    check_result_zero(&result);
    free_network_simplex_result(&result);
}

static void infeasible_and_unbounded_cases(void){
    const level_constraint positive_cycle[] = {{0,1,1}, {1,0,0}, {0,0,0}};
    const int64_t zero_cost[] = {0,0};
    const level_problem infeasible = {2,3,(level_constraint *)positive_cycle,
                                      (int64_t *)zero_cost,0,0,NULL};
    network_simplex_result result = {0};
    assert(solve_network_simplex(&infeasible, &result) == NETWORK_SIMPLEX_INFEASIBLE);
    check_result_zero(&result);

    /* The two weak components have opposite cost sums, so the global sum is
     * zero while each component still has an unbounded translation direction. */
    const level_constraint disconnected_edges[] = {{0,1,0}, {2,3,0}};
    const int64_t disconnected_cost[] = {1,0,-1,0};
    const level_problem disconnected = {4,2,(level_constraint *)disconnected_edges,
                                        (int64_t *)disconnected_cost,0,0,NULL};
    assert(solve_network_simplex(&disconnected, &result) == NETWORK_SIMPLEX_UNBOUNDED);
    check_result_zero(&result);

    const level_constraint connected_edge[] = {{0,1,0}};
    const int64_t connected_cost[] = {1,-1};
    const level_problem connected = {2,1,(level_constraint *)connected_edge,
                                     (int64_t *)connected_cost,0,0,NULL};
    assert(solve_network_simplex(&connected, &result) == NETWORK_SIMPLEX_UNBOUNDED);
    check_result_zero(&result);
    free_network_simplex_result(&result);
}

static void empty_and_isolated_components(void){
    const level_problem empty = {0,0,NULL,NULL,17,0,NULL};
    network_simplex_result result = {0};
    solve_and_check(&empty, 17, &result);
    assert(result.levels == NULL && result.dual == NULL);
    free_network_simplex_result(&result);

    /* The oracle for every disconnected singleton is normalized level zero;
     * this also exercises component handling without a timing assertion. */
    enum { ISOLATED = 96 };
    int64_t cost[ISOLATED] = {0};
    const level_problem isolated = {ISOLATED,0,NULL,cost,0,0,NULL};
    solve_and_check(&isolated, 0, &result);
    for (uint32_t v = 0; v < ISOLATED; ++v) assert(result.levels[v] == 0);
    free_network_simplex_result(&result);
    check_result_zero(&result);
    free_network_simplex_result(NULL);
}

static void exact_and_range_boundaries(void){
    const level_constraint maximum_edge[] = {{0,1,INT64_MAX}};
    const int64_t unit_cost[] = {-1,1};
    const level_problem exact = {2,1,(level_constraint *)maximum_edge,
                                 (int64_t *)unit_cost,0,0,NULL};
    network_simplex_result result = {0};
    solve_and_check(&exact, INT64_MAX, &result);
    assert(result.levels[0] == 0 && result.levels[1] == INT64_MAX);
    free_network_simplex_result(&result);

    const int64_t half_range = INT64_C(1) << 62;
    const level_constraint negative_edge[] = {{0,1,-half_range}};
    const int64_t negative_cost[] = {-2,2};
    const level_problem negative_objective = {
        2,1,(level_constraint *)negative_edge,(int64_t *)negative_cost,0,0,NULL
    };
    solve_and_check(&negative_objective, INT64_MIN, &result);
    assert(result.levels[0] == half_range && result.levels[1] == 0);
    free_network_simplex_result(&result);

    const int64_t overflowing_cost[] = {-2,2};
    const level_problem objective_range = {2,1,(level_constraint *)maximum_edge,
                                           (int64_t *)overflowing_cost,0,0,NULL};
    assert(solve_network_simplex(&objective_range, &result) == NETWORK_SIMPLEX_RANGE);
    check_result_zero(&result);

    const level_constraint minimum_edge[] = {{0,1,INT64_MIN}};
    const int64_t zero_cost[] = {0,0};
    const level_problem minimum = {2,1,(level_constraint *)minimum_edge,
                                   (int64_t *)zero_cost,0,0,NULL};
    assert(solve_network_simplex(&minimum, &result) == NETWORK_SIMPLEX_RANGE);
    check_result_zero(&result);

    const level_constraint initialization_overflow[] = {
        {0,1,INT64_MAX}, {1,2,1}
    };
    const int64_t three_zero_cost[] = {0,0,0};
    const level_problem initialization = {
        3,2,(level_constraint *)initialization_overflow,
        (int64_t *)three_zero_cost,0,0,NULL
    };
    assert(solve_network_simplex(&initialization, &result) == NETWORK_SIMPLEX_RANGE);
    check_result_zero(&result);
    free_network_simplex_result(&result);
}

static void deterministic_ownership(void){
    level_constraint constraints[] = {{0,1,2}, {0,1,3}, {1,0,-4}};
    int64_t cost[] = {-1,1};
    const level_problem problem = {2,3,constraints,cost,11,0,NULL};
    level_constraint original_constraints[3];
    int64_t original_cost[2];
    for (uint32_t i = 0; i < 3; ++i) original_constraints[i] = constraints[i];
    for (uint32_t i = 0; i < 2; ++i) original_cost[i] = cost[i];
    network_simplex_result first = {0}, second = {0};
    solve_and_check(&problem, 14, &first);
    solve_and_check(&problem, 14, &second);
    assert((const void *)first.levels != (const void *)cost);
    assert((const void *)first.dual != (const void *)constraints);
    assert(first.objective == second.objective && first.pivots == second.pivots &&
           first.degenerate_pivots == second.degenerate_pivots);
    int64_t saved_levels[2], saved_dual[3];
    for (uint32_t i = 0; i < 2; ++i) {
        assert(first.levels[i] == second.levels[i]);
        saved_levels[i] = first.levels[i];
    }
    for (uint32_t i = 0; i < 3; ++i) {
        assert(first.dual[i] == second.dual[i]);
        saved_dual[i] = first.dual[i];
        assert(constraints[i].source == original_constraints[i].source);
        assert(constraints[i].target == original_constraints[i].target);
        assert(constraints[i].minimum == original_constraints[i].minimum);
    }
    assert(cost[0] == original_cost[0] && cost[1] == original_cost[1]);
    constraints[0] = (level_constraint){1,0,INT64_MAX};
    cost[0] = INT64_MAX;
    for (uint32_t i = 0; i < 2; ++i) assert(first.levels[i] == saved_levels[i]);
    for (uint32_t i = 0; i < 3; ++i) assert(first.dual[i] == saved_dual[i]);
    free_network_simplex_result(&first);
    free_network_simplex_result(&second);
    check_result_zero(&first);
    check_result_zero(&second);
}

static void positive_pivot_case(void){
    const level_constraint constraints[] = {
        {0,1,1}, {0,2,3}, {1,2,1}
    };
    const int64_t cost[] = {-1,-4,5};
    const level_problem problem = {3,3,(level_constraint *)constraints,
                                   (int64_t *)cost,0,0,NULL};
    network_simplex_result result = {0};
    solve_and_check(&problem, 7, &result);
    assert(result.levels[0] == 0 && result.levels[1] == 2 && result.levels[2] == 3);
    assert(result.pivots == 1 && result.degenerate_pivots == 0);
    free_network_simplex_result(&result);
}

static void degenerate_bland_case(void){
    const level_constraint constraints[] = {
        {0,1,1}, {0,2,2}, {0,3,3},
        {1,2,1}, {1,3,2}, {2,3,1}
    };
    const int64_t cost[] = {0,-1,-1,2};
    const level_problem problem = {4,6,(level_constraint *)constraints,
                                   (int64_t *)cost,0,0,NULL};
    network_simplex_result result = {0};
    solve_and_check(&problem, 3, &result);
    assert(result.levels[0] == 0 && result.levels[1] == 1 &&
           result.levels[2] == 2 && result.levels[3] == 3);
    assert(result.pivots == 3 && result.degenerate_pivots == 3);
    free_network_simplex_result(&result);
}

static void zero_slack_bland_ties(void){
    /* The first boundary row has tight edge 4, but the next row has tight
     * edge 3. Bland's rule must keep scanning later rows and select edge 3. */
    const level_constraint cross_row[] = {
        {0,1,1}, {1,2,1}, {0,3,3}, {2,3,1}, {1,3,2}
    };
    const int64_t cross_row_cost[] = {0,0,-1,1};
    const level_problem cross_row_problem = {
        4,5,(level_constraint *)cross_row,(int64_t *)cross_row_cost,0,0,NULL
    };
    network_simplex_result result = {0};
    solve_and_check(&cross_row_problem, 1, &result);
    const int64_t cross_row_dual[] = {0,0,0,1,0};
    for (uint32_t e = 0; e < 5; ++e) assert(result.dual[e] == cross_row_dual[e]);
    assert(result.pivots == 1 && result.degenerate_pivots == 1);
    free_network_simplex_result(&result);

    /* Edge 1 has a lower ID but positive slack. It must not displace the
     * tight edge 4 that first repairs the negative tree flow. */
    const level_constraint positive_lower_id[] = {
        {0,1,1}, {1,2,0}, {0,2,2}, {0,3,3},
        {1,2,1}, {1,3,2}, {2,3,1}
    };
    const int64_t positive_lower_id_cost[] = {0,-1,-1,2};
    const level_problem positive_lower_id_problem = {
        4,7,(level_constraint *)positive_lower_id,(int64_t *)positive_lower_id_cost,0,0,NULL
    };
    solve_and_check(&positive_lower_id_problem, 3, &result);
    const int64_t positive_lower_id_dual[] = {0,0,0,0,0,1,1};
    for (uint32_t e = 0; e < 7; ++e) assert(result.dual[e] == positive_lower_id_dual[e]);
    assert(result.pivots == 3 && result.degenerate_pivots == 3);
    free_network_simplex_result(&result);
}

static void reroot_orientations(void){
    /* Trace: edge 0 leaves for edge 3, rerooting the old inside-to-child
     * path 2->1.  In the first case the cut rises; in the second it falls. */
    level_constraint rising_constraints[] = {
        {0,1,1},{1,2,1},{0,3,1},{2,3,-2}
    };
    int64_t rising_cost[] = {0,-2,1,1};
    const level_problem rising = {
        4,4,rising_constraints,rising_cost,0,0,NULL
    };
    network_simplex_result result = {0};
    solve_and_check(&rising, 0, &result);
    const int64_t rising_levels[] = {0,2,3,1};
    const int64_t rising_dual[] = {0,2,0,1};
    for (uint32_t i = 0; i < 4; ++i) {
        assert(result.levels[i] == rising_levels[i]);
        assert(result.dual[i] == rising_dual[i]);
    }
    assert(result.pivots == 1 && result.degenerate_pivots == 0);
    free_network_simplex_result(&result);

    level_constraint falling_constraints[] = {
        {1,0,0},{2,1,0},{3,0,0},{3,2,-2}
    };
    int64_t falling_cost[] = {0,2,-1,-1};
    const level_problem falling = {
        4,4,falling_constraints,falling_cost,0,0,NULL
    };
    solve_and_check(&falling, -2, &result);
    const int64_t falling_levels[] = {2,0,0,2};
    const int64_t falling_dual[] = {0,2,0,1};
    for (uint32_t i = 0; i < 4; ++i) {
        assert(result.levels[i] == falling_levels[i]);
        assert(result.dual[i] == falling_dual[i]);
    }
    assert(result.pivots == 1 && result.degenerate_pivots == 0);
    free_network_simplex_result(&result);
}

static void heap_membership_transitions(void){
    /* Trace: edge 0 leaves for edge 2 at zero distance.  Edge 1 is another
     * negative tree entry but not the heap root; the cycle update removes it. */
    level_constraint removal_constraints[] = {{0,1,0},{2,0,0},{1,2,0}};
    int64_t removal_cost[] = {0,-1,1};
    const level_problem removal = {
        3,3,removal_constraints,removal_cost,0,0,NULL
    };
    network_simplex_result result = {0};
    solve_and_check(&removal, 0, &result);
    const int64_t removal_dual[] = {0,0,1};
    for (uint32_t i = 0; i < 3; ++i) {
        assert(result.levels[i] == 0);
        assert(result.dual[i] == removal_dual[i]);
    }
    assert(result.pivots == 1 && result.degenerate_pivots == 1);
    free_network_simplex_result(&result);

    /* Trace: edge 0 leaves for edge 2 at zero distance and makes zero-flow
     * edge 1 negative, so the heap inserts it.  Edge 1 then leaves for edge 3. */
    level_constraint insertion_constraints[] = {
        {0,1,0},{0,2,0},{1,2,0},{2,0,-2}
    };
    int64_t insertion_cost[] = {1,-1,0};
    const level_problem insertion = {
        3,4,insertion_constraints,insertion_cost,0,0,NULL
    };
    solve_and_check(&insertion, -2, &result);
    const int64_t insertion_levels[] = {0,2,2};
    const int64_t insertion_dual[] = {0,0,1,1};
    for (uint32_t i = 0; i < 3; ++i) assert(result.levels[i] == insertion_levels[i]);
    for (uint32_t i = 0; i < 4; ++i) assert(result.dual[i] == insertion_dual[i]);
    assert(result.pivots == 2 && result.degenerate_pivots == 1);
    free_network_simplex_result(&result);
}

static void complement_cut_directions(void){
    /* The initial tree is 0--1--{2,3,4}. Removing edge 0 cuts the branch at
     * 1. Its subtree has eight CSR incidences, while root 0 has two, so these
     * cases require the implementation to walk the complement. The reversed
     * orientation makes the same branch fall instead of rise. Exact levels,
     * flows, and the independent certificate prove that either representation
     * of the cut preserves the ordinary deterministic simplex result. */
    const level_constraint rising_constraints[] = {
        {0,1,0}, {1,2,0}, {1,3,0}, {1,4,0}, {4,0,-2}
    };
    const int64_t rising_cost[] = {1,-1,0,0,0};
    const level_problem rising = {
        5,5,(level_constraint *)rising_constraints,(int64_t *)rising_cost,0,0,NULL
    };
    const level_constraint falling_constraints[] = {
        {1,0,0}, {2,1,0}, {3,1,0}, {4,1,0}, {0,4,-2}
    };
    const int64_t falling_cost[] = {-1,1,0,0,0};
    const level_problem falling = {
        5,5,(level_constraint *)falling_constraints,(int64_t *)falling_cost,0,0,NULL
    };
    const level_problem *problems[] = {&rising,&falling};
    const int64_t expected_levels[][5] = {
        {0,2,2,2,2}, {2,0,0,0,0}
    };
    const int64_t expected_dual[] = {0,0,0,1,1};
    for (uint32_t direction = 0; direction < 2; ++direction) {
        network_simplex_result result = {0};
        solve_and_check(problems[direction], -2, &result);
        for (uint32_t v = 0; v < 5; ++v)
            assert(result.levels[v] == expected_levels[direction][v]);
        for (uint32_t e = 0; e < 5; ++e)
            assert(result.dual[e] == expected_dual[e]);
        assert(result.pivots == 1 && result.degenerate_pivots == 0);
        free_network_simplex_result(&result);
    }
}

static void self_loops_remain_nonbasis(void){
    /* The three self constraints have zero or positive slack at the initial
     * forest. They must remain nonbasis rows through a real pivot, with zero
     * dual, rather than becoming cut candidates through CSR partitioning. */
    const level_constraint constraints[] = {
        {0,1,1}, {0,2,3}, {1,2,1}, {0,0,-7}, {1,1,0}, {2,2,-4}
    };
    const int64_t cost[] = {-1,-4,5};
    const level_problem problem = {
        3,6,(level_constraint *)constraints,(int64_t *)cost,0,0,NULL
    };
    network_simplex_result result = {0};
    solve_and_check(&problem, 7, &result);
    const int64_t expected_levels[] = {0,2,3};
    const int64_t expected_dual[] = {0,1,4,0,0,0};
    for (uint32_t v = 0; v < 3; ++v) assert(result.levels[v] == expected_levels[v]);
    for (uint32_t e = 0; e < 6; ++e) assert(result.dual[e] == expected_dual[e]);
    assert(result.pivots == 1 && result.degenerate_pivots == 0);
    free_network_simplex_result(&result);

    const level_constraint positive_self[] = {{0,0,1}};
    const int64_t zero_cost[] = {0};
    const level_problem infeasible = {
        1,1,(level_constraint *)positive_self,(int64_t *)zero_cost,0,0,NULL
    };
    assert(solve_network_simplex(&infeasible, &result) == NETWORK_SIMPLEX_INFEASIBLE);
    check_result_zero(&result);
}

static void bounded_disconnected_components(void){
    /* Each component has a finite, separately normalized interval. The first
     * selects its lower bound and the second its upper bound; a global shift
     * cannot satisfy this literal vector. */
    const level_constraint constraints[] = {
        {0,1,2}, {1,0,-5}, {2,3,-1}, {3,2,-4}
    };
    const int64_t cost[] = {-1,1,2,-2};
    const level_problem problem = {
        4,4,(level_constraint *)constraints,(int64_t *)cost,0,0,NULL
    };
    network_simplex_result result = {0};
    solve_and_check(&problem, -6, &result);
    const int64_t expected_levels[] = {0,2,0,4};
    const int64_t expected_dual[] = {1,0,0,2};
    for (uint32_t v = 0; v < 4; ++v) assert(result.levels[v] == expected_levels[v]);
    for (uint32_t e = 0; e < 4; ++e) assert(result.dual[e] == expected_dual[e]);
    assert(result.pivots == 1 && result.degenerate_pivots == 0);
    free_network_simplex_result(&result);
}

static void reverse_chain(void){
    /* The independent oracle is levels[i] = 799-i: every reverse-numbered
     * edge is tight, the minimum component level is zero, and the endpoint
     * cost difference makes the objective 799. */
    enum { VERTICES = 800, EDGES = VERTICES - 1 };
    level_constraint *constraints = malloc((size_t)EDGES * sizeof(*constraints));
    int64_t *cost = calloc(VERTICES, sizeof(*cost));
    assert(constraints && cost);
    for (uint32_t i = 0; i < EDGES; ++i) constraints[i] = (level_constraint){i + 1, i, 1};
    cost[0] = 1;
    cost[VERTICES - 1] = -1;
    const level_problem problem = {VERTICES,EDGES,constraints,cost,0,0,NULL};
    network_simplex_result result = {0};
    solve_and_check(&problem, VERTICES - 1, &result);
    for (uint32_t i = 0; i < VERTICES; ++i) assert(result.levels[i] == VERTICES - 1 - i);
    free_network_simplex_result(&result);
    free(constraints);
    free(cost);
}

static void opposite_cost_directions(void){
    /* A bounded signed interval exposes the optimum's dependence on the cost
     * direction: one weight choice takes the lower bound, the other the upper. */
    const level_constraint constraints[] = {{0,1,0}, {1,0,-3}};
    const level_problem lower_problem = {
        2, 2, (level_constraint *)constraints, (int64_t[]){-1,1}, 0, 0, NULL
    };
    const level_problem upper_problem = {
        2, 2, (level_constraint *)constraints, (int64_t[]){1,-1}, 0, 0, NULL
    };
    network_simplex_result lower = {0}, upper = {0};
    solve_and_check(&lower_problem, 0, &lower);
    solve_and_check(&upper_problem, -3, &upper);
    assert(lower.levels[0] == 0 && lower.levels[1] == 0);
    assert(upper.levels[0] == 0 && upper.levels[1] == 3);
    free_network_simplex_result(&lower);
    free_network_simplex_result(&upper);
}

static void explicit_equalities_match_inequality_pairs(void){
    const int64_t cost[] = {1,-1};
    const level_equality equality[] = {{0,1,-3}};
    const level_constraint paired[] = {{0,1,-3},{1,0,3}};
    const level_problem explicit_problem = {
        .variable_count = 2, .cost = (int64_t *)cost,
        .equality_count = 1, .equalities = (level_equality *)equality
    };
    const level_problem paired_problem = {
        .variable_count = 2, .constraint_count = 2,
        .constraints = (level_constraint *)paired, .cost = (int64_t *)cost
    };
    network_simplex_result explicit_result = {0}, paired_result = {0};
    solve_and_check(&explicit_problem, 3, &explicit_result);
    solve_and_check(&paired_problem, 3, &paired_result);
    assert(explicit_result.levels[0] == paired_result.levels[0] &&
           explicit_result.levels[1] == paired_result.levels[1]);
    assert(explicit_result.levels[0] == 3 && explicit_result.levels[1] == 0);
    assert(explicit_result.equality_dual[0] == -1);
    free_network_simplex_result(&explicit_result);
    free_network_simplex_result(&paired_result);
}

static void equality_forest_certificates_and_normalization(void){
    const level_equality signed_equalities[] = {{0,1,3},{1,2,-2},{0,2,1}};
    const int64_t signed_cost[] = {1,-3,2};
    const level_problem signed_problem = {
        .variable_count = 3, .cost = (int64_t *)signed_cost,
        .equality_count = 3, .equalities = (level_equality *)signed_equalities
    };
    network_simplex_result result = {0};
    solve_and_check(&signed_problem, -7, &result);
    assert(result.levels[0] == 0 && result.levels[1] == 3 && result.levels[2] == 1);
    assert(result.equality_dual[0] == -1 && result.equality_dual[1] == 2 &&
           result.equality_dual[2] == 0);
    free_network_simplex_result(&result);

    const level_equality disconnected_equalities[] = {{0,1,5},{2,3,-4}};
    const int64_t zero_cost[] = {0,0,0,0,0};
    const level_problem disconnected = {
        .variable_count = 5, .cost = (int64_t *)zero_cost,
        .equality_count = 2, .equalities = (level_equality *)disconnected_equalities
    };
    solve_and_check(&disconnected, 0, &result);
    assert(result.levels[0] == 0 && result.levels[1] == 5 &&
           result.levels[2] == 4 && result.levels[3] == 0 && result.levels[4] == 0);
    free_network_simplex_result(&result);

    const level_equality equality[] = {{0,1,-3}};
    const level_constraint constraints[] = {{1,2,4},{2,0,-5},{0,1,-3}};
    const int64_t cost[] = {1,0,-1};
    const level_problem mixed = {
        .variable_count = 3, .constraint_count = 3,
        .constraints = (level_constraint *)constraints, .cost = (int64_t *)cost,
        .equality_count = 1, .equalities = (level_equality *)equality
    };
    solve_and_check(&mixed, -5, &result);
    assert(result.levels[0] == 3 && result.levels[1] == 0 && result.levels[2] == 8);
    assert(result.dual[2] == 0); /* substituted tautology has no inequality flow */
    free_network_simplex_result(&result);
}

static void equality_parallel_bounds(void){
    /* D=x[2]-x[0]. The offsets make rows 2,3,8 tie at D>=10,
     * although their original endpoints/minima differ. Rows 5,7 bound D<=12.
     * Both cost directions exercise the retained row and equality dual lift. */
    const level_equality equalities[] = {{0,1,5},{2,3,-2}};
    const level_constraint constraints[] = {
        {1,3,1}, {0,2,9}, {1,2,5}, {0,3,8}, {0,2,-4},
        {2,0,-12}, {1,0,-5}, {3,1,-5}, {1,2,5}
    };
    int64_t cost[] = {-2,0,0,2};
    const level_problem problem = {
        .variable_count = 4, .constraint_count = 9,
        .constraints = (level_constraint *)constraints, .cost = cost,
        .equality_count = 2, .equalities = (level_equality *)equalities
    };
    for (unsigned reverse = 0; reverse < 2; ++reverse) {
        network_simplex_result result = {0};
        solve_and_check(&problem, reverse ? -20 : 16, &result);
        assert(result.levels[2]-result.levels[0] == (reverse ? 12 : 10));
        for (uint32_t e = 0; e < 9; ++e)
            assert(result.dual[e] == (e == (reverse ? 5U : 2U) ? 2 : 0));
        free_network_simplex_result(&result);
        cost[0] = 2; cost[3] = -2;
    }
    /* Keeping a weaker bound in either direction would hide D>=10, D<=9. */
    level_constraint incompatible[] = {{0,2,5},{0,2,10},{2,0,-9},{2,0,-12}};
    level_problem impossible = problem;
    impossible.constraints = incompatible;
    impossible.constraint_count = 4;
    network_simplex_result result = {0};
    assert(solve_network_simplex(&impossible, &result) == NETWORK_SIMPLEX_INFEASIBLE);
    check_result_zero(&result);
}

static void equality_failures_and_range(void){
    const int64_t zero_cost[] = {0,0,0};
    const level_equality contradiction[] = {{0,1,1},{1,0,0}};
    const level_problem inconsistent = {
        .variable_count = 2, .cost = (int64_t *)zero_cost,
        .equality_count = 2, .equalities = (level_equality *)contradiction
    };
    network_simplex_result result = {0};
    assert(solve_network_simplex(&inconsistent, &result) == NETWORK_SIMPLEX_INFEASIBLE);
    check_result_zero(&result);

    const level_equality fixed[] = {{0,1,2}};
    const level_constraint impossible[] = {{0,1,3}};
    const level_problem positive_self = {
        .variable_count = 2, .constraint_count = 1,
        .constraints = (level_constraint *)impossible, .cost = (int64_t *)zero_cost,
        .equality_count = 1, .equalities = (level_equality *)fixed
    };
    assert(solve_network_simplex(&positive_self, &result) == NETWORK_SIMPLEX_INFEASIBLE);
    check_result_zero(&result);

    const level_equality overflowing[] = {{0,1,INT64_MAX},{1,2,1}};
    const level_problem range = {
        .variable_count = 3, .cost = (int64_t *)zero_cost,
        .equality_count = 2, .equalities = (level_equality *)overflowing
    };
    assert(solve_network_simplex(&range, &result) == NETWORK_SIMPLEX_RANGE);
    check_result_zero(&result);
}

static const directed_edge integration_edges[] = {
    {4,6}, {0,9}, {1,3}, {4,6}
};
static const uint32_t integration_vertices[] = {1,3,4,6,8};
static const uint32_t integration_edge_ids[] = {0,2,3};
static const uint32_t integration_object_ids[] = {20,4,77};
static const local_assignment_node integration_nodes[] = {
    {0,100,100,0}, {0,7,7,2}, {0,100,100,3},
    {1,100,100,0}, {1,7,7,1}
};
static const directed_edge integration_order[] = {{0,1}};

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

static int64_t mixed_direct_score(uint32_t dependency_weight,
                                  uint32_t goal_weight,
                                  const int64_t *starts){
    int64_t score = 0;
    for (uint32_t e = 0; e < 7; ++e) {
        const directed_edge edge = mixed_edges[e];
        const local_assignment_node *source = &mixed_nodes[edge.source];
        const local_assignment_node *target = &mixed_nodes[edge.target];
        int64_t source_level = starts[source->object] + source->level;
        int64_t target_level = starts[target->object] + target->level;
        score += (int64_t)dependency_weight * (target_level - source_level);
    }
    for (uint32_t goal = 0; goal < 2; ++goal) {
        int found = 0;
        int64_t minimum = INT64_MAX, maximum = INT64_MIN;
        for (uint32_t node = 0; node < 6; ++node) {
            if (mixed_nodes[node].goal != goal) continue;
            int64_t level = starts[mixed_nodes[node].object] + mixed_nodes[node].level;
            if (level < minimum) minimum = level;
            if (level > maximum) maximum = level;
            found = 1;
        }
        assert(found);
        score += (int64_t)goal_weight * (maximum - minimum);
    }
    return score;
}

static void local_weight_tradeoff_fixture(void){
    /* C's Stage path 2->3->2 forms a mixed-Goal Stage SCC. Its fixed midpoint
     * is already at level 2. Dependency weight favors B at 3; Goal weight
     * favors B at 2. The certificate and direct node score are separate oracles. */
    const subgraph_view dependencies = {
        (directed_graph_view){6,7,mixed_edges}, 6,
        mixed_vertices, 7, mixed_edge_ids
    };
    const layout_parameters choices[] = {{.dependency_weight=3,.goal_span_weight=1}, {.dependency_weight=1,.goal_span_weight=3}};
    const int64_t expected_starts[][4] = {{0,3,1,4}, {0,2,1,4}};
    const int64_t expected_scores[] = {33,25};
    for (uint32_t choice = 0; choice < 2; ++choice) {
        local_assignment_problem local = {0};
        linear_assignment_problem linear = {0};
        network_simplex_result result = {0};
        assert(build_local_assignment_problem((directed_graph_view){4,4,mixed_order},
                                              mixed_object_ids, dependencies,
                                              mixed_nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
        assert(local.span[0] == 1 && local.span[1] == 1 &&
               local.span[2] == 3 && local.span[3] == 1);
        assert(build_linear_assignment_problem(&local, &choices[choice], &linear) ==
               LOCAL_ASSIGNMENT_OK);
        solve_and_check(&linear.numeric, expected_scores[choice], &result);
        for (uint32_t object = 0; object < 4; ++object)
            assert(result.levels[object] == expected_starts[choice][object]);
        assert(mixed_direct_score(choices[choice].dependency_weight,
                                  choices[choice].goal_span_weight,
                                  result.levels) == expected_scores[choice]);
        free_network_simplex_result(&result);
        free_linear_assignment_problem(&linear);
        free_local_assignment_problem(&local);
    }
}

static void integration_fixture(void){
    const subgraph_view dependencies = {
        (directed_graph_view){10,4,integration_edges}, 5,
        integration_vertices, 3, integration_edge_ids
    };
    local_assignment_problem local = {0};
    linear_assignment_problem linear = {0};
    network_simplex_result result = {0};
    assert(build_local_assignment_problem((directed_graph_view){3,1,integration_order},
                                          integration_object_ids, dependencies,
                                          integration_nodes, NULL, &local) == LOCAL_ASSIGNMENT_OK);
    assert(build_linear_assignment_problem(&local, &(layout_parameters){.dependency_weight=2,.goal_span_weight=3},
                                           &linear) == LOCAL_ASSIGNMENT_OK);
    solve_and_check(&linear.numeric, 29, &result);
    const int64_t expected[] = {0,4,0,2,5,0,4};
    for (uint32_t i = 0; i < 7; ++i) assert(result.levels[i] == expected[i]);
    free_network_simplex_result(&result);
    free_linear_assignment_problem(&linear);
    const layout_parameters zero_choices[] = {{.dependency_weight=2,.goal_span_weight=0},{.dependency_weight=0,.goal_span_weight=3},{.dependency_weight=0,.goal_span_weight=0}};
    const int64_t zero_scores[] = {8,21,0};
    for (uint32_t choice = 0; choice < 3; ++choice) {
        assert(build_linear_assignment_problem(&local, &zero_choices[choice], &linear) ==
               LOCAL_ASSIGNMENT_OK);
        solve_and_check(&linear.numeric, zero_scores[choice], &result);
        free_network_simplex_result(&result);
        free_linear_assignment_problem(&linear);
    }
    free_local_assignment_problem(&local);
}

static void auxiliary_bound_coupling(void){
    /* Only auxiliary bounds link the two zero-cost object variables. Minimizing
     * U-L aligns object 0's fixed level 2 with object 1's fixed level 0.
     * Normalizing the objects independently would destroy the optimum. */
    level_constraint constraints[] = {{2,0,-2},{0,3,2},{2,1,0},{1,3,0}};
    int64_t cost[] = {0,0,-5,5};
    const level_problem problem = {4,4,constraints,cost,0,0,NULL};
    network_simplex_result result = {0};
    solve_and_check(&problem, 0, &result);
    assert(result.levels[0] == 0 && result.levels[1] == 2);
    assert(result.levels[2] == 2 && result.levels[3] == 2);
    free_network_simplex_result(&result);
}

int main(void){
    known_signed_parallel_case();
    infeasible_and_unbounded_cases();
    empty_and_isolated_components();
    exact_and_range_boundaries();
    deterministic_ownership();
    positive_pivot_case();
    degenerate_bland_case();
    zero_slack_bland_ties();
    reroot_orientations();
    heap_membership_transitions();
    complement_cut_directions();
    self_loops_remain_nonbasis();
    bounded_disconnected_components();
    reverse_chain();
    opposite_cost_directions();
    explicit_equalities_match_inequality_pairs();
    equality_forest_certificates_and_normalization();
    equality_parallel_bounds();
    equality_failures_and_range();
    local_weight_tradeoff_fixture();
    integration_fixture();
    auxiliary_bound_coupling();
    return 0;
}
