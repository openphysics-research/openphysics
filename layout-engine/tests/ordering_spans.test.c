#include "../headers/ordering_spans.h"
#include "../headers/ordering_policy.h"
#include "../headers/prepare_ordering.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    ordering_problem problem;
    ordering_constraints constraints;
    ordering_span_index index;
} fixture;

static void open_fixture(const ordering_source *source, uint32_t count,
                          const ordering_relation *relations, fixture *f){
    ordering_expansion plan = {0};
    assert(plan_ordering_expansion(source, &plan) == ORDERING_OK);
    assert(prepare_ordering(&plan, count, relations, &f->problem) == ORDERING_OK);
    free_ordering_expansion(&plan);
    assert(build_ordering_constraints(&f->problem, &f->constraints) == ORDERING_OK);
    assert(build_ordering_span_index(&f->constraints, &f->index) == ORDERING_OK);
}

static void close_fixture(fixture *f){
    free_ordering_span_index(&f->index);
    free_ordering_constraints(&f->constraints);
    free_ordering_problem(&f->problem);
}

/* Expand just the two tiny rows under comparison, then compare all original
 * edge pairs. This oracle uses neither sparse stubs nor middle event arrays. */
static uint64_t crossings(const fixture *f, const uint32_t *children){
    const ordering_problem *p = &f->problem;
    uint32_t count = p->item_count;
    uint32_t *order = count ? malloc((size_t)count * sizeof(*order)) : NULL;
    uint32_t *rank = count ? malloc((size_t)count * sizeof(*rank)) : NULL;
    uint32_t *from = count ? malloc((size_t)count * sizeof(*from)) : NULL;
    uint32_t *to = count ? malloc((size_t)count * sizeof(*to)) : NULL;
    assert(!count || (order && rank && from && to));
    ordering_span_leaf_order(&f->index, children, order, rank);
    uint64_t total = 0;
    for (uint32_t gap = 0; gap + 1 < p->row_count; ++gap) {
        uint32_t from_count = 0, to_count = 0;
        for (uint32_t i = 0; i < count; ++i) {
            uint32_t item = order[i], first = p->items[item].row;
            from[item] = first <= gap && f->index.last_row[item] >= gap ? from_count++ : UINT32_MAX;
            to[item] = first <= gap + 1 && f->index.last_row[item] >= gap + 1 ? to_count++ : UINT32_MAX;
        }
        for (uint32_t a = 0; a < p->source.dag.edge_count; ++a) {
            directed_edge ea = p->source.dag.edges[a];
            if (p->items[ea.source].row > gap || p->items[ea.target].row <= gap) continue;
            uint32_t as = p->items[ea.source].row == gap ? ea.source : f->index.edge_span[a];
            uint32_t at = p->items[ea.target].row == gap + 1 ? ea.target : f->index.edge_span[a];
            while (f->index.last_row[as] < gap) ++as;
            while (f->index.last_row[at] < gap + 1) ++at;
            for (uint32_t b = 0; b < a; ++b) {
                directed_edge eb = p->source.dag.edges[b];
                if (p->items[eb.source].row > gap || p->items[eb.target].row <= gap) continue;
                uint32_t bs = p->items[eb.source].row == gap ? eb.source : f->index.edge_span[b];
                uint32_t bt = p->items[eb.target].row == gap + 1 ? eb.target : f->index.edge_span[b];
                while (f->index.last_row[bs] < gap) ++bs;
                while (f->index.last_row[bt] < gap + 1) ++bt;
                if (as != bs && at != bt) total += (from[as] < from[bs]) != (to[at] < to[bt]);
            }
        }
    }
    free(order); free(rank); free(from); free(to);
    return total;
}

static ordering_status observe_exact(const ordering_sibling_trial *trial, void *context){
    (void)context;
    if (trial->outcome == ORDERING_TRIAL_REJECTED) assert(trial->trial_score >= trial->before);
    if (trial->outcome == ORDERING_TRIAL_ACCEPTED) assert(trial->trial_score < trial->before);
    return ORDERING_OK;
}

