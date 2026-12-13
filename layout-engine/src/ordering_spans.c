#include "../headers/ordering_spans.h"

#include <stdlib.h>
#include <string.h>

static uint32_t parent_slot(const ordering_span_index *index, uint32_t vertex){
    uint32_t parent = index->constraints->parent[vertex];
    return parent == UINT32_MAX ? index->parent_count - 1 : parent;
}

static ordering_scope edge_scope(const ordering_source *source, directed_edge edge){
    uint32_t a = source->node_stage[edge.source], b = source->node_stage[edge.target];
    if (a == b) return (ordering_scope){ORDERING_STAGE, a};
    uint32_t ga = source->stage_goal[a], gb = source->stage_goal[b];
    if (ga == gb) return (ordering_scope){ORDERING_GOAL, ga};
    return (ordering_scope){ORDERING_ROOT, 0};
}

static uint32_t span_piece_count(uint32_t span){
    uint32_t count = span - 1;
    return count > 3 ? 3 : count;
}

/* Each stub belongs to the union of its endpoints' nonroot ancestors; each
 * middle event belongs to its item's ancestors. Two passes count, then fill
 * parent-grouped sparse slices. Scanning the original gap slices preserves
 * both gap order and each filtered member order without a parent-by-row table. */
static ordering_status build_scope_lists(ordering_span_index *index){
    const ordering_problem *problem = index->constraints->problem;
    uint32_t root = index->parent_count - 1, rows = problem->row_count;
    if (!index->stub_count) return ORDERING_OK;
    typedef struct {
        uint32_t next[4]; /* gap, stub, enter, leave */
        uint32_t last_gap, last_stub;
    } scope_cursor;
    if ((uint64_t)root * sizeof(scope_cursor) > SIZE_MAX)
        return ORDERING_RANGE;
    scope_cursor *cursor = root ? calloc(root, sizeof(*cursor)) : NULL;
    index->scope_offsets = calloc((size_t)index->parent_count + 1, sizeof(*index->scope_offsets));
    ordering_status status = ORDERING_NO_MEMORY;
    if ((root && !cursor) || !index->scope_offsets) goto cleanup;
    for (unsigned pass = 0; pass < 2; ++pass) {
        for (uint32_t p = 0; p < root; ++p)
            cursor[p].last_gap = cursor[p].last_stub = UINT32_MAX;
        for (uint32_t gap = 0; gap < rows; ++gap) {
            const uint32_t *offsets[] = {index->stub_offsets, index->enter_offsets,
                index->leave_offsets};
            for (unsigned kind = 0; kind < 3; ++kind) {
                for (uint32_t e = offsets[kind][gap]; e < offsets[kind][gap + 1]; ++e) {
                    unsigned endpoints = kind == 0 ? 2 : 1;
                    for (unsigned endpoint = 0; endpoint < endpoints; ++endpoint) {
                        uint32_t item = kind == 0
                            ? (endpoint ? index->stubs[e].target : index->stubs[e].source)
                            : (kind == 1 ? index->enter_items[e] : index->leave_items[e]);
                        for (uint32_t p = index->constraints->parent[root + item];
                             p != UINT32_MAX; p = index->constraints->parent[p]) {
                            scope_cursor *c = &cursor[p];
                            /* Shared ancestors see a stub once, even when both
                             * endpoints are inside the same scope. */
                            if (kind == 0 && c->last_stub == e) continue;
                            if (kind == 0) c->last_stub = e;
                            if (c->last_gap != gap) {
                                if (pass) index->scope_gaps[c->next[0]] =
                                    (ordering_span_scope_gap){c->next[1], c->next[2], c->next[3]};
                                ++c->next[0];
                                c->last_gap = gap;
                            }
                            if (pass) {
                                uint32_t *members = kind == 0 ? index->scope_stub_ids
                                    : kind == 1 ? index->scope_enter_items : index->scope_leave_items;
                                members[c->next[kind + 1]] = kind == 0 ? e : item;
                            }
                            ++c->next[kind + 1];
                        }
                    }
                }
            }
        }
        if (pass) break;
        uint64_t totals[4] = {0};
        for (uint32_t p = 0; p < root; ++p) {
            index->scope_offsets[p] = (uint32_t)totals[0];
            for (unsigned kind = 0; kind < 4; ++kind) {
                uint32_t count = cursor[p].next[kind];
                cursor[p].next[kind] = (uint32_t)totals[kind];
                totals[kind] += count;
                if (totals[kind] > UINT32_MAX) { status = ORDERING_RANGE; goto cleanup; }
            }
        }
        index->scope_offsets[root] = index->scope_offsets[root + 1] = (uint32_t)totals[0];
        if ((totals[0] + 1) * sizeof(*index->scope_gaps) > SIZE_MAX ||
            totals[1] * sizeof(uint32_t) > SIZE_MAX ||
            totals[2] * sizeof(uint32_t) > SIZE_MAX ||
            totals[3] * sizeof(uint32_t) > SIZE_MAX) { status = ORDERING_RANGE; goto cleanup; }
        index->scope_gaps = malloc((size_t)(totals[0] + 1) * sizeof(*index->scope_gaps));
        index->scope_stub_ids = totals[1] ? malloc((size_t)totals[1] * sizeof(*index->scope_stub_ids)) : NULL;
        index->scope_enter_items = totals[2] ? malloc((size_t)totals[2] * sizeof(*index->scope_enter_items)) : NULL;
        index->scope_leave_items = totals[3] ? malloc((size_t)totals[3] * sizeof(*index->scope_leave_items)) : NULL;
        if (!index->scope_gaps || (totals[1] && !index->scope_stub_ids) ||
            (totals[2] && !index->scope_enter_items) || (totals[3] && !index->scope_leave_items)) goto cleanup;
        index->scope_gaps[totals[0]] = (ordering_span_scope_gap){
            (uint32_t)totals[1], (uint32_t)totals[2], (uint32_t)totals[3]};
    }
    status = ORDERING_OK;
cleanup:
    free(cursor);
    return status;
}

