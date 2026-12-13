#include "../headers/passage_routes.h"

#include <assert.h>
#include <stdio.h>
#include <string.h>

static void make_fixture(passage_graph *graph, horizontal_order_result *order,
                         directed_edge *input_edges){
    static passage_object objects[3];
    static passage_event events[1];
    static passage_cell cells[1];
    static passage_interface interfaces[2];
    static uint32_t node_rows[2] = {0, 1};
    static uint32_t region_offsets[4] = {0, 1, 2, 4};
    static uint32_t region_darts[4] = {0, 2, 1, 3};
    objects[0] = (passage_object){.kind = PASSAGE_NODE, .id = 0, .parent = 2};
    objects[1] = (passage_object){.kind = PASSAGE_NODE, .id = 1, .parent = 2};
    objects[2] = (passage_object){.kind = PASSAGE_ROOT, .id = 2, .parent = PASSAGE_NONE};
    interfaces[0] = (passage_interface){
        .from = 0, .to = 2, .object = 0, .scope = 2,
        .side = {PASSAGE_TOP, PASSAGE_BOTTOM}
    };
    interfaces[1] = (passage_interface){
        .from = 1, .to = 2, .object = 1, .scope = 2,
        .side = {PASSAGE_BOTTOM, PASSAGE_TOP}
    };
    *order = (horizontal_order_result){.node_count = 2};
    *graph = (passage_graph){
        .source = {
            .order = order,
            .graph = {.vertex_count = 2, .edge_count = 3, .edges = input_edges}
        },
        .object_count = 3, .root = 2, .event_count = 1, .cell_count = 1,
        .interface_count = 2, .region_count = 3,
        .objects = objects, .events = events, .node_rows = node_rows,
        .cells = cells, .interfaces = interfaces,
        .region_offsets = region_offsets, .region_darts = region_darts
    };
}

static void test_routes(void){
    directed_edge input_edges[3] = {{0, 1}, {1, 0}, {0, 0}};
    horizontal_order_result order;
    passage_graph graph;
    make_fixture(&graph, &order, input_edges);
    passage_routes routes = {0};
    passage_route_parameters parameters = default_passage_route_parameters();
    assert(route_passage_wires(&graph, &parameters, &routes) == PASSAGE_OK);
    assert(routes.wire_count == 3 && routes.step_count == 4);
    assert(routes.offsets[0] == 0 && routes.offsets[1] == 2 &&
           routes.offsets[2] == 4 && routes.offsets[3] == 4);
    assert(routes.darts[0] == 0 && routes.darts[1] == 3);
    assert(routes.darts[2] == 2 && routes.darts[3] == 1);
    assert(routes.cost[0] == 0 && routes.cost[1] == 0 && routes.cost[2] == 0);
    assert(routes.states_settled != 0 && routes.transitions != 0);

    passage_wire_order wire_order = {0};
    assert(order_passage_wires(&graph, &routes, &wire_order) == PASSAGE_OK);
    assert(wire_order.interface_count == 2 && wire_order.incidence_count == 4);
    assert(wire_order.offsets[0] == 0 && wire_order.offsets[1] == 2 &&
           wire_order.offsets[2] == 4);
    assert(wire_order.wires[0] == 0 && wire_order.wires[1] == 1);
    assert(wire_order.wires[2] == 1 && wire_order.wires[3] == 0);
    free_passage_wire_order(&wire_order);
    free_passage_routes(&routes);

    graph.source.graph.edge_count = 0;
    graph.source.graph.edges = NULL;
    passage_routes empty_routes = {0};
    passage_wire_order empty_order = {0};
    assert(order_passage_wires(&graph, &empty_routes, &empty_order) == PASSAGE_OK);
    assert(empty_order.interface_count == 2 && empty_order.incidence_count == 0 &&
           empty_order.offsets[0] == 0 && empty_order.offsets[1] == 0 &&
           empty_order.offsets[2] == 0);
    free_passage_wire_order(&empty_order);
}

