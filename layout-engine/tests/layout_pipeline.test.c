#ifdef NDEBUG
#error "layout_pipeline.test.c requires assertions"
#endif
#include "../headers/layout_pipeline.h"
#include "../headers/ordering_retained.h"
#include "fixtures.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static layout_pipeline_result *run(const graph_data *graph, const layout_pipeline_result *prior,
                                   const layout_changes *changes) {
    layout_pipeline_result *result = NULL;
    layout_pipeline_error error = {0};
    layout_pipeline_options options = default_layout_pipeline_options();
    int failed =
        build_layout_pipeline(graph, prior, changes, &options, NULL, NULL, &result, &error);
    if (failed)
        fprintf(stderr, "failed %s: %d\n", layout_pipeline_phase_name(error.phase), error.status);
    assert(!failed && result);
    for (uint32_t e = 0; e < result->rank.edge_count; ++e) {
        directed_edge a = result->rank.arcs[e];
        assert(result->levels.node_levels[a.target] > result->levels.node_levels[a.source]);
    }
    return result;
}

static index_remap map(uint32_t old_count, uint32_t count, uint32_t *values) {
    uint32_t deleted = 0;
    for (uint32_t i = 0; i < old_count; ++i)
        if (values[i] >= count) ++deleted;
    return (index_remap){old_count, count, deleted, values};
}

static passage_status fail_solve(void *context, const passage_graph *g, const passage_wire_order *w,
                                 const passage_rectangles *r, const passage_metric_problem *p,
                                 passage_geometry *out) {
    (void)g;
    (void)w;
    (void)r;
    (void)p;
    (void)out;
    ++*(unsigned *)context;
    return PASSAGE_NO_MEMORY;
}

static coordinate_point local_origin(const layout_pipeline_result *result, uint32_t object) {
    const passage_graph *graph = &result->passages;
    assert(object < graph->object_count);
    if (object == graph->root || graph->objects[object].begin == PASSAGE_NONE)
        return (coordinate_point){0, 0};
    uint32_t parent = graph->objects[object].parent;
    assert(parent < graph->object_count);
    if (graph->objects[parent].begin == PASSAGE_NONE) return (coordinate_point){0, 0};
    coordinate_point position = result->geometry.objects[object].position;
    coordinate_point parent_position = result->geometry.objects[parent].position;
    return (coordinate_point){position.x - parent_position.x, position.y - parent_position.y};
}