static local_ordering_status worsen_order(const local_ordering_problem *problem,
                                           void *context, uint32_t **order){
    (void)context;
    assert(problem->child_count == 6);
    *order = malloc(6 * sizeof(**order)); assert(*order);
    memcpy(*order, problem->initial_order, 6 * sizeof(**order));
    uint32_t first = (*order)[0]; (*order)[0] = (*order)[2]; (*order)[2] = first;
    return LOCAL_ORDERING_OK;
}

static ordering_status observe_worse(const ordering_sibling_trial *trial, void *context){
    if (trial->outcome == ORDERING_TRIAL_REJECTED) {
        /* Reversing the three sources turns one crossing into two. This must
         * report two, not the incumbent-clamped rejection value of one. */
        assert(trial->before == 1 && trial->trial_score == 2 && trial->after == 1);
        ++*(uint32_t *)context;
    }
    return ORDERING_OK;
}

static void check_rejected_diagnostic(void){
    const int64_t levels[] = {0,0,0,1,1,1};
    const uint32_t stages[] = {0,0,0,0,0,0}, goals[] = {0};
    const directed_edge edges[] = {{0,4},{1,3},{2,5}};
    ordering_source source = {.dag={6,3,edges}, .node_levels=levels,
        .stage_count=1, .goal_count=1, .node_stage=stages, .stage_goal=goals};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    ordering_span_result result = {0}; uint32_t rejected = 0;
    assert(search_ordering_spans(&f.index, (ordering_search_options){2,4096},
        worsen_order, NULL, observe_worse, &rejected, &result) == ORDERING_OK);
    assert(rejected && result.search.score == 1 && !result.search.accepted);
    free_ordering_span_result(&result); close_fixture(&f);
}

static local_ordering_status scripted_order(const local_ordering_problem *problem,
                                             void *context, uint32_t **order){
    ++*(uint32_t *)context;
    const uint32_t root[] = {0,2,1}, stage[] = {1,2,4,0,3};
    const uint32_t *chosen = problem->child_count == 3 ? root
        : problem->child_count == 5 ? stage : problem->initial_order;
    *order = malloc((size_t)problem->child_count * sizeof(**order)); assert(*order);
    memcpy(*order, chosen, (size_t)problem->child_count * sizeof(**order));
    return LOCAL_ORDERING_OK;
}

static void check_rejection_invalidation(void){
    /* Five sources in A connect to two targets in B and one in C. Swapping
     * B/C ties at five crossings and is rejected twice. Then A's internal
     * permutation reduces the score to three. The same B/C swap now gives
     * one crossing: the earlier rejection must no longer be reused. */
    const int64_t levels[] = {0,0,0,0,0,1,1,1};
    const uint32_t stages[] = {0,0,0,0,0,1,1,2}, goals[] = {0,1,2};
    const directed_edge edges[] = {{0,6},{1,5},{2,7},{3,6},{4,5}};
    ordering_source source = {.dag={8,5,edges}, .node_levels=levels,
        .stage_count=3, .goal_count=3, .node_stage=stages, .stage_goal=goals};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    ordering_span_result cached = {0}, exact = {0}; uint32_t calls = 0, exact_calls = 0;
    assert(search_ordering_spans(&f.index, (ordering_search_options){3,4096},
        scripted_order, &calls, NULL, NULL, &cached) == ORDERING_OK);
    assert(search_ordering_spans(&f.index, (ordering_search_options){3,4096},
        scripted_order, &exact_calls, observe_exact, NULL, &exact) == ORDERING_OK);
    assert(cached.search.initial_score == 5 && cached.search.score == 1);
    assert(crossings(&f, cached.children) == 1 && cached.search.accepted == 2);
    assert(calls == exact_calls && cached.search.score == exact.search.score &&
        cached.search.stop == exact.search.stop && cached.search.sweeps == exact.search.sweeps &&
        cached.search.candidates == exact.search.candidates &&
        cached.search.feasible == exact.search.feasible && cached.search.accepted == exact.search.accepted);
    assert(!memcmp(cached.children, exact.children,
        (size_t)f.constraints.vertex_count * sizeof(*cached.children)));
    free_ordering_span_result(&cached); free_ordering_span_result(&exact); close_fixture(&f);
}

