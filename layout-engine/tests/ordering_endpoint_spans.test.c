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
    uint32_t *children;
} fixture;

static void open_fixture(const ordering_source *source, uint32_t count, const ordering_relation *relations, fixture *f){
    ordering_expansion plan = {0};
    assert(plan_ordering_expansion(source, &plan) == ORDERING_OK);
    assert(prepare_ordering(&plan, count, relations, &f->problem) == ORDERING_OK);
    free_ordering_expansion(&plan);
    assert(build_ordering_constraints(&f->problem, &f->constraints) == ORDERING_OK);
    assert(build_ordering_span_index(&f->constraints, &f->index) == ORDERING_OK);
    uint32_t count_vertices = f->constraints.vertex_count;
    f->children = count_vertices ? malloc((size_t)count_vertices * sizeof(*f->children)) : NULL;
    assert(!count_vertices || f->children);
    if (count_vertices) memcpy(f->children, f->index.children, (size_t)count_vertices * sizeof(*f->children));
}

static void close_fixture(fixture *f){
    free(f->children);
    free_ordering_span_index(&f->index);
    free_ordering_constraints(&f->constraints);
    free_ordering_problem(&f->problem);
    *f = (fixture){0};
}

/* The indexed slices must reproduce the original relation scan exactly,
 * including interleaved parents, duplicate arcs and lifted row relations. */
static void check_precedence_index(const fixture *f){
    const ordering_span_index *index = &f->index;
    const ordering_constraints *constraints = &f->constraints;
    assert(index->precedence_offsets[0] == 0);
    assert(index->precedence_offsets[index->parent_count] == constraints->relation_count);
    for (uint32_t parent = 0; parent < index->parent_count; ++parent) {
        uint32_t next = index->precedence_offsets[parent];
        for (uint32_t e = 0; e < constraints->relation_count; ++e) {
            directed_edge arc = constraints->arcs[e];
            uint32_t source_parent = constraints->parent[arc.source];
            if (source_parent == UINT32_MAX) source_parent = index->parent_count - 1;
            if (source_parent != parent) continue;
            assert(next < index->precedence_offsets[parent + 1]);
            directed_edge indexed = index->precedences[next++];
            assert(indexed.source == index->child_id[arc.source]);
            assert(indexed.target == index->child_id[arc.target]);
        }
        assert(next == index->precedence_offsets[parent + 1]);
    }
}

/* Reconstruct the conceptual interval directly from each prepared path. A
 * helper lasts until the row before its successor; neither sparse events nor
 * index.last_row/edge_span are consulted by the crossing oracle. */
static uint32_t *expanded_last_rows(const ordering_problem *p){
    uint32_t *last = p->item_count ? malloc((size_t)p->item_count * sizeof(*last)) : NULL;
    assert(!p->item_count || last);
    for (uint32_t i = 0; i < p->item_count; ++i)
        last[i] = p->items[i].kind == ORDERING_NODE ? p->items[i].row : UINT32_MAX;
    for (uint32_t c = 0; c < p->connection_count; ++c) {
        ordering_connection connection = p->connections[c];
        if (p->items[connection.source].kind != ORDERING_HELPER) continue;
        assert(last[connection.source] == UINT32_MAX);
        assert(p->items[connection.target].row > p->items[connection.source].row);
        last[connection.source] = p->items[connection.target].row - 1;
    }
    for (uint32_t i = 0; i < p->item_count; ++i) assert(last[i] != UINT32_MAX);
    return last;
}

static void row_positions(const fixture *f, const uint32_t *children, const uint32_t *last,
                          uint32_t parent, uint32_t row, uint32_t *positions, uint32_t *next){
    uint32_t base = f->problem.source.goal_count + f->problem.source.stage_count;
    for (uint32_t c = f->index.child_offsets[parent]; c < f->index.child_offsets[parent + 1]; ++c) {
        uint32_t vertex = children[c];
        if (vertex < base) row_positions(f, children, last, vertex, row, positions, next);
        else {
            uint32_t item = vertex - base;
            if (f->problem.items[item].row <= row && row <= last[item]) {
                assert(positions[item] == UINT32_MAX);
                positions[item] = (*next)++;
            }
        }
    }
}

