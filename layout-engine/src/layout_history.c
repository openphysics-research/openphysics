#include "../headers/layout_history.h"
#include <stdlib.h>

/* SCC partitions contain no empty parts. Matching the first member's old
 * part, the cardinality and every remaining member suffices for exact identity. */
static void match_parts(const graph_partition *old, const graph_partition *next,
                        const uint32_t *new_to_old, uint32_t *result) {
    for (uint32_t p = 0; p < next->part_count; ++p) {
        uint32_t begin = next->vertex_offsets[p], end = next->vertex_offsets[p + 1];
        uint32_t member = new_to_old[next->vertices[begin]], match = LAYOUT_NO_MATCH;
        if (member != LAYOUT_NO_MATCH) {
            uint32_t candidate = old->part_of[member];
            if (old->vertex_offsets[candidate + 1] - old->vertex_offsets[candidate] ==
                end - begin) {
                match = candidate;
                for (uint32_t i = begin + 1; i < end; ++i) {
                    member = new_to_old[next->vertices[i]];
                    if (member == LAYOUT_NO_MATCH || old->part_of[member] != candidate) {
                        match = LAYOUT_NO_MATCH;
                        break;
                    }
                }
            }
        }
        result[p] = match;
    }
}
void free_layout_level_history(layout_level_history *h) {
    if (!h) return;
    free(h->stage_scc_previous);
    free(h->goal_scc_previous);
    free(h->nodes);
    free(h->stage_sccs);
    free(h->goal_sccs);
    *h = (layout_level_history){0};
}
static assignment_history level_prior(int64_t value) {
    return (assignment_history){value, 1, 0};
}
int build_layout_start_order_history(const layout_changes *c, const layout_hierarchy *old,
                                     const layout_hierarchy *next,
                                     const hierarchical_assignment_result *levels,
                                     layout_level_history *out) {
    uint32_t n = c->nodes.current_count, s = next->stages_by_scc.part_count,
             g = next->goals_by_scc.part_count;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)n > SIZE_MAX / sizeof(assignment_history) ||
        (uint64_t)s > SIZE_MAX / sizeof(assignment_history) ||
        (uint64_t)g > SIZE_MAX / sizeof(assignment_history))
        return 1;
#endif
    layout_level_history r = {0};
    r.stage_scc_previous = s ? malloc((size_t)s * sizeof(uint32_t)) : NULL;
    r.goal_scc_previous = g ? malloc((size_t)g * sizeof(uint32_t)) : NULL;
    r.nodes = n ? malloc((size_t)n * sizeof *r.nodes) : NULL;
    r.stage_sccs = s ? malloc((size_t)s * sizeof *r.stage_sccs) : NULL;
    r.goal_sccs = g ? malloc((size_t)g * sizeof *r.goal_sccs) : NULL;
    int status = 1;
    if ((n && !r.nodes) || (s && (!r.stage_sccs || !r.stage_scc_previous)) ||
        (g && (!r.goal_sccs || !r.goal_scc_previous)))
        goto cleanup;
    match_parts(&old->stages_by_scc, &next->stages_by_scc, c->stages.new_to_old,
                r.stage_scc_previous);
    match_parts(&old->goals_by_scc, &next->goals_by_scc, c->goals.new_to_old, r.goal_scc_previous);
    for (uint32_t i = 0; i < g; ++i) {
        uint32_t p = r.goal_scc_previous[i];
        r.goal_sccs[i] = p == LAYOUT_NO_MATCH ? (assignment_history){.dirty = 1}
                                              : level_prior(levels->goal_scc_offsets[p]);
    }
    for (uint32_t i = 0; i < s; ++i) {
        uint32_t p = r.stage_scc_previous[i];
        int same =
            p != LAYOUT_NO_MATCH && r.goal_scc_previous[next->stage_sccs_by_goal_scc.part_of[i]] ==
                                        old->stage_sccs_by_goal_scc.part_of[p];
        for (uint32_t j = next->stages_by_scc.vertex_offsets[i];
             same && j < next->stages_by_scc.vertex_offsets[i + 1]; ++j)
            if (c->stages.reparented[next->stages_by_scc.vertices[j]]) same = 0;
        r.stage_sccs[i] =
            same ? level_prior(levels->stage_scc_offsets[p]) : (assignment_history){.dirty = 1};
    }
    for (uint32_t i = 0; i < n; ++i) {
        uint32_t p = c->nodes.new_to_old[i];
        int same =
            p != LAYOUT_NO_MATCH && r.stage_scc_previous[next->nodes_by_stage_scc.part_of[i]] ==
                                        old->nodes_by_stage_scc.part_of[p];
        if (c->nodes.reparented[i]) same = 0;
        r.nodes[i] = same ? level_prior(levels->node_local_levels[p])
                          : (assignment_history){.dirty = 1};
    }
    r.view = (hierarchical_assignment_history){r.nodes, r.stage_sccs, r.goal_sccs};
    *out = r;
    r = (layout_level_history){0};
    status = 0;
