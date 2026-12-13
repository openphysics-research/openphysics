#include "../headers/layout_history.h"
#include "../headers/ordering_retained.h"
#include "../headers/ordering_policy.h"
#include "../headers/ordering_spans.h"
#include "../headers/prepare_ordering.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>

static graph_data graph(uint32_t n, const uint32_t *ns, uint32_t s, const uint32_t *sg,
                        uint32_t g, uint32_t e, const directed_edge *edges) {
    graph_data r = {.nodeArrLen = n, .stageArrLen = s, .goalArrLen = g, .edgeArrLen = e};
    r.nodeArr = n ? calloc(n, sizeof *r.nodeArr) : NULL;
    r.stageArr = s ? calloc(s, sizeof *r.stageArr) : NULL;
    r.edgeArr = e ? calloc(e, sizeof *r.edgeArr) : NULL;
    assert((!n || r.nodeArr) && (!s || r.stageArr) && (!e || r.edgeArr));
    for (uint32_t i = 0; i < n; ++i) r.nodeArr[i].parent_stage = ns[i];
    for (uint32_t i = 0; i < s; ++i) r.stageArr[i].parent_goal = sg[i];
    for (uint32_t i = 0; i < e; ++i)
        r.edgeArr[i] = (OPedge){.bottom = edges[i].source, .top = edges[i].target};
    return r;
}

static void free_graph(graph_data *g) {
    free(g->nodeArr);
    free(g->stageArr);
    free(g->edgeArr);
}

static layout_changes changes(const graph_data *a, const graph_data *b,
                              uint32_t *nm, uint32_t *sm, uint32_t *gm) {
    index_remap nodes = {.old_len = a->nodeArrLen, .next_len = b->nodeArrLen,
                        .old_to_working = nm};
    index_remap stages = {.old_len = a->stageArrLen, .next_len = b->stageArrLen,
                         .old_to_working = sm};
    index_remap goals = {.old_len = a->goalArrLen, .next_len = b->goalArrLen,
                        .old_to_working = gm};
    layout_changes c = {0};
    assert(!build_layout_changes(a, b, &nodes, &stages, &goals, &c));
    return c;
}

static ordering_source source(directed_graph_view dag, const uint32_t *node_stage,
                              uint32_t stages, const uint32_t *stage_goal, uint32_t goals,
                              const int64_t *levels, const layout_order_history *h) {
    return (ordering_source){.dag = dag, .node_levels = levels, .stage_count = stages,
        .goal_count = goals, .node_stage = node_stage, .stage_goal = stage_goal,
        .nodes = h->nodes, .stages = h->stages, .goals = h->goals,
        .node_history_chains = h->node_chains};
}

static void open_problem(const ordering_source *s, uint32_t count,
                         const ordering_relation *relations, ordering_problem *p,
                         ordering_constraints *c) {
    ordering_expansion expansion = {0};
    assert(plan_ordering_expansion(s, &expansion) ==
           ORDERING_OK);
    assert(prepare_ordering(&expansion, count, relations, p) == ORDERING_OK);
    free_ordering_expansion(&expansion);
    assert(build_ordering_constraints(p, c) == ORDERING_OK);
}

static void ids(const uint32_t *actual, const uint32_t *expected, uint32_t count) {
    for (uint32_t i = 0; i < count; ++i) assert(actual[i] == expected[i]);
}

