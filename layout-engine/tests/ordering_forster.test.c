#include "../headers/ordering_forster.h"
#include "../headers/ordering_exact.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int feasible(const local_ordering_problem *p, const uint32_t *order){
    uint32_t positions[5]; unsigned char seen[5] = {0};
    for (uint32_t i = 0; i < p->child_count; ++i) {
        if (order[i] >= p->child_count || seen[order[i]]++) return 0;
        positions[order[i]] = i;
    }
    for (uint32_t i = 0; i < p->precedence_count; ++i)
        if (positions[p->precedences[i].source] >= positions[p->precedences[i].target]) return 0;
    return 1;
}

static uint64_t crossings(const local_ordering_problem *p, const uint32_t *order){
    uint32_t positions[5]; uint64_t score = 0;
    for (uint32_t i = 0; i < p->child_count; ++i) positions[order[i]] = i;
    for (uint32_t i = 0; i < p->incidence_count; ++i) for (uint32_t j = i + 1; j < p->incidence_count; ++j) {
        local_ordering_incidence a = p->incidences[i], b = p->incidences[j];
        if (a.child != b.child && a.position != b.position &&
            ((positions[a.child] < positions[b.child]) != (a.position < b.position)))
            score += (uint64_t)a.weight * b.weight;
    }
    return score;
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

/* Only supplied tiny fixtures. Compare every feasible seed with an independent
 * incidence/permutation optimum and with the exact solver; the heuristic is
 * allowed to be worse than either the optimum or its starting seed. */
static void check_oracle(local_ordering_problem p){
    uint32_t seed[5] = {0,1,2,3,4}; uint64_t optimum = UINT64_MAX;
    do {
        if (feasible(&p, seed)) {
            uint64_t score = crossings(&p, seed);
            if (score < optimum) optimum = score;
        }
    } while (next_permutation(seed, p.child_count));
    for (uint32_t i = 0; i < p.child_count; ++i) seed[i] = i;
    do {
        if (!feasible(&p, seed)) continue;
        p.initial_order = seed;
        uint32_t unchanged[5]; memcpy(unchanged, seed, sizeof seed);
        ordering_forster_result result = {0}, repeat = {0};
        assert(order_local_forster(&p, default_ordering_forster_visit_limit(), &result) == LOCAL_ORDERING_OK);
        assert(result.stop == ORDERING_FORSTER_COMPLETE && feasible(&p, result.order));
        assert(!memcmp(seed, unchanged, sizeof seed));
        assert(result.merges < p.child_count || !p.child_count);
        assert(order_local_forster(&p, default_ordering_forster_visit_limit(), &repeat) == LOCAL_ORDERING_OK);
        if (p.child_count) assert(!memcmp(result.order, repeat.order, p.child_count * sizeof(uint32_t)));
        assert(result.merges == repeat.merges && result.constraint_visits == repeat.constraint_visits);
        free_ordering_forster_result(&repeat);
        ordering_preference_limits limits = default_ordering_preference_limits();
        local_ordering_costs costs = {0}; ordering_preferences preferences = {0}; ordering_exact_result exact = {0};
        assert(build_local_ordering_costs(&p, limits, &costs) == LOCAL_ORDERING_OK);
        assert(build_ordering_preferences(&p, &costs, limits, &preferences) == LOCAL_ORDERING_OK);
        assert(solve_ordering_exact(&costs, &preferences, default_ordering_exact_limits(), &exact) == LOCAL_ORDERING_OK);
        uint64_t score = 0;
        assert(score_local_ordering_costs(&costs, result.order, &score) == LOCAL_ORDERING_OK);
        assert(score == crossings(&p, result.order) && score >= optimum && exact.optimal && exact.cost == optimum);
        free_ordering_exact_result(&exact); free_ordering_preferences(&preferences); free_local_ordering_costs(&costs);
        assert(feasible(&p, result.order));
        free_ordering_forster_result(&result);
        assert(!result.order && !result.child_count);
    } while (next_permutation(seed, p.child_count));
}

static void check_expected(local_ordering_problem p, const uint32_t *expected, uint32_t merges){
    ordering_forster_result result = {0};
    assert(order_local_forster(&p, default_ordering_forster_visit_limit(), &result) == LOCAL_ORDERING_OK);
    assert(result.stop == ORDERING_FORSTER_COMPLETE && result.merges == merges && feasible(&p, result.order));
    assert(!memcmp(result.order, expected, p.child_count * sizeof(uint32_t)));
    free_ordering_forster_result(&result);
    check_oracle(p);
}

static void check_grouping(void){
    const uint32_t seed[] = {0,1,2,3};
    /* A weight-3 target pulls the merged group to 2.25, left of child 2 at 3.
     * Averaging child centers without incidence mass would put it at 4.5. */
    const local_ordering_incidence weighted[] = {{0,9,1},{1,0,3},{2,3,1}};
    const directed_edge hard[] = {{0,1},{0,1}};
    check_expected((local_ordering_problem){.child_count=3,.position_count=10,.incidence_count=3,.incidences=weighted,
        .precedence_count=2,.precedences=hard,.initial_order=seed}, seed, 1);
    /* Shortcut first in input: contracting it before either path edge would
     * create a hard cycle. Test both earliest-target and latest-source rules. */
    const directed_edge triangle[] = {{0,2},{0,1},{1,2}};
    const local_ordering_incidence earliest[] = {{0,2,1},{1,1,1},{2,0,1}};
    const local_ordering_incidence latest[] = {{0,2,1},{1,3,1},{2,1,1}};
    local_ordering_problem p = {.child_count=3,.position_count=4,.incidence_count=3,.incidences=earliest,
        .precedence_count=3,.precedences=triangle,.initial_order=seed};
    check_expected(p, seed, 2); p.incidences = latest; check_expected(p, seed, 2);
    ordering_forster_result interrupted = {0};
    p.incidences = earliest;
    assert(order_local_forster(&p, 8, &interrupted) == LOCAL_ORDERING_OK);
    assert(interrupted.stop == ORDERING_FORSTER_WORK_LIMIT && interrupted.merges == 1 && interrupted.constraint_visits == 8);
    assert(!memcmp(interrupted.order, seed, 3 * sizeof(uint32_t)));
    free_ordering_forster_result(&interrupted);
    /* Inactive mediator contributes no fake mass. The constrained triple has
     * mean 9, so independent child 3 at 8 comes first. */
    const local_ordering_incidence inactive[] = {{0,18,1},{1,0,1},{3,8,1}};
    const directed_edge path[] = {{0,2},{2,1}};
    const uint32_t path_seed[] = {0,2,1,3}, expected[] = {3,0,2,1};
    check_expected((local_ordering_problem){.child_count=4,.position_count=19,.incidence_count=3,.incidences=inactive,
        .precedence_count=2,.precedences=path,.initial_order=path_seed}, expected, 2);
    /* Zero-mass groups can merge even when another child has incidences. */
    const local_ordering_incidence shared[] = {{2,0,1}};
    check_expected((local_ordering_problem){.child_count=3,.position_count=1,.incidence_count=1,.incidences=shared,
        .precedence_count=1,.precedences=hard,.initial_order=seed}, seed, 1);
    const uint32_t tied_seed[] = {1,0};
    const local_ordering_incidence tied[] = {{0,0,1},{0,4,1},{1,2,1}};
    check_expected((local_ordering_problem){.child_count=2,.position_count=5,.incidence_count=3,.incidences=tied,
        .initial_order=tied_seed}, tied_seed, 0);
    check_oracle((local_ordering_problem){.child_count=4,.precedence_count=3,.precedences=triangle});
    check_oracle((local_ordering_problem){0});
    const local_ordering_incidence cycle[] = {{0,1,1},{0,6,1},{0,8,1},
        {1,2,1},{1,4,1},{1,9,1},{2,3,1},{2,5,1},{2,7,1}};
    check_oracle((local_ordering_problem){.child_count=3,.position_count=10,.incidence_count=9,.incidences=cycle});
}

static void check_quality_and_limits(void){
    const uint32_t seed[] = {0,1};
    const local_ordering_incidence outlier[] = {{0,0,2},{0,10,1},{1,3,3}};
    local_ordering_problem p = {.child_count=2,.position_count=11,.incidence_count=3,.incidences=outlier,.initial_order=seed};
    ordering_forster_result result = {0};
    assert(order_local_forster(&p, 0, &result) == LOCAL_ORDERING_OK);
    assert(result.stop == ORDERING_FORSTER_COMPLETE && !result.constraint_visits);
    assert(crossings(&p, seed) == 3 && crossings(&p, result.order) == 6);
    free_ordering_forster_result(&result); check_oracle(p);
    const local_ordering_incidence reversed[] = {{0,2,1},{1,0,1}};
    const directed_edge hard[] = {{0,1}};
    p = (local_ordering_problem){.child_count=2,.position_count=3,.incidence_count=2,.incidences=reversed,
        .precedence_count=1,.precedences=hard,.initial_order=seed};
    for (uint32_t limit = 0; limit <= 3; ++limit) {
        assert(order_local_forster(&p, limit, &result) == LOCAL_ORDERING_OK);
        assert(result.stop == (limit == 3 ? ORDERING_FORSTER_COMPLETE : ORDERING_FORSTER_WORK_LIMIT));
        assert(result.constraint_visits == limit && result.merges == (limit == 3 ? 1U : 0U));
        assert(!memcmp(result.order, seed, sizeof seed)); free_ordering_forster_result(&result);
    }
    const local_ordering_incidence ascending[] = {{0,0,1},{1,2,1}};
    p.incidences = ascending;
    assert(order_local_forster(&p, 2, &result) == LOCAL_ORDERING_OK);
    assert(result.stop == ORDERING_FORSTER_COMPLETE && !result.merges && result.constraint_visits == 2);
    free_ordering_forster_result(&result);
    /* Wide weighted-position sums need more than uint64, but finite heuristic
     * keys still respect hard orders; no pair-cost construction is needed. */
    const local_ordering_incidence wide[] = {{0,UINT32_MAX-1,UINT32_MAX},{0,UINT32_MAX-1,UINT32_MAX},{1,0,UINT32_MAX}};
    p.position_count = UINT32_MAX; p.incidence_count = 3; p.incidences = wide;
    assert(order_local_forster(&p, 3, &result) == LOCAL_ORDERING_OK);
    assert(result.stop == ORDERING_FORSTER_COMPLETE && result.merges == 1 && !memcmp(result.order, seed, sizeof seed));
    free_ordering_forster_result(&result);
    uint64_t table[] = {0,UINT64_MAX,0,0};
    local_ordering_costs costs = {.child_count=2,.cost=table}; uint64_t score = 0;
    assert(score_local_ordering_costs(&costs, seed, &score) == LOCAL_ORDERING_OK && score == UINT64_MAX);
    uint64_t overflow[] = {0,UINT64_MAX,1, 0,0,0, 0,0,0}; const uint32_t three[] = {0,1,2};
    costs = (local_ordering_costs){.child_count=3,.cost=overflow}; score = 17;
    assert(score_local_ordering_costs(&costs, three, &score) == LOCAL_ORDERING_RANGE && score == 17);
}

static void check_large_without_matrix(void){
    /* Known reversed matching: large enough to exceed the default dense-table
     * cap, with the unique crossing-free incidence order available by sorting.
     * No graph/permutation enumeration or quadratic oracle on this fixture. */
    const uint32_t count = 2048;
    uint32_t *seed = malloc(count * sizeof(*seed));
    local_ordering_incidence *incidences = malloc(count * sizeof(*incidences));
    assert(seed && incidences);
    for (uint32_t i = 0; i < count; ++i) { seed[i] = i; incidences[i] = (local_ordering_incidence){i,count-1-i,1}; }
    local_ordering_problem p = {.child_count=count,.position_count=count,.incidence_count=count,.incidences=incidences,.initial_order=seed};
    local_ordering_costs costs = {0}; ordering_forster_result result = {0};
    assert(build_local_ordering_costs(&p, default_ordering_preference_limits(), &costs) == LOCAL_ORDERING_LIMIT);
    assert(!costs.cost && order_local_forster(&p, 0, &result) == LOCAL_ORDERING_OK);
    free(seed); free(incidences);
    assert(result.stop == ORDERING_FORSTER_COMPLETE && !result.constraint_visits && !result.merges);
    for (uint32_t i = 0; i < count; ++i) assert(result.order[i] == count - 1 - i);
    free_ordering_forster_result(&result);
}

static void check_sparse_without_precedences(void){
    /* Active ties straddle an inactive key; zero-weight incidences retain the
     * scaled seed key. Child IDs deliberately differ from seed ranks. */
    const uint32_t seed[] = {3,1,0,2}, expected[] = {1,3,0,2};
    const local_ordering_incidence mixed[] = {{3,2,1},{1,1,0},{0,0,0},{2,1,1},{2,3,1}};
    local_ordering_problem p = {.child_count=4,.position_count=4,.incidence_count=5,.incidences=mixed,.initial_order=seed};
    check_expected(p, expected, 0);
    const local_ordering_incidence one_position[] = {{3,0,1},{2,0,1},{0,0,0}};
    p.position_count = 1; p.incidence_count = 3; p.incidences = one_position;
    check_expected(p, seed, 0);
    p.incidence_count = 0; p.incidences = NULL;
    check_expected(p, seed, 0);

    /* Sparse activity among thousands of helpers: the known full order has an
     * active child on each side of the inactive child at the tied center key.
     * This checks a linear oracle, without a dense matrix or enumeration. */
    const uint32_t count = 8192, center = count / 2;
    uint32_t *large_seed = malloc(count * sizeof(*large_seed));
    assert(large_seed);
    for (uint32_t i = 0; i < count; ++i) large_seed[i] = i;
    const local_ordering_incidence sparse[] = {{0,center,1},{center-1,0,2},{3,7,0},
        {count-1,center-1,UINT32_MAX},{count-1,center+1,UINT32_MAX}};
    p = (local_ordering_problem){.child_count=count,.position_count=count,.incidence_count=5,
        .incidences=sparse,.initial_order=large_seed};
    ordering_forster_result result = {0};
    assert(order_local_forster(&p, 0, &result) == LOCAL_ORDERING_OK);
    assert(result.stop == ORDERING_FORSTER_COMPLETE && !result.constraint_visits && !result.merges);
    assert(result.order[0] == center - 1);
    for (uint32_t i = 1; i < center - 1; ++i) assert(result.order[i] == i);
    assert(result.order[center-1] == 0 && result.order[center] == center && result.order[center+1] == count-1);
    for (uint32_t i = center + 2; i < count; ++i) assert(result.order[i] == i - 1);
    free(large_seed); free_ordering_forster_result(&result);
}

static void check_sparse_with_precedences(void){
    /* At seed_scale zero, a zero-weight group merges across an intervening
     * singleton. All barycenters tie, so group seeds determine the full order. */
    const uint32_t seed[] = {4,0,1,2,3}, tied_order[] = {4,1,0,2,3};
    const local_ordering_incidence tied[] = {{2,0,1}};
    const directed_edge zero_group[] = {{4,1}};
    local_ordering_problem p = {.child_count=5,.position_count=1,.incidence_count=1,.incidences=tied,
        .precedence_count=1,.precedences=zero_group,.initial_order=seed};
    check_expected(p, tied_order, 1);
    ordering_forster_result result = {0};
    assert(order_local_forster(&p, 2, &result) == LOCAL_ORDERING_OK);
    assert(result.stop == ORDERING_FORSTER_WORK_LIMIT && !result.merges && result.constraint_visits == 2);
    assert(!memcmp(result.order, seed, sizeof seed));
    free_ordering_forster_result(&result);
    assert(order_local_forster(&p, 3, &result) == LOCAL_ORDERING_OK);
    assert(result.stop == ORDERING_FORSTER_COMPLETE && result.merges == 1 && result.constraint_visits == 3);
    assert(!memcmp(result.order, tied_order, sizeof tied_order));
    free_ordering_forster_result(&result);

    /* A positive-weight merged group belongs after two zero-weight singleton
     * keys, while an independent positive-weight child belongs before them. */
    const uint32_t ordered_seed[] = {0,1,2,3,4}, mixed_order[] = {4,1,3,0,2};
    const local_ordering_incidence mixed[] = {{0,4,1},{4,0,1}};
    const directed_edge positive_group[] = {{0,2}};
    p = (local_ordering_problem){.child_count=5,.position_count=5,.incidence_count=2,.incidences=mixed,
        .precedence_count=1,.precedences=positive_group,.initial_order=ordered_seed};
    check_expected(p, mixed_order, 1);
}

int main(void){
    check_grouping(); check_quality_and_limits(); check_large_without_matrix();
    check_sparse_without_precedences(); check_sparse_with_precedences();
    puts("constrained Forster ordering checks passed");
    return 0;
}