static uint32_t edge_item_on_row(const ordering_problem *p, const uint32_t *last,
                                uint32_t edge_id, uint32_t row){
    directed_edge edge = p->source.dag.edges[edge_id];
    if (p->items[edge.source].row == row) return edge.source;
    if (p->items[edge.target].row == row) return edge.target;
    uint32_t found = UINT32_MAX;
    for (uint32_t i = p->source.dag.vertex_count; i < p->item_count; ++i) {
        const ordering_item *item = &p->items[i];
        if (p->members[item->member_begin] == edge_id && item->row <= row && row <= last[i]) {
            assert(found == UINT32_MAX);
            found = i;
        }
    }
    assert(found != UINT32_MAX);
    return found;
}

/* Tiny, deliberately expanded pairwise oracle. Filter the containment
 * tree independently on both sides of every gap, then compare conceptual
 * adjacent segments pairwise, excluding shared endpoints but retaining copies. */
static uint64_t expanded_crossings(const fixture *f, const uint32_t *children){
    const ordering_problem *p = &f->problem;
    uint32_t *last = expanded_last_rows(p);
    uint32_t *upper = p->item_count ? malloc((size_t)p->item_count * sizeof(*upper)) : NULL;
    uint32_t *lower = p->item_count ? malloc((size_t)p->item_count * sizeof(*lower)) : NULL;
    assert(!p->item_count || (upper && lower));
    uint64_t total = 0;
    for (uint32_t gap = 0; gap + 1 < p->row_count; ++gap) {
        for (uint32_t i = 0; i < p->item_count; ++i) upper[i] = lower[i] = UINT32_MAX;
        uint32_t next = 0;
        row_positions(f, children, last, f->index.parent_count - 1, gap, upper, &next);
        next = 0;
        row_positions(f, children, last, f->index.parent_count - 1, gap + 1, lower, &next);
        for (uint32_t a = 0; a < p->source.dag.edge_count; ++a) {
            directed_edge ea = p->source.dag.edges[a];
            if (p->items[ea.source].row > gap || p->items[ea.target].row <= gap) continue;
            uint32_t as = edge_item_on_row(p, last, a, gap);
            uint32_t at = edge_item_on_row(p, last, a, gap + 1);
            for (uint32_t b = 0; b < a; ++b) {
                directed_edge eb = p->source.dag.edges[b];
                if (p->items[eb.source].row > gap || p->items[eb.target].row <= gap) continue;
                uint32_t bs = edge_item_on_row(p, last, b, gap);
                uint32_t bt = edge_item_on_row(p, last, b, gap + 1);
                assert(upper[as] != UINT32_MAX && upper[bs] != UINT32_MAX);
                assert(lower[at] != UINT32_MAX && lower[bt] != UINT32_MAX);
                if (as != bs && at != bt && (upper[as] < upper[bs]) != (lower[at] < lower[bt])) ++total;
            }
        }
    }
    free(last); free(upper); free(lower);
    return total;
}

static uint64_t check_score(const fixture *f, const uint32_t *children){
    uint64_t score = UINT64_MAX;
    assert(score_ordering_spans(&f->index, children, &score) == ORDERING_OK);
    assert(score == expanded_crossings(f, children));
    return score;
}

static ordering_scope expected_scope(const ordering_source *source, directed_edge edge){
    uint32_t a = source->node_stage[edge.source], b = source->node_stage[edge.target];
    if (a == b) return (ordering_scope){ORDERING_STAGE,a};
    uint32_t ga = source->stage_goal[a], gb = source->stage_goal[b];
    return ga == gb ? (ordering_scope){ORDERING_GOAL,ga} : (ordering_scope){ORDERING_ROOT,0};
}

