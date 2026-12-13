#include "../headers/ordering_spans.h"
#include "../headers/prepare_ordering.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef struct {
    ordering_problem problem;
    ordering_constraints constraints;
    ordering_span_index index;
    ordering_span_score_workspace scoring;
    uint32_t *children;
} fixture;

static void open_fixture(const ordering_source *source, fixture *f){
    ordering_expansion expansion = {0};
    assert(plan_ordering_expansion(source, &expansion) == ORDERING_OK);
    assert(prepare_ordering(&expansion, 0, NULL, &f->problem) == ORDERING_OK);
    free_ordering_expansion(&expansion);
    assert(build_ordering_constraints(&f->problem, &f->constraints) == ORDERING_OK);
    assert(build_ordering_span_index(&f->constraints, &f->index) == ORDERING_OK);
    assert(prepare_ordering_span_score(&f->index, &f->scoring) == ORDERING_OK);
    uint32_t count = f->constraints.vertex_count;
    f->children = count ? malloc((size_t)count * sizeof(*f->children)) : NULL;
    assert(!count || f->children);
    if (count) memcpy(f->children, f->index.children, (size_t)count * sizeof(*f->children));
}

static void close_fixture(fixture *f){
    free_ordering_span_score(&f->scoring);
    free(f->children);
    free_ordering_span_index(&f->index);
    free_ordering_constraints(&f->constraints);
    free_ordering_problem(&f->problem);
    *f = (fixture){0};
}

static uint32_t edge_item(const ordering_problem *p, uint32_t edge, uint32_t row){
    directed_edge endpoints = p->source.dag.edges[edge];
    if (p->items[endpoints.source].row == row) return endpoints.source;
    if (p->items[endpoints.target].row == row) return endpoints.target;
    for (uint32_t i = p->source.dag.vertex_count; i < p->item_count; ++i) {
        if (p->members[p->items[i].member_begin] != edge) continue;
        for (uint32_t c = 0; c < p->connection_count; ++c) {
            ordering_connection connection = p->connections[c];
            if (connection.source == i && p->items[i].row <= row &&
                row < p->items[connection.target].row) return i;
        }
    }
    assert(0); return 0;
}

static int on_row(const ordering_problem *p, uint32_t item, uint32_t row){
    const ordering_item *leaf = &p->items[item];
    if (leaf->kind == ORDERING_NODE) return leaf->row == row;
    uint32_t edge = p->members[leaf->member_begin];
    directed_edge endpoints = p->source.dag.edges[edge];
    return row > p->items[endpoints.source].row && row < p->items[endpoints.target].row &&
        edge_item(p, edge, row) == item;
}

/* Independently filter the containment tree once per expanded row. This does
 * not use the scorer's global leaf ranks, event lists, or endpoint stubs. */
static void row_positions(const fixture *f, uint32_t parent, uint32_t row,
                           uint32_t *positions, uint32_t *next){
    uint32_t base = f->problem.source.goal_count + f->problem.source.stage_count;
    for (uint32_t c = f->index.child_offsets[parent]; c < f->index.child_offsets[parent + 1]; ++c) {
        uint32_t vertex = f->children[c];
        if (vertex < base) row_positions(f, vertex, row, positions, next);
        else if (on_row(&f->problem, vertex - base, row)) {
            assert(positions[vertex - base] == UINT32_MAX);
            positions[vertex - base] = (*next)++;
        }
    }
}

typedef struct { uint32_t gap, source, target; } expanded_segment;

/* Read authored memberships directly, independently of the sparse lists and
 * constraints' ancestry links. */
static int scope_contains(const fixture *f, uint32_t parent, uint32_t item){
    const ordering_source *source = &f->problem.source;
    ordering_scope owner = f->problem.items[item].parent;
    if (parent == f->index.parent_count - 1) return 1;
    if (parent < source->goal_count)
        return (owner.kind == ORDERING_GOAL && owner.id == parent) ||
            (owner.kind == ORDERING_STAGE && source->stage_goal[owner.id] == parent);
    return owner.kind == ORDERING_STAGE && owner.id == parent - source->goal_count;
}