static void merged_chains(void) {
    uint32_t ns[] = {0, 0, 0, 0, 0}, sg[] = {0}, identity[] = {0, 1, 2, 3};
    uint32_t goals[] = {0}, stage_offsets[] = {0, 1}, stages[] = {0};
    int64_t old_levels[] = {0, 8}, levels[] = {9, 9, 9, 9, 9};
    uint32_t row_offsets[] = {0, 2, 4}, nodes[] = {1, 0, 3, 2};
    horizontal_order_result old = {.goal_count = 1, .stage_count = 1, .row_count = 2,
        .node_count = 4, .goals = goals, .stage_offsets = stage_offsets, .stages = stages,
        .row_levels = old_levels, .row_offsets = row_offsets, .nodes = nodes};
    graph_data a = graph(4, ns, 1, sg, 1, 0, NULL);
    layout_changes edit = changes(&a, &a, identity, identity, identity);
    layout_order_history h = {0};
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    for (uint32_t i = 0; i < 4; ++i) assert(h.nodes[i].present && !h.nodes[i].dirty);
    assert(h.node_chains[0] == h.node_chains[1] &&
           h.node_chains[2] == h.node_chains[3] && h.node_chains[0] != h.node_chains[2]);
    ordering_source s = source((directed_graph_view){4, 0, NULL}, ns, 1, sg, 1, levels, &h);
    horizontal_order_result retained = {0};
    int fixed = 1;
    assert(retain_horizontal_order(&s, &retained, &fixed) == ORDERING_OK && !fixed);
    assert(!retained.nodes && !retained.stage_offsets);
    ordering_problem p = {0};
    ordering_constraints c = {0};
    open_problem(&s, 0, NULL, &p, &c);
    assert(c.relation_count == 2);
    ordering_state state = {0};
    assert(initial_ordering_state(&c, &state) == ORDERING_OK);
    ids(state.items, (uint32_t[]){1, 0, 3, 2}, 4);
    free_ordering_state(&state);
    /* Independent rows share ordinal 0/1, but impose no order on one another. */
    assert(build_ordering_state(&p, goals, stages, (uint32_t[]){3, 1, 2, 0}, &state) ==
           ORDERING_OK);
    assert(check_ordering_feasibility(&c, &state) == ORDERING_OK);
    free_ordering_state(&state);
    assert(build_ordering_state(&p, goals, stages, (uint32_t[]){0, 1, 3, 2}, &state) ==
           ORDERING_OK);
    assert(check_ordering_feasibility(&c, &state) == ORDERING_INFEASIBLE);
    free_ordering_state(&state);
    free_ordering_constraints(&c);
    free_ordering_problem(&p);
    /* Explicit dirt releases just that member's old comparisons. */
    h.nodes[1].dirty = 1;
    open_problem(&s, 0, NULL, &p, &c);
    assert(c.relation_count == 1);
    assert(build_ordering_state(&p, goals, stages, (uint32_t[]){0, 1, 3, 2}, &state) ==
           ORDERING_OK);
    assert(check_ordering_feasibility(&c, &state) == ORDERING_OK);
    free_ordering_state(&state);
    free_ordering_constraints(&c);
    free_ordering_problem(&p);
    free_layout_order_history(&h);
    free_layout_changes(&edit);

    graph_data b = graph(5, ns, 1, sg, 1, 0, NULL);
    edit = changes(&a, &b, identity, identity, identity);
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    assert(!h.nodes[4].present && h.nodes[4].dirty);
    s = source((directed_graph_view){5, 0, NULL}, ns, 1, sg, 1, levels, &h);
    open_problem(&s, 0, NULL, &p, &c);
    assert(c.relation_count == 2);
    assert(build_ordering_state(&p, goals, stages, (uint32_t[]){3, 1, 4, 2, 0}, &state) ==
           ORDERING_OK);
    assert(check_ordering_feasibility(&c, &state) == ORDERING_OK);
    free_ordering_state(&state);
    free_ordering_constraints(&c);
    free_ordering_problem(&p);
    free_layout_order_history(&h);
    free_layout_changes(&edit);
    free_graph(&b);
    free_graph(&a);
}