static void check_preparation(const fixture *f){
    const ordering_problem *p = &f->problem;
    uint32_t helper = p->source.dag.vertex_count, connection = 0, middles = 0;
    for (uint32_t e = 0; e < p->source.dag.edge_count; ++e) {
        directed_edge edge = p->source.dag.edges[e];
        uint32_t first = p->items[edge.source].row, last = p->items[edge.target].row;
        uint32_t span = last - first, count = span < 4 ? span - 1 : 3;
        uint32_t current = edge.source;
        ordering_scope scope = expected_scope(&p->source, edge);
        assert(p->members[e] == e);
        assert(f->index.edge_span[e] == (count ? helper : UINT32_MAX));
        for (uint32_t h = 0; h < count; ++h, ++helper) {
            const ordering_item *item = &p->items[helper];
            uint32_t row = first + h + 1;
            if (span >= 4 && h == 2) row = last - 1;
            uint32_t final_row = span >= 4 && h == 1 ? last - 2 : row;
            assert(item->kind == ORDERING_HELPER && item->row == row);
            assert(item->parent.kind == scope.kind && item->parent.id == scope.id);
            assert(item->member_begin == e && item->member_end == e + 1);
            assert(f->index.last_row[helper] == final_row);
            ordering_connection c = p->connections[connection++];
            assert(c.source == current && c.target == helper);
            assert(c.member_begin == e && c.member_end == e + 1);
            current = helper;
        }
        ordering_connection c = p->connections[connection++];
        assert(c.source == current && c.target == edge.target);
        assert(c.member_begin == e && c.member_end == e + 1);
        middles += span >= 5;
    }
    assert(helper == p->item_count && connection == p->connection_count);
    assert(f->index.stub_count == connection);
    assert(f->index.enter_offsets[p->row_count] == middles);
    assert(f->index.leave_offsets[p->row_count] == middles);
    for (uint32_t i = 0; i < p->source.dag.vertex_count; ++i)
        assert(p->items[i].kind == ORDERING_NODE && p->items[i].node == i && f->index.last_row[i] == p->items[i].row);
}

static uint32_t random_step(uint32_t *seed){
    *seed = *seed * 1664525U + 1013904223U;
    return *seed;
}

/* Bounded permutations target changes in helper order and shared ancestor
 * order. No supplied relations are present in these two scoring fixtures. */
static void check_permutations(fixture *f){
    uint32_t seed = 37;
    uint32_t count = f->constraints.vertex_count;
    for (uint32_t trial = 0; trial < 24; ++trial) {
        if (count) memcpy(f->children, f->index.children, (size_t)count * sizeof(*f->children));
        for (uint32_t parent = 0; parent < f->index.parent_count; ++parent) {
            uint64_t before = expanded_crossings(f, f->children), local_before, local_after;
            assert(score_ordering_span_scope(&f->index, f->children, parent, &local_before) == ORDERING_OK);
            uint32_t begin = f->index.child_offsets[parent], end = f->index.child_offsets[parent + 1];
            for (uint32_t i = end; i > begin + 1; --i) {
                uint32_t swap = begin + random_step(&seed) % (i - begin);
                uint32_t value = f->children[i - 1];
                f->children[i - 1] = f->children[swap]; f->children[swap] = value;
            }
            assert(score_ordering_span_scope(&f->index, f->children, parent, &local_after) == ORDERING_OK);
            uint64_t after = expanded_crossings(f, f->children);
            /* This oracle compares independently expanded edge pairs, including
             * outside endpoints, shared endpoints and parallel original edges. */
            assert(local_before <= before && local_after <= after);
            assert(before - local_before == after - local_after);
        }
        check_score(f, f->children);
    }
}

static void check_shapes_and_scores(void){
    const int64_t levels[] = {-90,0,7,100,2000,3000,1000000};
    const uint32_t stages[] = {0,0,0,0,0,0,0}, goal = 0;
    const directed_edge edges[] = {{0,1},{0,2},{0,3},{0,4},{0,5},{0,6},{0,6},{1,5},{2,6}};
    ordering_source source = {.dag={7,9,edges}, .node_levels=levels,
        .stage_count=1,.goal_count=1,.node_stage=stages,.stage_goal=&goal};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    check_precedence_index(&f);
    assert(f.problem.row_count == 7 && !memcmp(f.problem.row_levels, levels, sizeof(levels)));
    check_preparation(&f); check_permutations(&f);
    /* An invalid helper row must be rejected without publishing a partial index. */
    uint32_t saved_row = f.problem.items[7].row;
    f.problem.items[7].row = 0;
    ordering_span_index rejected = {0};
    assert(build_ordering_span_index(&f.constraints, &rejected) == ORDERING_INVALID);
    assert(!rejected.constraints && !rejected.children && !rejected.last_row);
    f.problem.items[7].row = saved_row;
    close_fixture(&f);

    const int64_t nested_levels[] = {0,0,1,1,2,2,3,3,4,4,5,5};
    const uint32_t nested_stages[] = {0,1,0,2,1,2,0,2,1,2,0,2}, goals[] = {0,0,1,2};
    const directed_edge nested_edges[] = {{0,10},{1,8},{0,8},{0,11},{2,9},{3,10},{1,8},{4,11}};
    source = (ordering_source){.dag={12,8,nested_edges},.node_levels=nested_levels,
        .stage_count=4,.goal_count=3,.node_stage=nested_stages,.stage_goal=goals};
    open_fixture(&source, 0, NULL, &f);
    check_precedence_index(&f);
    check_preparation(&f); check_permutations(&f); close_fixture(&f);
}