void free_ordering_span_index(ordering_span_index *index){
    if (!index) return;
    free(index->child_offsets); free(index->children); free(index->child_id);
    free(index->precedence_offsets); free(index->precedences);
    free(index->last_row); free(index->edge_span);
    free(index->stubs); free(index->stub_offsets);
    free(index->enter_offsets); free(index->enter_items);
    free(index->leave_offsets); free(index->leave_items);
    free(index->scope_offsets); free(index->scope_gaps); free(index->scope_stub_ids);
    free(index->scope_enter_items); free(index->scope_leave_items);
    *index = (ordering_span_index){0};
}

ordering_status build_ordering_span_index(const ordering_constraints *constraints,
                                           ordering_span_index *out){
    const ordering_problem *problem = constraints->problem;
    const ordering_source *source = &problem->source;
    uint32_t nodes = source->dag.vertex_count, edges = source->dag.edge_count;
    uint32_t items = problem->item_count, rows = problem->row_count;
    uint32_t containers = source->goal_count + source->stage_count;
    if (items < nodes || constraints->vertex_count != containers + items)
        return ORDERING_INVALID;
    ordering_status status = ORDERING_NO_MEMORY;
    ordering_span_index result = {.constraints=constraints, .parent_count=containers + 1,
        .stub_count=problem->connection_count};
    uint32_t *next = NULL;
    unsigned char *seen = NULL; /* Helper counts, then boundary-stub masks per edge. */
    uint64_t cursor_count = (uint64_t)result.parent_count > rows ? result.parent_count : rows;
    if (((uint64_t)result.parent_count + 1) * sizeof(uint32_t) > SIZE_MAX ||
        ((uint64_t)rows + 1) * sizeof(uint32_t) > SIZE_MAX ||
        (uint64_t)constraints->vertex_count * sizeof(uint32_t) > SIZE_MAX ||
        (uint64_t)constraints->relation_count * sizeof(directed_edge) > SIZE_MAX ||
        (uint64_t)items * sizeof(uint32_t) > SIZE_MAX ||
        (uint64_t)edges * sizeof(uint32_t) > SIZE_MAX ||
        (uint64_t)result.stub_count * sizeof(ordering_span_stub) > SIZE_MAX)
        return ORDERING_RANGE;
    result.child_offsets = calloc((size_t)result.parent_count + 1, sizeof(*result.child_offsets));
    result.children = constraints->vertex_count ? malloc((size_t)constraints->vertex_count * sizeof(*result.children)) : NULL;
    result.child_id = constraints->vertex_count ? malloc((size_t)constraints->vertex_count * sizeof(*result.child_id)) : NULL;
    result.precedence_offsets = calloc((size_t)result.parent_count + 1, sizeof(*result.precedence_offsets));
    result.precedences = constraints->relation_count
        ? malloc((size_t)constraints->relation_count * sizeof(*result.precedences)) : NULL;
    result.last_row = items ? malloc((size_t)items * sizeof(*result.last_row)) : NULL;
    result.edge_span = edges ? malloc((size_t)edges * sizeof(*result.edge_span)) : NULL;
    result.stubs = result.stub_count ? malloc((size_t)result.stub_count * sizeof(*result.stubs)) : NULL;
    result.stub_offsets = calloc((size_t)rows + 1, sizeof(*result.stub_offsets));
    result.enter_offsets = calloc((size_t)rows + 1, sizeof(*result.enter_offsets));
    result.leave_offsets = calloc((size_t)rows + 1, sizeof(*result.leave_offsets));
    next = cursor_count ? malloc((size_t)cursor_count * sizeof(*next)) : NULL;
    seen = edges ? calloc(edges, sizeof(*seen)) : NULL;
    if (!result.child_offsets || !result.precedence_offsets || !result.stub_offsets ||
        !result.enter_offsets || !result.leave_offsets ||
        (constraints->vertex_count && (!result.children || !result.child_id)) ||
        (constraints->relation_count && !result.precedences) ||
        (items && !result.last_row) || (edges && (!result.edge_span || !seen)) ||
        (result.stub_count && !result.stubs) || (cursor_count && !next)) goto cleanup;

    status = ORDERING_INVALID;
    for (uint32_t e = 0; e < edges; ++e) result.edge_span[e] = UINT32_MAX;
    for (uint32_t i = 0; i < nodes; ++i) {
        if (problem->items[i].kind != ORDERING_NODE || problem->items[i].node != i) goto cleanup;
        result.last_row[i] = problem->items[i].row;
    }
    for (uint32_t i = nodes; i < items; ++i) {
        const ordering_item *item = &problem->items[i];
        if (item->kind != ORDERING_HELPER || item->member_end - item->member_begin != 1) goto cleanup;
        uint32_t e = problem->members[item->member_begin];
        directed_edge edge = source->dag.edges[e];
        uint32_t first = problem->items[edge.source].row, last = problem->items[edge.target].row;
        ordering_scope scope = edge_scope(source, edge);
        if (last <= first || last - first < 2 ||
            item->parent.kind != scope.kind || item->parent.id != scope.id)
            goto cleanup;
        uint32_t count = span_piece_count(last - first), piece = seen[e];
        if (piece >= count) goto cleanup;
        if (!piece) result.edge_span[e] = i;
        else if (result.edge_span[e] + piece != i) goto cleanup;
        uint32_t start = first + 1 + piece, end = start;
        if (count == 3 && piece == 1) end = last - 2;
        else if (count == 3 && piece == 2) start = end = last - 1;
        if (item->row != start) goto cleanup;
        ++seen[e];
        result.last_row[i] = end;
        if (item->row < result.last_row[i]) {
            ++result.enter_offsets[item->row + 1];
            ++result.leave_offsets[result.last_row[i] + 1];
        }
    }
    uint64_t expected = edges;
    for (uint32_t e = 0; e < edges; ++e) {
        directed_edge edge = source->dag.edges[e];
        uint32_t first = problem->items[edge.source].row, last = problem->items[edge.target].row;
        if (last <= first) goto cleanup;
        uint32_t count = span_piece_count(last - first);
        if (seen[e] != count) goto cleanup;
        expected += count;
        seen[e] = 0;
    }
    if (expected != result.stub_count) goto cleanup;
    for (uint32_t c = 0; c < problem->connection_count; ++c) {
        ordering_connection connection = problem->connections[c];
        if (connection.member_end - connection.member_begin != 1) goto cleanup;
        uint32_t e = problem->members[connection.member_begin], bit = 1;
        directed_edge edge = source->dag.edges[e];
        uint32_t first = problem->items[edge.source].row, last = problem->items[edge.target].row;
        uint32_t count = span_piece_count(last - first), span = result.edge_span[e], gap = first;
        if (!count) {
            if (connection.source != edge.source || connection.target != edge.target) goto cleanup;
        } else if (connection.source == edge.source && connection.target == span) {
            bit = 1;
        } else if (connection.source >= span && connection.source - span < count) {
            uint32_t piece = connection.source - span;
            uint32_t target = piece + 1 < count ? connection.source + 1 : edge.target;
            if (connection.target != target) goto cleanup;
            bit = 1U << (piece + 1); gap = result.last_row[connection.source];
        } else goto cleanup;
        if (seen[e] & bit) goto cleanup;
        seen[e] |= (unsigned char)bit;
        ++result.stub_offsets[gap + 1];
    }
    for (uint32_t e = 0; e < edges; ++e) {
        directed_edge edge = source->dag.edges[e];
        uint32_t span = problem->items[edge.target].row - problem->items[edge.source].row;
        uint32_t count = span_piece_count(span);
        if (seen[e] != (1U << (count + 1)) - 1) goto cleanup;
    }

    for (uint32_t v = 0; v < constraints->vertex_count; ++v)
        ++result.child_offsets[parent_slot(&result, v) + 1];
    for (uint32_t p = 0; p < result.parent_count; ++p) {
        result.child_offsets[p + 1] += result.child_offsets[p]; next[p] = result.child_offsets[p];
    }
    for (uint32_t v = 0; v < constraints->vertex_count; ++v) {
        uint32_t p = parent_slot(&result, v), slot = next[p]++;
        result.children[slot] = v; result.child_id[v] = slot - result.child_offsets[p];
    }
    for (uint32_t e = 0; e < constraints->relation_count; ++e)
        ++result.precedence_offsets[parent_slot(&result, constraints->arcs[e].source) + 1];
    for (uint32_t p = 0; p < result.parent_count; ++p)
        result.precedence_offsets[p + 1] += result.precedence_offsets[p];
    memcpy(next, result.precedence_offsets, (size_t)result.parent_count * sizeof(*next));
    for (uint32_t e = 0; e < constraints->relation_count; ++e) {
        directed_edge arc = constraints->arcs[e];
        result.precedences[next[parent_slot(&result, arc.source)]++] =
            (directed_edge){result.child_id[arc.source], result.child_id[arc.target]};
    }
    for (uint32_t r = 0; r < rows; ++r) {
        result.stub_offsets[r + 1] += result.stub_offsets[r]; next[r] = result.stub_offsets[r];
        result.enter_offsets[r + 1] += result.enter_offsets[r];
        result.leave_offsets[r + 1] += result.leave_offsets[r];
    }
    for (uint32_t c = 0; c < problem->connection_count; ++c) {
        ordering_connection connection = problem->connections[c];
        uint32_t gap = problem->items[connection.source].kind == ORDERING_HELPER
            ? result.last_row[connection.source] : problem->items[connection.source].row;
        result.stubs[next[gap]++] = (ordering_span_stub){connection.source, connection.target};
    }
    uint32_t middle_count = result.enter_offsets[rows];
    status = ORDERING_NO_MEMORY;
    result.enter_items = middle_count ? malloc((size_t)middle_count * sizeof(*result.enter_items)) : NULL;
    result.leave_items = middle_count ? malloc((size_t)middle_count * sizeof(*result.leave_items)) : NULL;
    if (middle_count && (!result.enter_items || !result.leave_items)) goto cleanup;
    if (rows) memcpy(next, result.enter_offsets, (size_t)rows * sizeof(*next));
    for (uint32_t i = nodes; i < items; ++i)
        if (problem->items[i].row < result.last_row[i]) result.enter_items[next[problem->items[i].row]++] = i;
    if (rows) memcpy(next, result.leave_offsets, (size_t)rows * sizeof(*next));
    for (uint32_t i = nodes; i < items; ++i)
        if (problem->items[i].row < result.last_row[i]) result.leave_items[next[result.last_row[i]]++] = i;
    status = build_scope_lists(&result);
    if (status != ORDERING_OK) goto cleanup;
    *out = result;
    result = (ordering_span_index){0};
    status = ORDERING_OK;
cleanup:
    free(next); free(seen); free_ordering_span_index(&result);
    return status;
}