static void split_translation_and_reindex(void) {
    uint32_t ns[] = {0, 0, 0, 0}, sg[] = {0}, remap[] = {2, 0, 3, 1}, identity[] = {0};
    uint32_t goals[] = {0}, stage_offsets[] = {0, 1}, stages[] = {0};
    int64_t old_levels[] = {17}, levels[] = {-8, -3, -8, -3};
    uint32_t row_offsets[] = {0, 4}, nodes[] = {1, 0, 3, 2};
    horizontal_order_result old = {.goal_count = 1, .stage_count = 1, .row_count = 1,
        .node_count = 4, .goals = goals, .stage_offsets = stage_offsets, .stages = stages,
        .row_levels = old_levels, .row_offsets = row_offsets, .nodes = nodes};
    graph_data a = graph(4, ns, 1, sg, 1, 0, NULL), b = graph(4, ns, 1, sg, 1, 0, NULL);
    layout_changes edit = changes(&a, &b, remap, identity, identity);
    layout_order_history h = {0};
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    ordering_source s = source((directed_graph_view){4, 0, NULL}, ns, 1, sg, 1, levels, &h);
    horizontal_order_result retained = {0};
    int fixed = 0;
    assert(retain_horizontal_order(&s, &retained, &fixed) == ORDERING_OK && fixed);
    ids(retained.nodes, (uint32_t[]){0, 2, 1, 3}, 4);
    assert(retained.row_count == 2 && retained.row_levels[0] == -8 &&
           retained.row_levels[1] == -3);
    free_horizontal_order(&retained);
    ordering_problem p = {0};
    ordering_constraints c = {0};
    open_problem(&s, 0, NULL, &p, &c);
    assert(c.relation_count == 2);
    ordering_state state = {0};
    assert(initial_ordering_state(&c, &state) == ORDERING_OK);
    ids(state.items, (uint32_t[]){0, 2, 1, 3}, 4);
    assert(check_ordering_feasibility(&c, &state) == ORDERING_OK);
    free_ordering_state(&state);
    free_ordering_constraints(&c);
    free_ordering_problem(&p);
    free_layout_order_history(&h);
    free_layout_changes(&edit);
    free_graph(&b);
    /* Delete the leading sibling and reindex the survivors. Their original
     * ordinals need neither numerical anchoring nor dense renumbering. */
    uint32_t deleted[] = {2, 3, 0, 1};
    int64_t translated[] = {6, 6, 6};
    b = graph(3, ns, 1, sg, 1, 0, NULL);
    edit = changes(&a, &b, deleted, identity, identity);
    assert(edit.nodes.old_to_new[1] == LAYOUT_NO_MATCH);
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    s = source((directed_graph_view){3, 0, NULL}, ns, 1, sg, 1, translated, &h);
    assert(retain_horizontal_order(&s, &retained, &fixed) == ORDERING_OK && fixed);
    ids(retained.nodes, (uint32_t[]){2, 1, 0}, 3);
    free_horizontal_order(&retained);
    free_layout_order_history(&h);
    free_layout_changes(&edit);
    free_graph(&a);
    free_graph(&b);
}

static void incidence_and_parent_domains(void) {
    uint32_t ns[] = {0, 0, 1, 1, 2, 2}, sg[] = {0, 0, 1}, identity[] = {0, 1, 2, 3, 4, 5};
    uint32_t goals[] = {1, 0}, stage_offsets[] = {0, 2, 3}, stages[] = {1, 0, 2};
    int64_t old_levels[] = {0, 2}, levels[] = {0, 2, 0, 2, 0, 2};
    uint32_t row_offsets[] = {0, 3, 6}, nodes[] = {4, 2, 0, 5, 3, 1};
    directed_edge edges[] = {{0, 5}, {2, 1}};
    horizontal_order_result old = {.goal_count = 2, .stage_count = 3, .row_count = 2,
        .node_count = 6, .goals = goals, .stage_offsets = stage_offsets, .stages = stages,
        .row_levels = old_levels, .row_offsets = row_offsets, .nodes = nodes};
    graph_data a = graph(6, ns, 3, sg, 2, 0, NULL), b = graph(6, ns, 3, sg, 2, 2, edges);
    layout_changes edit = changes(&a, &b, identity, identity, identity);
    layout_order_history h = {0};
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    for (uint32_t i = 0; i < 6; ++i) assert(h.nodes[i].present && !h.nodes[i].dirty);
    for (uint32_t i = 0; i < 3; ++i) assert(h.stages[i].present && !h.stages[i].dirty);
    assert(!h.goals[0].dirty && !h.goals[1].dirty);
    ordering_source s = source((directed_graph_view){6, 2, edges}, ns, 3, sg, 2, levels, &h);
    horizontal_order_result retained = {0};
    int fixed = 0;
    assert(retain_horizontal_order(&s, &retained, &fixed) == ORDERING_OK && fixed);
    ids(retained.goals, goals, 2);
    ids(retained.stages, stages, 3);
    ids(retained.nodes, nodes, 6);
    free_horizontal_order(&retained);
    free_layout_order_history(&h);
    free_layout_changes(&edit);
    /* Removing the same dependencies preserves sibling order as well. */
    edit = changes(&b, &a, identity, identity, identity);
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    for (uint32_t i = 0; i < 6; ++i) assert(!h.nodes[i].dirty);
    assert(!h.stages[0].dirty && !h.stages[1].dirty && !h.goals[0].dirty);
    free_layout_order_history(&h);
    free_layout_changes(&edit);
    free_graph(&b);
    /* Reparent a Stage and a node independently. A Stage move does not release
     * its other descendants' local sibling order. */
    uint32_t bns[] = {1, 0, 1, 1, 2, 2}, bsg[] = {0, 1, 1};
    b = graph(6, bns, 3, bsg, 2, 0, NULL);
    edit = changes(&a, &b, identity, identity, identity);
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    assert(!h.nodes[0].present && h.nodes[0].dirty);
    assert(!h.stages[1].present && h.stages[1].dirty);
    assert(h.nodes[2].present && !h.nodes[2].dirty && h.nodes[3].present && !h.nodes[3].dirty);
    assert(!h.stages[0].dirty && !h.stages[2].dirty && !h.goals[0].dirty && !h.goals[1].dirty);
    free_layout_order_history(&h);
    free_layout_changes(&edit);
    free_graph(&a);
    free_graph(&b);
}

