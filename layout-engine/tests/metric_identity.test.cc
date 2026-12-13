extern "C" {
#include "../headers/passage_identity.h"
}
#include <algorithm>
#include <array>
#include <cassert>
#include <cstdio>
#include <cstring>
#include <vector>

using Key = std::array<unsigned char, sizeof(metric_key)>;
static Key key(const metric_key &value) {
    Key result;
    std::memcpy(result.data(), value.bytes, result.size());
    return result;
}

/* Each source-ID permutation describes the same accepted authored graph.
 * Use real producers so aliases, auxiliary variables and empty regions follow
 * the production contracts rather than hand-built metric variable indices. */
struct Fixture {
    horizontal_order_result order{};
    passage_graph graph{};
    passage_routes routes{};
    passage_wire_order wires{};
    passage_subdivision subdivision{};
    passage_shape shape{};
    passage_rectangles rectangles{};
    passage_metric_problem metric{};
    passage_metric_identities identities{};
    std::vector<uint32_t> node_stage, stage_goal, ordered_nodes, goals, stages;
    std::vector<uint32_t> row_offsets, stage_offsets;
    std::vector<int64_t> levels;
    std::vector<directed_edge> edges;
    std::vector<coordinate_size> sizes;
    std::vector<const char *> node_ids, stage_ids, goal_ids;
    std::array<uint32_t, 4> node_index{};
    std::array<uint32_t, 2> stage_index{}, goal_index{};

    Fixture(bool permuted = false, bool empty = false, bool crossed = false) {
        const uint32_t n = empty ? 0U : 4U, containers = empty ? 0U : 2U;
        const uint32_t node_old[] = {2, 0, 3, 1};
        static const char *const node_names[] = {"node-a", "node-b", "node-c", "node-d"};
        static const char *const stage_names[] = {"stage-a", "stage-b"};
        static const char *const goal_names[] = {"goal-a", "goal-b"};
        for (uint32_t i = 0; i < n; ++i) node_index[permuted ? node_old[i] : i] = i;
        for (uint32_t i = 0; i < containers; ++i) {
            stage_index[permuted ? 1U-i : i] = i;
            goal_index[permuted ? 1U-i : i] = i;
        }
        node_stage.resize(n); stage_goal.resize(containers);
        node_ids.resize(n); stage_ids.resize(containers); goal_ids.resize(containers);
        sizes.resize(n, {32, 32});
        for (uint32_t old = 0; old < n; ++old) {
            node_stage[node_index[old]] = stage_index[old/2U];
            node_ids[node_index[old]] = node_names[old];
            ordered_nodes.push_back(node_index[old]);
            if (!crossed || old%2U == 0) {
                row_offsets.push_back(old);
                levels.push_back(crossed ? old/2U : old);
            }
        }
        row_offsets.push_back(n);
        for (uint32_t old = 0; old < containers; ++old) {
            stage_goal[stage_index[old]] = goal_index[old];
            stage_ids[stage_index[old]] = stage_names[old];
            goal_ids[goal_index[old]] = goal_names[old];
            goals.push_back(goal_index[old]);
        }
        for (uint32_t current_goal = 0; current_goal < containers; ++current_goal) {
            stage_offsets.push_back(current_goal);
            const uint32_t old = permuted ? 1U-current_goal : current_goal;
            stages.push_back(stage_index[old]);
        }
        stage_offsets.push_back(containers);
        if (!empty) {
            const directed_edge ordinary[] = {{0, 1}, {1, 2}, {2, 3}, {0, 1}};
            const directed_edge crossing[] = {{0, 2}, {0, 3}, {1, 2}, {1, 3}};
            const uint32_t edge_old[] = {2, 3, 1, 0};
            for (uint32_t i = 0; i < 4; ++i) {
                const directed_edge edge = (crossed ? crossing : ordinary)[permuted ? edge_old[i] : i];
                edges.push_back({node_index[edge.source], node_index[edge.target]});
            }
        }
        order.goal_count = order.stage_count = containers;
        order.row_count = static_cast<uint32_t>(row_offsets.size()-1U);
        order.node_count = n;
        order.goals = goals.data(); order.stage_offsets = stage_offsets.data();
        order.stages = stages.data(); order.row_offsets = row_offsets.data();
        order.nodes = ordered_nodes.data(); order.row_levels = levels.data();
        passage_source source{&order, node_stage.data(), stage_goal.data(),
            {n, static_cast<uint32_t>(edges.size()), edges.data()}};
        assert(build_passage_graph(&source, &graph) == PASSAGE_OK);
        assert(route_passage_wires(&graph, nullptr, &routes) == PASSAGE_OK);
        assert(order_passage_wires(&graph, &routes, &wires) == PASSAGE_OK);
        assert(subdivide_passage_wires(&graph, &wires, &subdivision) == PASSAGE_OK);
        assert(solve_passage_shape(&subdivision, &shape) == PASSAGE_OK);
        assert(dissect_passage_faces(&subdivision, &shape, &rectangles) == PASSAGE_OK);
        rebuild(32, false);
    }
    void rebuild(int64_t size, bool zero_weights) {
        free_passage_metric_identities(&identities);
        free_passage_metric_problem(&metric);
        for (auto &value : sizes) value = {size, size};
        passage_metric_parameters parameters = default_passage_metric_parameters();
        if (zero_weights) parameters.alignment_weight = parameters.wire_straightness_weight = 0;
        assert(build_passage_metric_problem(&graph, &wires, &rectangles, sizes.data(),
            &parameters, &metric) == PASSAGE_OK);
        const passage_authored_identities authored{node_ids.data(), stage_ids.data(), goal_ids.data(), nullptr};
        assert(build_passage_metric_identities(&graph, &wires, &rectangles, &metric,
            &authored, &identities) == PASSAGE_OK);
        assert(identities.variable_count == metric.linear.variable_count);
        std::vector<Key> sorted;
        for (uint32_t i = 0; i < identities.variable_count; ++i) {
            Key value = key(identities.variables[i]); assert(value != Key{}); sorted.push_back(value);
        }
        std::sort(sorted.begin(), sorted.end());
        assert(std::adjacent_find(sorted.begin(), sorted.end()) == sorted.end());
    }
    ~Fixture() {
        free_passage_metric_identities(&identities); free_passage_metric_problem(&metric);
        free_passage_rectangles(&rectangles); free_passage_shape(&shape);
        free_passage_subdivision(&subdivision); free_passage_wire_order(&wires);
        free_passage_routes(&routes); free_passage_graph(&graph);
    }
    Fixture(const Fixture &) = delete;
    Fixture &operator=(const Fixture &) = delete;
};