static ordering_span_result run(fixture *f, ordering_search_options options){
    ordering_policy_options policy = default_ordering_policy_options();
    ordering_span_result result = {0};
    assert(search_ordering_spans(&f->index, options, propose_ordering_forster, &policy,
                                 NULL, NULL, &result) == ORDERING_OK);
    assert(result.search.score <= result.search.initial_score);
    assert(result.search.score == crossings(f, result.children));
    assert(result.search.candidates <= options.candidate_limit && result.search.sweeps <= options.sweep_limit);
    assert(result.search.accepted <= result.search.feasible && result.search.feasible <= result.search.candidates);
    assert(check_ordering_feasibility(&f->constraints, &result.search.state) == ORDERING_OK);
    horizontal_order_result projected = {0};
    assert(project_horizontal_order(&result.search.state, &projected) == ORDERING_OK);
    assert(projected.node_count == f->problem.source.dag.vertex_count);
    free_horizontal_order(&projected);
    /* An observer requests exact rejected scores; the unobserved search can
     * stop scoring at its incumbent. Both must make the same decisions. */
    ordering_span_result exact = {0};
    assert(search_ordering_spans(&f->index, options, propose_ordering_forster, &policy,
                                 observe_exact, NULL, &exact) == ORDERING_OK);
    assert(result.search.initial_score == exact.search.initial_score &&
           result.search.score == exact.search.score && result.search.stop == exact.search.stop);
    assert(result.search.sweeps == exact.search.sweeps &&
           result.search.candidates == exact.search.candidates &&
           result.search.feasible == exact.search.feasible &&
           result.search.accepted == exact.search.accepted);
    assert(!f->constraints.vertex_count || !memcmp(result.children, exact.children,
        (size_t)f->constraints.vertex_count * sizeof(*result.children)));
    free_ordering_span_result(&exact);
    return result;
}

static void check_empty(void){
    const uint32_t stage_goals[] = {1,0,1};
    ordering_source source = {.stage_count=3, .goal_count=3, .stage_goal=stage_goals};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    assert(f.index.parent_count == 7 && f.index.child_offsets[7] == 6);
    ordering_span_leaf_order(&f.index, f.index.children, NULL, NULL);
    ordering_span_result result = run(&f, (ordering_search_options){8,4096});
    assert(result.search.stop == ORDERING_SEARCH_ZERO_SCORE && !result.search.sweeps);
    assert(!result.search.state.items && result.search.state.goals[2] == 2);
    assert(result.search.state.stages[0] == 1 && result.search.state.stages[1] == 0);
    free_ordering_span_result(&result); close_fixture(&f);
}

static void check_linear_storage(void){
    int64_t levels[80]; uint32_t stages[80] = {0};
    const uint32_t goals[] = {0};
    const directed_edge edges[] = {{0,79},{0,78},{1,77}};
    for (uint32_t i = 0; i < 80; ++i) levels[i] = (int64_t)i * 1000;
    ordering_source source = {.dag={80,3,edges}, .node_levels=levels,
        .stage_count=1, .goal_count=1, .node_stage=stages, .stage_goal=goals};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    assert(f.problem.item_count == 89 && f.problem.connection_count == 12);
    assert(f.index.stub_count == 12 && f.index.enter_offsets[80] == 3 && f.index.leave_offsets[80] == 3);
    assert(f.index.last_row[81] == 77 && f.index.last_row[84] == 76 && f.index.last_row[87] == 75);
    assert(f.index.child_offsets[3] == 91);
    ordering_span_result result = run(&f, (ordering_search_options){0,0});
    assert(!result.search.sweeps && !result.search.candidates);
    free_ordering_span_result(&result); close_fixture(&f);

}

