#ifdef NDEBUG
#error "start_order_dirt.test.c requires assertions"
#endif
#include "../headers/start_order_dirt.h"
#include "../headers/layout_history.h"
#include "../headers/simplex_assignment.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    local_assignment_problem problem;
    local_assignment_node nodes[16];
    uint32_t ids[16];
} local_fixture;

static void local(local_fixture *f, uint32_t n, const directed_edge *edges, uint32_t m,
                  const int64_t *spans, const int64_t *origins) {
    assert(n <= 8);
    uint32_t members = 0;
    for (uint32_t i = 0; i < 16; ++i) f->ids[i] = i;
    for (uint32_t i = 0; i < n; ++i) {
        int64_t span = spans ? spans[i] : 1;
        if (!span) continue;
        f->nodes[members++] = (local_assignment_node){i, i, 0, 0};
        if (span > 1) f->nodes[members++] = (local_assignment_node){i, i, 0, span - 1};
    }
    assert(build_local_assignment_problem((directed_graph_view){n, m, edges}, f->ids,
        (subgraph_view){.graph = {members, 0, NULL}, .vertex_count = members,
                        .vertex_ids = f->ids}, f->nodes, NULL, &f->problem) == LOCAL_ASSIGNMENT_OK);
    f->problem.start_origins = origins;
}

static void solve(local_assignment_problem *p, const assignment_history *history) {
    p->start_history = history;
    const layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
    local_assignment_result result = {0};
    assert(assign_levels_simplex(p, &parameters, &result) == LOCAL_ASSIGNMENT_OK);
    assert(result.origin == 0 && result.object_count == p->order.vertex_count);
    for (uint32_t e = 0; e < p->order.edge_count; ++e) {
        directed_edge a = p->order.edges[e];
        assert(result.offsets[a.target] >= result.offsets[a.source] + p->span[a.source]);
    }
    for (uint32_t i = 0; history && i < result.object_count; ++i) {
        if (!p->span[i] || !history[i].present || history[i].dirty) continue;
        int64_t a = result.offsets[i] - (p->start_origins ? p->start_origins[i] : 0);
        for (uint32_t j = i + 1; j < result.object_count; ++j) {
            if (!p->span[j] || !history[j].present || history[j].dirty) continue;
            int64_t b = result.offsets[j] - (p->start_origins ? p->start_origins[j] : 0);
            if (history[i].previous == history[j].previous) assert(a == b);
            else if (history[i].previous < history[j].previous) assert(a < b);
            else assert(a > b);
        }
    }
    free_local_assignment_result(&result);
}

static void terminal_and_conflict_region(void) {
    local_fixture f = {0};
    const directed_edge terminal[] = {{0, 1}, {1, 2}};
    assignment_history h[] = {{0, 1, 0}, {1, 1, 0}, {.dirty = 1}};
    local(&f, 3, terminal, 2, NULL, NULL);
    uint32_t released = 99;
    assert(select_start_order_dirt(&f.problem, h, h, &released) == LOCAL_ASSIGNMENT_OK);
    assert(!released && !h[0].dirty && !h[1].dirty && h[2].dirty);
    solve(&f.problem, h);
    free_local_assignment_problem(&f.problem);

    /* The reverse path B->new C->dirty D->A releases A, the historical group
     * between A/B, and B. Historical groups outside that interval survive. */
    const directed_edge contrary[] = {{3, 5}, {5, 6}, {6, 1}};
    assignment_history region[] = {{-1, 1, 0}, {0, 1, 0}, {1, 1, 0},
                                  {2, 1, 0}, {3, 1, 0}, {.dirty = 1}, {10, 1, 1}};
    local(&f, 7, contrary, 3, NULL, NULL);
    assert(select_start_order_dirt(&f.problem, region, region, &released) == LOCAL_ASSIGNMENT_OK);
    assert(released == 3 && !region[0].dirty && !region[4].dirty);
    for (uint32_t i = 1; i < 4; ++i) assert(region[i].dirty);
    assert(region[5].dirty && !region[5].present && region[6].dirty && region[6].present);
    solve(&f.problem, region);
    free_local_assignment_problem(&f.problem);
}