static void test_restricted_sides_and_zero_weights(void){
    directed_edge input_edges[1] = {{0, 1}};
    horizontal_order_result order;
    passage_graph graph;
    make_fixture(&graph, &order, input_edges);
    graph.source.graph.edge_count = 1;
    passage_route_parameters parameters = default_passage_route_parameters();
    parameters.top_bottom_only = 0;
    parameters.vertical_reversal = 0;
    parameters.horizontal_reversal = 0;
    parameters.quarter_turn = 0;
    passage_routes routes = {0};
    assert(route_passage_wires(&graph, &parameters, &routes) == PASSAGE_OK);
    assert(routes.cost[0] == 0);
    free_passage_routes(&routes);
    graph.interfaces[0].side[0] = PASSAGE_LEFT;
    parameters.top_bottom_only = 1;
    assert(route_passage_wires(&graph, &parameters, &routes) == PASSAGE_INFEASIBLE);
}

static void test_directed_endpoints(void){
    directed_edge edges[] = {{0, 1}, {1, 0}};
    horizontal_order_result order = {.node_count = 2};
    passage_object objects[] = {
        {.kind = PASSAGE_NODE, .id = 0, .parent = 2},
        {.kind = PASSAGE_NODE, .id = 1, .parent = 2},
        {.kind = PASSAGE_ROOT, .parent = PASSAGE_NONE}
    };
    /* Put the wrong endpoint gates first. With all costs zero, the former
     * either-top-or-bottom mask chooses those gates by its stable tie rule. */
    passage_interface interfaces[] = {
        {.from = 0, .to = 2, .object = 0, .scope = 2, .side = {PASSAGE_BOTTOM, PASSAGE_TOP}},
        {.from = 0, .to = 2, .object = 0, .scope = 2, .side = {PASSAGE_TOP, PASSAGE_BOTTOM}},
        {.from = 1, .to = 2, .object = 1, .scope = 2, .side = {PASSAGE_TOP, PASSAGE_BOTTOM}},
        {.from = 1, .to = 2, .object = 1, .scope = 2, .side = {PASSAGE_BOTTOM, PASSAGE_TOP}}
    };
    uint32_t rows[] = {0, 1}, offsets[] = {0, 2, 4, 8}, darts[] = {0, 2, 4, 6, 1, 3, 5, 7};
    passage_graph graph = {
        .source = {.order = &order, .graph = {2, 2, edges}},
        .object_count = 3, .root = 2, .cell_count = 1, .interface_count = 4,
        .region_count = 3, .objects = objects, .node_rows = rows, .interfaces = interfaces,
        .region_offsets = offsets, .region_darts = darts
    };
    passage_route_parameters parameters = {.top_bottom_only = 1};
    passage_routes routes = {0};
    assert(route_passage_wires(&graph, &parameters, &routes) == PASSAGE_OK);
    const uint32_t expected[] = {2, 7, 6, 3};
    assert(routes.step_count == 4 && routes.offsets[1] == 2);
    assert(memcmp(routes.darts, expected, sizeof expected) == 0);
    assert(routes.cost[0] == 0 && routes.cost[1] == 0);
    free_passage_routes(&routes);
    parameters.top_bottom_only = 0;
    assert(route_passage_wires(&graph, &parameters, &routes) == PASSAGE_OK);
    assert(routes.darts[0] == 0 && routes.darts[routes.offsets[1]] == 4);
    free_passage_routes(&routes);
    /* There is no directed endpoint side for an equal-row non-self edge. */
    parameters.top_bottom_only = 1; rows[1] = 0;
    assert(route_passage_wires(&graph, &parameters, &routes) == PASSAGE_INFEASIBLE);
}