static void check_search(int clean){
    const int64_t levels[] = {0,0,1,1,2,2};
    const uint32_t stages[] = {0,0,0,0,0,0}, goals[] = {0};
    const directed_edge edges[] = {{0,5},{1,4}};
    const ordering_history history[] = {{0,1,0},{1,1,0},{0,0,1},{0,0,1},{0,1,0},{1,1,0}};
    ordering_source source = {.dag={6,2,edges}, .node_levels=levels,
        .stage_count=1, .goal_count=1, .node_stage=stages, .stage_goal=goals, .nodes=clean ? history : NULL};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    ordering_span_result zero = run(&f, (ordering_search_options){0,4096});
    assert(zero.search.initial_score == 1 && zero.search.score == 1 && !zero.search.candidates);
    assert(zero.search.stop == ORDERING_SEARCH_SWEEP_LIMIT);
    ordering_span_result result = run(&f, (ordering_search_options){8,4096});
    if (clean) {
        assert(result.search.score == 1 && !result.search.accepted);
        assert(result.search.state.items[f.problem.row_offsets[0]] == 0);
        assert(result.search.state.items[f.problem.row_offsets[2]] == 4);
        assert(result.search.stop == ORDERING_SEARCH_NO_IMPROVEMENT);
    } else {
        assert(result.search.score == 0 && result.search.accepted > 0);
        assert(result.search.state.items[f.problem.row_offsets[2]] == 5);
        assert(result.search.stop == ORDERING_SEARCH_ZERO_SCORE);
    }
    ordering_span_result limited = run(&f, (ordering_search_options){8,1});
    assert(limited.search.candidates <= 1);
    free_ordering_span_result(&limited); free_ordering_span_result(&result);
    free_ordering_span_result(&zero); close_fixture(&f);
}

typedef struct { uint32_t nodes, middle_calls, observations; int limit, fail; } proposal_context;

static local_ordering_status inspect_seed(const local_ordering_problem *problem, void *pointer,
                                           uint32_t **order){
    proposal_context *context = pointer;
    if (context->fail) return LOCAL_ORDERING_NO_MEMORY;
    if (context->limit) return LOCAL_ORDERING_LIMIT;
    if (problem->position_count == 3 && problem->incidence_count == 2 &&
        problem->incidences[0].child >= context->nodes && problem->incidences[1].child >= context->nodes) {
        assert(problem->incidences[0].position == 1 && problem->incidences[1].position == 2);
        assert(problem->incidences[0].weight == 1 && problem->incidences[1].weight == 1);
        ++context->middle_calls;
    }
    *order = malloc((size_t)problem->child_count * sizeof(**order)); assert(*order);
    memcpy(*order, problem->initial_order, (size_t)problem->child_count * sizeof(**order));
    return LOCAL_ORDERING_OK;
}

static ordering_status inspect_trial(const ordering_sibling_trial *trial, void *pointer){
    proposal_context *context = pointer;
    assert(trial->before == 1 && trial->after == 1);
    ++context->observations;
    return ORDERING_OK;
}

static void check_incidences_and_limits(void){
    const int64_t levels[] = {0,0,1,2,3,4,4};
    const uint32_t stages[] = {0,0,0,0,0,0,0}, goals[] = {0};
    const directed_edge edges[] = {{0,6},{1,5}};
    ordering_source source = {.dag={7,2,edges}, .node_levels=levels,
        .stage_count=1, .goal_count=1, .node_stage=stages, .stage_goal=goals};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    for (int mode = 0; mode < 3; ++mode) {
        proposal_context context = {.nodes=7, .limit=mode == 1, .fail=mode == 2};
        ordering_span_result result = {0};
        ordering_status status = search_ordering_spans(&f.index, (ordering_search_options){8,4096},
            inspect_seed, &context, inspect_trial, &context, &result);
        if (mode == 2) {
            assert(status == ORDERING_NO_MEMORY && !result.children && !result.search.state.problem);
        } else {
            assert(status == ORDERING_OK && result.search.score == 1);
            assert(!result.search.candidates && result.search.sweeps == 2);
            assert(context.observations > 0);
            if (!mode) assert(context.middle_calls >= 4);
        }
        free_ordering_span_result(&result);
    }
    close_fixture(&f);
}

static ordering_status fail_after_accept(const ordering_sibling_trial *trial, void *pointer){
    uint32_t *accepted = pointer;
    if (trial->outcome == ORDERING_TRIAL_ACCEPTED) {
        ++*accepted; return ORDERING_NO_MEMORY;
    }
    return ORDERING_OK;
}

