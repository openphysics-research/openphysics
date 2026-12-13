#include "../headers/ordering_spans.h"

#include <stdlib.h>
#include <string.h>

/* A tree leaf has one global rank, and filtering inactive leaves preserves
 * relative order on every row. Hence two vertical middles never cross. A stub
 * crosses a middle exactly when the middle's rank is strictly between its two
 * endpoint ranks. Sweep gaps with one persistent Fenwick tree of active middle
 * ranks, processing leave events before enter events.
 *
 * The remaining pairs are stubs in the same gap. Sort by (source,target), then
 * count strict target inversions with merge sort: ascending targets within a
 * shared-source group exclude shared sources; strict inversions exclude shared
 * targets. Both passes visit only stubs, not expanded rows or segment pairs.
 * After the linear containment-tree traversal, time is
 * O((I+E+R) log(I+E+1)); scratch O(I+E), plus logarithmic merge-sort stack.
 * Search reuses scratch between scores. Each score still reconstructs leaf
 * ranks and sorts each included stub slice twice. Nonroot scores traverse
 * prefiltered sparse gap/event lists; root scores use the global lists.
 * Every counted crossing involves a stub and a different original edge. Thus
 * the total is at most S*(E-1), where S is the prepared connection count. Both
 * S and E fit uint32, so uint64 suffices for the endpoint-span representation.
 */
typedef ordering_span_stub ranked_stub;

static void middle_update(uint32_t *tree, uint32_t count, uint32_t rank, int enter){
    for (uint32_t t = rank; t < count; t |= t + 1) {
        if (enter) ++tree[t];
        else --tree[t];
    }
}

/* Number of active ranks strictly below end. */
static uint32_t middle_prefix(const uint32_t *tree, uint32_t end){
    uint32_t count = 0;
    for (uint32_t t = end; t; t &= t - 1) count += tree[t - 1];
    return count;
}

static int before(ranked_stub a, ranked_stub b, int by_target){
    if (by_target) return a.target <= b.target;
    return a.source < b.source || (a.source == b.source && a.target <= b.target);
}

static uint64_t sort_stubs(ranked_stub *stubs, ranked_stub *scratch,
                           uint32_t count, int by_target){
    if (count < 2) return 0;
    uint32_t middle = count / 2;
    uint64_t crossings = sort_stubs(stubs, scratch, middle, by_target) +
        sort_stubs(stubs + middle, scratch + middle, count - middle, by_target);
    uint32_t left = 0, right = middle, next = 0;
    while (left < middle && right < count) {
        if (before(stubs[left], stubs[right], by_target)) scratch[next++] = stubs[left++];
        else {
            scratch[next++] = stubs[right++];
            if (by_target) crossings += middle - left;
        }
    }
    while (left < middle) scratch[next++] = stubs[left++];
    while (right < count) scratch[next++] = stubs[right++];
    memcpy(stubs, scratch, (size_t)count * sizeof(*stubs));
    return crossings;
}

void free_ordering_span_score(ordering_span_score_workspace *work){
    free(work->scratch); free(work->stubs); free(work->middle);
    free(work->rank); free(work->order);
    *work = (ordering_span_score_workspace){0};
}

ordering_status prepare_ordering_span_score(const ordering_span_index *index,
                                             ordering_span_score_workspace *out){
    const ordering_problem *problem = index->constraints->problem;
    ordering_span_score_workspace work = {0};
    if (!index->stub_count) { *out = work; return ORDERING_OK; }
    uint32_t items = problem->item_count;
#if SIZE_MAX <= UINT32_MAX
    if (items > SIZE_MAX / sizeof(uint32_t) ||
        index->stub_count > SIZE_MAX / sizeof(ranked_stub)) return ORDERING_RANGE;
#endif
    work.order = malloc((size_t)items * sizeof(*work.order));
    work.rank = malloc((size_t)items * sizeof(*work.rank));
    work.middle = malloc((size_t)items * sizeof(*work.middle));
    work.stubs = malloc((size_t)index->stub_count * sizeof(*work.stubs));
    work.scratch = malloc((size_t)index->stub_count * sizeof(*work.scratch));
    if (!work.order || !work.rank || !work.middle || !work.stubs || !work.scratch) {
        free_ordering_span_score(&work);
        return ORDERING_NO_MEMORY;
    }
    *out = work;
    return ORDERING_OK;
}

