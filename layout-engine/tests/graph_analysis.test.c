#ifdef NDEBUG
#error "graph_analysis.test.c requires active assertions"
#endif

#include <assert.h>
#include <stdbool.h>
#include <stdint.h>

#include "fixtures.h"
#include "../headers/rank_relation.h"

/* These tests deliberately use small, fixed independent oracles. */
enum {
    ORACLE_MAX_VERTICES = 16,
    ORACLE_MAX_EDGES = 32
};

#define NO_COMPONENT UINT32_MAX

typedef struct {
    uint32_t component_count;
    uint32_t component_of[ORACLE_MAX_VERTICES];
    uint32_t offsets[ORACLE_MAX_VERTICES + 1];
    uint32_t members[ORACLE_MAX_VERTICES];
} oracle_scc;

typedef struct {
    uint32_t node_count;
    uint32_t stage_count;
    uint32_t goal_count;
    uint32_t edge_count;
    uint32_t node_stages[ORACLE_MAX_VERTICES];
    uint32_t stage_goals[ORACLE_MAX_VERTICES];
    directed_edge edges[ORACLE_MAX_EDGES];
} semantic_snapshot;

static void compute_reachability(uint32_t vertex_count, uint32_t edge_count,
        const directed_edge *edges,
        bool reach[ORACLE_MAX_VERTICES][ORACLE_MAX_VERTICES]){
    assert(vertex_count <= ORACLE_MAX_VERTICES);
    assert(edge_count <= ORACLE_MAX_EDGES);

    for(uint32_t source = 0; source < vertex_count; ++source){
        for(uint32_t target = 0; target < vertex_count; ++target){
            reach[source][target] = false;
        }
    }
    for(uint32_t edge = 0; edge < edge_count; ++edge){
        assert(edges[edge].source < vertex_count);
        assert(edges[edge].target < vertex_count);
        reach[edges[edge].source][edges[edge].target] = true;
    }
    for(uint32_t via = 0; via < vertex_count; ++via){
        for(uint32_t source = 0; source < vertex_count; ++source){
            for(uint32_t target = 0; target < vertex_count; ++target){
                if(reach[source][via] && reach[via][target]){
                    reach[source][target] = true;
                }
            }
        }
    }
}

static void compute_oracle_scc(uint32_t vertex_count, uint32_t edge_count,
        const directed_edge *edges, oracle_scc *out){
    bool reach[ORACLE_MAX_VERTICES][ORACLE_MAX_VERTICES];
    compute_reachability(vertex_count, edge_count, edges, reach);

    for(uint32_t vertex = 0; vertex < vertex_count; ++vertex){
        out->component_of[vertex] = NO_COMPONENT;
    }

    uint32_t member_count = 0;
    uint32_t component_count = 0;
    for(uint32_t seed = 0; seed < vertex_count; ++seed){
        if(out->component_of[seed] != NO_COMPONENT){
            continue;
        }

        out->offsets[component_count] = member_count;
        for(uint32_t vertex = 0; vertex < vertex_count; ++vertex){
            bool same_component = seed == vertex ||
                (reach[seed][vertex] && reach[vertex][seed]);
            if(same_component){
                out->component_of[vertex] = component_count;
                out->members[member_count++] = vertex;
            }
        }
        ++component_count;
    }
    out->offsets[component_count] = member_count;
    out->component_count = component_count;
}

static bool has_directed_cycle(uint32_t vertex_count, uint32_t edge_count,
        const directed_edge *edges){
    bool reach[ORACLE_MAX_VERTICES][ORACLE_MAX_VERTICES];
    compute_reachability(vertex_count, edge_count, edges, reach);
    for(uint32_t vertex = 0; vertex < vertex_count; ++vertex){
        if(reach[vertex][vertex]){
            return true;
        }
    }
    return false;
}

static void assert_scc_exact(uint32_t vertex_count, uint32_t edge_count,
        const directed_edge *edges, const scc_result *actual){
    oracle_scc expected = {0};
    compute_oracle_scc(vertex_count, edge_count, edges, &expected);

    assert(actual->vertex_count == vertex_count);
    assert(actual->component_count == expected.component_count);
    if(vertex_count == 0){
        assert(actual->component_of == NULL);
        assert(actual->offsets == NULL);
        assert(actual->members == NULL);
    }else{
        assert(actual->component_of != NULL);
        assert(actual->offsets != NULL);
        assert(actual->members != NULL);
        for(uint32_t vertex = 0; vertex < vertex_count; ++vertex){
            assert(actual->component_of[vertex] == expected.component_of[vertex]);
        }
        for(uint32_t component = 0;
                component <= expected.component_count; ++component){
            assert(actual->offsets[component] == expected.offsets[component]);
        }
        for(uint32_t member = 0; member < vertex_count; ++member){
            assert(actual->members[member] == expected.members[member]);
        }
    }
}

