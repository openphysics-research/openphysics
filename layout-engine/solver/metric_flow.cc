// Candidate-list optimization and retained-forest import from the native study.
#define XXH_INLINE_ALL
#include "metric_backend.hpp"

#include <lemon/list_graph.h>
#include <lemon/network_simplex.h>
#include <xxhash.h>

#include <cstring>

namespace metric_backend {
namespace {
Key structured_key(U32 tag, const Key &first, const Key &second, const Key &third) {
    unsigned char bytes[12 + 3 * sizeof(Key)];
    std::memcpy(bytes, "INCMET02", 8);
    for (unsigned i = 0; i < 4; ++i) bytes[8 + i] = static_cast<unsigned char>(tag >> (8 * i));
    std::memcpy(bytes + 12, first.data(), sizeof(Key));
    std::memcpy(bytes + 12 + sizeof(Key), second.data(), sizeof(Key));
    std::memcpy(bytes + 12 + 2 * sizeof(Key), third.data(), sizeof(Key));
    Key key;
    XXH128_canonical_t canonical;
    XXH128_canonicalFromHash(&canonical, XXH3_128bits(bytes, sizeof bytes));
    static_assert(sizeof canonical.digest == sizeof key);
    std::memcpy(key.data(), canonical.digest, key.size());
    return key;
}

/* Flat slots hold indices into existing full keys, not another key copy. */
class KeyIndex {
    const std::vector<const Key *> &keys;
    std::vector<int> slots;
    size_t mask;
public:
    explicit KeyIndex(const std::vector<const Key *> &input) : keys(input) {
        size_t capacity = 2;
        while (capacity < 2 * keys.size() + 1) capacity *= 2;
        slots.assign(capacity, -1);
        mask = capacity - 1;
        for (size_t value = 0; value < keys.size(); ++value) {
            size_t slot = hash_key(*keys[value]) & mask;
            while (slots[slot] >= 0) {
                require(*keys[slots[slot]] != *keys[value], "duplicate current basis key");
                slot = (slot + 1) & mask;
            }
            slots[slot] = static_cast<int>(value);
        }
    }
    int find(const Key &key) const {
        size_t slot = hash_key(key) & mask;
        while (slots[slot] >= 0) {
            if (*keys[slots[slot]] == key) return slots[slot];
            slot = (slot + 1) & mask;
        }
        return -1;
    }
};
struct Location { U32 block, local; };

/* Slots reference current arcs and their owners without copying either. The
 * endpoint-only legacy buckets let digest-format identities be checked only after their
 * endpoints map, without building another array of current arc digests. */
class ArcIndex {
    const std::vector<Flow> &flows;
    const std::vector<Location> &arcs;
    const std::vector<U32> &node_offset;
    const bool legacy;
    std::vector<int> slots;
    size_t mask;
    const FlowArc &edge(U32 value) const {
        const auto where = arcs[value];
        return flows[where.block].arcs[where.local];
    }
    U32 source(U32 value) const { return node_offset[arcs[value].block] + edge(value).source; }
    U32 target(U32 value) const { return node_offset[arcs[value].block] + edge(value).target; }
    U64 hash(U32 source, U32 target, std::uint8_t kind, const Key &owner) const {
        return legacy ? hash_arc(source, target, 0, Key{}) : hash_arc(source, target, kind, owner);
    }
public:
    ArcIndex(const std::vector<Flow> &input, const std::vector<Location> &locations,
             const std::vector<U32> &offsets, bool legacy_keys)
        : flows(input), arcs(locations), node_offset(offsets), legacy(legacy_keys) {
        size_t capacity = 2;
        while (capacity < 2 * arcs.size() + 1) capacity *= 2;
        slots.assign(capacity, -1); mask = capacity - 1;
        for (U32 value = 0; value < arcs.size(); ++value) {
            const auto &a = edge(value);
            const U32 from = source(value), to = target(value);
            size_t slot = hash(from, to, a.kind, a.owner) & mask;
            while (slots[slot] >= 0) {
                const U32 old = static_cast<U32>(slots[slot]);
                const auto &b = edge(old);
                require(from != source(old) || to != target(old) ||
                        a.kind != b.kind || a.owner != b.owner,
                        "duplicate current arc identity");
                slot = (slot + 1) & mask;
            }
            slots[slot] = static_cast<int>(value);
        }
    }
    int find(U32 from, U32 to, std::uint8_t kind, const Key &identity) const {
        size_t slot = hash(from, to, kind, identity) & mask;
        while (slots[slot] >= 0) {
            const U32 value = static_cast<U32>(slots[slot]);
            if (source(value) == from && target(value) == to) {
                const auto &a = edge(value);
                if (!legacy) {
                    if (a.kind == kind && a.owner == identity) return slots[slot];
                } else {
                    const auto &flow = flows[arcs[value].block];
                    if (arc_key(a.kind, flow.nodes[a.source].key, flow.nodes[a.target].key, a.owner) == identity)
                        return slots[slot];
                }
            }
            slot = (slot + 1) & mask;
        }
        return -1;
    }
};
}  // namespace

Key arc_key(U32 tag, const Key &source, const Key &target, const Key &owner) {
    return structured_key(tag, source, target, owner);
}
Key node_key(const Key &variable, const Key &block) {
    return structured_key(1, variable, block, Key{});
}

void match_basis(std::vector<Flow> &flows, const State &prior, metric_solver_stats &stats) {
    std::vector<const Key *> node_keys;
    std::vector<Location> nodes, arcs;
    std::vector<U32> node_offset(flows.size());
    for (U32 b = 0; b < flows.size(); ++b) {
        auto &flow = flows[b];
        node_offset[b] = static_cast<U32>(nodes.size());
        for (U32 u = 0; u < flow.nodes.size(); ++u) {
            node_keys.push_back(&flow.nodes[u].key); nodes.push_back({b, u});
        }
        for (U32 e = 0; e < flow.arcs.size(); ++e) {
            arcs.push_back({b, e});
        }
        if (stats.resumed) {
            flow.node_parent.assign(flow.nodes.size(), -1);
            flow.node_pred.assign(flow.nodes.size(), -1);
            flow.arc_state.assign(flow.arcs.size(), 1);
        }
    }
    dimensions(nodes.size(), arcs.size());
    KeyIndex node_index(node_keys);
    ArcIndex arc_index(flows, arcs, node_offset, prior.legacy_arc_keys && !prior.arcs.empty());
    std::vector<int> node_map(prior.nodes.size(), -1), arc_map(prior.arcs.size(), -1);
    for (size_t u = 0; u < prior.nodes.size(); ++u) {
        node_map[u] = node_index.find(prior.nodes[u].key);
        if (node_map[u] >= 0) ++stats.matched_nodes;
    }
    for (size_t e = 0; e < prior.arcs.size(); ++e) {
        const auto &old = prior.arcs[e];
        if (node_map[old.source] < 0 || node_map[old.target] < 0) continue;
        const int found = arc_index.find(static_cast<U32>(node_map[old.source]),
                                         static_cast<U32>(node_map[old.target]), old.kind, old.identity);
        if (found < 0) continue;
        const auto where = arcs[found];
        arc_map[e] = found;
        flows[where.block].arc_state[where.local] = old.state;
        ++stats.matched_arcs;
    }
    for (size_t u = 0; u < prior.nodes.size(); ++u) {
        const auto &old = prior.nodes[u];
        if (node_map[u] < 0 || old.parent < 0 || old.pred < 0 ||
            node_map[old.parent] < 0 || arc_map[old.pred] < 0) continue;
        const auto vertex = nodes[node_map[u]], parent = nodes[node_map[old.parent]];
        const auto edge = arcs[arc_map[old.pred]];
        if (vertex.block != parent.block || vertex.block != edge.block) continue;
        flows[vertex.block].node_parent[vertex.local] = parent.local;
        flows[vertex.block].node_pred[vertex.local] = edge.local;
    }
}

namespace {
using Graph = lemon::ListDigraph;
template<class Cost> struct Network {
    Graph graph;
    std::vector<Graph::Node> nodes;
    std::vector<Graph::Arc> arcs;
    Graph::NodeMap<I64> supply;
    Graph::ArcMap<I64> upper;
    Graph::ArcMap<Cost> cost;
    explicit Network(const Flow &flow) : supply(graph), upper(graph), cost(graph) {
        graph.reserveNode(static_cast<int>(flow.nodes.size()));
        graph.reserveArc(static_cast<int>(flow.arcs.size()));
        nodes.reserve(flow.nodes.size()); arcs.reserve(flow.arcs.size());
        for (const auto &value : flow.nodes) {
            auto node = graph.addNode(); nodes.push_back(node); supply[node] = value.supply;
        }
        for (const auto &value : flow.arcs) {
            auto arc = graph.addArc(nodes[value.source], nodes[value.target]);
            arcs.push_back(arc); upper[arc] = value.upper; cost[arc] = static_cast<Cost>(value.cost);
        }
    }
};

template<class Cost>
FlowSolution solve_typed(const Flow &flow, bool resume, metric_solver_stats &stats) {
    using Solver = lemon::NetworkSimplex<Graph, I64, Cost>;
    Network<Cost> network(flow); Solver solver(network.graph);
    solver.upperMap(network.upper).costMap(network.cost).supplyMap(network.supply);
    typename Solver::IncBasisSnapshot snapshot;
    std::vector<int> node_map, arc_map;
    if (resume) {
        snapshot.nodes = static_cast<int>(flow.nodes.size());
        snapshot.arcs = static_cast<int>(flow.arcs.size());
        snapshot.parent.assign(flow.node_parent.begin(), flow.node_parent.end());
        snapshot.pred.assign(flow.node_pred.begin(), flow.node_pred.end());
        snapshot.state.assign(flow.arc_state.begin(), flow.arc_state.end());
        snapshot.source.resize(flow.arcs.size()); snapshot.target.resize(flow.arcs.size());
        node_map.resize(flow.nodes.size()); arc_map.resize(flow.arcs.size());
        for (U32 u = 0; u < flow.nodes.size(); ++u)
            node_map[u] = solver.incNodeIndex(network.nodes[u]);
        for (U32 e = 0; e < flow.arcs.size(); ++e) {
            snapshot.source[e] = static_cast<int>(flow.arcs[e].source);
            snapshot.target[e] = static_cast<int>(flow.arcs[e].target);
            arc_map[e] = solver.incArcIndex(network.arcs[e]);
        }
    }
    const auto status = resume ? solver.incImportBasis(snapshot, node_map, arc_map, Solver::CANDIDATE_LIST)
                               : solver.run(Solver::CANDIDATE_LIST);
    stats.pivots += static_cast<U64>(solver.incLastPivots());
    stats.zero_pivots += static_cast<U64>(solver.incLastZeroPivots());
    stats.nonzero_pivots += static_cast<U64>(solver.incLastNonzeroPivots());
    // Feasibility of the original difference constraints was already proved
    // by labels. Infeasible dual flow therefore means primal unboundedness.
    if (status != Solver::OPTIMAL)
        throw Failure(status == Solver::INFEASIBLE ? NETWORK_SIMPLEX_UNBOUNDED : NETWORK_SIMPLEX_RANGE,
                      "no finite metric minimum");

    FlowSolution result;
    result.potentials.resize(flow.nodes.size()); result.flows.resize(flow.arcs.size());
    std::vector<Wide> divergence(flow.nodes.size(), 0);
    for (U32 u = 0; u < flow.nodes.size(); ++u)
        result.potentials[u] = solver.potential(network.nodes[u]);
    for (U32 e = 0; e < flow.arcs.size(); ++e) {
        const auto &edge = flow.arcs[e]; const auto value = solver.flow(network.arcs[e]);
        result.flows[e] = value;
        require(value >= 0 && value <= edge.upper, "flow bound certificate");
        divergence[edge.source] += value; divergence[edge.target] -= value;
        const Wide reduced = Wide(edge.cost) + result.potentials[edge.source] - result.potentials[edge.target];
        require(value == edge.upper || reduced >= 0, "forward residual certificate");
        require(value == 0 || reduced <= 0, "reverse residual certificate");
    }
    for (U32 u = 0; u < flow.nodes.size(); ++u)
        require(divergence[u] == flow.nodes[u].supply && result.potentials[u] <= 0,
                "flow supply/potential certificate");
    auto &state = result.state;
    state.sparse = true;
    state.original_arcs = flow.arcs.size(); state.nodes.resize(flow.nodes.size());
    state.arcs.reserve(std::min(flow.arcs.size(), 2 * flow.nodes.size()));
    std::vector<int> node_inverse(flow.nodes.size()), arc_inverse(flow.arcs.size(), -1);
    for (U32 u = 0; u < flow.nodes.size(); ++u)
        node_inverse[solver.incNodeIndex(network.nodes[u])] = static_cast<int>(u);
    for (U32 e = 0; e < flow.arcs.size(); ++e) {
        const auto basis_state = solver.incBasisArcState(network.arcs[e]);
        if (basis_state == 1) continue;
        arc_inverse[solver.incArcIndex(network.arcs[e])] = static_cast<int>(state.arcs.size());
        const auto &edge = flow.arcs[e];
        state.arcs.push_back({edge.owner, edge.source, edge.target, basis_state, edge.kind});
    }
    for (U32 u = 0; u < flow.nodes.size(); ++u) {
        auto &node = state.nodes[u]; node.key = flow.nodes[u].key;
        const int parent = solver.incBasisParentIndex(network.nodes[u]);
        const int edge = solver.incBasisPredIndex(network.nodes[u]);
        if (parent >= 0 && size_t(parent) < flow.nodes.size() && edge >= 0 && size_t(edge) < flow.arcs.size()) {
            node.parent = node_inverse[parent]; node.pred = arc_inverse[edge];
        }
    }
    return result;
}
}  // namespace

FlowSolution solve_flow(const Flow &flow, bool resume, metric_solver_stats &stats) {
    if (flow.cost32) { ++stats.cost32_blocks; return solve_typed<std::int32_t>(flow, resume, stats); }
    ++stats.cost64_blocks;
    return solve_typed<I64>(flow, resume, stats);
}

void append_state(State &target, State &&part) {
    target.sparse = true;
    const auto node_base = target.nodes.size(), arc_base = target.arcs.size();
    for (auto &node : part.nodes) {
        if (node.parent >= 0) node.parent += static_cast<I64>(node_base);
        if (node.pred >= 0) node.pred += static_cast<I64>(arc_base);
        target.nodes.push_back(std::move(node));
    }
    for (auto &arc : part.arcs) {
        arc.source += static_cast<U32>(node_base); arc.target += static_cast<U32>(node_base);
        target.arcs.push_back(std::move(arc));
    }
    target.original_arcs += part.original_arcs;
}
}  // namespace metric_backend
