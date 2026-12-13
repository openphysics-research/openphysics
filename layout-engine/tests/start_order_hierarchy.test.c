#ifdef NDEBUG
#error "start_order_hierarchy.test.c requires assertions"
#endif
#include "../headers/hierarchical_assignment.h"
#include "../headers/simplex_assignment.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static layout_hierarchy hierarchy(uint32_t count, uint32_t edge_count,
                                  const directed_edge *edges, uint32_t stage_count,
                                  const uint32_t *stages, uint32_t goal_count,
                                  const uint32_t *goals) {
    layout_hierarchy h = {0};
    assert(!build_layout_hierarchy((directed_graph_view){count, edge_count, edges},
                                   stage_count, stages, goal_count, goals, &h));
    return h;
}

static void same_values(const int64_t *a, const int64_t *b, uint32_t count) {
    if (count) assert(!memcmp(a, b, (size_t)count * sizeof *a));
}

static void same_assignment(const hierarchical_assignment_result *a,
                            const hierarchical_assignment_result *b) {
    assert(a->node_count == b->node_count && a->stage_scc_count == b->stage_scc_count &&
           a->goal_scc_count == b->goal_scc_count);
    assert(a->span == b->span && a->goal_origin == b->goal_origin);
    same_values(a->node_levels, b->node_levels, a->node_count);
    same_values(a->node_local_levels, b->node_local_levels, a->node_count);
    same_values(a->stage_scc_offsets, b->stage_scc_offsets, a->stage_scc_count);
    same_values(a->node_origins, b->node_origins, a->stage_scc_count);
    same_values(a->goal_scc_offsets, b->goal_scc_offsets, a->goal_scc_count);
    same_values(a->stage_origins, b->stage_origins, a->goal_scc_count);
}

static hierarchical_assignment_result assign(const layout_hierarchy *h,
                                             const layout_parameters *parameters,
                                             const hierarchical_assignment_history *history) {
    hierarchical_assignment_result r = {0};
    hierarchical_assignment_dirt dirt = {0};
    assert(assign_start_ordered_hierarchical_levels(h, parameters, assign_levels_simplex,
                                                   history, &r, &dirt) == LOCAL_ASSIGNMENT_OK);
    /* These cases need no permissions beyond their supplied seeds. */
    assert(!dirt.released_nodes && !dirt.released_stage_sccs && !dirt.released_goal_sccs);
    if (history && (history->nodes || history->stage_sccs || history->goal_sccs))
        for (unsigned i = 0; i < 3; ++i) assert(!dirt.fixed_scopes[i]);
    free_hierarchical_assignment_dirt(&dirt);
    return r;
}

static void check_no_history(const layout_hierarchy *h) {
    const layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
    /* Requesting diagnostics changes empty-scope callback dispatch, while
     * preserving every placement and signed origin. */
    hierarchical_assignment_result without_dirt = {0};
    assert(assign_start_ordered_hierarchical_levels(h, &parameters, assign_levels_simplex,
                                                   NULL, &without_dirt, NULL) ==
           LOCAL_ASSIGNMENT_OK);
    hierarchical_assignment_result with_dirt = assign(h, &parameters, NULL);
    same_assignment(&without_dirt, &with_dirt);
    free_hierarchical_assignment_result(&with_dirt);
    free_hierarchical_assignment_result(&without_dirt);
}

static void no_history_exactness(void) {
    const uint32_t stages[] = {0, 1, 0, 1, 2, 2, 3, 3}, goals[] = {0, 0, 1, 1};
    const directed_edge edges[] = {{0, 2}, {0, 2}, {2, 4}, {4, 1}, {1, 3}, {3, 5}, {6, 7}};
    layout_hierarchy h = hierarchy(8, 7, edges, 4, stages, 2, goals);
    check_no_history(&h);
    free_layout_hierarchy(&h);
    h = hierarchy(0, 0, NULL, 0, NULL, 0, NULL);
    check_no_history(&h);
    free_layout_hierarchy(&h);
    /* Include empty authored containers alongside a singleton. */
    h = hierarchy(1, 0, NULL, 3, stages, 2, goals);
    check_no_history(&h);
    free_layout_hierarchy(&h);
}

