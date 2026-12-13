#pragma once

#include "directed_graph.h"

/* Previous ordinal within the same ordering domain, not an array-slot pin.
 * Upstream remaps history to current authored IDs/domains and supplies dirt.
 * Clean entries require present != 0. NULL history means all new/dirty.
 * Goal domains are root, Stage domains are their Goal, node domains are their
 * Stage and row. Moving a parent does not grant permission to reorder children.
 */
typedef struct {
    uint32_t previous;
    unsigned char present, dirty;
} ordering_history;

typedef struct {
    directed_graph_view dag;
    const int64_t *node_levels;      /* dag.vertex_count, composed vertical levels */
    uint32_t stage_count, goal_count;
    const uint32_t *node_stage;      /* dag.vertex_count authored Stage IDs */
    const uint32_t *stage_goal;      /* stage_count authored Goal IDs */
    const ordering_history *nodes, *stages, *goals; /* optional, source-ID indexed */
    /* Optional independent node-history comparison frames, source-ID indexed.
     * Equal tags share old ordinals only within the same current Stage and row.
     * Different tags retain separate subsequences when old rows merge. NULL
     * means a single history chain in each current Stage and row.
     * Tags for absent/dirty entries are ignored by hard history constraints. */
    const uint32_t *node_history_chains;
} ordering_source;

typedef enum { ORDERING_ROOT, ORDERING_GOAL, ORDERING_STAGE } ordering_scope_kind;
typedef struct {
    ordering_scope_kind kind;
    uint32_t id;                    /* authored ID; root uses 0 */
} ordering_scope;

typedef enum { ORDERING_NODE, ORDERING_HELPER } ordering_item_kind;
typedef struct {
    ordering_item_kind kind;
    uint32_t row;                   /* index into row_levels, not a level value */
    ordering_scope parent;          /* node's Stage, or supplied helper scope */
    uint32_t node;                  /* authored node ID for NODE; ignored for HELPER */
    uint32_t member_begin, member_end; /* HELPER: nonempty source-edge slice;
                                       * NODE: both zero */
} ordering_item;

typedef struct {
    uint32_t source, target;        /* prepared item IDs */
    uint32_t member_begin, member_end; /* nonempty original-edge slice */
} ordering_connection;

typedef enum {
    ORDERING_GOALS,                 /* domain = 0; before/after are Goal IDs */
    ORDERING_STAGES,                /* domain = Goal ID; before/after are Stage IDs */
    ORDERING_ROW                    /* domain = row index; before/after are item IDs */
} ordering_domain;
typedef struct {
    ordering_domain kind;
    uint32_t domain, before, after;
} ordering_relation;

/* Borrowed description of already-prepared leaves/connections/relations.
 * Goal and Stage containers use authored maps directly; no duplicate container
 * vertices, SCC containers, or temporary Goal/Stage boxes are introduced here.
 * members retains original DAG edge IDs, including constituents of a group.
 * Slices may share storage: all segments of one path can use the same slice.
 */
typedef struct {
    uint32_t row_count, item_count, connection_count, member_count, relation_count;
    const int64_t *row_levels;      /* strictly increasing occupied levels */
    const ordering_item *items;     /* arbitrary item-ID order; one per real node */
    const ordering_connection *connections;
    const uint32_t *members;
    const ordering_relation *relations;
} ordering_preparation;

/* Immutable after construction. Only source is borrowed; all other arrays owned.
 * Row slices hold item IDs, Stage slices hold authored Stage IDs, initially in
 * ascending ID order. These are membership indexes, not a feasible ordering.
 */
typedef struct {
    ordering_source source;
    uint32_t row_count, item_count, connection_count, member_count, relation_count;
    int64_t *row_levels;
    ordering_item *items;
    ordering_connection *connections;
    uint32_t *members;
    ordering_relation *relations;
    uint32_t *stage_offsets, *stage_ids; /* goal_count + 1; stage_count */
    uint32_t *row_offsets, *row_items;   /* row_count + 1; item_count */
} ordering_problem;

/* Own three permutations; borrow the problem and its slice boundaries.
 * goals: all authored Goals. stages: each Goal's authored Stages, with slices
 * indexed by Goal ID (not by its position in goals). items: complete row leaves.
 * Trial/current/best candidates share the same problem, never mutable arrays.
 *
 * A FEASIBLE state additionally obeys mandatory/history relations and hierarchy:
 * descendants are contiguous within each row and follow shared sibling orders.
 * Helpers are leaves of their declared scope and can sit between child blocks.
 * A shared container move must update all affected rows as a single candidate.
 * This data module checks permutations only; ordering_feasibility.h provides
 * feasible initialization/checking.
 */
typedef struct {
    const ordering_problem *problem;
    uint32_t *goals, *stages, *items;
} ordering_state;

/* Fully owned authored output; no borrowed problem, state or source arrays.
 * stages is sliced by Goal ID. nodes is sliced by row index and contains source
 * node IDs. Helper-only rows are omitted; retained row_levels are not renumbered.
 * Empty authored containers stay in goals/stages. No coordinates or route pins.
 */
typedef struct {
    uint32_t goal_count, stage_count, row_count, node_count;
    uint32_t *goals, *stage_offsets, *stages;
    int64_t *row_levels;
    uint32_t *row_offsets, *nodes;
} horizontal_order_result;

typedef enum {
    ORDERING_OK = 0,
    ORDERING_INVALID,
    ORDERING_NO_MEMORY,
    ORDERING_RANGE,
    ORDERING_INFEASIBLE
} ordering_status;

/* All constructors require non-NULL, zero-initialized out, and readable inputs
 * of the documented lengths (NULL allowed for zero-length arrays). Failure
 * leaves out untouched. Offset arrays always have a sentinel, even when empty;
 * other owned zero-length arrays are NULL. Free functions also reset the record.
 *
 * Source is a valid DAG with valid authored membership and compatible history;
 * it must outlive the problem/states. No topology/vertical/dirt analysis here.
 * Build checks prepared record IDs, node coverage/levels, occupied rows and
 * relation domains, then copies arrays and constructs linear membership indexes.
 * It does not generate helpers, resolve history or test relation feasibility.
 * Connection adjacency/provenance semantics are preparation-policy obligations;
 * this contract permits long connections for policies that support them.
 */
ordering_status build_ordering_problem(const ordering_source *source,
                                       const ordering_preparation *prepared,
                                       ordering_problem *out);
void free_ordering_problem(ordering_problem *problem);

/* Copy supplied permutations, checking exactly-once and slice membership.
 * These checks do not certify feasibility.
 */
ordering_status build_ordering_state(const ordering_problem *problem,
                                     const uint32_t *goals, const uint32_t *stages,
                                     const uint32_t *items, ordering_state *out);
void free_ordering_state(ordering_state *state);

/* Filter a structurally valid state; caller decides whether to project a trial
 * or an accepted feasible state. No repair, optimization, or feasibility claim.
 * Result survives freeing both state and problem (and their borrowed inputs).
 */
ordering_status project_horizontal_order(const ordering_state *state,
                                         horizontal_order_result *out);
void free_horizontal_order(horizontal_order_result *result);
