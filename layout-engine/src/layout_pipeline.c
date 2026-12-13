#include "../headers/layout_pipeline.h"
#include "../headers/ordering_retained.h"
#include "../headers/ordering_spans.h"
#include "../headers/ordering_policy.h"
#include "../headers/simplex_assignment.h"
#include <stdlib.h>

layout_pipeline_options default_layout_pipeline_options(void) {
    layout_pipeline_options p = {default_layout_parameters(), default_passage_route_parameters(),
                                 default_passage_metric_parameters(), 1};
    p.metric.stage_padding = p.assignment.coordinates.stage_padding;
    p.metric.stage_header = p.assignment.coordinates.stage_header;
    p.metric.goal_padding = p.assignment.coordinates.goal_padding;
    p.metric.goal_header = p.assignment.coordinates.goal_header;
    p.metric.cut_straightness_weight = p.assignment.routing_cut_straightness_weight;
    return p;
}

const char *layout_pipeline_phase_name(layout_pipeline_phase phase) {
    static const char *const names[] = {
        "analysis", "levels", "order", "passages", "paths", "wire_order",
        "subdivision", "shape", "rectangles", "metric", "solve"};
    return phase < LAYOUT_PHASE_COUNT && phase >= 0 ? names[phase] : "invalid";
}

void free_layout_pipeline(layout_pipeline_result *r) {
    if (!r) return;
    free_passage_geometry(&r->geometry);
    free_passage_metric_problem(&r->metric);
    free_passage_rectangles(&r->rectangles);
    free_passage_shape(&r->shape);
    free_passage_subdivision(&r->subdivision);
    free_passage_wire_order(&r->wires);
    free_passage_routes(&r->routes);
    free_passage_graph(&r->passages);
    free(r->node_sizes);
    free(r->semantic_edges);
    free_horizontal_order(&r->order);
    free_hierarchical_assignment_dirt(&r->level_dirt);
    free_hierarchical_assignment_result(&r->levels);
    free_layout_hierarchy(&r->hierarchy);
    free_rank_relation(&r->rank);
    free(r);
}

static int analyze(const graph_data *g, layout_pipeline_result *r) {
    if (build_rank_relation(g, &r->rank)) return 1;
    uint32_t *node_stage =
        g->nodeArrLen ? malloc((size_t)g->nodeArrLen * sizeof(*node_stage)) : NULL;
    uint32_t *stage_goal =
        g->stageArrLen ? malloc((size_t)g->stageArrLen * sizeof(*stage_goal)) : NULL;
    if ((g->nodeArrLen && !node_stage) || (g->stageArrLen && !stage_goal)) {
        free(node_stage);
        free(stage_goal);
        return 1;
    }
    for (uint32_t i = 0; i < g->nodeArrLen; ++i) node_stage[i] = g->nodeArr[i].parent_stage;
    for (uint32_t i = 0; i < g->stageArrLen; ++i) stage_goal[i] = g->stageArr[i].parent_goal;
    int status = build_layout_hierarchy(
        (directed_graph_view){g->nodeArrLen, g->edgeArrLen, r->rank.arcs}, g->stageArrLen,
        node_stage, g->goalArrLen, stage_goal, &r->hierarchy);
    free(node_stage);
    free(stage_goal);
    return status;
}

static ordering_status assign_order(layout_pipeline_result *r,
                                    const layout_order_history *history) {
    const layout_parameters *p = &r->options.assignment;
    ordering_source source = {.dag = r->hierarchy.nodes_by_stage.graph,
                              .node_levels = r->levels.node_levels,
                              .stage_count = r->hierarchy.nodes_by_stage.part_count,
                              .goal_count = r->hierarchy.nodes_by_goal.part_count,
                              .node_stage = r->hierarchy.nodes_by_stage.part_of,
                              .stage_goal = r->hierarchy.stage_goal,
                              .nodes = history->nodes,
                              .stages = history->stages,
                              .goals = history->goals,
                              .node_history_chains = history->node_chains};
    ordering_status status = retain_horizontal_order(&source, &r->order, &r->order_fixed);
    if (status != ORDERING_OK || r->order_fixed) return status;
    ordering_expansion expansion = {0};
    ordering_problem problem = {0};
    ordering_constraints constraints = {0};
    ordering_span_index index = {0};
    ordering_span_result result = {0};
    ordering_policy_options options = {
        .preferences = {p->search_pair_cells, p->search_incidence_pairs, p->search_graph_arcs},
        .exact = {p->search_exact_children, p->search_exact_bytes, p->search_exact_trials},
        .forster_visits = p->search_forster_visits};
    status = plan_ordering_expansion(&source, &expansion);
    if (status != ORDERING_OK) goto cleanup;
    status = prepare_ordering(&expansion, 0, NULL, &problem);
    if (status != ORDERING_OK) goto cleanup;
    status = build_ordering_constraints(&problem, &constraints);
    if (status != ORDERING_OK) goto cleanup;
    status = build_ordering_span_index(&constraints, &index);
    if (status != ORDERING_OK) goto cleanup;
    status = search_ordering_spans(
        &index, (ordering_search_options){p->search_sweeps, p->search_candidates},
        p->search_policy == ORDERING_POLICY_EXACT ? propose_ordering_exact
                                                  : propose_ordering_forster,
        &options, NULL, NULL, &result);
    if (status == ORDERING_OK) status = project_horizontal_order(&result.search.state, &r->order);
cleanup:
    free_ordering_span_result(&result);
    free_ordering_span_index(&index);
    free_ordering_constraints(&constraints);
    free_ordering_problem(&problem);
    free_ordering_expansion(&expansion);
    return status;
}