static void ties_signed_origins_and_validation(void) {
    local_fixture f = {0};
    assignment_history ties[] = {{0, 1, 0}, {0, 1, 0}, {1, 1, 0}, {0, 0, 0}};
    const int64_t spans[] = {5, 1, 2, 0};
    local(&f, 4, NULL, 0, spans, NULL);
    uint32_t released = 99;
    assert(select_start_order_dirt(&f.problem, ties, ties, &released) == LOCAL_ASSIGNMENT_OK);
    assert(!released && !ties[0].dirty && !ties[1].dirty && !ties[2].dirty);
    solve(&f.problem, ties); /* A tall tied sibling does not order whole objects. */
    free_local_assignment_problem(&f.problem);

    const directed_edge arc[] = {{0, 1}};
    const int64_t origins[] = {-5, 10};
    local(&f, 2, arc, 1, NULL, origins);
    assignment_history equal[] = {{0, 1, 0}, {0, 1, 0}};
    solve(&f.problem, equal); /* Signed-origin weights can make the tie feasible. */
    assert(select_start_order_dirt(&f.problem, equal, equal, &released) == LOCAL_ASSIGNMENT_OK);
    assert(released == 2 && equal[0].dirty && equal[1].dirty);
    solve(&f.problem, equal); /* The weight-independent SCC rule is conservative. */
    free_local_assignment_problem(&f.problem);

    local(&f, 2, arc, 1, NULL, NULL);
    equal[0].dirty = equal[1].dirty = 0;
    assert(select_start_order_dirt(&f.problem, equal, equal, &released) == LOCAL_ASSIGNMENT_OK);
    assert(released == 2); /* Mandatory self-loop after collapsing a tied group. */
    assignment_history extreme[] = {{INT64_MIN, 1, 0}, {INT64_MAX, 1, 0}};
    assert(select_start_order_dirt(&f.problem, extreme, extreme, &released) == LOCAL_ASSIGNMENT_OK);
    assert(!released); /* Sorting does not subtract history keys. */
    solve(&f.problem, extreme);
    assignment_history absent[] = {{0, 0, 0}, {0, 1, 0}};
    assignment_history untouched[] = {{42, 1, 1}, {43, 1, 1}}, before[2];
    memcpy(before, untouched, sizeof before);
    released = 99;
    assert(select_start_order_dirt(&f.problem, absent, untouched, &released) == LOCAL_ASSIGNMENT_INVALID);
    assert(released == 99 && !memcmp(before, untouched, sizeof before));
    assert(select_start_order_dirt(&f.problem, NULL, untouched, &released) == LOCAL_ASSIGNMENT_OK);
    assert(!released && !untouched[0].present && untouched[0].dirty &&
           !untouched[1].present && untouched[1].dirty);
    free_local_assignment_problem(&f.problem);
    local(&f, 0, NULL, 0, NULL, NULL);
    assert(select_start_order_dirt(&f.problem, NULL, NULL, &released) == LOCAL_ASSIGNMENT_OK && !released);
    free_local_assignment_problem(&f.problem);
}

/* Independent difference-constraint oracle: all pairwise retained comparisons
 * are relaxed directly, without historical grouping, SCCs or a group chain.
 * A positive cycle would still improve a distance on the nth full pass. */
static void feasible_oracle(const local_assignment_problem *p, const assignment_history *h) {
    uint32_t n = p->order.vertex_count;
    int64_t distance[4] = {0};
    for (uint32_t pass = 0; pass < n; ++pass) {
        int changed = 0;
        for (uint32_t e = 0; e < p->order.edge_count; ++e) {
            directed_edge a = p->order.edges[e];
            int64_t bound = distance[a.source] + p->span[a.source];
            if (distance[a.target] < bound) distance[a.target] = bound, changed = 1;
        }
        for (uint32_t i = 0; i < n; ++i) if (h[i].present && !h[i].dirty)
            for (uint32_t j = 0; j < n; ++j) if (h[j].present && !h[j].dirty &&
                                               h[i].previous <= h[j].previous) {
                int64_t minimum = (h[i].previous < h[j].previous) +
                    (p->start_origins ? p->start_origins[j] - p->start_origins[i] : 0);
                int64_t bound = distance[i] + minimum;
                if (distance[j] < bound) distance[j] = bound, changed = 1;
            }
        if (!changed) return;
        assert(pass + 1 < n);
    }
}

