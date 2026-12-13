#pragma once

#include "ordering_sibling_search.h"
#include "prepare_ordering.h"

/* Restricted ordering uses independent singleton tokens on the first and last
 * interior rows, plus one fixed middle interval token; short spans merge
 * coincident pieces. All pieces retain their authored LCA. A single ordered
 * containment tree induces every row by filtering leaves by
 * activity. Each piece keeps one sibling position throughout its own interval,
 * including a fixed side of every sibling authored container. Endpoint freedom
 * does not restore arbitrary independent per-row helper permutations. No
 * geometry or route pin is implied.
 *
 * Borrow a successfully prepared problem and its constraints. Authored nodes
 * have item ID == node ID. An edge's helper pieces have consecutive IDs and
 * increasing first active rows. All arrays below are owned. Membership
 * IDs use constraints' Goal/Stage/item vertex convention; parent slots are
 * container vertex IDs, with the root at parent_count-1.
 */
typedef struct { uint32_t source, target; } ordering_span_stub;
typedef struct {
    uint32_t stub_begin, enter_begin, leave_begin;
} ordering_span_scope_gap;
typedef struct {
    const ordering_constraints *constraints;
    uint32_t parent_count, stub_count;
    uint32_t *child_offsets, *children, *child_id;
    /* Stable slices of lifted local-child hard arcs, grouped by parent.
     * Retains 4*(parent_count+1)+8*relation_count bytes. */
    uint32_t *precedence_offsets;
    directed_edge *precedences;
    uint32_t *last_row, *edge_span; /* edge_span[e] is its first helper, or UINT32_MAX */
    ordering_span_stub *stubs;
    uint32_t *stub_offsets;
    /* Vertical middles are active in gaps [first_row,last_row). Only spans
     * with at least one such gap have enter/leave events. Offsets have R+1
     * entries, events carry item IDs; stubs also have R gap slices. */
    uint32_t *enter_offsets, *enter_items, *leave_offsets, *leave_items;
    /* Sparse nonroot scope slices, in global gap and member order. Each gap's
     * member slices end at the next record's begins; the final record is a
     * sentinel. Gap order is implicit in record order. Stub IDs refer to
     * stubs; event lists carry item IDs. Retains
     * 4*(parent_count+1)+12*(Q+1)+4*(A+2*B) bytes, where Q is the number of
     * nonempty scope gaps and A/B are stub/middle memberships in nonroot scopes.
     * The fixed containment depth makes Q, A and B linear in I+E. */
    uint32_t *scope_offsets;
    ordering_span_scope_gap *scope_gaps;
    uint32_t *scope_stub_ids, *scope_enter_items, *scope_leave_items;
} ordering_span_index;

/* out is non-NULL and zero-initialized; failure leaves it untouched. */
ordering_status build_ordering_span_index(const ordering_constraints *constraints,
                                           ordering_span_index *out);
void free_ordering_span_index(ordering_span_index *index);

/* children is a full vertex permutation, grouped by index->child_offsets.
 * Each group obeys mandatory sibling relations. Both output arrays have I
 * entries and are caller-allocated. Tree depth is Goal/Stage/leaf; traversal
 * takes O(G+S+I) time, including empty authored containers. */
void ordering_span_leaf_order(const ordering_span_index *index,
                              const uint32_t *children,
                              uint32_t *order, uint32_t *rank);

/* Exact crossings of this restricted normalized proxy. Count boundary-stub
 * inversions and stub/vertical-middle intersections, without row expansion.
 * Shared endpoints are excluded. Middle/middle crossings are zero by
 * construction. O(G+S+(I+E+R) log(I+E+1)) time and O(I+E+R) scratch. */
ordering_status score_ordering_spans(const ordering_span_index *index,
                                      const uint32_t *children, uint64_t *out);

/* Score only stub pairs touching this parent's subtree, and their crossings
 * with its vertical middles. For two trees differing only in this parent's
 * child permutation, the score difference equals the complete-score difference.
 * External endpoint ranks are retained. parent is a valid parent slot; root
 * gives the complete score. Nonroot scores visit only their sparse gap, stub
 * and middle-event lists; every score still reconstructs global leaf ranks. */
ordering_status score_ordering_span_scope(const ordering_span_index *index,
                                          const uint32_t *children,
                                          uint32_t parent, uint64_t *out);

/* Repeated scores of one index can share this scratch. It contains no cached
 * scores or ranks: each call overwrites ranks and resets the active middles.
 * The _work call requires scratch successfully prepared for this same index.
 * Initialize once for the index, then free after the last score. */
typedef struct {
    uint32_t *order, *rank, *middle;
    ordering_span_stub *stubs, *scratch;
} ordering_span_score_workspace;
ordering_status prepare_ordering_span_score(const ordering_span_index *index,
                                             ordering_span_score_workspace *out);
void free_ordering_span_score(ordering_span_score_workspace *work);
uint64_t score_ordering_span_scope_work(const ordering_span_index *index,
                                        const uint32_t *children, uint32_t parent,
                                        ordering_span_score_workspace *work);
/* Return min(exact scoped score, limit). Every contribution is nonnegative,
 * so reaching limit proves that this candidate cannot strictly improve it.
 * May stop with scratch partially filled; the next score initializes it anew.
 * UINT64_MAX requests an exact score; zero needs no traversal. */
uint64_t score_ordering_span_scope_capped_work(const ordering_span_index *index,
                                               const uint32_t *children, uint32_t parent,
                                               ordering_span_score_workspace *work,
                                               uint64_t limit);

typedef struct {
    ordering_search_result search; /* projected compact state + normal counters */
    uint32_t *children;            /* retained full ordered containment tree */
} ordering_span_result;

/* Same Forster/local-policy contract and strict complete-score acceptance as
 * sibling search, but moving a piece changes its position on all its active rows.
 * Source/history/hard relations remain unchanged. No expanded row arrays are
 * allocated. Zero budgets still return the feasible initial tree and score.
 * out must be zero-initialized; failure leaves it untouched. */
ordering_status search_ordering_spans(const ordering_span_index *index,
                                       ordering_search_options options,
                                       ordering_proposal_function propose, void *proposal_context,
                                       ordering_trial_function observe, void *observer_context,
                                       ordering_span_result *out);
void free_ordering_span_result(ordering_span_result *result);