static void check_observer_atomicity(void){
    const int64_t levels[] = {0,0,1,1,2,2};
    const uint32_t stages[] = {0,0,0,0,0,0}, goals[] = {0};
    const directed_edge edges[] = {{0,5},{1,4}};
    ordering_source source = {.dag={6,2,edges}, .node_levels=levels,
        .stage_count=1, .goal_count=1, .node_stage=stages, .stage_goal=goals};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    uint32_t before[10]; memcpy(before, f.index.children, sizeof(before));
    ordering_policy_options policy = default_ordering_policy_options();
    uint32_t accepted = 0; ordering_span_result failed = {0};
    assert(search_ordering_spans(&f.index, (ordering_search_options){8,4096},
        propose_ordering_forster, &policy, fail_after_accept, &accepted, &failed) == ORDERING_NO_MEMORY);
    assert(accepted == 1 && !failed.children && !failed.search.state.problem);
    assert(!memcmp(before, f.index.children, sizeof(before)));
    ordering_span_result complete = run(&f, (ordering_search_options){8,4096});
    assert(complete.search.score == 0);
    free_ordering_span_result(&complete); close_fixture(&f);
}

static void check_hierarchy(void){
    const int64_t levels[] = {0,0,0,0,1,1,2,2,2};
    const uint32_t stages[] = {0,0,1,2,0,2,0,1,2}, goals[] = {0,0,1,1};
    const directed_edge edges[] = {{0,6},{0,7},{0,8},{2,8}};
    const ordering_history goal_history[] = {{1,1,0},{0,1,0},{2,1,0}};
    const ordering_relation relations[] = {{ORDERING_STAGES,0,1,0},{ORDERING_ROW,0,1,0}};
    ordering_source source = {.dag={9,4,edges}, .node_levels=levels,
        .stage_count=4, .goal_count=3, .node_stage=stages, .stage_goal=goals, .goals=goal_history};
    fixture f = {0}; open_fixture(&source, 2, relations, &f);
    assert(f.problem.items[9].parent.kind == ORDERING_STAGE);
    assert(f.problem.items[10].parent.kind == ORDERING_GOAL);
    assert(f.problem.items[11].parent.kind == ORDERING_ROOT);
    ordering_span_result result = run(&f, (ordering_search_options){8,4096});
    assert(result.search.state.goals[0] == 1 && result.search.state.goals[1] == 0 && result.search.state.goals[2] == 2);
    assert(result.search.state.stages[0] == 1 && result.search.state.stages[1] == 0);
    horizontal_order_result authored = {0};
    assert(project_horizontal_order(&result.search.state, &authored) == ORDERING_OK);
    for (uint32_t r = 0; r < authored.row_count; ++r) {
        uint32_t last_goal = 1, last_stage = UINT32_MAX;
        for (uint32_t i = authored.row_offsets[r]; i < authored.row_offsets[r + 1]; ++i) {
            uint32_t node = authored.nodes[i], stage = stages[node], goal = goals[stage];
            assert(goal <= last_goal); last_goal = goal;
            if (goal == 0 && last_stage == 0) assert(stage == 0);
            last_stage = stage;
        }
    }
    free_horizontal_order(&authored); free_ordering_span_result(&result); close_fixture(&f);
}

static void check_infeasible_initial(void){
    const int64_t levels[] = {0,1};
    const uint32_t stages[] = {0,1}, goals[] = {0,1};
    const directed_edge edges[] = {{0,1}};
    const ordering_relation relations[] = {{ORDERING_GOALS,0,0,1},{ORDERING_GOALS,0,1,0}};
    ordering_source source = {.dag={2,1,edges}, .node_levels=levels,
        .stage_count=2, .goal_count=2, .node_stage=stages, .stage_goal=goals};
    fixture f = {0}; open_fixture(&source, 2, relations, &f);
    ordering_policy_options policy = default_ordering_policy_options();
    ordering_span_result result = {0};
    assert(search_ordering_spans(&f.index, (ordering_search_options){0,0},
        propose_ordering_forster, &policy, NULL, NULL, &result) == ORDERING_INFEASIBLE);
    assert(!result.children && !result.search.state.problem);
    free_ordering_span_result(&result); close_fixture(&f);
}

int main(void){
    check_empty(); check_linear_storage(); check_search(0); check_search(1);
    check_rejected_diagnostic();
    check_rejection_invalidation();
    check_incidences_and_limits(); check_observer_atomicity(); check_hierarchy();
    check_infeasible_initial();
    puts("ordering_spans.test: ok");
    return 0;
}