static void emit_leaves(const ordering_span_index *index, const uint32_t *children,
                         uint32_t parent, uint32_t *next, uint32_t *order, uint32_t *rank){
    uint32_t base = index->parent_count - 1;
    for (uint32_t i = index->child_offsets[parent]; i < index->child_offsets[parent + 1]; ++i) {
        uint32_t child = children[i];
        if (child < base) emit_leaves(index, children, child, next, order, rank);
        else {
            uint32_t item = child - base;
            order[*next] = item; rank[item] = (*next)++;
        }
    }
}

void ordering_span_leaf_order(const ordering_span_index *index, const uint32_t *children,
                              uint32_t *order, uint32_t *rank){
    uint32_t next = 0;
    emit_leaves(index, children, index->parent_count - 1, &next, order, rank);
}

static void emit_rows(const ordering_span_index *index, const uint32_t *children,
                       uint32_t parent, uint32_t *next, ordering_state *state){
    uint32_t base = index->parent_count - 1;
    for (uint32_t i = index->child_offsets[parent]; i < index->child_offsets[parent + 1]; ++i) {
        uint32_t child = children[i];
        if (child < base) emit_rows(index, children, child, next, state);
        else {
            uint32_t item = child - base, row = state->problem->items[item].row;
            state->items[next[row]++] = item;
        }
    }
}