static void bounded_feasibility(void) {
    const int64_t spans[] = {1, 3, 2, 1}, origins[] = {-3, 2, -1, 4};
    for (uint32_t n = 1; n <= 4; ++n) {
        uint32_t possible = n * (n - 1) / 2, combinations = 1;
        for (uint32_t i = 0; i < n; ++i) combinations *= 3;
        for (uint32_t graph = 0; graph < (1u << possible); ++graph) {
            directed_edge edges[6];
            uint32_t m = 0, bit = 0;
            for (uint32_t i = 0; i < n; ++i)
                for (uint32_t j = i + 1; j < n; ++j, ++bit)
                    if (graph & (1u << bit)) edges[m++] = (directed_edge){i, j};
            local_fixture f = {0};
            local(&f, n, edges, m, spans, origins);
            for (uint32_t keys = 0; keys < combinations; ++keys)
                for (uint32_t dirt = 0; dirt < (1u << n); ++dirt) {
                    assignment_history prior[4], selected[4];
                    uint32_t values = keys, released = 99, counted = 0;
                    for (uint32_t i = 0; i < n; ++i) {
                        unsigned char dirty = (unsigned char)((dirt >> i) & 1u);
                        prior[i] = (assignment_history){(int64_t)(values % 3) - 1,
                            (unsigned char)(!dirty || !(i & 1u)), dirty};
                        values /= 3;
                    }
                    assert(select_start_order_dirt(&f.problem, prior, selected, &released) == LOCAL_ASSIGNMENT_OK);
                    for (uint32_t i = 0; i < n; ++i) {
                        assert(prior[i].previous == selected[i].previous &&
                               prior[i].present == selected[i].present);
                        assert(!prior[i].dirty || selected[i].dirty);
                        if (!prior[i].dirty && selected[i].dirty) ++counted;
                    }
                    assert(counted == released);
                    feasible_oracle(&f.problem, selected);
                }
            free_local_assignment_problem(&f.problem);
        }
    }
}

static graph_data graph(uint32_t n, const uint32_t *parents, uint32_t s,
                        const uint32_t *goals, uint32_t g, uint32_t m, const directed_edge *edges) {
    graph_data r = {.nodeArrLen = n, .stageArrLen = s, .goalArrLen = g, .edgeArrLen = m};
    r.nodeArr = n ? calloc(n, sizeof *r.nodeArr) : NULL;
    r.stageArr = s ? calloc(s, sizeof *r.stageArr) : NULL;
    r.edgeArr = m ? calloc(m, sizeof *r.edgeArr) : NULL;
    assert((!n || r.nodeArr) && (!s || r.stageArr) && (!m || r.edgeArr));
    for (uint32_t i = 0; i < n; ++i) r.nodeArr[i].parent_stage = parents[i];
    for (uint32_t i = 0; i < s; ++i) r.stageArr[i].parent_goal = goals[i];
    for (uint32_t i = 0; i < m; ++i) r.edgeArr[i] = (OPedge){.bottom = edges[i].source, .top = edges[i].target};
    return r;
}

static void free_graph(graph_data *g) {
    free(g->nodeArr); free(g->stageArr); free(g->edgeArr);
}

static layout_hierarchy hierarchy(uint32_t n, uint32_t m, const directed_edge *edges,
                                  uint32_t s, const uint32_t *parents, uint32_t g,
                                  const uint32_t *goals) {
    layout_hierarchy h = {0};
    assert(!build_layout_hierarchy((directed_graph_view){n, m, edges}, s, parents, g, goals, &h));
    return h;
}

static layout_changes changes(const graph_data *old, const graph_data *next,
                               uint32_t *node_map, uint32_t deleted) {
    uint32_t ids[] = {0, 1, 2, 3};
    index_remap nodes = {old->nodeArrLen, next->nodeArrLen, deleted, node_map};
    index_remap stages = {old->stageArrLen, next->stageArrLen, 0, ids};
    index_remap goals = {old->goalArrLen, next->goalArrLen, 0, ids};
    layout_changes c = {0};
    assert(!build_layout_changes(old, next, &nodes, &stages, &goals, &c));
    return c;
}

static hierarchical_assignment_result fresh(const layout_hierarchy *h) {
    const layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
    hierarchical_assignment_result r = {0};
    assert(assign_start_ordered_hierarchical_levels(h, &parameters, assign_levels_simplex, NULL, &r, NULL) == LOCAL_ASSIGNMENT_OK);
    return r;
}