static void test_star_elimination(void){
    static passage_object objects[5];
    static passage_interface interfaces[4];
    static uint32_t offsets[6] = {0, 1, 2, 3, 4, 8};
    static uint32_t darts[8] = {1, 3, 5, 7, 0, 2, 4, 6};
    static uint32_t rows[4] = {0, 1, 2, 3};
    static horizontal_order_result order = {.node_count = 4};
    static directed_edge input_edges[3] = {{0, 1}, {1, 2}, {2, 3}};
    static uint32_t route_offsets[4] = {0, 2, 4, 6};
    static uint32_t route_darts[6] = {1, 2, 3, 4, 5, 6};
    for (uint32_t node = 0; node < 4; ++node)
        objects[node] = (passage_object){.kind = PASSAGE_NODE, .id = node, .parent = 4};
    objects[4] = (passage_object){.kind = PASSAGE_ROOT, .id = 0, .parent = PASSAGE_NONE};
    for (uint32_t i = 0; i < 4; ++i)
        interfaces[i] = (passage_interface){
            .from = 4, .to = i, .object = PASSAGE_NONE, .scope = 4,
            .side = {PASSAGE_TOP, PASSAGE_BOTTOM}
        };
    passage_graph graph = {
        .source = {.order = &order,
                   .graph = {.vertex_count = 4, .edge_count = 3, .edges = input_edges}},
        .object_count = 5, .root = 4, .cell_count = 1, .interface_count = 4,
        .region_count = 5, .objects = objects, .node_rows = rows,
        .interfaces = interfaces, .region_offsets = offsets, .region_darts = darts
    };
    passage_routes routes = {
        .wire_count = 3, .step_count = 6, .offsets = route_offsets, .darts = route_darts
    };
    passage_wire_order result = {0};
    assert(order_passage_wires(&graph, &routes, &result) == PASSAGE_OK);
    assert(result.incidence_count == 6);
    assert(result.offsets[1] - result.offsets[0] == 1);
    assert(result.offsets[2] - result.offsets[1] == 2);
    assert(result.offsets[3] - result.offsets[2] == 2);
    assert(result.offsets[4] - result.offsets[3] == 1);
    free_passage_wire_order(&result);
}

static void test_branching_passages(void){
    horizontal_order_result order = {.node_count = 8};
    directed_edge input_edges[] = {
        {6, 0}, {0, 3}, {5, 2}, {0, 4}, {3, 7}, {1, 2}, {0, 6}, {4, 0},
        {7, 4}, {2, 0}, {0, 2}, {6, 5}, {0, 4}, {1, 1}, {2, 7}, {5, 3}
    };
    passage_interface interfaces[] = {
        {.from = 0, .to = 8}, {.from = 8, .to = 1}, {.from = 2, .to = 8},
        {.from = 8, .to = 3}, {.from = 8, .to = 9}, {.from = 9, .to = 4},
        {.from = 5, .to = 9}, {.from = 9, .to = 6}, {.from = 7, .to = 9}
    };
    uint32_t region_offsets[] = {0, 1, 2, 3, 4, 5, 6, 7, 8, 13, 18};
    uint32_t region_darts[] = {0, 3, 4, 7, 11, 12, 15, 16, 6, 1, 8, 5, 2, 17, 9, 13, 10, 14};
    uint32_t route_offsets[] = {0, 3, 5, 8, 11, 14, 16, 19, 22, 24, 26, 28, 30, 33, 33, 36, 39};
    uint32_t route_darts[] = {
        15, 9, 1, 0, 6, 12, 9, 5, 0, 8, 10, 7, 8, 17, 3, 5, 0, 8, 14,
        11, 9, 1, 16, 10, 4, 1, 0, 5, 15, 13, 0, 8, 10, 4, 8, 17, 12, 9, 6
    };
    passage_graph graph = {
        .source = {.order = &order, .graph = {.vertex_count = 8, .edge_count = 16, .edges = input_edges}},
        .cell_count = 2, .interface_count = 9, .region_count = 10,
        .interfaces = interfaces, .region_offsets = region_offsets, .region_darts = region_darts
    };
    passage_routes routes = {.wire_count = 16, .step_count = 39, .offsets = route_offsets, .darts = route_darts};
    passage_wire_order result = {0};
    assert(order_passage_wires(&graph, &routes, &result) == PASSAGE_OK);
    assert(result.interface_count == 9 && result.incidence_count == 39);
    uint32_t expected_offsets[] = {0, 8, 9, 14, 17, 26, 30, 33, 36, 39};
    uint32_t expected_wires[] = {
        3, 7, 12, 0, 6, 9, 10, 1, 5, 5, 10, 9, 2, 14, 4, 15, 1, 3, 7, 12,
        0, 6, 15, 4, 2, 14, 3, 7, 12, 8, 11, 2, 15, 11, 0, 6, 14, 4, 8
    };
    assert(memcmp(result.offsets, expected_offsets, sizeof(expected_offsets)) == 0);
    assert(memcmp(result.wires, expected_wires, sizeof(expected_wires)) == 0);
    free_passage_wire_order(&result);
}