static ordering_status project_tree(const ordering_span_index *index, const uint32_t *children,
                                     ordering_state *out){
    const ordering_problem *problem = index->constraints->problem;
    uint32_t goals = problem->source.goal_count, stages = problem->source.stage_count;
    ordering_state result = {.problem=problem};
    ordering_status status = ORDERING_NO_MEMORY;
    uint32_t *next = problem->row_count ? malloc((size_t)problem->row_count * sizeof(*next)) : NULL;
    result.goals = goals ? malloc((size_t)goals * sizeof(*result.goals)) : NULL;
    result.stages = stages ? malloc((size_t)stages * sizeof(*result.stages)) : NULL;
    result.items = problem->item_count ? malloc((size_t)problem->item_count * sizeof(*result.items)) : NULL;
    if ((problem->row_count && !next) || (goals && !result.goals) ||
        (stages && !result.stages) || (problem->item_count && !result.items)) goto cleanup;
    uint32_t root = index->parent_count - 1, write = 0;
    for (uint32_t i = index->child_offsets[root]; i < index->child_offsets[root + 1]; ++i)
        if (children[i] < goals) result.goals[write++] = children[i];
    for (uint32_t g = 0; g < goals; ++g) {
        write = problem->stage_offsets[g];
        for (uint32_t i = index->child_offsets[g]; i < index->child_offsets[g + 1]; ++i)
            if (children[i] < root) result.stages[write++] = children[i] - goals;
    }
    if (problem->row_count) memcpy(next, problem->row_offsets, (size_t)problem->row_count * sizeof(*next));
    emit_rows(index, children, root, next, &result);
    status = check_ordering_feasibility(index->constraints, &result);
    if (status == ORDERING_OK) { *out = result; result = (ordering_state){0}; }
cleanup:
    free(next); free_ordering_state(&result);
    return status;
}