/* A container's leaves are one contiguous interval in the global leaf order.
 * Reordering its children cannot change a comparison with a leaf outside that
 * interval. A changing stub/stub crossing therefore has at least one endpoint
 * of EACH stub inside; a changing stub/middle crossing has the middle and at
 * least one stub endpoint inside. Everything omitted below is constant under
 * this parent's permutations. Subtracting two such scores gives the exact
 * complete-score difference, including crossings with external endpoints.
 * Keep global ranks: collapsing external endpoints would lose their order. */
uint64_t score_ordering_span_scope_capped_work(const ordering_span_index *index,
                                               const uint32_t *children, uint32_t parent,
                                               ordering_span_score_workspace *work,
                                               uint64_t limit){
    if (!limit || !index->stub_count) return 0;
    const ordering_problem *problem = index->constraints->problem;
    uint32_t items = problem->item_count;
    uint32_t *rank = work->rank, *middle = work->middle;
    ranked_stub *stubs = work->stubs, *scratch = work->scratch;
    memset(middle, 0, (size_t)items * sizeof(*middle));
    ordering_span_leaf_order(index, children, work->order, rank);
    uint64_t crossings = 0;
    int root = parent == index->parent_count - 1;
    const uint32_t *enter_items = root ? index->enter_items : index->scope_enter_items;
    const uint32_t *leave_items = root ? index->leave_items : index->scope_leave_items;
    uint32_t first = root ? 0 : index->scope_offsets[parent];
    uint32_t last = root ? problem->row_count : index->scope_offsets[parent + 1];
    for (uint32_t gap = first; gap < last; ++gap) {
        uint32_t leave_begin, leave_end, enter_begin, enter_end, begin, end;
        if (root) {
            leave_begin = index->leave_offsets[gap]; leave_end = index->leave_offsets[gap + 1];
            enter_begin = index->enter_offsets[gap]; enter_end = index->enter_offsets[gap + 1];
            begin = index->stub_offsets[gap]; end = index->stub_offsets[gap + 1];
        } else {
            ordering_span_scope_gap a = index->scope_gaps[gap], b = index->scope_gaps[gap + 1];
            leave_begin = a.leave_begin; leave_end = b.leave_begin;
            enter_begin = a.enter_begin; enter_end = b.enter_begin;
            begin = a.stub_begin; end = b.stub_begin;
        }
        for (uint32_t e = leave_begin; e < leave_end; ++e)
            middle_update(middle, items, rank[leave_items[e]], 0);
        for (uint32_t e = enter_begin; e < enter_end; ++e)
            middle_update(middle, items, rank[enter_items[e]], 1);
        uint32_t count = 0;
        for (uint32_t e = begin; e < end; ++e) {
            ordering_span_stub endpoints = index->stubs[root ? e : index->scope_stub_ids[e]];
            ranked_stub stub = {rank[endpoints.source], rank[endpoints.target]};
            stubs[count++] = stub;
            uint32_t low = stub.source < stub.target ? stub.source : stub.target;
            uint32_t high = stub.source < stub.target ? stub.target : stub.source;
            if (high > low + 1)
                crossings += middle_prefix(middle, high) - middle_prefix(middle, low + 1);
        }
        /* Rejection is already certain if stub/middle crossings reach the
         * limit; omit this gap's two sorts as well as the remaining gaps. */
        if (crossings >= limit) return limit;
        (void)sort_stubs(stubs, scratch, count, 0);
        crossings += sort_stubs(stubs, scratch, count, 1);
        if (crossings >= limit) return limit;
    }
    return crossings;
}

uint64_t score_ordering_span_scope_work(const ordering_span_index *index,
                                        const uint32_t *children, uint32_t parent,
                                        ordering_span_score_workspace *work){
    return score_ordering_span_scope_capped_work(index, children, parent, work, UINT64_MAX);
}

ordering_status score_ordering_span_scope(const ordering_span_index *index,
                                          const uint32_t *children,
                                          uint32_t parent, uint64_t *out){
    ordering_span_score_workspace work = {0};
    ordering_status status = prepare_ordering_span_score(index, &work);
    if (status != ORDERING_OK) return status;
    *out = score_ordering_span_scope_work(index, children, parent, &work);
    free_ordering_span_score(&work);
    return ORDERING_OK;
}

ordering_status score_ordering_spans(const ordering_span_index *index,
                                      const uint32_t *children, uint64_t *out){
    return score_ordering_span_scope(index, children, index->parent_count - 1, out);
}
