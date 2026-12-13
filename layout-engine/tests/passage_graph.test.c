#include "../headers/passage_graph.h"

#include <assert.h>
#include <stddef.h>
#include <stdint.h>

static void toy10(passage_graph *graph){
    static uint32_t node_stage[] = {0, 0, 1, 1, 2, 2, 3, 3, 4, 4};
    static uint32_t stage_goal[] = {0, 0, 1, 1, 2};
    static uint32_t goals[] = {0, 2, 1};
    static uint32_t stage_offsets[] = {0, 2, 4, 5};
    static uint32_t stages[] = {0, 1, 2, 3, 4};
    static int64_t row_levels[] = {0, 1, 2, 3, 4, 5, 6, 7};
    static uint32_t row_offsets[] = {0, 2, 3, 4, 5, 7, 8, 9, 10};
    static uint32_t nodes[] = {0, 2, 1, 3, 4, 8, 6, 5, 7, 9};
    static horizontal_order_result order = {
        .goal_count = 3, .stage_count = 5, .row_count = 8, .node_count = 10,
        .goals = goals, .stage_offsets = stage_offsets, .stages = stages,
        .row_levels = row_levels, .row_offsets = row_offsets, .nodes = nodes
    };
    const passage_source source = {
        .order = &order, .node_stage = node_stage, .stage_goal = stage_goal,
        .graph = {10, 0, NULL}
    };
    assert(build_passage_graph(&source, graph) == PASSAGE_OK);
}

static void exact_toy10(void){
    passage_graph graph = {0};
    toy10(&graph);
    assert(graph.object_count == 19 && graph.root == 18);
    assert(graph.event_count == 32 && graph.cell_count == 62);
    assert(graph.region_count == 72 && graph.child_count == 18);
    assert(graph.interface_count == 203);
    assert(graph.objects[0].kind == PASSAGE_NODE);
    assert(graph.objects[10].kind == PASSAGE_STAGE);
    assert(graph.objects[15].kind == PASSAGE_GOAL);
    assert(graph.objects[18].kind == PASSAGE_ROOT);
    assert(graph.objects[10].begin == 2 && graph.objects[10].end == 7);
    assert(graph.objects[15].begin == 1 && graph.objects[15].end == 11);
    assert(graph.objects[18].begin == 0 && graph.objects[18].end == 31);
    assert(graph.cells[0].scope == 10 && graph.cells[0].left == PASSAGE_NONE &&
           graph.cells[0].right == PASSAGE_NONE && graph.cells[0].begin == 2 &&
           graph.cells[0].end == 3);
    assert(graph.cells[35].scope == 15 && graph.cells[35].left == PASSAGE_NONE &&
           graph.cells[35].right == PASSAGE_NONE && graph.cells[35].begin == 1 &&
           graph.cells[35].end == 2);
    assert(graph.cells[52].scope == 18 && graph.cells[52].begin == 0 &&
           graph.cells[52].end == 1);
    assert(graph.interfaces[0].from == 10 && graph.interfaces[0].to == 11);
    assert(graph.interfaces[0].side[0] == PASSAGE_TOP &&
           graph.interfaces[0].side[1] == PASSAGE_BOTTOM);
    assert(graph.interfaces[graph.interface_count - 1].object != PASSAGE_NONE);
    assert(graph.region_offsets[0] == 0 && graph.region_offsets[1] == 4);
    assert(graph.region_darts[0] == 146 && graph.region_darts[1] == 144 &&
           graph.region_darts[2] == 148 && graph.region_darts[3] == 142);
    assert(graph.region_offsets[10] == 40 && graph.region_offsets[11] == 46);
    assert(graph.region_darts[40] == 242 && graph.region_darts[41] == 232 &&
           graph.region_darts[42] == 2 && graph.region_darts[43] == 147 &&
           graph.region_darts[44] == 0 && graph.region_darts[45] == 222);
    assert(graph.region_offsets[0] == 0 &&
           graph.region_offsets[graph.region_count] == graph.interface_count * 2);
    free_passage_graph(&graph);
    assert(graph.objects == NULL && graph.region_offsets == NULL);
}

static void empty_and_simultaneous(void){
    static uint32_t empty_row_offsets[] = {0};
    static horizontal_order_result order = {
        .goal_count = 0, .stage_count = 0, .row_count = 0, .node_count = 0,
        .row_offsets = empty_row_offsets
    };
    const passage_source source = {.order = &order, .graph = {0, 0, NULL}};
    passage_graph graph = {0};
    assert(build_passage_graph(&source, &graph) == PASSAGE_OK);
    assert(graph.object_count == 1 && graph.event_count == 2 &&
           graph.cell_count == 1 && graph.interface_count == 0);
    assert(graph.cells[0].scope == graph.root && graph.cells[0].begin == 0 &&
           graph.cells[0].end == 1);
    free_passage_graph(&graph);

    static uint32_t node_stage[] = {0, 0};
    static uint32_t stage_goal[] = {0};
    static uint32_t goals[] = {0};
    static uint32_t stage_offsets[] = {0, 1};
    static uint32_t stages[] = {0};
    static int64_t row_levels[] = {3};
    static uint32_t row_offsets[] = {0, 2};
    static uint32_t nodes[] = {1, 0};
    horizontal_order_result simultaneous = {
        .goal_count = 1, .stage_count = 1, .row_count = 1, .node_count = 2,
        .goals = goals, .stage_offsets = stage_offsets, .stages = stages,
        .row_levels = row_levels, .row_offsets = row_offsets, .nodes = nodes
    };
    const passage_source simultaneous_source = {
        .order = &simultaneous, .node_stage = node_stage,
        .stage_goal = stage_goal, .graph = {2, 0, NULL}
    };
    assert(build_passage_graph(&simultaneous_source, &graph) == PASSAGE_OK);
    assert(graph.event_count == 8);
    assert(graph.events[1].row == 0 && graph.events[1].phase == 1);
    assert(graph.events[2].row == 0 && graph.events[2].phase == 2);
    assert(graph.events[3].row == 0 && graph.events[3].phase == 3);
    assert(graph.cells[0].begin == 2 && graph.cells[0].end == 3);
    free_passage_graph(&graph);
}

int main(void){
    exact_toy10();
    empty_and_simultaneous();
    return 0;
}