void free_ordering_span_result(ordering_span_result *result){
    if (!result) return;
    free_ordering_search_result(&result->search); free(result->children);
    *result = (ordering_span_result){0};
}

typedef struct {
    uint64_t score, generation;
} scoped_score;

typedef struct {
    const ordering_span_index *index;
    ordering_proposal_function propose;
    void *proposal_context;
    ordering_trial_function observe;
    void *observer_context;
    ordering_span_result *result;
    uint32_t *trial, *order, *positions, *seed, *proposal_rank;
    uint32_t *active_edges;
    uint32_t active_edge_count;
    local_ordering_incidence *incidences;
    uint32_t fixed_row, fixed_accepted, fixed_position_count;
    unsigned char fixed_positions_valid;
    unsigned char *active;
    ordering_span_score_workspace scoring;
    scoped_score *scoped;
    /* One exact rejected child order per parent, invalidated by every accept. */
    uint32_t *last_rejected_order;
    uint64_t *last_rejected_generation;
} span_search_work;

/* The path has exactly one conceptual occurrence on every endpoint/interior
 * row. Its at most three consecutive helper identities partition the interior. */
static uint32_t edge_item(const ordering_span_index *index, uint32_t edge_id, uint32_t row){
    const ordering_problem *problem = index->constraints->problem;
    directed_edge edge = problem->source.dag.edges[edge_id];
    if (row == problem->items[edge.source].row) return edge.source;
    if (row == problem->items[edge.target].row) return edge.target;
    uint32_t item = index->edge_span[edge_id];
    while (index->last_row[item] < row) ++item;
    return item;
}

static uint32_t child_of_item(const ordering_span_index *index, uint32_t parent, uint32_t item){
    uint32_t root = index->parent_count - 1, vertex = root + item;
    for (;;) {
        uint32_t p = parent_slot(index, vertex);
        if (p == parent) return index->child_id[vertex];
        if (p == root) return UINT32_MAX;
        vertex = p;
    }
}

/* One full edge scan per gap; local extraction then visits only crossing edges.
 * Scratch is O(E), independent of the total length of all edge spans. */
static void incident_parents(span_search_work *work, uint32_t gap, uint32_t row){
    const ordering_span_index *index = work->index;
    const ordering_problem *problem = index->constraints->problem;
    uint32_t root = index->parent_count - 1;
    memset(work->active, 0, index->parent_count);
    work->active_edge_count = 0;
    for (uint32_t e = 0; e < problem->source.dag.edge_count; ++e) {
        directed_edge edge = problem->source.dag.edges[e];
        if (problem->items[edge.source].row > gap || problem->items[edge.target].row <= gap) continue;
        /* Retain DAG edge order for every parent's local incidence list. */
        work->active_edges[work->active_edge_count++] = e;
        uint32_t parent = parent_slot(index, root + edge_item(index, e, row));
        work->active[parent] = 1;
        while (parent != root) {
            parent = parent_slot(index, parent); work->active[parent] = 1;
        }
    }
}