static void test_deep_scope_reuse(void){
    horizontal_order_result order = {.node_count = 4};
    directed_edge input_edges[] = {
        {0, 3}, {0, 1}, {2, 3}, {1, 2}, {3, 0}, {2, 2}, {0, 2}, {1, 3}, {3, 1}, {1, 0}
    };
    uint32_t parents[] = {4, 4, 6, 7, 5, 8, 5, 9, 10, 12, 11, 12, PASSAGE_NONE};
    passage_object objects[13];
    passage_interface interfaces[13];
    uint32_t node_rows[] = {0, 1, 2, 3};
    uint32_t region_offsets[14] = {0}, region_darts[26], positions[13];
    for (uint32_t object = 0; object < 13; ++object) {
        passage_kind kind = object < 4 ? PASSAGE_NODE :
            object == 12 ? PASSAGE_ROOT :
            object == 4 || object == 6 || object == 7 ? PASSAGE_STAGE : PASSAGE_GOAL;
        objects[object] = (passage_object){.kind = kind, .id = object, .parent = parents[object]};
        if (object == 12) continue;
        interfaces[object] = (passage_interface){
            .from = object, .to = parents[object], .object = object, .scope = parents[object],
            .side = {PASSAGE_TOP, PASSAGE_BOTTOM}
        };
    }
    /* The root-scoped shortcut opens only when the containment path reaches
     * the root. Successive lower-LCA routes must clear its previous rank. */
    interfaces[12] = (passage_interface){
        .from = 4, .to = 7, .object = PASSAGE_NONE, .scope = 12,
        .side = {PASSAGE_TOP, PASSAGE_BOTTOM}
    };
    for (uint32_t i = 0; i < 13; ++i) {
        ++region_offsets[interfaces[i].from + 1];
        ++region_offsets[interfaces[i].to + 1];
    }
    for (uint32_t region = 0; region < 13; ++region) {
        region_offsets[region + 1] += region_offsets[region];
        positions[region] = region_offsets[region];
    }
    for (uint32_t i = 0; i < 13; ++i) {
        region_darts[positions[interfaces[i].from]++] = i * 2;
        region_darts[positions[interfaces[i].to]++] = i * 2 + 1;
    }
    passage_graph graph = {
        .source = {.order = &order, .graph = {.vertex_count = 4, .edge_count = 10, .edges = input_edges}},
        .object_count = 13, .root = 12, .cell_count = 9, .interface_count = 13, .region_count = 13,
        .objects = objects, .node_rows = node_rows, .interfaces = interfaces,
        .region_offsets = region_offsets, .region_darts = region_darts
    };
    passage_routes result = {0};
    /* This synthetic hierarchy supplies only a top gate at every node.
     * It tests chain-buffer reuse, independently of endpoint-side policy. */
    passage_route_parameters parameters = default_passage_route_parameters();
    parameters.top_bottom_only = 0;
    assert(route_passage_wires(&graph, &parameters, &result) == PASSAGE_OK);
    uint32_t expected_offsets[] = {0, 3, 5, 14, 18, 21, 21, 25, 28, 31, 33};
    uint32_t expected_darts[] = {
        0, 24, 7, 0, 3, 4, 12, 10, 16, 20, 22, 19, 15, 7, 2, 8, 13,
        5, 6, 25, 1, 0, 8, 13, 5, 2, 24, 7, 6, 25, 3, 2, 1
    };
    uint64_t expected_cost[] = {18, 18, 18, 18, 18, 0, 18, 18, 18, 18};
    assert(result.wire_count == 10 && result.step_count == 33);
    assert(memcmp(result.offsets, expected_offsets, sizeof(expected_offsets)) == 0);
    assert(memcmp(result.darts, expected_darts, sizeof(expected_darts)) == 0);
    assert(memcmp(result.cost, expected_cost, sizeof(expected_cost)) == 0);
    assert(result.states_settled > 0 && result.transitions >= result.step_count);
    free_passage_routes(&result);

    objects[5].parent = 4;
    assert(route_passage_wires(&graph, NULL, &result) == PASSAGE_INVALID);
    objects[5].parent = 13;
    assert(route_passage_wires(&graph, NULL, &result) == PASSAGE_INVALID);
    objects[5].parent = parents[5];
    objects[0].parent = 13;
    assert(route_passage_wires(&graph, NULL, &result) == PASSAGE_INVALID);
}