cleanup:
    free_layout_level_history(&r);
    return status;
}
void free_layout_order_history(layout_order_history *h) {
    if (!h) return;
    free(h->nodes);
    free(h->stages);
    free(h->goals);
    free(h->node_chains);
    *h = (layout_order_history){0};
}
int build_layout_start_order_horizontal_history(const layout_changes *c,
                                                const horizontal_order_result *old,
                                                layout_order_history *out) {
    layout_order_history r = {0};
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)c->nodes.current_count > SIZE_MAX / sizeof(ordering_history) ||
        (uint64_t)c->stages.current_count > SIZE_MAX / sizeof(ordering_history) ||
        (uint64_t)c->goals.current_count > SIZE_MAX / sizeof(ordering_history))
        return 1;
#endif
    r.nodes =
        c->nodes.current_count ? malloc((size_t)c->nodes.current_count * sizeof *r.nodes) : NULL;
    r.stages =
        c->stages.current_count ? malloc((size_t)c->stages.current_count * sizeof *r.stages) : NULL;
    r.goals =
        c->goals.current_count ? malloc((size_t)c->goals.current_count * sizeof *r.goals) : NULL;
    r.node_chains = c->nodes.current_count
                        ? malloc((size_t)c->nodes.current_count * sizeof *r.node_chains) : NULL;
    if ((c->nodes.current_count && (!r.nodes || !r.node_chains)) ||
        (c->stages.current_count && !r.stages) ||
        (c->goals.current_count && !r.goals)) {
        free_layout_order_history(&r);
        return 1;
    }
    for (uint32_t i = 0; i < c->nodes.current_count; ++i) {
        r.nodes[i] = (ordering_history){.dirty = 1};
        r.node_chains[i] = LAYOUT_NO_MATCH;
    }
    for (uint32_t i = 0; i < c->stages.current_count; ++i)
        r.stages[i] = (ordering_history){.dirty = 1};
    for (uint32_t i = 0; i < c->goals.current_count; ++i)
        r.goals[i] = (ordering_history){.dirty = 1};
    for (uint32_t i = 0; i < old->goal_count; ++i) {
        uint32_t id = c->goals.old_to_new[old->goals[i]];
        if (id != LAYOUT_NO_MATCH) r.goals[id] = (ordering_history){i, 1, 0};
    }
    for (uint32_t parent = 0; parent < old->goal_count; ++parent)
        for (uint32_t i = old->stage_offsets[parent]; i < old->stage_offsets[parent + 1]; ++i) {
            uint32_t id = c->stages.old_to_new[old->stages[i]];
            if (id != LAYOUT_NO_MATCH && !(c->stages.reparented[id]))
                r.stages[id] = (ordering_history){i - old->stage_offsets[parent], 1, 0};
        }
    for (uint32_t row = 0; row < old->row_count; ++row)
        for (uint32_t i = old->row_offsets[row]; i < old->row_offsets[row + 1]; ++i) {
            uint32_t id = c->nodes.old_to_new[old->nodes[i]];
            if (id != LAYOUT_NO_MATCH && !(c->nodes.reparented[id])) {
                r.nodes[id] = (ordering_history){i - old->row_offsets[row], 1, 0};
                r.node_chains[id] = row;
            }
        }
    *out = r;
    return 0;
}