static void assert_scc_equal(const scc_result *left, const scc_result *right){
    assert(left->vertex_count == right->vertex_count);
    assert(left->component_count == right->component_count);
    if(left->vertex_count != 0){
        for(uint32_t vertex = 0; vertex < left->vertex_count; ++vertex){
            assert(left->component_of[vertex] == right->component_of[vertex]);
            assert(left->members[vertex] == right->members[vertex]);
        }
        for(uint32_t component = 0;
                component <= left->component_count; ++component){
            assert(left->offsets[component] == right->offsets[component]);
        }
    }
}

static void assert_zero_scc(const scc_result *result){
    assert(result->vertex_count == 0);
    assert(result->component_count == 0);
    assert(result->component_of == NULL);
    assert(result->offsets == NULL);
    assert(result->members == NULL);
}

static void assert_zero_rank(const rank_relation *result){
    assert(result->node_count == 0);
    assert(result->edge_count == 0);
    assert_zero_scc(&result->components);
    assert(result->feedback == NULL);
    assert(result->arcs == NULL);
    assert(result->internal_edge_offsets == NULL);
    assert(result->internal_edges == NULL);
}

static void snapshot_graph(const graph_data *graph, semantic_snapshot *out){
    assert(graph->nodeArrLen <= ORACLE_MAX_VERTICES);
    assert(graph->stageArrLen <= ORACLE_MAX_VERTICES);
    assert(graph->goalArrLen <= ORACLE_MAX_VERTICES);
    assert(graph->edgeArrLen <= ORACLE_MAX_EDGES);

    out->node_count = graph->nodeArrLen;
    out->stage_count = graph->stageArrLen;
    out->goal_count = graph->goalArrLen;
    out->edge_count = graph->edgeArrLen;
    for(uint32_t node = 0; node < graph->nodeArrLen; ++node){
        out->node_stages[node] = graph->nodeArr[node].parent_stage;
    }
    for(uint32_t stage = 0; stage < graph->stageArrLen; ++stage){
        out->stage_goals[stage] = graph->stageArr[stage].parent_goal;
    }
    for(uint32_t edge = 0; edge < graph->edgeArrLen; ++edge){
        out->edges[edge] = (directed_edge){
            .source = graph->edgeArr[edge].bottom,
            .target = graph->edgeArr[edge].top
        };
    }
}

static void assert_graph_unchanged(const graph_data *graph,
        const semantic_snapshot *before){
    semantic_snapshot after = {0};
    snapshot_graph(graph, &after);
    assert(after.node_count == before->node_count);
    assert(after.stage_count == before->stage_count);
    assert(after.goal_count == before->goal_count);
    assert(after.edge_count == before->edge_count);
    for(uint32_t node = 0; node < before->node_count; ++node){
        assert(after.node_stages[node] == before->node_stages[node]);
    }
    for(uint32_t stage = 0; stage < before->stage_count; ++stage){
        assert(after.stage_goals[stage] == before->stage_goals[stage]);
    }
    for(uint32_t edge = 0; edge < before->edge_count; ++edge){
        assert(after.edges[edge].source == before->edges[edge].source);
        assert(after.edges[edge].target == before->edges[edge].target);
    }
}

static uint32_t graph_edges(const graph_data *graph,
        directed_edge out[ORACLE_MAX_EDGES]){
    assert(graph->edgeArrLen <= ORACLE_MAX_EDGES);
    for(uint32_t edge = 0; edge < graph->edgeArrLen; ++edge){
        out[edge] = (directed_edge){
            .source = graph->edgeArr[edge].bottom,
            .target = graph->edgeArr[edge].top
        };
    }
    return graph->edgeArrLen;
}