static passage_status prepare_passages(const graph_data *g, layout_pipeline_result *r) {
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)g->nodeArrLen > SIZE_MAX / sizeof(coordinate_size) ||
        (uint64_t)g->edgeArrLen > SIZE_MAX / sizeof(directed_edge))
        return PASSAGE_RANGE;
#endif
    r->semantic_edges =
        g->edgeArrLen ? malloc((size_t)g->edgeArrLen * sizeof(*r->semantic_edges)) : NULL;
    r->node_sizes = g->nodeArrLen ? malloc((size_t)g->nodeArrLen * sizeof(*r->node_sizes)) : NULL;
    if ((g->edgeArrLen && !r->semantic_edges) || (g->nodeArrLen && !r->node_sizes))
        return PASSAGE_NO_MEMORY;
    for (uint32_t i = 0; i < g->edgeArrLen; ++i)
        r->semantic_edges[i] = (directed_edge){g->edgeArr[i].bottom, g->edgeArr[i].top};
    for (uint32_t i = 0; i < g->nodeArrLen; ++i)
        r->node_sizes[i] = (coordinate_size){r->options.assignment.coordinates.node_width,
                                             r->options.assignment.coordinates.node_height};
    passage_source source = {&r->order,
                             r->hierarchy.nodes_by_stage.part_of,
                             r->hierarchy.stage_goal,
                             {g->nodeArrLen, g->edgeArrLen, r->semantic_edges}};
    return build_passage_graph(&source, &r->passages);
}

int build_layout_pipeline(const graph_data *g, const layout_pipeline_result *previous,
                          const layout_changes *changes, const layout_pipeline_options *options,
                          layout_metric_solver solve, void *context, layout_pipeline_result **out,
                          layout_pipeline_error *error) {
    layout_pipeline_result *r = calloc(1, sizeof(*r));
    layout_level_history levels = {0};
    layout_order_history order = {0};
    int status = PASSAGE_NO_MEMORY;
    layout_pipeline_phase phase = LAYOUT_ANALYSIS;
    if (!r) goto cleanup;
    r->options = *options;
    if (!!previous != !!changes || options->retain_vertical_start_order != 1 ||
        (options->assignment.search_policy != ORDERING_POLICY_FORSTER &&
         options->assignment.search_policy != ORDERING_POLICY_EXACT)) {
        status = PASSAGE_INVALID;
        goto cleanup;
    }
#define RUN(which, operation)                                                                      \
    do {                                                                                           \
        phase = (which);                                                                           \
        status = (int)(operation);                                                                 \
        if (status) goto cleanup;                                                                  \
    } while (0)
    RUN(LAYOUT_ANALYSIS, analyze(g, r));
    /* History mapping belongs to the phase consuming it. */
    if (previous)
        RUN(LAYOUT_LEVELS,
            build_layout_start_order_history(changes, &previous->hierarchy, &r->hierarchy,
                                             &previous->levels, &levels));
    RUN(LAYOUT_LEVELS,
        assign_start_ordered_hierarchical_levels(&r->hierarchy, &options->assignment,
                                                 assign_levels_simplex, &levels.view, &r->levels,
                                                 &r->level_dirt));
    if (previous)
        RUN(LAYOUT_ORDER,
            build_layout_start_order_horizontal_history(changes, &previous->order, &order));
    RUN(LAYOUT_ORDER, assign_order(r, &order));
    RUN(LAYOUT_PASSAGES, prepare_passages(g, r));
    RUN(LAYOUT_PATHS, route_passage_wires(&r->passages, &options->routing, &r->routes));
    RUN(LAYOUT_WIRE_ORDER, order_passage_wires(&r->passages, &r->routes, &r->wires));
    RUN(LAYOUT_SUBDIVISION, subdivide_passage_wires(&r->passages, &r->wires, &r->subdivision));
    RUN(LAYOUT_SHAPE, solve_passage_shape_after(&r->subdivision,
        previous ? &previous->subdivision : NULL, previous ? &previous->shape : NULL, &r->shape));
    RUN(LAYOUT_RECTANGLES, dissect_passage_faces(&r->subdivision, &r->shape, &r->rectangles));
    RUN(LAYOUT_METRIC, build_passage_metric_problem(&r->passages, &r->wires, &r->rectangles,
                                                    r->node_sizes, &options->metric, &r->metric));
    RUN(LAYOUT_SOLVE,
        solve ? solve(context, &r->passages, &r->wires, &r->rectangles, &r->metric, &r->geometry)
              : solve_passage_coordinates(&r->passages, &r->metric, &r->geometry));
#undef RUN
    *out = r;
    r = NULL;
cleanup:
    if (error) *error = (layout_pipeline_error){phase, status};
    free_layout_order_history(&order);
    free_layout_level_history(&levels);
    free_layout_pipeline(r);
    return status != 0;
}
