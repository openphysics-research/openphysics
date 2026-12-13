#include "../headers/ordering_exact.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

/* Independent direct-incidence oracle on supplied small fixtures. Permutation
 * enumeration tests the optimum, not another implementation of subset DP. */
static uint64_t crossings(const local_ordering_problem *p, const uint32_t *order){
    uint32_t position[6];
    for (uint32_t i = 0; i < p->child_count; ++i) position[order[i]] = i;
    uint64_t total = 0;
    for (uint32_t i = 0; i < p->incidence_count; ++i) for (uint32_t j = i + 1; j < p->incidence_count; ++j) {
        local_ordering_incidence a = p->incidences[i], b = p->incidences[j];
        if (a.child != b.child && a.position != b.position &&
            ((position[a.child] < position[b.child]) != (a.position < b.position)))
            total += (uint64_t)a.weight * b.weight;
    }
    return total;
}

static int feasible(const local_ordering_problem *p, const uint32_t *order){
    uint32_t position[6];
    unsigned char seen[6] = {0};
    for (uint32_t i = 0; i < p->child_count; ++i) {
        if (order[i] >= p->child_count || seen[order[i]]++) return 0;
        position[order[i]] = i;
    }
    for (uint32_t i = 0; i < p->precedence_count; ++i)
        if (position[p->precedences[i].source] >= position[p->precedences[i].target]) return 0;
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

static void build(const local_ordering_problem *p, local_ordering_costs *costs, ordering_preferences *preferences){
    ordering_preference_limits limits = default_ordering_preference_limits();
    assert(build_local_ordering_costs(p, limits, costs) == LOCAL_ORDERING_OK);
    assert(build_ordering_preferences(p, costs, limits, preferences) == LOCAL_ORDERING_OK);
}

static void check_oracle(local_ordering_problem p){
    uint32_t order[6] = {0,1,2,3,4,5};
    uint64_t optimum = UINT64_MAX;
    do {
        if (feasible(&p, order)) {
            uint64_t cost = crossings(&p, order);
            if (cost < optimum) optimum = cost;
        }
    } while (next_permutation(order, p.child_count));
    for (uint32_t i = 0; i < p.child_count; ++i) order[i] = i;
    do {
        if (!feasible(&p, order)) continue;
        p.initial_order = order;
        local_ordering_costs costs = {0}; ordering_preferences preferences = {0};
        ordering_exact_result result = {0};
        build(&p, &costs, &preferences);
        assert(solve_ordering_exact(&costs, &preferences, default_ordering_exact_limits(), &result) == LOCAL_ORDERING_OK);
        assert(result.optimal && !result.unresolved_count && result.cost == optimum && result.lower_bound == optimum);
        assert(feasible(&p, result.order) && crossings(&p, result.order) == optimum);
        assert(result.cost <= preferences.cost && preferences.cost == crossings(&p, preferences.order));
        uint32_t covered = 0;
        uint64_t trials = 0;
        for (uint32_t i = 0; i < result.component_count; ++i) {
            uint32_t c = preferences.component_order[i];
            ordering_exact_component report = result.components[c];
            assert(report.begin == covered && report.cost <= report.seed_cost && report.lower_bound == report.cost);
            assert(report.stop == (report.count == 1 ? ORDERING_EXACT_TRIVIAL : ORDERING_EXACT_SOLVED));
            for (uint32_t j = 0; j < report.count; ++j)
                assert(preferences.components.component_of[result.order[covered + j]] == c);
            if (report.cost == report.seed_cost)
                assert(!memcmp(result.order + covered, preferences.order + covered, report.count * sizeof(uint32_t)));
            covered += report.count; trials += report.append_trials;
        }
        assert(covered == p.child_count && trials == result.append_trials);
        free_ordering_preferences(&preferences); free_local_ordering_costs(&costs);
        assert(feasible(&p, result.order) && crossings(&p, result.order) == optimum);
        free_ordering_exact_result(&result);
        assert(!result.order && !result.components && !result.child_count);
    } while (next_permutation(order, p.child_count));
}

static const local_ordering_incidence dice[] = {
    {0,1,1},{0,6,1},{0,8,1},{1,2,1},{1,4,1},{1,9,1},{2,3,1},{2,5,1},{2,7,1}
};

static void check_shapes(void){
    check_oracle((local_ordering_problem){.child_count=3,.position_count=10,.incidence_count=9,.incidences=dice});
    const directed_edge hard[] = {{2,0},{2,0}};
    check_oracle((local_ordering_problem){.child_count=3,.position_count=10,.incidence_count=9,.incidences=dice,
        .precedence_count=2,.precedences=hard});
    const directed_edge outside[] = {{4,0},{2,3}};
    check_oracle((local_ordering_problem){.child_count=5,.position_count=10,.incidence_count=9,.incidences=dice,
        .precedence_count=2,.precedences=outside});
    /* A hard path through two inactive children joins the preference cycle,
     * exercising a five-child DP with sparse reachable subset prefixes. */
    const directed_edge through[] = {{0,3},{3,4},{4,1}};
    check_oracle((local_ordering_problem){.child_count=5,.position_count=10,.incidence_count=9,.incidences=dice,
        .precedence_count=3,.precedences=through});
    local_ordering_incidence weighted[9];
    for (uint32_t i = 0; i < 9; ++i) { weighted[i] = dice[i]; weighted[i].weight = 2; }
    check_oracle((local_ordering_problem){.child_count=3,.position_count=10,.incidence_count=9,.incidences=weighted});
    /* Inactive child 2 must mediate an opposing hard path, not be projected out. */
    const local_ordering_incidence opposed[] = {{0,0,2},{1,1,3}};
    const directed_edge path[] = {{1,2},{2,0}};
    check_oracle((local_ordering_problem){.child_count=3,.position_count=2,.incidence_count=2,.incidences=opposed,
        .precedence_count=2,.precedences=path});
    /* Ties, repeated weighted incidences, and an inactive child. */
    const local_ordering_incidence tied[] = {{0,0,1},{0,0,1},{0,2,2},{1,1,3}};
    check_oracle((local_ordering_problem){.child_count=3,.position_count=3,.incidence_count=4,.incidences=tied});
    check_oracle((local_ordering_problem){0});
}

static void check_limits(void){
    const uint32_t seed[] = {0,2,1}; /* Cost 14, optimum 13, pair bound 12. */
    local_ordering_problem p = {.child_count=3,.position_count=10,.incidence_count=9,.incidences=dice,.initial_order=seed};
    local_ordering_costs costs = {0}; ordering_preferences preferences = {0};
    build(&p, &costs, &preferences);
    ordering_exact_limits limits[] = {{2,96,12}, {3,95,12}, {3,96,0}, {3,96,11}, {3,96,12}};
    ordering_exact_stop stops[] = {ORDERING_EXACT_CHILD_LIMIT, ORDERING_EXACT_MEMORY_LIMIT,
        ORDERING_EXACT_WORK_LIMIT, ORDERING_EXACT_WORK_LIMIT, ORDERING_EXACT_SOLVED};
    for (unsigned i = 0; i < sizeof limits / sizeof *limits; ++i) {
        ordering_exact_result result = {0};
        assert(solve_ordering_exact(&costs, &preferences, limits[i], &result) == LOCAL_ORDERING_OK);
        ordering_exact_component report = result.components[0];
        assert(report.stop == stops[i] && result.append_trials <= limits[i].append_trials);
        assert(report.append_trials == (i < 3 ? 0 : limits[i].append_trials));
        assert(report.workspace_bytes == (i < 3 ? 0 : 96));
        assert(result.optimal == (i == 4) && result.unresolved_count == (i == 4 ? 0U : 1U));
        assert(result.cost == (i == 4 ? 13U : 14U) && result.lower_bound == (i == 4 ? 13U : 12U));
        if (i != 4) assert(!memcmp(result.order, seed, sizeof seed));
        else assert(report.prefixes == 8);
        free_ordering_exact_result(&result);
    }
    free_ordering_preferences(&preferences); free_local_ordering_costs(&costs);
    /* Two independent cyclic SCCs: the total budget must not reset per SCC,
     * and a completed improvement/proof survives interruption of the next. */
    local_ordering_incidence twice[18];
    for (uint32_t i = 0; i < 9; ++i) {
        twice[i] = dice[i]; twice[i + 9] = dice[i];
        twice[i + 9].child += 3; twice[i + 9].position += 10;
    }
    const uint32_t two_seed[] = {0,2,1,3,5,4};
    p = (local_ordering_problem){.child_count=6,.position_count=20,.incidence_count=18,.incidences=twice,.initial_order=two_seed};
    build(&p, &costs, &preferences);
    assert(preferences.nontrivial_count == 2);
    for (uint32_t trials = 12; trials <= 24; trials += 12) {
        ordering_exact_result result = {0};
        assert(solve_ordering_exact(&costs, &preferences, (ordering_exact_limits){3,96,trials}, &result) == LOCAL_ORDERING_OK);
        assert(feasible(&p, result.order) && crossings(&p, result.order) == result.cost);
        assert(result.append_trials == trials && result.peak_workspace_bytes == 96);
        assert(result.cost == (trials == 12 ? 27U : 26U) && result.lower_bound == (trials == 12 ? 25U : 26U));
        assert(result.optimal == (trials == 24));
        if (trials == 12) assert(!memcmp(result.order + 3, two_seed + 3, 3 * sizeof(uint32_t)));
        free_ordering_exact_result(&result);
    }
    free_ordering_preferences(&preferences); free_local_ordering_costs(&costs);
}

static void check_large_costs(void){
    /* A hard edge forces cost UINT64_MAX = (2^32-1)*(2^32+1). This must not
     * collide with the DP's unreachable-state marker. */
    const local_ordering_incidence maximum[] = {{0,1,UINT32_MAX},{1,0,UINT32_MAX},{1,0,2}};
    const directed_edge hard[] = {{0,1}};
    const uint32_t seed[] = {0,1};
    local_ordering_problem p = {.child_count=2,.position_count=2,.incidence_count=3,.incidences=maximum,
        .precedence_count=1,.precedences=hard,.initial_order=seed};
    local_ordering_costs costs = {0}; ordering_preferences preferences = {0}; ordering_exact_result result = {0};
    build(&p, &costs, &preferences);
    assert(costs.initial_cost == UINT64_MAX && preferences.nontrivial_count == 1);
    assert(solve_ordering_exact(&costs, &preferences, default_ordering_exact_limits(), &result) == LOCAL_ORDERING_OK);
    assert(result.optimal && result.cost == UINT64_MAX && result.lower_bound == UINT64_MAX);
    assert(!memcmp(result.order, seed, sizeof seed));
    free_ordering_exact_result(&result); free_ordering_preferences(&preferences); free_local_ordering_costs(&costs);
    /* Abstract numerical pair fixture: every reverse preference costs more
     * than half UINT64_MAX. Some feasible permutations overflow, the supplied
     * seed and optimum do not. Discard only overflowing paths, not the solve. */
    uint64_t big = UINT64_MAX / 2 + 1;
    uint64_t table[] = {0,0,big, big,0,0, 0,big,0};
    const uint32_t cycle_seed[] = {0,1,2};
    p = (local_ordering_problem){.child_count=3,.initial_order=cycle_seed};
    costs = (local_ordering_costs){.child_count=3,.cost=table,.initial_cost=big};
    assert(build_ordering_preferences(&p, &costs, default_ordering_preference_limits(), &preferences) == LOCAL_ORDERING_OK);
    assert(solve_ordering_exact(&costs, &preferences, default_ordering_exact_limits(), &result) == LOCAL_ORDERING_OK);
    assert(result.optimal && result.cost == big && result.lower_bound == big);
    assert(!memcmp(result.order, cycle_seed, sizeof cycle_seed));
    free_ordering_exact_result(&result); free_ordering_preferences(&preferences);
    /* Dimension mismatch is a true API error and must leave output empty. */
    costs.child_count = 1;
    assert(solve_ordering_exact(&costs, &preferences, default_ordering_exact_limits(), &result) == LOCAL_ORDERING_INVALID);
    assert(!result.order && !result.components);
}

static void check_mask_boundary(void){
    /* One directed preference cycle at the bit-width boundary. No graph
     * enumeration: check size/memory preflight without allocating a DP table. */
    for (uint32_t count = 31; count <= 32; ++count) {
        uint64_t table[32 * 32] = {0};
        uint32_t seed[32];
        for (uint32_t i = 0; i < count; ++i) seed[i] = i;
        for (uint32_t i = 1; i < count; ++i) table[i * count + i - 1] = 1;
        table[count - 1] = 1;
        local_ordering_costs costs = {.child_count=count,.cost=table,.initial_cost=1};
        local_ordering_problem p = {.child_count=count,.initial_order=seed};
        ordering_preferences preferences = {0}; ordering_exact_result result = {0};
        assert(build_ordering_preferences(&p, &costs, default_ordering_preference_limits(), &preferences) == LOCAL_ORDERING_OK);
        assert(preferences.components.component_count == 1);
        assert(solve_ordering_exact(&costs, &preferences,
            (ordering_exact_limits){UINT32_MAX,UINT32_MAX,UINT32_MAX}, &result) == LOCAL_ORDERING_OK);
        assert(result.components[0].stop == (count == 31 ? ORDERING_EXACT_MEMORY_LIMIT : ORDERING_EXACT_CHILD_LIMIT));
        assert(!result.peak_workspace_bytes && !result.append_trials && !result.optimal);
        assert(!memcmp(result.order, seed, count * sizeof(uint32_t)));
        free_ordering_exact_result(&result); free_ordering_preferences(&preferences);
    }
}

int main(void){
    check_shapes(); check_limits(); check_large_costs(); check_mask_boundary();
    puts("bounded exact local ordering checks passed");
    return 0;
}
