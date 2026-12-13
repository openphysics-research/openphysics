#include "../headers/ordering_preferences.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

/* Tiny supplied fixtures only. Enumerate their permutations to provide an
 * independent crossing oracle, not an exhaustive family of graphs. */
static uint64_t crossings(const local_ordering_problem *p, const uint32_t *order){
    uint32_t position[5];
    for (uint32_t i = 0; i < p->child_count; ++i) position[order[i]] = i;
    uint64_t cost = 0;
    for (uint32_t i = 0; i < p->incidence_count; ++i) {
        local_ordering_incidence a = p->incidences[i];
        for (uint32_t j = i + 1; j < p->incidence_count; ++j) {
            local_ordering_incidence b = p->incidences[j];
            if (a.child == b.child || a.position == b.position) continue;
            if ((position[a.child] < position[b.child]) != (a.position < b.position))
                cost += (uint64_t)a.weight * b.weight;
        }
    }
    return cost;
}

static int feasible(const local_ordering_problem *p, const uint32_t *order){
    uint32_t position[5];
    for (uint32_t i = 0; i < p->child_count; ++i) position[order[i]] = i;
    for (uint32_t e = 0; e < p->precedence_count; ++e)
        if (position[p->precedences[e].source] >= position[p->precedences[e].target]) return 0;
    return 1;
}

static int next_permutation(uint32_t *order, uint32_t count){
    if (count < 2) return 0;
    uint32_t i = count - 1;
    while (i && order[i - 1] > order[i]) --i;
    if (!i) return 0;
    uint32_t j = count - 1, value = order[i - 1];
    while (order[j] < value) --j;
    order[i - 1] = order[j]; order[j] = value;
    for (j = count - 1; i < j; ++i, --j) { value = order[i]; order[i] = order[j]; order[j] = value; }
    return 1;
}

static void check_case(local_ordering_problem p, uint32_t expected_nontrivial, uint32_t expected_largest){
    uint32_t enumeration[5] = {0,1,2,3,4};
    uint64_t optimum = UINT64_MAX;
    do {
        if (feasible(&p, enumeration)) {
            uint64_t cost = crossings(&p, enumeration);
            if (cost < optimum) optimum = cost;
        }
    } while (next_permutation(enumeration, p.child_count));
    for (uint32_t i = 0; i < p.child_count; ++i) enumeration[i] = i;
    do {
        if (!feasible(&p, enumeration)) continue;
        p.initial_order = enumeration;
        local_ordering_costs costs = {0}; ordering_preferences result = {0};
        ordering_preference_limits limits = default_ordering_preference_limits();
        assert(build_local_ordering_costs(&p, limits, &costs) == LOCAL_ORDERING_OK);
        assert(costs.initial_cost == crossings(&p, enumeration));
        assert(costs.lower_bound <= optimum);
        /* Each cell has an independent directed-incidence enumeration. */
        for (uint32_t a = 0; a < p.child_count; ++a) for (uint32_t b = 0; b < p.child_count; ++b) {
            uint64_t expected = 0;
            if (a != b) for (uint32_t i = 0; i < p.incidence_count; ++i) for (uint32_t j = 0; j < p.incidence_count; ++j) {
                local_ordering_incidence x = p.incidences[i], y = p.incidences[j];
                if (x.child == a && y.child == b && x.position > y.position) expected += (uint64_t)x.weight * y.weight;
            }
            assert(costs.cost[(size_t)a * p.child_count + b] == expected);
        }
        assert(build_ordering_preferences(&p, &costs, limits, &result) == LOCAL_ORDERING_OK);
        assert(result.nontrivial_count == expected_nontrivial && result.largest_component == expected_largest);
        assert(result.hard_count == p.precedence_count);
        assert(!p.precedence_count || !memcmp(result.edges, p.precedences, p.precedence_count * sizeof(directed_edge)));
        uint32_t expected_edges = p.precedence_count;
        for (uint32_t a = 0; a < p.child_count; ++a) for (uint32_t b = a + 1; b < p.child_count; ++b)
            expected_edges += costs.cost[(size_t)a * p.child_count + b] != costs.cost[(size_t)b * p.child_count + a];
        assert(result.edge_count == expected_edges);
        uint32_t positions[5], component_positions[5];
        unsigned char seen[5] = {0}, reach[5][5] = {{0}};
        for (uint32_t i = 0; i < p.child_count; ++i) {
            assert(result.order[i] < p.child_count && !seen[result.order[i]]++);
            positions[result.order[i]] = i;
        }
        for (uint32_t i = 0; i < result.components.component_count; ++i)
            component_positions[result.component_order[i]] = i;
        for (uint32_t e = 0; e < result.edge_count; ++e) {
            uint32_t a = result.edges[e].source, b = result.edges[e].target;
            reach[a][b] = 1;
            if (e >= result.hard_count) assert(costs.cost[(size_t)a * p.child_count + b] < costs.cost[(size_t)b * p.child_count + a]);
            uint32_t ca = result.components.component_of[a], cb = result.components.component_of[b];
            if (ca != cb) assert(component_positions[ca] < component_positions[cb]);
        }
        for (uint32_t k = 0; k < p.child_count; ++k)
            for (uint32_t a = 0; a < p.child_count; ++a)
                for (uint32_t b = 0; b < p.child_count; ++b) reach[a][b] |= reach[a][k] && reach[k][b];
        for (uint32_t a = 0; a < p.child_count; ++a) for (uint32_t b = 0; b < p.child_count; ++b)
            assert((result.components.component_of[a] == result.components.component_of[b]) == (a == b || (reach[a][b] && reach[b][a])));
        /* Condensation order and seed interiors together determine the output. */
        for (uint32_t i = 0; i < p.child_count; ++i) for (uint32_t j = i + 1; j < p.child_count; ++j) {
            uint32_t a = enumeration[i], b = enumeration[j];
            if (result.components.component_of[a] == result.components.component_of[b]) assert(positions[a] < positions[b]);
        }
        assert(feasible(&p, result.order));
        assert(result.cost == crossings(&p, result.order) && result.cost <= costs.initial_cost);
        assert(result.optimal == (expected_nontrivial == 0));
        if (result.optimal) assert(result.cost == optimum && result.cost == costs.lower_bound);
        if (result.optimal && costs.initial_cost == costs.lower_bound)
            assert(!memcmp(result.order, enumeration, p.child_count * sizeof(uint32_t)));
        free_local_ordering_costs(&costs);
        assert(result.cost == crossings(&p, result.order)); /* No borrowed table. */
        free_ordering_preferences(&result);
        assert(!result.order && !result.edges && !result.components.members);
    } while (next_permutation(enumeration, p.child_count));
}