/* Test-only expanded-row and O(C^2) segment-pair oracle. Small fixtures expose
 * span lengths, shared endpoints and independently permuted hierarchy blocks;
 * production must never allocate the R*I table or enumerate segment pairs. */
static uint64_t expanded_scope_crossings(const fixture *f, uint32_t parent){
    const ordering_problem *p = &f->problem;
    size_t slots = (size_t)p->row_count * p->item_count;
    uint32_t *positions = slots ? malloc(slots * sizeof(*positions)) : NULL;
    assert(!slots || positions);
    for (size_t i = 0; i < slots; ++i) positions[i] = UINT32_MAX;
    for (uint32_t row = 0; row < p->row_count; ++row) {
        uint32_t next = 0;
        row_positions(f, f->index.parent_count - 1, row,
            positions + (size_t)row * p->item_count, &next);
    }
    uint32_t count = 0;
    for (uint32_t e = 0; e < p->source.dag.edge_count; ++e) {
        directed_edge edge = p->source.dag.edges[e];
        count += p->items[edge.target].row - p->items[edge.source].row;
    }
    expanded_segment *segments = count ? malloc((size_t)count * sizeof(*segments)) : NULL;
    assert(!count || segments);
    uint32_t next = 0;
    for (uint32_t e = 0; e < p->source.dag.edge_count; ++e) {
        directed_edge edge = p->source.dag.edges[e];
        uint32_t first = p->items[edge.source].row, last = p->items[edge.target].row;
        for (uint32_t gap = first; gap < last; ++gap)
            segments[next++] = (expanded_segment){gap,
                edge_item(p, e, gap), edge_item(p, e, gap + 1)};
    }
    assert(next == count);
    uint64_t crossings = 0;
    for (uint32_t i = 0; i < count; ++i) {
        expanded_segment a = segments[i];
        for (uint32_t j = 0; j < i; ++j) {
            expanded_segment b = segments[j];
            if (a.gap != b.gap || a.source == b.source || a.target == b.target) continue;
            if (parent != f->index.parent_count - 1) {
                int a_middle = a.source == a.target, b_middle = b.source == b.target;
                int a_inside = scope_contains(f, parent, a.source) || scope_contains(f, parent, a.target);
                int b_inside = scope_contains(f, parent, b.source) || scope_contains(f, parent, b.target);
                if ((a_middle && b_middle) || !a_inside || !b_inside) continue;
            }
            size_t upper = (size_t)a.gap * p->item_count, lower = upper + p->item_count;
            assert(positions[upper + a.source] != UINT32_MAX && positions[upper + b.source] != UINT32_MAX);
            assert(positions[lower + a.target] != UINT32_MAX && positions[lower + b.target] != UINT32_MAX);
            if ((positions[upper + a.source] < positions[upper + b.source]) !=
                (positions[lower + a.target] < positions[lower + b.target])) ++crossings;
        }
    }
    free(segments); free(positions);
    return crossings;
}

static uint64_t expanded_crossings(const fixture *f){
    return expanded_scope_crossings(f, f->index.parent_count - 1);
}