static void test_repeated_interface_rejection(void){
    directed_edge input_edges[] = {{0, 1}};
    horizontal_order_result order;
    passage_graph graph;
    make_fixture(&graph, &order, input_edges);
    graph.source.graph.edge_count = 1;
    uint32_t offsets[] = {0, 4}, darts[] = {0, 1, 0, 3};
    passage_routes routes = {.wire_count = 1, .step_count = 4, .offsets = offsets, .darts = darts};
    passage_wire_order result = {0};
    assert(order_passage_wires(&graph, &routes, &result) == PASSAGE_INVALID);
    assert(result.offsets == NULL && result.wires == NULL && result.incidence_count == 0);
}

static void test_empty_and_self_routes(void){
    directed_edge input_edges[] = {{0, 0}, {1, 1}};
    horizontal_order_result order;
    passage_graph graph;
    make_fixture(&graph, &order, input_edges);
    graph.source.graph.edge_count = 2;
    passage_routes result = {0};
    assert(route_passage_wires(&graph, NULL, &result) == PASSAGE_OK);
    assert(result.wire_count == 2 && result.step_count == 0 && result.darts == NULL);
    assert(result.offsets[0] == 0 && result.offsets[1] == 0 && result.offsets[2] == 0);
    assert(result.cost[0] == 0 && result.cost[1] == 0);
    assert(result.states_settled == 0 && result.transitions == 0);
    free_passage_routes(&result);
    graph.source.graph.edge_count = 0;
    assert(route_passage_wires(&graph, NULL, &result) == PASSAGE_OK);
    assert(result.wire_count == 0 && result.step_count == 0 && result.offsets[0] == 0);
    free_passage_routes(&result);
}

static void assert_single_route(const passage_graph *graph, const uint32_t *darts,
                                uint32_t count, uint64_t cost){
    passage_routes routes = {0};
    assert(route_passage_wires(graph, NULL, &routes) == PASSAGE_OK);
    assert(routes.wire_count == 1 && routes.step_count == count);
    assert(routes.offsets[0] == 0 && routes.offsets[1] == count);
    assert(routes.cost[0] == cost);
    assert(memcmp(routes.darts, darts, (size_t)count * sizeof(*darts)) == 0);
    free_passage_routes(&routes);
}