static void sequential_edits(void) {
    graph_data g = {0}, next = {0};
    uint32_t parents[] = {0, 0, 1, 1}, goals[] = {0, 1};
    directed_edge edges[] = {{0, 1}, {1, 2}, {2, 3}};
    assert(!fixture_graph(4, 2, 2, parents, goals, 3, edges, &g));
    layout_pipeline_result *first = run(&g, NULL, NULL);
    uint32_t node_map[] = {0, 1, 2, 3}, stage_map[] = {0, 1}, goal_map[] = {0, 1};
    index_remap nm = map(4, 4, node_map), sm = map(2, 2, stage_map), gm = map(2, 2, goal_map);
    layout_changes changes = {0};
    assert(!build_layout_changes(&g, &g, &nm, &sm, &gm, &changes));
    layout_pipeline_result *same = run(&g, first, &changes);
    assert(same->order_fixed);
    /* With history every scope is policy-solved, and every wire is routed again. */
    for (unsigned i = 0; i < 3; ++i) assert(!same->level_dirt.fixed_scopes[i]);
    assert(same->level_dirt.optimized_scopes[0] == 2 &&
           same->level_dirt.optimized_scopes[1] == 2 && same->level_dirt.optimized_scopes[2] == 1);
    assert(same->routes.states_settled > 0);
    assert(!memcmp(same->levels.node_levels, first->levels.node_levels, 4 * sizeof(int64_t)));
    for (uint32_t i = 0; i < same->geometry.object_count; ++i) {
        coordinate_point same_local = local_origin(same, i), first_local = local_origin(first, i);
        assert(same_local.x == first_local.x);
        assert(same_local.y == first_local.y);
    }
    free_layout_pipeline(first);
    first = NULL;
    free_layout_changes(&changes);

    /* A deep wire changes incidence, which grants no permission to reorder. */
    directed_edge more[] = {{0, 1}, {1, 2}, {2, 3}, {0, 3}};
    assert(!fixture_graph(4, 2, 2, parents, goals, 4, more, &next));
    assert(!build_layout_changes(&g, &next, &nm, &sm, &gm, &changes));
    layout_pipeline_result *wired = run(&next, same, &changes);
    assert(wired->order_fixed && wired->routes.wire_count == 4);
    assert(wired->routes.states_settled > 0);
    free_layout_changes(&changes);
    free_layout_pipeline(same);
    free_graph_data(&g);
    g = next;
    next = (graph_data){0};

    /* A pure authored-ID permutation keeps the order, and here the levels and
     * local placements as well. */
    uint32_t reverse[] = {3, 2, 1, 0}, swap[] = {1, 0};
    nm = map(4, 4, reverse);
    sm = map(2, 2, swap);
    gm = map(2, 2, swap);
    directed_edge reversed[] = {{3, 2}, {2, 1}, {1, 0}, {3, 0}};
    assert(!fixture_graph(4, 2, 2, parents, goals, 4, reversed, &next));
    assert(!build_layout_changes(&g, &next, &nm, &sm, &gm, &changes));
    layout_pipeline_result *permuted = run(&next, wired, &changes);
    assert(permuted->order_fixed);
    for (uint32_t i = 0; i < 4; ++i) {
        assert(permuted->levels.node_levels[reverse[i]] == wired->levels.node_levels[i]);
        coordinate_point permuted_local = local_origin(permuted, reverse[i]);
        coordinate_point wired_local = local_origin(wired, i);
        assert(permuted_local.x == wired_local.x);
        assert(permuted_local.y == wired_local.y);
    }
    /* A failing final backend cannot mutate the retained owner or publish a
     * partially constructed generation. It is called exactly once. */
    layout_pipeline_options options = default_layout_pipeline_options();
    layout_pipeline_result *failed = NULL;
    layout_pipeline_error error = {0};
    unsigned calls = 0;
    assert(build_layout_pipeline(&next, wired, &changes, &options, fail_solve, &calls, &failed,
                                 &error));
    assert(!failed && calls == 1 && error.phase == LAYOUT_SOLVE &&
           error.status == PASSAGE_NO_MEMORY);
    assert(wired->routes.wire_count == 4);
    free_layout_changes(&changes);
    free_layout_pipeline(wired);
    free_graph_data(&g);
    free_graph_data(&next);
    /* Owner's borrowed internal views remain valid after source and prior die. */
    assert(permuted->passages.source.order == &permuted->order);
    assert(permuted->passages.source.node_stage[0] == 0);
    free_layout_pipeline(permuted);
}

static void retained_order_rows(void) {
    int64_t levels[] = {0, 0, 2, 2};
    uint32_t stages[] = {0, 0, 0, 1}, goals[] = {0, 1};
    ordering_history nodes[] = {{9, 1, 0}, {4, 1, 0}, {9, 1, 0}, {0, 1, 0}};
    ordering_history ss[] = {{0, 1, 0}, {0, 1, 0}}, gg[] = {{8, 1, 0}, {3, 1, 0}};
    ordering_source source = {{4, 0, NULL}, levels, 2, 2, stages, goals, nodes, ss, gg, NULL};
    horizontal_order_result r = {0};
    int fixed = 0;
    assert(retain_horizontal_order(&source, &r, &fixed) == ORDERING_OK && fixed);
    assert(r.row_count == 2 && r.goals[0] == 1);
    assert(!memcmp(r.nodes, (uint32_t[]){1, 0, 3, 2}, 4 * sizeof(uint32_t)));
    free_horizontal_order(&r);
    nodes[0].dirty = 1;
    assert(retain_horizontal_order(&source, &r, &fixed) == ORDERING_OK && !fixed && !r.nodes);
}

int main(void) {
    graph_data empty = {0};
    assert(!fixture_graph(0, 0, 0, NULL, NULL, 0, NULL, &empty));
    layout_pipeline_result *empty_result = run(&empty, NULL, NULL);
    assert(empty_result->order_fixed && !empty_result->routes.wire_count);
    free_layout_pipeline(empty_result);
    /* The request-format mode field admits one value. */
    layout_pipeline_options options = default_layout_pipeline_options();
    layout_pipeline_error error = {LAYOUT_SOLVE, 0};
    empty_result = NULL;
    options.retain_vertical_start_order = 0;
    assert(build_layout_pipeline(&empty, NULL, NULL, &options, NULL, NULL, &empty_result, &error));
    assert(!empty_result && error.phase == LAYOUT_ANALYSIS && error.status == PASSAGE_INVALID);
    free_graph_data(&empty);
    retained_order_rows();
    sequential_edits();
    puts("retained layout pipeline: authored order, deep wire, ID permutation, "
         "failure ownership passed");
    return 0;
}