static void check_score(fixture *f, uint64_t expected){
    uint32_t count = f->constraints.vertex_count;
    uint32_t *snapshot = count ? malloc((size_t)count * sizeof(*snapshot)) : NULL;
    assert(!count || snapshot);
    if (count) memcpy(snapshot, f->children, (size_t)count * sizeof(*snapshot));
    uint64_t score = UINT64_MAX;
    assert(score_ordering_spans(&f->index, f->children, &score) == ORDERING_OK);
    assert(score == expected && score == expanded_crossings(f));
    assert(score_ordering_spans(&f->index, f->children, &score) == ORDERING_OK && score == expected);
    /* Reuse dirty scratch across scopes and changed permutations. Public
     * single-call scores and the independent expanded oracle remain checks. */
    for (uint32_t parent = 0; parent < f->index.parent_count; ++parent) {
        assert(score_ordering_span_scope(&f->index, f->children, parent, &score) == ORDERING_OK);
        assert(score == expanded_scope_crossings(f, parent));
        assert(score_ordering_span_scope_work(&f->index, f->children, parent, &f->scoring) == score);
        const uint64_t limits[] = {0, score / 2, score, score + 1, UINT64_MAX};
        for (uint32_t i = 0; i < sizeof(limits) / sizeof(*limits); ++i) {
            uint64_t capped = score_ordering_span_scope_capped_work(&f->index,
                f->children, parent, &f->scoring, limits[i]);
            assert(capped == (score < limits[i] ? score : limits[i]));
            /* Early return may leave active middles/scratch incomplete. */
            assert(score_ordering_span_scope_work(&f->index, f->children,
                                                  parent, &f->scoring) == score);
        }
    }
    assert(score_ordering_span_scope_work(&f->index, f->children,
                                          f->index.parent_count - 1, &f->scoring) == expected);
    assert(!count || !memcmp(snapshot, f->children, (size_t)count * sizeof(*snapshot)));
    free(snapshot);
}

static void stage_order(fixture *f, const uint32_t *items){
    uint32_t base = f->problem.source.goal_count + f->problem.source.stage_count;
    uint32_t begin = f->index.child_offsets[f->problem.source.goal_count];
    assert(f->index.child_offsets[f->problem.source.goal_count + 1] - begin == f->problem.item_count);
    for (uint32_t i = 0; i < f->problem.item_count; ++i) f->children[begin + i] = base + items[i];
}

/* All 0/1/2 multiplicities in a two-by-two proper-edge graph, in all four row
 * orders: source batching, equal targets and parallel-edge ties. */
static void check_two_rows(void){
    const int64_t levels[] = {0,0,1,1};
    const uint32_t stages[] = {0,0,0,0}, goal = 0;
    const directed_edge possible[] = {{1,3},{0,2},{1,2},{0,3}};
    for (uint32_t code = 0; code < 81; ++code) {
        directed_edge edges[8]; uint32_t count = 0, value = code;
        for (uint32_t e = 0; e < 4; ++e) {
            for (uint32_t copy = 0; copy < value % 3; ++copy) edges[count++] = possible[e];
            value /= 3;
        }
        ordering_source source = {.dag={4,count,edges}, .node_levels=levels,
            .stage_count=1,.goal_count=1,.node_stage=stages,.stage_goal=&goal};
        fixture f = {0}; open_fixture(&source, &f);
        for (uint32_t flip = 0; flip < 4; ++flip) {
            uint32_t items[] = {flip & 1, 1 - (flip & 1), 2 + (flip >> 1), 3 - (flip >> 1)};
            stage_order(&f, items);
            check_score(&f, expanded_crossings(&f));
        }
        close_fixture(&f);
    }
}

static uint32_t random_step(uint32_t *seed){
    *seed = *seed * 1664525U + 1013904223U;
    return *seed;
}

/* Fixed bounded samples combine independently reordered container and leaf
 * groups. Broad spans specifically exercise changing active middle sets. */
static void check_permutations(fixture *f){
    uint32_t seed = 17;
    for (uint32_t trial = 0; trial < 32; ++trial) {
        uint32_t count = f->constraints.vertex_count;
        if (count) memcpy(f->children, f->index.children, (size_t)count * sizeof(*f->children));
        for (uint32_t parent = 0; parent < f->index.parent_count; ++parent) {
            uint32_t begin = f->index.child_offsets[parent], end = f->index.child_offsets[parent + 1];
            for (uint32_t i = end; i > begin + 1; --i) {
                uint32_t swap = begin + random_step(&seed) % (i - begin);
                uint32_t value = f->children[i - 1];
                f->children[i - 1] = f->children[swap]; f->children[swap] = value;
            }
        }
        check_score(f, expanded_crossings(f));
    }
}