static void check_storage_and_empty(void){
    int64_t levels[80]; uint32_t stages[80] = {0};
    const uint32_t goal = 0;
    const directed_edge edges[] = {{0,79},{0,78},{1,77}};
    for (uint32_t i = 0; i < 80; ++i) levels[i] = (int64_t)i * 1000;
    ordering_source source = {.dag={80,3,edges},.node_levels=levels,
        .stage_count=1,.goal_count=1,.node_stage=stages,.stage_goal=&goal};
    fixture f = {0}; open_fixture(&source, 0, NULL, &f);
    assert(f.problem.item_count == 89 && f.problem.item_count - 80 <= 3 * source.dag.edge_count);
    assert(f.problem.connection_count == 12 && f.index.child_offsets[f.index.parent_count] == 91);
    check_preparation(&f); check_score(&f, f.children);
    ordering_policy_options policy = default_ordering_policy_options();
    ordering_span_result result = {0};
    assert(search_ordering_spans(&f.index, (ordering_search_options){0,0},
        propose_ordering_forster, &policy, NULL, NULL, &result) == ORDERING_OK);
    assert(!result.search.sweeps && !result.search.candidates);
    assert(result.search.score == expanded_crossings(&f, result.children));
    free_ordering_span_result(&result); close_fixture(&f);

    source = (ordering_source){0};
    open_fixture(&source, 0, NULL, &f);
    check_score(&f, f.children); close_fixture(&f);
}

/* Enumerate only the root's at-most-six children, with U<C<V fixed. Stage
 * groups have one node on each row, so these are all permitted span placements.
 * This proves the restricted optima independently of Forster's proposals. */
static void root_placements(fixture *f, uint32_t slot, uint32_t end,
                            uint64_t *best, uint32_t *count){
    if (slot == end) {
        uint32_t positions[3] = {0};
        uint32_t begin = f->index.child_offsets[f->index.parent_count - 1];
        for (uint32_t i = begin; i < end; ++i)
            if (f->children[i] < 3) positions[f->children[i]] = i;
        if (positions[0] >= positions[1] || positions[1] >= positions[2]) return;
        uint64_t score = check_score(f, f->children);
        if (score < *best) *best = score;
        ++*count;
        return;
    }
    for (uint32_t i = slot; i < end; ++i) {
        uint32_t value = f->children[slot];
        f->children[slot] = f->children[i]; f->children[i] = value;
        root_placements(f, slot + 1, end, best, count);
        value = f->children[slot];
        f->children[slot] = f->children[i]; f->children[i] = value;
    }
}

static uint64_t minimum_root_score(fixture *f, uint32_t expected_count){
    uint32_t root = f->index.parent_count - 1, count = 0;
    uint64_t best = UINT64_MAX;
    root_placements(f, f->index.child_offsets[root], f->index.child_offsets[root + 1], &best, &count);
    assert(count == expected_count);
    return best;
}

static void check_quality_optima(void){
    const uint32_t goals[] = {0,1,2};
    const ordering_relation relations[] = {{ORDERING_GOALS,0,0,1},{ORDERING_GOALS,0,1,2}};
    const int64_t levels[] = {0,0,1,2,3,3};
    const uint32_t stages[] = {0,1,1,1,1,2};
    const directed_edge edges[] = {{0,5},{1,2},{3,4}};
    ordering_source source = {.dag={6,3,edges},.node_levels=levels,
        .stage_count=3,.goal_count=3,.node_stage=stages,.stage_goal=goals};
    fixture f = {0};
    open_fixture(&source, 2, relations, &f);
    assert(minimum_root_score(&f, 20) == 0); close_fixture(&f);

    /* P on row 1 and Q on row 4 can move independently, but the middle M
     * has one side of C on both rows 2 and 3. The two pairs of proper edges
     * demand opposite sides. */
    const int64_t longer_levels[] = {0,0,1,2,3,4,5,5};
    const uint32_t longer_stages[] = {0,1,1,1,1,1,1,2};
    const directed_edge longer_edges[] = {{0,7},{1,2},{2,3},{4,5},{5,6}};
    source.dag = (directed_graph_view){8,5,longer_edges};
    source.node_levels = longer_levels; source.node_stage = longer_stages;
    open_fixture(&source, 2, relations, &f);
    assert(minimum_root_score(&f, 120) == 1); close_fixture(&f);
}