static void assert_rank_exact(const graph_data *graph,
        const rank_relation *rank){
    directed_edge semantic[ORACLE_MAX_EDGES];
    uint32_t semantic_count = graph_edges(graph, semantic);

    assert(rank->node_count == graph->nodeArrLen);
    assert(rank->edge_count == semantic_count);
    assert_scc_exact(rank->node_count, semantic_count, semantic,
        &rank->components);

    uint32_t internal_count = 0;
    if(rank->components.component_count != 0){
        assert(rank->internal_edge_offsets != NULL);
    }
    for(uint32_t component = 0;
            component < rank->components.component_count; ++component){
        assert(rank->internal_edge_offsets[component] == internal_count);
        for(uint32_t edge = 0; edge < semantic_count; ++edge){
            if(rank->components.component_of[semantic[edge].source] == component &&
                    rank->components.component_of[semantic[edge].target] ==
                        component){
                assert(rank->internal_edges != NULL);
                assert(rank->internal_edges[internal_count] == edge);
                ++internal_count;
            }
        }
        assert(rank->internal_edge_offsets[component + 1] == internal_count);
    }

    if(semantic_count != 0){
        assert(rank->feedback != NULL);
        assert(rank->arcs != NULL);
    }
    directed_edge nonfeedback[ORACLE_MAX_EDGES];
    uint32_t nonfeedback_count = 0;
    for(uint32_t edge = 0; edge < semantic_count; ++edge){
        uint32_t source_component =
            rank->components.component_of[semantic[edge].source];
        uint32_t target_component =
            rank->components.component_of[semantic[edge].target];
        assert(rank->feedback[edge] == 0 || rank->feedback[edge] == 1);
        if(rank->feedback[edge]){
            assert(source_component == target_component);
            assert(rank->components.offsets[source_component + 1] -
                rank->components.offsets[source_component] > 1);
            assert(rank->arcs[edge].source == semantic[edge].target);
            assert(rank->arcs[edge].target == semantic[edge].source);
        }else{
            nonfeedback[nonfeedback_count++] = semantic[edge];
            assert(rank->arcs[edge].source == semantic[edge].source);
            assert(rank->arcs[edge].target == semantic[edge].target);
        }
    }

    assert(!has_directed_cycle(rank->node_count, nonfeedback_count,
        nonfeedback));
    assert(!has_directed_cycle(rank->node_count, semantic_count, rank->arcs));
    for(uint32_t feedback = 0; feedback < semantic_count; ++feedback){
        if(rank->feedback[feedback]){
            directed_edge restored[ORACLE_MAX_EDGES];
            for(uint32_t edge = 0; edge < nonfeedback_count; ++edge){
                restored[edge] = nonfeedback[edge];
            }
            restored[nonfeedback_count] = semantic[feedback];
            assert(has_directed_cycle(rank->node_count, nonfeedback_count + 1,
                restored));
        }
    }
}

static void assert_rank_equal(const rank_relation *left,
        const rank_relation *right){
    assert(left->node_count == right->node_count);
    assert(left->edge_count == right->edge_count);
    assert_scc_equal(&left->components, &right->components);
    for(uint32_t edge = 0; edge < left->edge_count; ++edge){
        assert(left->feedback[edge] == right->feedback[edge]);
        assert(left->arcs[edge].source == right->arcs[edge].source);
        assert(left->arcs[edge].target == right->arcs[edge].target);
    }
    if(left->components.component_count != 0){
        for(uint32_t component = 0;
                component <= left->components.component_count; ++component){
            assert(left->internal_edge_offsets[component] ==
                right->internal_edge_offsets[component]);
        }
        uint32_t internal_count =
            left->internal_edge_offsets[left->components.component_count];
        for(uint32_t edge = 0; edge < internal_count; ++edge){
            assert(left->internal_edges[edge] == right->internal_edges[edge]);
        }
    }
}

static void test_scc_exhaustive(void){
    for(uint32_t vertex_count = 0; vertex_count <= 4; ++vertex_count){
        uint32_t possible_edges = vertex_count * vertex_count;
        uint32_t graph_count = UINT32_C(1) << possible_edges;
        for(uint32_t mask = 0; mask < graph_count; ++mask){
            directed_edge unordered[ORACLE_MAX_EDGES];
            directed_edge edges[ORACLE_MAX_EDGES];
            uint32_t edge_count = 0;
            for(uint32_t source = 0; source < vertex_count; ++source){
                for(uint32_t target = 0; target < vertex_count; ++target){
                    uint32_t bit = source * vertex_count + target;
                    if((mask & (UINT32_C(1) << bit)) != 0){
                        unordered[edge_count++] = (directed_edge){source, target};
                    }
                }
            }
            for(uint32_t edge = 0; edge < edge_count; ++edge){
                edges[edge] = unordered[edge_count - edge - 1];
            }

            scc_result actual = {0};
            assert(scc_compute(vertex_count, edge_count, edges, &actual) == 0);
            assert_scc_exact(vertex_count, edge_count, edges, &actual);
            free_scc_result(&actual);
        }
    }

    directed_edge bad_endpoint[] = {{0, 2}};
    scc_result invalid = {0};
    assert(scc_compute(2, 1, bad_endpoint, &invalid) != 0);
    assert_zero_scc(&invalid);
}

