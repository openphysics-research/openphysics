#include "../headers/level_composition.h"

local_assignment_status compose_node_levels(
    const layout_hierarchy *hierarchy, const int64_t *goal_offsets,
    const int64_t *stage_offsets, const int64_t *node_local_levels,
    int64_t *levels, int64_t *span){
    uint32_t count = hierarchy->nodes_by_stage.graph.vertex_count;
    int64_t extent = 0;
    for (uint32_t node = 0; node < count; ++node) {
        uint32_t stage = hierarchy->nodes_by_stage_scc.part_of[node];
        uint32_t goal = hierarchy->stage_sccs_by_goal_scc.part_of[stage];
        int64_t level = node_local_levels[node];
        if (stage_offsets[stage] > INT64_MAX - level) return LOCAL_ASSIGNMENT_RANGE;
        level += stage_offsets[stage];
        if (goal_offsets[goal] >= INT64_MAX - level) return LOCAL_ASSIGNMENT_RANGE;
        level += goal_offsets[goal];
        levels[node] = level;
        if (level + 1 > extent) extent = level + 1;
    }
    *span = extent;
    return LOCAL_ASSIGNMENT_OK;
}
