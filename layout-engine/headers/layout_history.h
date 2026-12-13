#pragma once
#include "layout_changes.h"
#include "hierarchical_assignment.h"
#include "ordering.h"

/* Owned current-ID histories. SCC correspondence requires identical sets of
 * authored members, not equal numeric SCC IDs. Histories are absent on a new
 * local domain (including SCC merge/split and reparenting). */
typedef struct {
    uint32_t *stage_scc_previous, *goal_scc_previous;
    assignment_history *nodes, *stage_sccs, *goal_sccs;
    hierarchical_assignment_history view;
} layout_level_history;

/* Candidate retained starts. Both hierarchies use their generation's accepted
 * node DAG; prior levels are the successful prior recursive result. Changed
 * incidence and contents retain mapped previous starts; new objects,
 * reparented objects and changed sibling domains have absent history. This
 * does not choose compatible order dirt.
 * assign_start_ordered_hierarchical_levels runs select_start_order_dirt after
 * completed child spans/rebases. O(N+S+G) time/space. */
int build_layout_start_order_history(const layout_changes *changes,
                                     const layout_hierarchy *previous,
                                     const layout_hierarchy *current,
                                     const hierarchical_assignment_result *levels,
                                     layout_level_history *out);
void free_layout_level_history(layout_level_history *history);

typedef struct {
    ordering_history *nodes, *stages, *goals;
    uint32_t *node_chains; /* current-ID old-row comparison frame tags */
} layout_order_history;
/* Remap previous authored ordinals; Stage/Goal ordinals use authored parent
 * domains. Retain each surviving old (Stage,row) subsequence in
 * its current (Stage,row), including independent chains when old rows merge.
 * Translation/splitting creates no permission to reorder. New/reparented
 * objects have absent, dirty history. Incidence/contents edit facts require
 * recomputation, but do not grant permission to reorder surviving siblings.
 * Caller may explicitly mark entries dirty after construction to release their
 * relations. Supply node_chains as ordering_source.node_history_chains; their
 * tags never compare ordinals across independent frames. Standard preparers
 * add no conflicting hard relations; custom relations require compatibility.
 * Time/space O(N+S+G), independent of changed-edge count. */
int build_layout_start_order_horizontal_history(const layout_changes *changes,
                                                const horizontal_order_result *previous,
                                                layout_order_history *out);
void free_layout_order_history(layout_order_history *history);

/* All inputs are successful producer results for the matching generations.
 * Builders own their outputs, borrow no pointers, require zero-initialized out,
 * and leave it untouched on failure (1). Empty arrays may be NULL. */