static void check_history_and_projection(void){
    const int64_t levels[] = {0,0,0,0,10,10,30,30,30,50,50};
    const uint32_t stages[] = {0,0,1,2,0,2,0,1,2,0,2}, goals[] = {0,0,1,1,2};
    const directed_edge edges[] = {{0,9},{0,7},{0,10},{2,10},{3,8},{4,10},{1,9}};
    const ordering_history goal_history[] = {{1,1,0},{0,1,0},{2,1,1}};
    const ordering_history stage_history[] = {{0,1,1},{1,1,1},{0,1,0},{1,1,0},{0,1,1}};
    const ordering_history node_history[] = {{0,1,0},{1,1,0},{0,1,1},{0,1,1},{0,1,1},{0,1,1},
        {0,1,1},{0,1,1},{0,1,1},{0,1,1},{0,1,1}};
    const ordering_relation relations[] = {{ORDERING_GOALS,0,0,2},{ORDERING_STAGES,0,1,0},{ORDERING_ROW,0,2,0}};
    ordering_source source = {.dag={11,7,edges},.node_levels=levels,
        .stage_count=5,.goal_count=3,.node_stage=stages,.stage_goal=goals,
        .nodes=node_history,.stages=stage_history,.goals=goal_history};
    fixture f = {0}; open_fixture(&source, 3, relations, &f);
    check_precedence_index(&f);
    check_preparation(&f);
    assert(f.problem.source.dag.edges == edges && f.problem.source.node_levels == levels);
    assert(f.problem.source.node_stage == stages && f.problem.source.stage_goal == goals);
    assert(f.problem.source.nodes == node_history && f.problem.source.stages == stage_history && f.problem.source.goals == goal_history);
    assert(f.problem.relation_count == 3 && !memcmp(f.problem.relations, relations, sizeof(relations)));
    assert(!memcmp(f.constraints.relations, relations, sizeof(relations)) && f.constraints.relation_count > 3);

    ordering_policy_options policy = default_ordering_policy_options();
    ordering_span_result result = {0};
    const ordering_search_options options = {8,128};
    assert(search_ordering_spans(&f.index, options, propose_ordering_forster, &policy,
        NULL, NULL, &result) == ORDERING_OK);
    assert(result.search.score <= result.search.initial_score);
    assert(result.search.score == expanded_crossings(&f, result.children));
    assert(result.search.candidates <= options.candidate_limit && result.search.sweeps <= options.sweep_limit);
    assert(result.search.accepted <= result.search.feasible && result.search.feasible <= result.search.candidates);
    assert(check_ordering_feasibility(&f.constraints, &result.search.state) == ORDERING_OK);
    assert(!memcmp(f.problem.relations, relations, sizeof(relations)));
    check_preparation(&f);

    horizontal_order_result authored = {0};
    assert(project_horizontal_order(&result.search.state, &authored) == ORDERING_OK);
    assert(authored.node_count == 11 && authored.goal_count == 3 && authored.stage_count == 5 && authored.row_count == 4);
    const uint32_t expected_goals[] = {1,0,2}, expected_stages[] = {1,0,2,3,4};
    const uint32_t expected_first_row[] = {3,2,0,1};
    assert(!memcmp(authored.goals, expected_goals, sizeof(expected_goals)));
    assert(!memcmp(authored.stages, expected_stages, sizeof(expected_stages)));
    assert(authored.row_offsets[1] == 4 && !memcmp(authored.nodes, expected_first_row, sizeof(expected_first_row)));
    for (uint32_t i = 0; i < authored.node_count; ++i) assert(authored.nodes[i] < source.dag.vertex_count);
    for (uint32_t row = 0; row < authored.row_count; ++row)
        for (uint32_t i = authored.row_offsets[row]; i < authored.row_offsets[row + 1]; ++i)
            assert(levels[authored.nodes[i]] == authored.row_levels[row]);
    free_ordering_span_result(&result); close_fixture(&f);
    assert(authored.goals[0] == 1 && authored.stages[0] == 1 && authored.nodes[3] == 1);
    free_horizontal_order(&authored);
}

int main(void){
    check_shapes_and_scores(); check_storage_and_empty();
    check_quality_optima(); check_history_and_projection();
    puts("ordering_endpoint_spans.test: ok");
    return 0;
}
