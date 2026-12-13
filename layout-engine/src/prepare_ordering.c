#include "../headers/prepare_ordering.h"

#include <stdlib.h>

typedef struct {
    int64_t level;
    uint32_t node;
} node_level;

static int compare_levels(const void *left, const void *right){
    const node_level *a = left, *b = right;
    return (a->level > b->level) - (a->level < b->level);
}

static uint32_t edge_helper_count(uint32_t span){
    uint32_t count = span - 1;
    return count > 3 ? 3 : count;
}

void free_ordering_expansion(ordering_expansion *expansion){
    if (!expansion) return;
    free(expansion->row_levels);
    free(expansion->node_rows);
    *expansion = (ordering_expansion){0};
}

ordering_status plan_ordering_expansion(const ordering_source *source,
                                         ordering_expansion *out){
    uint32_t nodes = source->dag.vertex_count;
    uint64_t containers = (uint64_t)source->goal_count + source->stage_count;
    /* Constraint vertices reserve UINT32_MAX for the root parent. */
    if (containers + nodes >= UINT32_MAX) return ORDERING_RANGE;
#if SIZE_MAX <= UINT32_MAX
    if (nodes > SIZE_MAX / sizeof(node_level) ||
        nodes > SIZE_MAX / sizeof(int64_t) ||
        nodes > SIZE_MAX / sizeof(uint32_t)) return ORDERING_RANGE;
#endif
    ordering_status status = ORDERING_NO_MEMORY;
    ordering_expansion result = {.source = *source};
    node_level *sorted = nodes ? malloc((size_t)nodes * sizeof(*sorted)) : NULL;
    result.row_levels = nodes ? malloc((size_t)nodes * sizeof(*result.row_levels)) : NULL;
    result.node_rows = nodes ? malloc((size_t)nodes * sizeof(*result.node_rows)) : NULL;
    if (nodes && (!sorted || !result.row_levels || !result.node_rows)) goto cleanup;
    for (uint32_t n = 0; n < nodes; ++n) sorted[n] = (node_level){source->node_levels[n], n};
    if (nodes > 1) qsort(sorted, nodes, sizeof(*sorted), compare_levels);
    for (uint32_t i = 0; i < nodes; ++i) {
        if (!i || sorted[i].level != sorted[i - 1].level)
            result.row_levels[result.row_count++] = sorted[i].level;
        result.node_rows[sorted[i].node] = result.row_count - 1;
    }

    uint64_t items = nodes, connections = source->dag.edge_count;
    for (uint32_t e = 0; e < source->dag.edge_count; ++e) {
        directed_edge edge = source->dag.edges[e];
        uint32_t from = result.node_rows[edge.source], to = result.node_rows[edge.target];
        status = ORDERING_INVALID;
        if (from >= to) goto cleanup;
        uint32_t helpers = edge_helper_count(to - from);
        items += helpers;
        connections += helpers;
        status = ORDERING_RANGE;
        if (containers + items >= UINT32_MAX || connections > UINT32_MAX) goto cleanup;
    }
#if SIZE_MAX <= UINT32_MAX
    status = ORDERING_RANGE;
    if (items > SIZE_MAX / sizeof(ordering_item) ||
        connections > SIZE_MAX / sizeof(ordering_connection) ||
        source->dag.edge_count > SIZE_MAX / sizeof(uint32_t)) goto cleanup;
#endif
    result.item_count = (uint32_t)items;
    result.connection_count = (uint32_t)connections;
    *out = result;
    result = (ordering_expansion){0};
    status = ORDERING_OK;
cleanup:
    free(sorted);
    free_ordering_expansion(&result);
    return status;
}

/* A policy decision, kept here rather than in ordering feasibility/search. */
static ordering_scope helper_scope(const ordering_source *source, directed_edge edge){
    uint32_t a = source->node_stage[edge.source], b = source->node_stage[edge.target];
    if (a == b) return (ordering_scope){ORDERING_STAGE, a};
    uint32_t ga = source->stage_goal[a], gb = source->stage_goal[b];
    if (ga == gb) return (ordering_scope){ORDERING_GOAL, ga};
    return (ordering_scope){ORDERING_ROOT, 0};
}

ordering_status prepare_ordering(const ordering_expansion *expansion,
                                  uint32_t relation_count,
                                  const ordering_relation *relations,
                                  ordering_problem *out){
    const ordering_source *source = &expansion->source;
    uint32_t nodes = source->dag.vertex_count, edges = source->dag.edge_count;
    ordering_status status = ORDERING_NO_MEMORY;
    ordering_item *items = expansion->item_count
        ? malloc((size_t)expansion->item_count * sizeof(*items)) : NULL;
    ordering_connection *connections = expansion->connection_count
        ? malloc((size_t)expansion->connection_count * sizeof(*connections)) : NULL;
    uint32_t *members = edges ? malloc((size_t)edges * sizeof(*members)) : NULL;
    if ((expansion->item_count && !items) || (expansion->connection_count && !connections) ||
        (edges && !members)) goto cleanup;

    for (uint32_t n = 0; n < nodes; ++n) {
        items[n] = (ordering_item){.kind = ORDERING_NODE, .row = expansion->node_rows[n],
            .parent = {ORDERING_STAGE, source->node_stage[n]}, .node = n};
    }
    uint32_t next_item = nodes, next_connection = 0;
    for (uint32_t e = 0; e < edges; ++e) {
        directed_edge edge = source->dag.edges[e];
        ordering_scope scope = helper_scope(source, edge);
        uint32_t previous = edge.source;
        members[e] = e;
        uint32_t first = expansion->node_rows[edge.source], last = expansion->node_rows[edge.target];
        uint32_t helpers = edge_helper_count(last - first);
        for (uint32_t piece = 0; piece < helpers; ++piece) {
            uint32_t row = first + 1 + piece;
            if (helpers == 3 && piece == 2)
                row = last - 1;
            items[next_item] = (ordering_item){.kind = ORDERING_HELPER, .row = row,
                .parent = scope, .member_begin = e, .member_end = e + 1};
            connections[next_connection++] = (ordering_connection){previous, next_item, e, e + 1};
            previous = next_item++;
        }
        connections[next_connection++] = (ordering_connection){previous, edge.target, e, e + 1};
    }
    ordering_preparation prepared = {
        .row_count = expansion->row_count, .item_count = expansion->item_count,
        .connection_count = expansion->connection_count, .member_count = edges,
        .relation_count = relation_count, .row_levels = expansion->row_levels,
        .items = items, .connections = connections, .members = members, .relations = relations
    };
    status = build_ordering_problem(source, &prepared, out);
cleanup:
    free(items);
    free(connections);
    free(members);
    return status;
}