static local_ordering_problem extract_local(span_search_work *work, uint32_t parent,
                                             uint32_t row, int predecessors){
    const ordering_span_index *index = work->index;
    const ordering_problem *problem = index->constraints->problem;
    uint32_t fixed = predecessors ? row - 1 : row + 1;
    uint32_t begin = index->child_offsets[parent], count = index->child_offsets[parent + 1] - begin;
    uint32_t precedence_begin = index->precedence_offsets[parent];
    local_ordering_problem result = {.child_count=count, .initial_order=work->seed,
        .incidences=work->incidences,
        .precedences=index->precedences ? index->precedences + precedence_begin : NULL,
        .precedence_count=index->precedence_offsets[parent + 1] - precedence_begin};
    if (!work->fixed_positions_valid || work->fixed_row != fixed ||
        work->fixed_accepted != work->result->search.accepted) {
        /* Reuse the rank output as fixed-row ordinal storage after DFS finishes. */
        ordering_span_leaf_order(index, work->result->children, work->order, work->positions);
        work->fixed_position_count = 0;
        for (uint32_t i = 0; i < problem->item_count; ++i) {
            uint32_t item = work->order[i];
            work->positions[item] = problem->items[item].row <= fixed && index->last_row[item] >= fixed
                ? work->fixed_position_count++ : UINT32_MAX;
        }
        work->fixed_row = fixed;
        work->fixed_accepted = work->result->search.accepted;
        work->fixed_positions_valid = 1;
    }
    result.position_count = work->fixed_position_count;
    for (uint32_t i = 0; i < count; ++i)
        work->seed[i] = index->child_id[work->result->children[begin + i]];
    for (uint32_t i = 0; i < work->active_edge_count; ++i) {
        uint32_t e = work->active_edges[i];
        uint32_t child = child_of_item(index, parent, edge_item(index, e, row));
        if (child != UINT32_MAX)
            work->incidences[result.incidence_count++] = (local_ordering_incidence){child,
                work->positions[edge_item(index, e, fixed)], 1};
    }
    return result;
}

