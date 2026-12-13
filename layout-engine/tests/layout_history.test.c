#include "../headers/layout_history.h"
#include "../headers/simplex_assignment.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

/* Tiny complete membership/edge fixtures. No random coverage: each case has
 * an explicit identity, domain or fixed-boundary oracle. */
static graph_data graph(uint32_t n, const uint32_t *ns, uint32_t s, const uint32_t *sg, uint32_t g,
                        uint32_t e, const directed_edge *edges) {
    graph_data r = {.nodeArrLen = n, .stageArrLen = s, .goalArrLen = g, .edgeArrLen = e};
    r.nodeArr = calloc(n, sizeof *r.nodeArr);
    r.stageArr = calloc(s, sizeof *r.stageArr);
    r.edgeArr = calloc(e, sizeof *r.edgeArr);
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
static layout_changes changes(const graph_data *a, const graph_data *b, uint32_t *nodes,
                              uint32_t *stages, uint32_t *goals) {
    index_remap nm = {.old_len = a->nodeArrLen, .next_len = b->nodeArrLen, .old_to_working = nodes};
    index_remap sm = {
        .old_len = a->stageArrLen, .next_len = b->stageArrLen, .old_to_working = stages};
    index_remap gm = {.old_len = a->goalArrLen, .next_len = b->goalArrLen, .old_to_working = goals};
    layout_changes c = {0};
    assert(!build_layout_changes(a, b, &nm, &sm, &gm, &c));
    return c;
}
static void change_facts(void) {
    uint32_t ns[] = {0, 1, 1}, sg[] = {0, 1}, identity[] = {0, 1, 2}, swap[] = {1, 0};
    directed_edge ae[] = {{0, 1}, {0, 1}, {1, 2}}, be[] = {{1, 0}, {2, 1}, {2, 1}};
    uint32_t mapped[] = {2, 1, 0}, bns[] = {0, 0, 1}, bsg[] = {0, 1};
    graph_data a = graph(3, ns, 2, sg, 2, 3, ae), b = graph(3, bns, 2, bsg, 2, 3, be);
    layout_changes c = changes(&a, &b, mapped, swap, swap);
    for (uint32_t i = 0; i < 3; ++i) assert(!c.nodes.reparented[i]);
    for (uint32_t i = 0; i < 2; ++i) assert(!c.stages.reparented[i]);
    /* Correspondence owns its maps independently of the input remaps. */
    mapped[0] = 0;
    assert(c.nodes.old_to_new[0] == 2);
    mapped[0] = 2;
    free_layout_changes(&c);
    free_graph(&b);
    directed_edge ce[] = {{1, 2}, {0, 1}};
    b = graph(3, ns, 2, sg, 2, 2, ce);
    c = changes(&a, &b, identity, identity, identity);
    /* Edge multiplicity changes do not change authored parent domains. */
    for (uint32_t i = 0; i < 3; ++i) assert(!c.nodes.reparented[i]);
    for (uint32_t i = 0; i < 2; ++i) assert(!c.stages.reparented[i]);
    free_layout_changes(&c);
    free_graph(&b);
    /* Node 0 changes Stage, node 2 is deleted, Stage 1 changes Goal. */
    uint32_t dns[] = {1, 1}, dsg[] = {0, 0};
    b = graph(2, dns, 2, dsg, 2, 0, NULL);
    c = changes(&a, &b, identity, identity, identity);
    assert(c.nodes.old_to_new[2] == LAYOUT_NO_MATCH);
    assert(c.nodes.reparented[0] && !c.nodes.reparented[1]);
    assert(!c.stages.reparented[0] && c.stages.reparented[1]);
    free_layout_changes(&c);
    free_graph(&a);
    free_graph(&b);
}
static void scope_identity(void) {
    /* Acyclic nodes induce a two-Stage SCC; remove one edge to split it. */
    uint32_t ns[] = {0, 1, 1, 0}, sg[] = {0, 1}, ids[] = {0, 1, 2, 3};
    directed_edge edges[] = {{0, 1}, {2, 3}};
    graph_data a = graph(4, ns, 2, sg, 2, 2, edges), b = graph(4, ns, 2, sg, 2, 1, edges);
    layout_changes c = changes(&a, &b, ids, ids, ids);
    layout_hierarchy old = {0}, next = {0};
    assert(!build_layout_hierarchy((directed_graph_view){4, 2, edges}, 2, ns, 2, sg, &old));
    assert(!build_layout_hierarchy((directed_graph_view){4, 1, edges}, 2, ns, 2, sg, &next));
    layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
    hierarchical_assignment_result prior = {0};
    assert(assign_start_ordered_hierarchical_levels(&old, &parameters, assign_levels_simplex, NULL, &prior, NULL) ==
           LOCAL_ASSIGNMENT_OK);
    layout_level_history h = {0};
    assert(!build_layout_start_order_history(&c, &old, &next, &prior, &h));
    assert(next.stages_by_scc.part_count == 2 && old.stages_by_scc.part_count == 1);
    for (uint32_t i = 0; i < 2; ++i) {
        assert(h.stage_scc_previous[i] == LAYOUT_NO_MATCH);
        assert(h.goal_scc_previous[i] == LAYOUT_NO_MATCH);
    }
    for (uint32_t i = 0; i < 4; ++i) assert(!h.nodes[i].present && h.nodes[i].dirty);
    free_layout_level_history(&h);
    free_hierarchical_assignment_result(&prior);
    /* Reverse generations: merging SCCs must also create new domains. */
    free_layout_changes(&c);
    c = changes(&b, &a, ids, ids, ids);
    assert(assign_start_ordered_hierarchical_levels(&next, &parameters, assign_levels_simplex, NULL, &prior, NULL) ==
           LOCAL_ASSIGNMENT_OK);
    assert(!build_layout_start_order_history(&c, &next, &old, &prior, &h));
    assert(h.stage_scc_previous[0] == LAYOUT_NO_MATCH && h.goal_scc_previous[0] == LAYOUT_NO_MATCH);
    free_layout_level_history(&h);
    free_hierarchical_assignment_result(&prior);
    free_layout_hierarchy(&old);
    free_layout_hierarchy(&next);
    free_layout_changes(&c);
    free_graph(&a);
    free_graph(&b);
}
int main(void) {
    change_facts();
    scope_identity();
    puts("layout changes/history checks passed");
}