static std::vector<Key> all_keys(const Fixture &fixture) {
    std::vector<Key> result;
    for (uint32_t i = 0; i < fixture.identities.variable_count; ++i)
        result.push_back(key(fixture.identities.variables[i]));
    return result;
}
static void same_keys(const passage_metric_identities &a,
                      const passage_metric_identities &b) {
    assert(a.variable_count == b.variable_count);
    for (uint32_t i = 0; i < a.variable_count; ++i)
        assert(key(a.variables[i]) == key(b.variables[i]));
}

int main() {
    Fixture original, permuted(true), empty(false, true);
    Fixture internal(false, false, true), reindexed_internal(true, false, true);
    /* Array IDs of nodes, Stages, Goals and wires all change. Match each stable
     * authored boundary, then check the full semantic key set for this graph. */
    for (uint32_t old = 0; old < 4; ++old) {
        for (uint32_t side = 0; side < 4; ++side) {
            const uint32_t a = original.metric.object_sides[4U*original.node_index[old]+side];
            const uint32_t b = permuted.metric.object_sides[4U*permuted.node_index[old]+side];
            assert(key(original.identities.variables[a]) == key(permuted.identities.variables[b]));
        }
    }
    auto first = all_keys(original), second = all_keys(permuted);
    std::sort(first.begin(), first.end()); std::sort(second.begin(), second.end());
    assert(first == second);
    auto unchanged = all_keys(original);
    original.rebuild(48, false);
    assert(all_keys(original) == unchanged);
    original.rebuild(48, true);
    assert(all_keys(original) == unchanged);
    assert(empty.identities.variable_count == empty.metric.linear.variable_count);

    /* Identical live producers reuse all regions, with independent output. */
    passage_authored_identities original_authored{original.node_ids.data(),
        original.stage_ids.data(), original.goal_ids.data(), nullptr};
    passage_metric_identities same_generation{};
    assert(build_passage_metric_identities_after(&original.graph, &original.wires,
        &original.rectangles, &original.metric, &original_authored,
        &original.rectangles, &original.metric, &original.identities,
        &same_generation) == PASSAGE_OK);
    same_keys(original.identities, same_generation);
    assert(same_generation.reused_regions > 0 &&
           same_generation.reused_regions <= original.graph.region_count);
    assert(same_generation.variables != original.identities.variables);
    free_passage_metric_identities(&same_generation);

    /* Reindexed graph/wire IDs may still match by semantic region and wire. */
    passage_authored_identities permuted_authored{permuted.node_ids.data(),
        permuted.stage_ids.data(), permuted.goal_ids.data(), nullptr};
    passage_metric_identities reindexed{};
    assert(build_passage_metric_identities_after(&permuted.graph, &permuted.wires,
        &permuted.rectangles, &permuted.metric, &permuted_authored,
        &original.rectangles, &original.metric, &original.identities,
        &reindexed) == PASSAGE_OK);
    same_keys(permuted.identities, reindexed);
    free_passage_metric_identities(&reindexed);

    /* Crossing routed wires create interior point coordinates. Reuse their
     * keys even when authored node and global wire IDs have moved. */
    passage_authored_identities internal_authored{internal.node_ids.data(),
        internal.stage_ids.data(), internal.goal_ids.data(), nullptr};
    passage_authored_identities reindexed_authored{reindexed_internal.node_ids.data(),
        reindexed_internal.stage_ids.data(), reindexed_internal.goal_ids.data(), nullptr};
    passage_metric_identities local_reuse{};
    assert(build_passage_metric_identities_after(&reindexed_internal.graph,
        &reindexed_internal.wires, &reindexed_internal.rectangles,
        &reindexed_internal.metric, &reindexed_authored,
        &internal.rectangles, &internal.metric, &internal.identities,
        &local_reuse) == PASSAGE_OK);
    same_keys(reindexed_internal.identities, local_reuse);
    assert(local_reuse.reused_local_coordinates > 0);
    free_passage_metric_identities(&local_reuse);

    /* A crossing route changes local topology; a changed Stage identity
     * changes boundary keys. Both must match an independent fresh build. */
    passage_metric_identities changed_topology{};
    assert(build_passage_metric_identities_after(&internal.graph, &internal.wires,
        &internal.rectangles, &internal.metric, &internal_authored,
        &original.rectangles, &original.metric, &original.identities,
        &changed_topology) == PASSAGE_OK);
    same_keys(internal.identities, changed_topology);
    assert(changed_topology.reused_regions < internal.graph.region_count);
    free_passage_metric_identities(&changed_topology);
    const char *renamed_stages[] = {"stage-a-renamed", "stage-b"};
    passage_authored_identities renamed{internal.node_ids.data(), renamed_stages,
        internal.goal_ids.data(), nullptr};
    passage_metric_identities changed_boundary_fresh{}, changed_boundary_reused{};
    assert(build_passage_metric_identities(&internal.graph, &internal.wires,
        &internal.rectangles, &internal.metric, &renamed,
        &changed_boundary_fresh) == PASSAGE_OK);
    assert(build_passage_metric_identities_after(&internal.graph, &internal.wires,
        &internal.rectangles, &internal.metric, &renamed,
        &internal.rectangles, &internal.metric, &internal.identities,
        &changed_boundary_reused) == PASSAGE_OK);
    same_keys(changed_boundary_fresh, changed_boundary_reused);
    free_passage_metric_identities(&changed_boundary_fresh);
    free_passage_metric_identities(&changed_boundary_reused);

    const char *const wire_names[] = {"wire-ab-1", "wire-bc", "wire-cd", "wire-ab-2"};
    passage_authored_identities authored{original.node_ids.data(), original.stage_ids.data(),
        original.goal_ids.data(), wire_names};
    passage_metric_identities explicit_wires{};
    assert(build_passage_metric_identities(&original.graph, &original.wires,
        &original.rectangles, &original.metric, &authored, &explicit_wires) == PASSAGE_OK);
    bool wire_keys_changed = false;
    for (uint32_t i = 0; i < explicit_wires.variable_count; ++i)
        wire_keys_changed |= key(explicit_wires.variables[i]) != key(original.identities.variables[i]);
    assert(wire_keys_changed);
    passage_metric_identities changed_wires{};
    assert(build_passage_metric_identities_after(&original.graph, &original.wires,
        &original.rectangles, &original.metric, &authored,
        &original.rectangles, &original.metric, &original.identities,
        &changed_wires) == PASSAGE_OK);
    same_keys(explicit_wires, changed_wires);
    free_passage_metric_identities(&changed_wires);
    free_passage_metric_identities(&explicit_wires);

    /* Input-seam errors leave the output owner untouched. */
    passage_metric_identities absent{};
    passage_authored_identities missing{};
    assert(build_passage_metric_identities(&original.graph, &original.wires,
        &original.rectangles, &original.metric, &missing, &absent) == PASSAGE_INVALID);
    assert(!absent.variables && !absent.variable_count);
    const metric_key *prior_variables = internal.identities.variables;
    assert(build_passage_metric_identities_after(&internal.graph, &internal.wires,
        &internal.rectangles, &internal.metric, &internal_authored,
        nullptr, &internal.metric, &internal.identities, &absent) == PASSAGE_INVALID);
    assert(!absent.variables && !absent.variable_count);
    assert(internal.identities.variables == prior_variables);
    free_passage_metric_identities(&absent);
    std::puts("metric identity tests passed");
}