static void check_spans(void){
    const uint32_t stages[] = {0,0,0,0,0,0}, goal = 0;
    const int64_t levels[] = {0,1,2,3,4,5};
    const directed_edge opposed[] = {{0,5},{1,4}};
    ordering_source source = {.dag={6,2,opposed}, .node_levels=levels,
        .stage_count=1,.goal_count=1,.node_stage=stages,.stage_goal=&goal};
    fixture f = {0}; open_fixture(&source, &f);
    check_score(&f, expanded_crossings(&f));
    check_permutations(&f); close_fixture(&f);

    const directed_edge broad[] = {{0,5},{1,4},{2,5},{0,3},{0,1},{4,5}};
    source.dag = (directed_graph_view){6,6,broad};
    open_fixture(&source, &f); check_permutations(&f); close_fixture(&f);

    /* Spans 2 and 3 have singleton helpers and no middle events.
     * Parallel long edges share both endpoints but retain distinct helpers. */
    for (uint32_t span = 2; span <= 3; ++span) {
        directed_edge parallel[] = {{0,span},{0,span}};
        source.dag = (directed_graph_view){span + 1,2,parallel};
        open_fixture(&source, &f);
        check_score(&f, expanded_crossings(&f));
        assert(!f.index.enter_offsets[f.problem.row_count] && !f.index.leave_offsets[f.problem.row_count]);
        check_permutations(&f); close_fixture(&f);
    }
}

/* Helpers at Stage, Goal and root depth, plus empty authored containers. Row
 * filtering must follow every shared ancestor order across the whole span. */
static void check_hierarchy(void){
    const int64_t levels[] = {0,0,1,1,2,2,3,3};
    const uint32_t stages[] = {0,1,0,2,1,2,0,2}, goals[] = {0,0,1,2};
    const directed_edge edges[] = {{0,6},{1,4},{0,4},{0,7},{2,5},{3,6}};
    ordering_source source = {.dag={8,6,edges}, .node_levels=levels,
        .stage_count=4,.goal_count=3,.node_stage=stages,.stage_goal=goals};
    fixture f = {0}; open_fixture(&source, &f);
    check_score(&f, expanded_crossings(&f));
    check_permutations(&f); close_fixture(&f);
}

static void check_empty(void){
    ordering_source source = {0}; fixture f = {0};
    open_fixture(&source, &f); check_score(&f, 0); close_fixture(&f);
    const int64_t levels[] = {0,0}; const uint32_t stages[] = {0,0}, goal = 0;
    source = (ordering_source){.dag={2,0,NULL},.node_levels=levels,
        .stage_count=1,.goal_count=1,.node_stage=stages,.stage_goal=&goal};
    open_fixture(&source, &f); check_score(&f, 0); close_fixture(&f);
}

/* One exact reversed matching, not graph enumeration. Its N*(N-1)/2 result
 * exceeds UINT32_MAX, checking merge-sort accumulation and the public total. */
static void check_large_count(void){
    const uint32_t size = 100000, count = 2 * size, goal = 0;
    int64_t *levels = malloc((size_t)count * sizeof(*levels));
    uint32_t *stages = calloc(count, sizeof(*stages));
    directed_edge *edges = malloc((size_t)size * sizeof(*edges));
    uint32_t *items = malloc((size_t)count * sizeof(*items));
    assert(levels && stages && edges && items);
    for (uint32_t i = 0; i < size; ++i) {
        levels[i] = 0; levels[size + i] = 1;
        edges[i] = (directed_edge){i,size + i};
        items[i] = i; items[size + i] = count - 1 - i;
    }
    ordering_source source = {.dag={count,size,edges}, .node_levels=levels,
        .stage_count=1,.goal_count=1,.node_stage=stages,.stage_goal=&goal};
    fixture f = {0}; open_fixture(&source, &f); stage_order(&f, items);
    uint64_t score = 0;
    assert(score_ordering_spans(&f.index, f.children, &score) == ORDERING_OK);
    assert(score == (uint64_t)size * (size - 1) / 2 && score > UINT32_MAX);
    close_fixture(&f); free(items); free(edges); free(stages); free(levels);
}

int main(void){
    check_two_rows(); check_spans(); check_hierarchy(); check_empty(); check_large_count();
    puts("span crossing tests passed (expanded oracle, shared endpoints, spans, hierarchy, uint64 total)");
    return 0;
}