/* Independent A/B/C children. A grows and shrinks; B has span 1 and C span 2.
 * A and B retain equal starts, while C retains a distinct later start. The
 * same fixture exercises Stage placement and, separately, Goal placement. */
static void recursive_start_groups(void) {
    const uint32_t lengths[] = {3, 5, 1};
    for (unsigned root = 0; root < 2; ++root) {
        int64_t prior_c = 50;
        for (unsigned pass = 0; pass < 3; ++pass) {
            uint32_t length = lengths[pass], stages[8], goals[] = {0, 0, 0};
            directed_edge edges[5];
            for (uint32_t i = 0; i < length; ++i) stages[i] = 0;
            stages[length] = 1;
            stages[length + 1] = stages[length + 2] = 2;
            for (uint32_t i = 1; i < length; ++i)
                edges[i - 1] = (directed_edge){i - 1, i};
            edges[length - 1] = (directed_edge){length + 1, length + 2};
            if (root) goals[1] = 1, goals[2] = 2;
            layout_hierarchy h = hierarchy(length + 3, length, edges, 3, stages,
                                            root ? 3 : 1, goals);
            assignment_history starts[3];
            uint32_t a = root ? h.goals_by_scc.part_of[0] : h.stages_by_scc.part_of[0];
            uint32_t b = root ? h.goals_by_scc.part_of[1] : h.stages_by_scc.part_of[1];
            uint32_t c = root ? h.goals_by_scc.part_of[2] : h.stages_by_scc.part_of[2];
            starts[a] = starts[b] = (assignment_history){0, 1, 0};
            starts[c] = (assignment_history){prior_c, 1, 0};
            hierarchical_assignment_history history = {0};
            if (root) history.goal_sccs = starts;
            else history.stage_sccs = starts;
            const layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
            hierarchical_assignment_result r = assign(&h, &parameters, &history);
            const int64_t *offsets = root ? r.goal_scc_offsets : r.stage_scc_offsets;
            assert(offsets[a] == offsets[b] && offsets[a] == 0);
            assert(offsets[c] == 1); /* Neither the old gap 50 nor A's span is retained. */
            assert(r.node_local_levels[length - 1] == (int64_t)length - 1);
            assert(r.node_levels[length] == 0 && r.node_levels[length + 1] == 1);
            prior_c = offsets[c];
            free_hierarchical_assignment_result(&r);
            free_layout_hierarchy(&h);
        }
    }
}

static void real_dependency_span(void) {
    const uint32_t stages[] = {0, 0, 0, 1}, goals[] = {0, 0};
    const directed_edge edges[] = {{0, 1}, {1, 2}, {2, 3}};
    layout_hierarchy h = hierarchy(4, 3, edges, 2, stages, 1, goals);
    assignment_history starts[2];
    uint32_t a = h.stages_by_scc.part_of[0], b = h.stages_by_scc.part_of[1];
    starts[a] = (assignment_history){0, 1, 0};
    starts[b] = (assignment_history){100, 1, 0};
    const hierarchical_assignment_history history = {.stage_sccs = starts};
    const layout_parameters parameters = {.dependency_weight = 1, .goal_span_weight = 1};
    hierarchical_assignment_result r = assign(&h, &parameters, &history);
    assert(r.stage_scc_offsets[a] == 0 && r.stage_scc_offsets[b] == 3);
    for (uint32_t i = 0; i < 4; ++i) assert(r.node_levels[i] == (int64_t)i);
    free_hierarchical_assignment_result(&r);
    free_layout_hierarchy(&h);
}

int main(void) {
    no_history_exactness();
    recursive_start_groups();
    real_dependency_span();
    puts("recursive retained start-order checks passed");
}