static void addition_and_leading_removal(void) {
    const uint32_t parents[] = {0, 0, 0}, goals[] = {0};
    const directed_edge short_edges[] = {{0, 1}}, long_edges[] = {{0, 1}, {1, 2}};
    for (unsigned removal = 0; removal < 2; ++removal) {
        uint32_t old_n = removal ? 3 : 2, next_n = removal ? 2 : 3;
        const directed_edge *old_edges = removal ? long_edges : short_edges;
        const directed_edge *next_edges = removal ? short_edges : long_edges;
        graph_data old_g = graph(old_n, parents, 1, goals, 1, old_n - 1, old_edges);
        graph_data next_g = graph(next_n, parents, 1, goals, 1, next_n - 1, next_edges);
        layout_hierarchy old = hierarchy(old_n, old_n - 1, old_edges, 1, parents, 1, goals);
        layout_hierarchy next = hierarchy(next_n, next_n - 1, next_edges, 1, parents, 1, goals);
        hierarchical_assignment_result prior = fresh(&old), r = {0};
        uint32_t map[] = {0, 1, 2};
        if (removal) map[0] = 2, map[1] = 0, map[2] = 1;
        layout_changes c = changes(&old_g, &next_g, map, removal);
        layout_level_history candidate = {0};
        assert(!build_layout_start_order_history(&c, &old, &next, &prior, &candidate));
        assert(candidate.nodes[0].present && !candidate.nodes[0].dirty &&
               candidate.nodes[1].present && !candidate.nodes[1].dirty);
        if (!removal) assert(!candidate.nodes[2].present && candidate.nodes[2].dirty);
        else assert(candidate.nodes[0].previous == 1 && candidate.nodes[1].previous == 2);
        candidate.stage_sccs[0].dirty = 1; /* Ancestor permission does not dirty nodes. */
        const layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
        hierarchical_assignment_dirt dirt = {0};
        assert(assign_start_ordered_hierarchical_levels(&next, &parameters, assign_levels_simplex,
            &candidate.view, &r, &dirt) == LOCAL_ASSIGNMENT_OK);
        assert(!dirt.released_nodes && !dirt.released_stage_sccs && !dirt.released_goal_sccs);
        assert(!dirt.nodes[0] && !dirt.nodes[1] && dirt.stage_sccs[0]);
        assert(!r.goal_origin && !r.node_origins[0] && !r.stage_origins[0]);
        for (uint32_t i = 0; i < next_n; ++i) assert(r.node_levels[i] == i);
        free_hierarchical_assignment_dirt(&dirt);
        free_hierarchical_assignment_result(&r); free_hierarchical_assignment_result(&prior);
        free_layout_level_history(&candidate);
        free_layout_changes(&c); free_layout_hierarchy(&old); free_layout_hierarchy(&next);
        free_graph(&old_g); free_graph(&next_g);
    }
}

static void reparent_and_changed_domains(void) {
    const uint32_t old_parents[] = {0, 1, 0, 0}, new_parents[] = {0, 1, 1, 0}, goals[] = {0, 0};
    const directed_edge edges[] = {{0, 1}, {1, 3}};
    for (unsigned split = 0; split < 2; ++split) {
        const uint32_t *parents = split ? old_parents : new_parents;
        uint32_t m = split ? 1 : 2;
        graph_data old_g = graph(4, old_parents, 2, goals, 1, 2, edges);
        graph_data next_g = graph(4, parents, 2, goals, 1, m, edges);
        layout_hierarchy old = hierarchy(4, 2, edges, 2, old_parents, 1, goals);
        layout_hierarchy next = hierarchy(4, m, edges, 2, parents, 1, goals);
        hierarchical_assignment_result prior = fresh(&old);
        uint32_t map[] = {0, 1, 2, 3};
        layout_changes c = changes(&old_g, &next_g, map, 0);
        layout_level_history history = {0};
        assert(!build_layout_start_order_history(&c, &old, &next, &prior, &history));
        for (uint32_t i = 0; i < 4; ++i) {
            int present = !split && i != 2;
            assert(history.nodes[i].present == present && history.nodes[i].dirty == !present);
        }
        if (split)
            for (uint32_t i = 0; i < next.stages_by_scc.part_count; ++i)
                assert(!history.stage_sccs[i].present && history.stage_sccs[i].dirty);
        assert(history.goal_sccs[0].present && !history.goal_sccs[0].dirty);
        free_layout_level_history(&history); free_layout_changes(&c);
        free_hierarchical_assignment_result(&prior); free_layout_hierarchy(&old); free_layout_hierarchy(&next);
        free_graph(&old_g); free_graph(&next_g);
    }
}

