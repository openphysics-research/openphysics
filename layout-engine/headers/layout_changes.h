#pragma once
#include "data_structures.h"

#define LAYOUT_NO_MATCH UINT32_MAX

typedef struct {
    uint32_t current_count;
    uint32_t *old_to_new, *new_to_old; /* respective generation's entity count */
    /* Current IDs whose authored parent changed; NULL for Goals. New objects
     * are identified by new_to_old == LAYOUT_NO_MATCH, not by this array. */
    unsigned char *reparented;
} layout_change_map;

typedef struct {
    layout_change_map nodes, stages, goals;
} layout_changes;

/* Valid graph generations and injective authored-key remaps are supplied by
 * the caller. Remaps use index_remap's deleted tail convention. Copy identity
 * correspondence and mark surviving nodes/Stages whose authored parent changed.
 * A pure ID permutation is not a reparenting. Edge edits do not invalidate
 * start-order history: the current hierarchy and precedence select its dirt.
 * No input storage is retained. Time and memory O(N+S+G), summed over both
 * generations. Counts/arrays obey producer contracts. out must be zero-
 * initialized; failures (1) leave it untouched. */
int build_layout_changes(const graph_data *previous, const graph_data *current,
                         const index_remap *nodes, const index_remap *stages,
                         const index_remap *goals, layout_changes *out);
void free_layout_changes(layout_changes *changes);