static void check_graph_shapes(void){
    const local_ordering_incidence weighted[] = {{0,2,2},{0,2,1},{0,0,1},{1,1,3},{2,2,1}};
    check_case((local_ordering_problem){.child_count=3,.position_count=3,.incidence_count=5,.incidences=weighted}, 0, 1);
    const local_ordering_incidence tied[] = {{0,0,2},{0,2,2},{1,1,3}};
    const directed_edge duplicate[] = {{1,0},{1,0}};
    check_case((local_ordering_problem){.child_count=3,.position_count=3,.incidence_count=3,.incidences=tied,
        .precedence_count=2,.precedences=duplicate}, 0, 1);
    /* Nontransitive dice: preferences 0->1->2->0, plus child 3 before the
     * whole cycle and inactive child 4. SCC interiors remain unresolved. */
    const local_ordering_incidence cycle[] = {{0,1,1},{0,6,1},{0,8,1},{1,2,1},{1,4,1},{1,9,1},
                                             {2,3,1},{2,5,1},{2,7,1},{3,0,1}};
    check_case((local_ordering_problem){.child_count=5,.position_count=10,.incidence_count=10,.incidences=cycle}, 1, 3);
    /* Soft 0->1 opposed by hard 1->2->0 through an inactive child. The hard
     * graph is feasible, but all three belong to one combined SCC. */
    const local_ordering_incidence opposed[] = {{0,0,1},{1,1,1}};
    const directed_edge hard[] = {{1,2},{2,0}};
    check_case((local_ordering_problem){.child_count=3,.position_count=2,.incidence_count=2,.incidences=opposed,
        .precedence_count=2,.precedences=hard}, 1, 3);
}

static void check_limits_and_range(void){
    const uint32_t seed[] = {0,1,2};
    const local_ordering_incidence incidences[] = {{0,2,1},{1,1,1},{2,0,1}};
    local_ordering_problem p = {.child_count=3,.position_count=3,.incidence_count=3,.incidences=incidences,.initial_order=seed};
    local_ordering_costs costs = {0}; ordering_preferences result = {0};
    assert(build_local_ordering_costs(&p, (ordering_preference_limits){8,3,3}, &costs) == LOCAL_ORDERING_LIMIT);
    assert(build_local_ordering_costs(&p, (ordering_preference_limits){9,2,3}, &costs) == LOCAL_ORDERING_LIMIT);
    assert(!costs.cost && !costs.child_count);
    assert(build_local_ordering_costs(&p, (ordering_preference_limits){9,3,3}, &costs) == LOCAL_ORDERING_OK);
    assert(build_ordering_preferences(&p, &costs, (ordering_preference_limits){9,3,2}, &result) == LOCAL_ORDERING_LIMIT);
    assert(!result.edges && !result.order);
    assert(build_ordering_preferences(&p, &costs, (ordering_preference_limits){9,3,3}, &result) == LOCAL_ORDERING_OK);
    assert(result.optimal && result.cost == 0 && costs.initial_cost == 3);
    free_ordering_preferences(&result); free_local_ordering_costs(&costs);
    const local_ordering_incidence overflow[] = {{0,1,UINT32_MAX},{0,1,UINT32_MAX},{1,0,UINT32_MAX}};
    p.incidences = overflow;
    assert(build_local_ordering_costs(&p, default_ordering_preference_limits(), &costs) == LOCAL_ORDERING_RANGE);
    assert(!costs.cost);
    const local_ordering_incidence score_overflow[] = {{0,2,UINT32_MAX},{1,1,UINT32_MAX},{2,0,UINT32_MAX}};
    p.incidences = score_overflow;
    assert(build_local_ordering_costs(&p, default_ordering_preference_limits(), &costs) == LOCAL_ORDERING_RANGE);
    const local_ordering_incidence bound_overflow[] = {{0,0,UINT32_MAX},{0,1,UINT32_MAX},
        {1,0,UINT32_MAX},{1,1,UINT32_MAX},{2,0,UINT32_MAX},{2,1,UINT32_MAX}};
    p.incidences = bound_overflow; p.incidence_count = 6;
    assert(build_local_ordering_costs(&p, default_ordering_preference_limits(), &costs) == LOCAL_ORDERING_RANGE);
    p = (local_ordering_problem){0};
    assert(build_local_ordering_costs(&p, (ordering_preference_limits){0}, &costs) == LOCAL_ORDERING_OK);
    assert(build_ordering_preferences(&p, &costs, (ordering_preference_limits){0}, &result) == LOCAL_ORDERING_OK);
    assert(result.optimal && !result.cost && !result.order && !result.largest_component);
    free_ordering_preferences(&result); free_local_ordering_costs(&costs);
}

int main(void){
    check_graph_shapes();
    check_limits_and_range();
    puts("local pair costs and preference SCC checks passed");
    return 0;
}