static ordering_status try_parent(span_search_work *work, uint32_t parent,
                                   uint32_t row, int predecessors){
    const ordering_span_index *index = work->index;
    const ordering_problem *problem = index->constraints->problem;
    ordering_search_result *search = &work->result->search;
    uint32_t goals = problem->source.goal_count, root = index->parent_count - 1;
    ordering_scope scope = parent == root ? (ordering_scope){ORDERING_ROOT, 0}
        : parent < goals ? (ordering_scope){ORDERING_GOAL, parent}
        : (ordering_scope){ORDERING_STAGE, parent - goals};
    ordering_sibling_trial record = {.parent=scope, .sweep=search->sweeps, .row=row,
        .predecessors=predecessors, .before=search->score};
    uint32_t *order = NULL;
    ordering_status status = ORDERING_OK;
    local_ordering_problem local = extract_local(work, parent, row, predecessors);
    record.children = local.child_count; record.incidences = local.incidence_count;
    record.precedences = local.precedence_count;
    if (local.child_count < 2 || local.incidence_count < 2) goto cleanup;
    local_ordering_status proposed = work->propose(&local, work->proposal_context, &order);
    if (proposed == LOCAL_ORDERING_LIMIT) { record.outcome = ORDERING_TRIAL_LOCAL_LIMIT; goto cleanup; }
    if (proposed != LOCAL_ORDERING_OK) {
        status = proposed == LOCAL_ORDERING_NO_MEMORY ? ORDERING_NO_MEMORY
            : proposed == LOCAL_ORDERING_RANGE ? ORDERING_RANGE : ORDERING_INVALID;
        goto cleanup;
    }
    record.outcome = ORDERING_TRIAL_SEED;
    if (!memcmp(order, work->seed, (size_t)local.child_count * sizeof(*order))) goto cleanup;
    for (uint32_t i = 0; i < local.child_count; ++i) work->proposal_rank[i] = UINT32_MAX;
    for (uint32_t i = 0; i < local.child_count; ++i) {
        if (order[i] >= local.child_count || work->proposal_rank[order[i]] != UINT32_MAX) {
            status = ORDERING_INVALID; goto cleanup;
        }
        work->proposal_rank[order[i]] = i;
    }
    ++search->candidates;
    for (uint32_t e = 0; e < local.precedence_count; ++e) {
        directed_edge edge = local.precedences[e];
        if (work->proposal_rank[edge.source] >= work->proposal_rank[edge.target]) {
            record.outcome = ORDERING_TRIAL_INFEASIBLE;
            goto cleanup;
        }
    }
    uint32_t vertices = index->constraints->vertex_count, begin = index->child_offsets[parent];
    uint64_t generation = (uint64_t)search->accepted + 1;
    if (!work->observe && work->last_rejected_generation[parent] == generation &&
        !memcmp(work->last_rejected_order + begin, order,
                (size_t)local.child_count * sizeof(*order))) {
        ++search->feasible;
        record.outcome = ORDERING_TRIAL_REJECTED;
        goto cleanup;
    }
    if (vertices) memcpy(work->trial, work->result->children, (size_t)vertices * sizeof(*work->trial));
    for (uint32_t i = 0; i < local.child_count; ++i) work->trial[begin + i] = index->children[begin + order[i]];
    uint64_t score;
    if (parent == root)
        score = score_ordering_span_scope_capped_work(index, work->trial, parent,
                    &work->scoring, work->observe ? UINT64_MAX : search->score);
    else {
        /* A rejected candidate leaves the accepted tree unchanged. Cache only
         * that tree's contribution, independently of the row being visited.
         * Any accepted permutation invalidates all entries conservatively.
         * Offset in uint64 keeps zero as the never-computed generation. */
        scoped_score *old = &work->scoped[parent];
        if (old->generation != generation) {
            old->score = score_ordering_span_scope_work(index, work->result->children,
                                                        parent, &work->scoring);
            old->generation = generation;
        }
        /* The unchanged contribution cancels. A scoped score at least old's
         * cannot improve the complete score. Observers still receive exact
         * rejected scores, so keep their existing full diagnostic traversal. */
        uint64_t after = score_ordering_span_scope_capped_work(index, work->trial, parent,
                            &work->scoring, work->observe ? UINT64_MAX : old->score);
        score = search->score - old->score + after;
    }
    record.trial_score = score; record.outcome = ORDERING_TRIAL_REJECTED;
    ++search->feasible;
    if (score < search->score) {
        uint32_t *old = work->result->children;
        work->result->children = work->trial; work->trial = old;
        search->score = score; ++search->accepted;
        record.outcome = ORDERING_TRIAL_ACCEPTED;
    } else if (!work->observe) {
        memcpy(work->last_rejected_order + begin, order,
               (size_t)local.child_count * sizeof(*order));
        work->last_rejected_generation[parent] = generation;
    }
cleanup:
    record.after = search->score;
    if (status == ORDERING_OK && work->observe) status = work->observe(&record, work->observer_context);
    free(order);
    return status;
}