static void test_vertical_opening_intervals(void){
    horizontal_order_result order = {.node_count = 2};
    directed_edge edge = {0, 1};
    passage_object objects[] = {
        {.kind = PASSAGE_NODE, .id = 0, .parent = 2},
        {.kind = PASSAGE_NODE, .id = 1, .parent = 3},
        {.kind = PASSAGE_STAGE, .id = 0, .parent = 4},
        {.kind = PASSAGE_STAGE, .id = 1, .parent = 4},
        {.kind = PASSAGE_ROOT, .parent = PASSAGE_NONE}
    };
    passage_cell cells[] = {
        {.scope = 2, .left = PASSAGE_NONE, .right = PASSAGE_NONE, .begin = 0, .end = 6},
        {.scope = 4, .left = 2, .right = 3, .begin = 0, .end = 6},
        {.scope = 3, .left = PASSAGE_NONE, .right = PASSAGE_NONE, .begin = 0, .end = 6}
    };
    passage_event events[7] = {{0}};
    passage_interface interfaces[] = {
        {.from = 0, .to = 2, .object = 0, .scope = 2,
         .side = {PASSAGE_TOP, PASSAGE_BOTTOM}},
        {.from = 2, .to = 3, .object = 2, .scope = 4,
         .side = {PASSAGE_RIGHT, PASSAGE_LEFT}},
        {.from = 4, .to = 3, .object = 3, .scope = 4,
         .side = {PASSAGE_LEFT, PASSAGE_RIGHT}},
        {.from = 1, .to = 4, .object = 1, .scope = 3,
         .side = {PASSAGE_BOTTOM, PASSAGE_TOP}}
    };
    uint32_t rows[] = {0, 1};
    uint32_t offsets[] = {0, 1, 2, 4, 6, 8};
    uint32_t darts[] = {0, 6, 1, 2, 3, 5, 4, 7};
    passage_graph graph = {
        .source = {.order = &order,
                   .graph = {.vertex_count = 2, .edge_count = 1, .edges = &edge}},
        .object_count = 5, .root = 4, .event_count = 7, .cell_count = 3,
        .interface_count = 4, .region_count = 5,
        .objects = objects, .events = events, .cells = cells, .node_rows = rows,
        .interfaces = interfaces, .region_offsets = offsets, .region_darts = darts
    };
    const uint32_t expected[] = {0, 2, 5, 7};
    const struct {
        uint32_t entry_low, entry_high, exit_low, exit_high;
        uint64_t cost[2][2]; /* [same wall][desired south] */
    } cases[] = {
        {1, 2, 3, 4, {{4, 20}, {8, 24}}},
        {3, 4, 1, 2, {{20, 4}, {24, 8}}},
        {1, 2, 2, 3, {{4, 20}, {8, 24}}}, /* touching open intervals */
        {2, 3, 1, 2, {{20, 4}, {24, 8}}},
        {1, 3, 2, 4, {{2, 2}, {8, 8}}}, /* overlapping */
        {1, 3, 1, 3, {{2, 2}, {8, 8}}}
    };
    for (unsigned same_wall = 0; same_wall < 2; ++same_wall) {
        interfaces[2].side[0] = same_wall ? PASSAGE_RIGHT : PASSAGE_LEFT;
        interfaces[2].side[1] = same_wall ? PASSAGE_LEFT : PASSAGE_RIGHT;
        for (unsigned south = 0; south < 2; ++south) {
            rows[0] = south; rows[1] = 1u - south;
            interfaces[0].side[0] = south ? PASSAGE_BOTTOM : PASSAGE_TOP;
            interfaces[0].side[1] = south ? PASSAGE_TOP : PASSAGE_BOTTOM;
            interfaces[3].side[0] = south ? PASSAGE_TOP : PASSAGE_BOTTOM;
            interfaces[3].side[1] = south ? PASSAGE_BOTTOM : PASSAGE_TOP;
            for (size_t c = 0; c < sizeof(cases) / sizeof(*cases); ++c) {
                for (unsigned endpoint = 0; endpoint < 2; ++endpoint) {
                    interfaces[1].low[endpoint] = cases[c].entry_low;
                    interfaces[1].high[endpoint] = cases[c].entry_high;
                    interfaces[2].low[endpoint] = cases[c].exit_low;
                    interfaces[2].high[endpoint] = cases[c].exit_high;
                }
                assert_single_route(&graph, expected, 4, cases[c].cost[same_wall][south]);
            }
        }
    }
}