static void recursive_conflict_masks(void) {
    const uint32_t parents[] = {0, 0, 0, 0, 0, 0, 0}, goals[] = {0};
    const directed_edge edges[] = {{3, 5}, {5, 6}, {6, 1}};
    layout_hierarchy h = hierarchy(7, 3, edges, 1, parents, 1, goals);
    assignment_history nodes[] = {{-1, 1, 0}, {0, 1, 0}, {1, 1, 0},
                                 {2, 1, 0}, {3, 1, 0}, {.dirty = 1}, {10, 1, 1}};
    assignment_history stage[] = {{.dirty = 1}}, goal[] = {{.dirty = 1}};
    const hierarchical_assignment_history history = {nodes, stage, goal};
    const layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
    hierarchical_assignment_result r = {0};
    hierarchical_assignment_dirt dirt = {0};
    assert(assign_start_ordered_hierarchical_levels(&h, &parameters, assign_levels_simplex,
        &history, &r, &dirt) == LOCAL_ASSIGNMENT_OK);
    assert(dirt.released_nodes == 3 && !dirt.released_stage_sccs && !dirt.released_goal_sccs);
    assert(!dirt.nodes[0] && !dirt.nodes[4] && r.node_levels[0] < r.node_levels[4]);
    for (uint32_t i = 1; i < 4; ++i) assert(dirt.nodes[i] && !nodes[i].dirty);
    assert(dirt.nodes[5] && dirt.nodes[6]);
    for (uint32_t e = 0; e < 3; ++e)
        assert(r.node_levels[edges[e].target] >= r.node_levels[edges[e].source] + 1);
    for (unsigned i = 0; i < 3; ++i)
        assert(!dirt.fixed_scopes[i] && dirt.optimized_scopes[i] == 1);
    free_hierarchical_assignment_dirt(&dirt);
    free_hierarchical_assignment_result(&r);
    free_layout_hierarchy(&h);
}

static void stage_reparent_and_goal_domain(void) {
    const uint32_t parents[] = {0, 1, 2, 3};
    const uint32_t old_goals[] = {0, 1, 0, 0}, moved_goals[] = {0, 1, 1, 0};
    const directed_edge edges[] = {{0, 1}, {1, 3}};
    for (unsigned split = 0; split < 2; ++split) {
        const uint32_t *next_goals = split ? old_goals : moved_goals;
        uint32_t m = split ? 1 : 2;
        graph_data old_g = graph(4, parents, 4, old_goals, 2, 2, edges);
        graph_data next_g = graph(4, parents, 4, next_goals, 2, m, edges);
        layout_hierarchy old = hierarchy(4, 2, edges, 4, parents, 2, old_goals);
        layout_hierarchy next = hierarchy(4, m, edges, 4, parents, 2, next_goals);
        hierarchical_assignment_result prior = fresh(&old);
        uint32_t map[] = {0, 1, 2, 3};
        layout_changes c = changes(&old_g, &next_g, map, 0);
        layout_level_history history = {0};
        assert(!build_layout_start_order_history(&c, &old, &next, &prior, &history));
        /* A changed parent domain releases container placement, while the
         * unchanged internal Stage domains keep their node start history. */
        for (uint32_t i = 0; i < 4; ++i)
            assert(history.nodes[i].present && !history.nodes[i].dirty);
        for (uint32_t i = 0; i < next.stages_by_scc.part_count; ++i) {
            int present = !split && i != next.stages_by_scc.part_of[2];
            assert(history.stage_sccs[i].present == present && history.stage_sccs[i].dirty == !present);
        }
        for (uint32_t i = 0; i < next.goals_by_scc.part_count; ++i)
            assert(history.goal_sccs[i].present == !split && history.goal_sccs[i].dirty == split);
        if (!split) assert(c.stages.reparented[2]);
        free_layout_level_history(&history); free_layout_changes(&c);
        free_hierarchical_assignment_result(&prior); free_layout_hierarchy(&old); free_layout_hierarchy(&next);
        free_graph(&old_g); free_graph(&next_g);
    }
}

int main(void) {
    terminal_and_conflict_region();
    ties_signed_origins_and_validation();
    bounded_feasibility();
    addition_and_leading_removal();
    reparent_and_changed_domains();
    recursive_conflict_masks();
    stage_reparent_and_goal_domain();
    puts("compatible retained start-order dirt checks passed");
}
