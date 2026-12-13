#include "../headers/layout_changes.h"
#include <stdlib.h>

static void free_map(layout_change_map *map) {
    free(map->old_to_new);
    free(map->new_to_old);
    free(map->reparented);
}
void free_layout_changes(layout_changes *changes) {
    if (!changes) return;
    free_map(&changes->nodes);
    free_map(&changes->stages);
    free_map(&changes->goals);
    *changes = (layout_changes){0};
}
static int copy_map(const index_remap *source, int has_parent, layout_change_map *out) {
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)source->old_len > SIZE_MAX / sizeof(uint32_t) ||
        (uint64_t)source->next_len > SIZE_MAX / sizeof(uint32_t))
        return 1;
#endif
    out->current_count = source->next_len;
    out->old_to_new = source->old_len ? malloc((size_t)source->old_len * sizeof(uint32_t)) : NULL;
    out->new_to_old = source->next_len ? malloc((size_t)source->next_len * sizeof(uint32_t)) : NULL;
    out->reparented = has_parent && source->next_len ? calloc(source->next_len, 1) : NULL;
    if ((source->old_len && !out->old_to_new) ||
        (source->next_len && (!out->new_to_old || (has_parent && !out->reparented))))
        return 1;
    for (uint32_t i = 0; i < source->next_len; ++i) out->new_to_old[i] = LAYOUT_NO_MATCH;
    for (uint32_t i = 0; i < source->old_len; ++i) {
        uint32_t current = source->old_to_working[i];
        out->old_to_new[i] = current < source->next_len ? current : LAYOUT_NO_MATCH;
        if (current < source->next_len) out->new_to_old[current] = i;
    }
    return 0;
}
int build_layout_changes(const graph_data *previous, const graph_data *current,
                         const index_remap *nodes, const index_remap *stages,
                         const index_remap *goals, layout_changes *out) {
    if (!previous || !current || !nodes || !stages || !goals || !out ||
        nodes->old_len != previous->nodeArrLen || nodes->next_len != current->nodeArrLen ||
        stages->old_len != previous->stageArrLen || stages->next_len != current->stageArrLen ||
        goals->old_len != previous->goalArrLen || goals->next_len != current->goalArrLen)
        return 1;
    layout_changes c = {0};
    if (copy_map(nodes, 1, &c.nodes) || copy_map(stages, 1, &c.stages) ||
        copy_map(goals, 0, &c.goals)) {
        free_layout_changes(&c);
        return 1;
    }
    for (uint32_t old = 0; old < previous->nodeArrLen; ++old) {
        uint32_t next = c.nodes.old_to_new[old];
        if (next != LAYOUT_NO_MATCH)
            c.nodes.reparented[next] =
                c.stages.old_to_new[previous->nodeArr[old].parent_stage] !=
                current->nodeArr[next].parent_stage;
    }
    for (uint32_t old = 0; old < previous->stageArrLen; ++old) {
        uint32_t next = c.stages.old_to_new[old];
        if (next != LAYOUT_NO_MATCH)
            c.stages.reparented[next] =
                c.goals.old_to_new[previous->stageArr[old].parent_goal] !=
                current->stageArr[next].parent_goal;
    }
    *out = c;
    return 0;
}