static void test_distinct_incoming_openings(void){
    horizontal_order_result order = {.node_count = 4};
    directed_edge edge = {0, 1};
    passage_object objects[] = {
        {.kind = PASSAGE_NODE, .id = 0, .parent = 4},
        {.kind = PASSAGE_NODE, .id = 1, .parent = 5},
        {.kind = PASSAGE_NODE, .id = 2, .parent = 4},
        {.kind = PASSAGE_NODE, .id = 3, .parent = 5},
        {.kind = PASSAGE_STAGE, .id = 0, .parent = 6},
        {.kind = PASSAGE_STAGE, .id = 1, .parent = 6},
        {.kind = PASSAGE_ROOT, .parent = PASSAGE_NONE}
    };
    passage_cell cells[] = {
        {.scope = 4, .left = PASSAGE_NONE, .right = PASSAGE_NONE, .begin = 3, .end = 4},
        {.scope = 4, .left = 2, .right = PASSAGE_NONE, .begin = 4, .end = 6},
        {.scope = 6, .left = 4, .right = 5, .begin = 3, .end = 7},
        {.scope = 5, .left = PASSAGE_NONE, .right = 3, .begin = 4, .end = 6},
        {.scope = 5, .left = PASSAGE_NONE, .right = PASSAGE_NONE, .begin = 6, .end = 7}
    };
    passage_event events[9] = {{0}};
    passage_interface interfaces[] = {
        {.from = 0, .to = 4, .object = 0, .scope = 4, .at = 3,
         .side = {PASSAGE_TOP, PASSAGE_BOTTOM}},
        {.from = 4, .to = 6, .object = 4, .scope = 6,
         .side = {PASSAGE_RIGHT, PASSAGE_LEFT}, .low = {3, 3}, .high = {4, 4}},
        {.from = 4, .to = 5, .object = PASSAGE_NONE, .scope = 4, .at = 4,
         .side = {PASSAGE_TOP, PASSAGE_BOTTOM}},
        {.from = 5, .to = 6, .object = 4, .scope = 6,
         .side = {PASSAGE_RIGHT, PASSAGE_LEFT}, .low = {4, 4}, .high = {6, 6}},
        {.from = 7, .to = 6, .object = 5, .scope = 6,
         .side = {PASSAGE_LEFT, PASSAGE_RIGHT}, .low = {4, 4}, .high = {6, 6}},
        {.from = 7, .to = 8, .object = PASSAGE_NONE, .scope = 5, .at = 6,
         .side = {PASSAGE_TOP, PASSAGE_BOTTOM}},
        {.from = 1, .to = 8, .object = 1, .scope = 5, .at = 7,
         .side = {PASSAGE_BOTTOM, PASSAGE_TOP}}
    };
    uint32_t rows[] = {0, 2, 1, 1};
    uint32_t offsets[] = {0, 1, 2, 2, 2, 5, 7, 10, 12, 14};
    uint32_t darts[] = {0, 12, 1, 2, 4, 5, 6, 3, 7, 9, 8, 10, 11, 13};
    passage_graph graph = {
        .source = {.order = &order,
                   .graph = {.vertex_count = 4, .edge_count = 1, .edges = &edge}},
        .object_count = 7, .root = 6, .event_count = 9, .cell_count = 5,
        .interface_count = 7, .region_count = 9,
        .objects = objects, .events = events, .cells = cells, .node_rows = rows,
        .interfaces = interfaces, .region_offsets = offsets, .region_darts = darts
    };
    /* Both arrivals at region 6 cost one and have identical E/E/N history.
     * The first discovered lower opening needs an extra northward leg to the
     * exit. Keeping the later upper entry separately gives the optimal route. */
    const uint32_t expected[] = {0, 4, 6, 9, 10, 13};
    assert_single_route(&graph, expected, 6, 2);
}

int main(void){
    test_routes();
    test_restricted_sides_and_zero_weights();
    test_directed_endpoints();
    test_star_elimination();
    test_branching_passages();
    test_deep_scope_reuse();
    test_repeated_interface_rejection();
    test_empty_and_self_routes();
    test_vertical_opening_intervals();
    test_distinct_incoming_openings();
    puts("passage route and wire-order tests passed");
    return 0;
}