static void retained_forster_search(void) {
    uint32_t ns[] = {0, 0, 0, 0, 0, 0, 0, 0}, sg[] = {0};
    uint32_t identity[] = {0, 1, 2, 3, 4, 5, 6, 7};
    uint32_t goals[] = {0}, stage_offsets[] = {0, 1}, stages[] = {0};
    int64_t old_levels[] = {0, 1, 2}, levels[] = {0, 0, 0, 0, 1, 1, 1, 1};
    uint32_t row_offsets[] = {0, 2, 4, 8}, nodes[] = {1, 0, 3, 2, 6, 7, 4, 5};
    directed_edge edges[] = {{0, 4}, {1, 5}, {2, 6}, {3, 7}};
    horizontal_order_result old = {.goal_count = 1, .stage_count = 1, .row_count = 3,
        .node_count = 8, .goals = goals, .stage_offsets = stage_offsets, .stages = stages,
        .row_levels = old_levels, .row_offsets = row_offsets, .nodes = nodes};
    graph_data a = graph(8, ns, 1, sg, 1, 4, edges);
    layout_changes edit = changes(&a, &a, identity, identity, identity);
    layout_order_history h = {0};
    assert(!build_layout_start_order_horizontal_history(&edit, &old, &h));
    ordering_source s = source((directed_graph_view){8, 4, edges}, ns, 1, sg, 1, levels, &h);
    ordering_problem p = {0};
    ordering_constraints c = {0};
    open_problem(&s, 0, NULL, &p, &c);
    assert(c.relation_count == 5);
    ordering_span_index index = {0};
    assert(build_ordering_span_index(&c, &index) == ORDERING_OK);
    ordering_span_result result = {0};
    ordering_policy_options options = default_ordering_policy_options();
    assert(search_ordering_spans(&index, (ordering_search_options){4, 64},
                                propose_ordering_forster, &options, NULL, NULL, &result) == ORDERING_OK);
    assert(result.search.initial_score == 6 && result.search.score == 2);
    assert(check_ordering_feasibility(&c, &result.search.state) == ORDERING_OK);
    horizontal_order_result ordered = {0};
    assert(project_horizontal_order(&result.search.state, &ordered) == ORDERING_OK);
    ids(ordered.nodes, (uint32_t[]){3, 2, 1, 0, 6, 7, 4, 5}, 8);
    free_horizontal_order(&ordered);
    free_ordering_span_result(&result);
    free_ordering_span_index(&index);
    free_ordering_constraints(&c);
    free_ordering_problem(&p);
    /* A caller-defined opposite hard relation is reported as infeasible. */
    ordering_relation conflict = {ORDERING_ROW, 0, 0, 1};
    open_problem(&s, 1, &conflict, &p, &c);
    ordering_state state = {0};
    assert(initial_ordering_state(&c, &state) == ORDERING_INFEASIBLE);
    assert(!state.items && !state.problem);
    free_ordering_constraints(&c);
    free_ordering_problem(&p);
    free_layout_order_history(&h);
    free_layout_changes(&edit);
    free_graph(&a);
}

int main(void) {
    merged_chains();
    split_translation_and_reindex();
    incidence_and_parent_domains();
    retained_forster_search();
    puts("horizontal history: independent merged chains, split/reindexed rows, edge edits, "
         "parent domains and constrained Forster search");
    return 0;
}