ordering_status search_ordering_spans(const ordering_span_index *index,
                                       ordering_search_options options,
                                       ordering_proposal_function propose, void *proposal_context,
                                       ordering_trial_function observe, void *observer_context,
                                       ordering_span_result *out){
    if (!propose) return ORDERING_INVALID;
    const ordering_constraints *constraints = index->constraints;
    const ordering_problem *problem = constraints->problem;
    uint32_t vertices = constraints->vertex_count, items = problem->item_count;
    ordering_span_result result = {0};
    span_search_work work = {.index=index, .propose=propose, .proposal_context=proposal_context,
        .observe=observe, .observer_context=observer_context, .result=&result};
    ordering_status status = ORDERING_NO_MEMORY;
    uint32_t *initial = vertices ? malloc((size_t)vertices * sizeof(*initial)) : NULL;
    uint32_t *next = malloc((size_t)index->parent_count * sizeof(*next));
    result.children = vertices ? malloc((size_t)vertices * sizeof(*result.children)) : NULL;
    if ((vertices && (!initial || !result.children)) || !next) goto cleanup;
    status = initial_ordering_vertices(constraints, initial);
    if (status != ORDERING_OK) goto cleanup;
    memcpy(next, index->child_offsets, (size_t)index->parent_count * sizeof(*next));
    for (uint32_t i = 0; i < vertices; ++i) result.children[next[parent_slot(index, initial[i])]++] = initial[i];
    free(initial); initial = NULL; free(next); next = NULL;
    status = project_tree(index, result.children, &result.search.state);
    if (status != ORDERING_OK) goto cleanup;
    status = prepare_ordering_span_score(index, &work.scoring);
    if (status != ORDERING_OK) goto cleanup;
    result.search.initial_score = score_ordering_span_scope_work(index, result.children,
                                            index->parent_count - 1, &work.scoring);
    result.search.score = result.search.initial_score;
    uint32_t max_children = 0;
    if (result.search.score && options.sweep_limit && options.candidate_limit) {
        if ((uint64_t)problem->source.dag.edge_count * sizeof(*work.incidences) > SIZE_MAX) {
            status = ORDERING_RANGE; goto cleanup;
        }
        for (uint32_t p = 0; p < index->parent_count; ++p) {
            uint32_t count = index->child_offsets[p + 1] - index->child_offsets[p];
            if (count > max_children) max_children = count;
        }
        work.trial = vertices ? malloc((size_t)vertices * sizeof(*work.trial)) : NULL;
        work.order = items ? malloc((size_t)items * sizeof(*work.order)) : NULL;
        work.positions = items ? malloc((size_t)items * sizeof(*work.positions)) : NULL;
        work.seed = max_children ? malloc((size_t)max_children * sizeof(*work.seed)) : NULL;
        work.proposal_rank = max_children ? malloc((size_t)max_children * sizeof(*work.proposal_rank)) : NULL;
        work.incidences = problem->source.dag.edge_count
            ? malloc((size_t)problem->source.dag.edge_count * sizeof(*work.incidences)) : NULL;
        work.active_edges = problem->source.dag.edge_count
            ? malloc((size_t)problem->source.dag.edge_count * sizeof(*work.active_edges)) : NULL;
        work.active = malloc(index->parent_count);
        if ((uint64_t)index->parent_count * sizeof(*work.scoped) > SIZE_MAX) {
            status = ORDERING_RANGE;
            goto cleanup;
        }
        work.scoped = calloc(index->parent_count, sizeof(*work.scoped));
        if (!observe) {
            work.last_rejected_order = vertices
                ? malloc((size_t)vertices * sizeof(*work.last_rejected_order)) : NULL;
            work.last_rejected_generation = calloc(index->parent_count,
                                                    sizeof(*work.last_rejected_generation));
        }
        status = ORDERING_NO_MEMORY;
        if ((vertices && !work.trial) || (items && (!work.order || !work.positions)) ||
            (max_children && (!work.seed || !work.proposal_rank)) ||
            (problem->source.dag.edge_count && (!work.incidences || !work.active_edges)) ||
            !work.active || !work.scoped ||
            (!observe && ((vertices && !work.last_rejected_order) ||
                          !work.last_rejected_generation))) goto cleanup;
    }
    uint32_t unchanged = 0;
    while (result.search.score && result.search.sweeps < options.sweep_limit &&
           result.search.candidates < options.candidate_limit && unchanged < 2) {
        int reverse = (result.search.sweeps & 1U) != 0;
        ++result.search.sweeps;
        uint32_t accepted = result.search.accepted;
        for (uint32_t step = 0; step < problem->row_count && result.search.score &&
             result.search.candidates < options.candidate_limit; ++step) {
            uint32_t row = reverse ? problem->row_count - 1 - step : step;
            if ((!reverse && !row) || (reverse && row + 1 == problem->row_count)) continue;
            incident_parents(&work, reverse ? row : row - 1, row);
            /* Root first, then authored Goals and Stages in ID order. */
            for (uint32_t visit = 0; visit < index->parent_count && result.search.score &&
                 result.search.candidates < options.candidate_limit; ++visit) {
                uint32_t parent = visit ? visit - 1 : index->parent_count - 1;
                if (!work.active[parent]) continue;
                status = try_parent(&work, parent, row, !reverse);
                if (status != ORDERING_OK) goto cleanup;
            }
        }
        unchanged = result.search.accepted == accepted ? unchanged + 1 : 0;
    }
    result.search.stop = !result.search.score ? ORDERING_SEARCH_ZERO_SCORE
        : result.search.candidates == options.candidate_limit ? ORDERING_SEARCH_CANDIDATE_LIMIT
        : unchanged == 2 ? ORDERING_SEARCH_NO_IMPROVEMENT : ORDERING_SEARCH_SWEEP_LIMIT;
    ordering_state final = {0};
    status = project_tree(index, result.children, &final);
    if (status != ORDERING_OK) goto cleanup;
    free_ordering_state(&result.search.state); result.search.state = final;
    *out = result; result = (ordering_span_result){0};
    status = ORDERING_OK;
cleanup:
    free(initial); free(next); free(work.trial); free(work.order); free(work.positions);
    free(work.seed); free(work.proposal_rank); free(work.incidences); free(work.active_edges); free(work.active);
    free(work.scoped); free(work.last_rejected_order); free(work.last_rejected_generation);
    free_ordering_span_score(&work.scoring);
    free_ordering_span_result(&result);
    return status;
}