static uint32_t loop_free_edges(uint32_t vertex_count, uint32_t mask,
        directed_edge out[ORACLE_MAX_EDGES]){
    uint32_t bit = 0;
    uint32_t edge_count = 0;
    /* Match the imported canonical edge order: target, then source. */
    for(uint32_t target = 0; target < vertex_count; ++target){
        for(uint32_t source = 0; source < vertex_count; ++source){
            if(source == target){
                continue;
            }
            if((mask & (UINT32_C(1) << bit)) != 0){
                out[edge_count++] = (directed_edge){source, target};
            }
            ++bit;
        }
    }
    return edge_count;
}

static void test_rank_exhaustive(void){
    for(uint32_t vertex_count = 0; vertex_count <= 4; ++vertex_count){
        uint32_t possible_edges = vertex_count == 0 ? 0 :
            vertex_count * (vertex_count - 1);
        uint32_t graph_count = UINT32_C(1) << possible_edges;
        for(uint32_t mask = 0; mask < graph_count; ++mask){
            uint32_t node_stages[4] = {0, 0, 0, 0};
            uint32_t stage_goals[] = {0};
            directed_edge edges[ORACLE_MAX_EDGES];
            uint32_t edge_count = loop_free_edges(vertex_count, mask, edges);
            graph_data graph = {0};
            assert(fixture_graph(vertex_count, vertex_count == 0 ? 0 : 1,
                vertex_count == 0 ? 0 : 1,
                vertex_count == 0 ? NULL : node_stages,
                vertex_count == 0 ? NULL : stage_goals,
                edge_count, edges, &graph) == 0);
            semantic_snapshot before = {0};
            snapshot_graph(&graph, &before);

            rank_relation first = {0};
            rank_relation second = {0};
            assert(build_rank_relation(&graph, &first) == 0);
            assert(build_rank_relation(&graph, &second) == 0);
            assert_rank_exact(&graph, &first);
            assert_rank_exact(&graph, &second);
            assert_rank_equal(&first, &second);
            assert_graph_unchanged(&graph, &before);
            free_rank_relation(&first);
            free_rank_relation(&second);
            free_graph_data(&graph);
        }
    }
}

static void test_rank_els_tie_golden(void){
    uint32_t node_stages[] = {0, 0, 0};
    uint32_t stage_goals[] = {0};
    /* Canonical edge IDs are (2 -> 0)e0, (0 -> 1)e1, (1 -> 2)e2. */
    directed_edge cycle[] = {{2, 0}, {0, 1}, {1, 2}};
    graph_data graph = {0};
    assert(fixture_graph(3, 1, 1, node_stages, stage_goals, 3, cycle,
        &graph) == 0);
    semantic_snapshot before = {0};
    snapshot_graph(&graph, &before);
    assert(before.edges[0].source == 2 && before.edges[0].target == 0);
    assert(before.edges[1].source == 0 && before.edges[1].target == 1);
    assert(before.edges[2].source == 1 && before.edges[2].target == 2);

    rank_relation rank = {0};
    assert(build_rank_relation(&graph, &rank) == 0);
    assert_rank_exact(&graph, &rank);
    assert(rank.feedback[0] == 1);
    assert(rank.feedback[1] == 0);
    assert(rank.feedback[2] == 0);
    assert(rank.arcs[0].source == 0 && rank.arcs[0].target == 2);
    assert(rank.arcs[1].source == 0 && rank.arcs[1].target == 1);
    assert(rank.arcs[2].source == 1 && rank.arcs[2].target == 2);
    assert_graph_unchanged(&graph, &before);
    free_rank_relation(&rank);
    free_graph_data(&graph);
}

static void test_rank_invalid_input(void){
    uint32_t node_stages[] = {0, 0};
    uint32_t stage_goals[] = {0};
    directed_edge edge[] = {{0, 1}};
    graph_data graph = {0};
    assert(fixture_graph(2, 1, 1, node_stages, stage_goals, 1, edge,
        &graph) == 0);
    graph.edgeArr[0].top = 2;

    rank_relation invalid = {0};
    assert(build_rank_relation(&graph, &invalid) != 0);
    assert_zero_rank(&invalid);
    free_graph_data(&graph);

    assert(fixture_graph(2, 1, 1, node_stages, stage_goals, 1, edge,
        &graph) == 0);
    graph.edgeArr[0].top = graph.edgeArr[0].bottom;
    invalid = (rank_relation){0};
    assert(build_rank_relation(&graph, &invalid) != 0);
    assert_zero_rank(&invalid);
    free_graph_data(&graph);
}

int main(void){
    test_scc_exhaustive();
    test_rank_exhaustive();
    test_rank_els_tie_golden();
    test_rank_invalid_input();
    return 0;
}
