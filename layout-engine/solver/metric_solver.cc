// Exact numeric codec and original-problem certificate recovery.
#include "metric_backend.hpp"

#include <cstdlib>
#include <cstring>
#include <memory>
#include <numeric>
#include <tuple>

namespace metric_backend {
namespace {
struct Dsu {
    std::vector<U32> parent;
    std::vector<unsigned char> rank;
    std::vector<I64> delta;
    explicit Dsu(U32 count) : parent(count), rank(count, 0), delta(count, 0) {
        std::iota(parent.begin(), parent.end(), 0);
    }
    std::pair<U32, I64> find(U32 vertex) {
        if (parent[vertex] != vertex) {
            auto [root, offset] = find(parent[vertex]);
            delta[vertex] = narrow(Wide(delta[vertex]) + offset); parent[vertex] = root;
        }
        return {parent[vertex], delta[vertex]};
    }
    bool equal(U32 source, U32 target, I64 offset) {
        auto [left, lo] = find(source); auto [right, ro] = find(target);
        const I64 difference = narrow(Wide(offset) + lo - ro);
        if (left == right) {
            if (difference != 0) throw Failure(NETWORK_SIMPLEX_INFEASIBLE, "inconsistent equalities");
            return false;
        }
        if (rank[left] < rank[right]) { parent[left] = right; delta[left] = narrow(-Wide(difference)); }
        else { parent[right] = left; delta[right] = difference; if (rank[left] == rank[right]) ++rank[left]; }
        return true;
    }
};
struct PairHash {
    size_t operator()(U64 value) const {
        value ^= value >> 33; value *= UINT64_C(0xff51afd7ed558ccd); return value ^ (value >> 33);
    }
};

Reduced reduce(const level_problem &problem, const metric_key *keys) {
    const U32 n = problem.variable_count;
    Dsu dsu(n);
    Reduced reduced;
    for (U32 e = 0; e < problem.equality_count; ++e) {
        const auto &row = problem.equalities[e];
        if (dsu.equal(row.source, row.target, row.offset)) reduced.equality_forest.push_back(e);
    }
    std::vector<U32> root_class(n, none);
    reduced.raw_class.resize(n); reduced.offset.resize(n);
    Wide constant = problem.constant;
    for (U32 v = 0; v < n; ++v) {
        auto [root, offset] = dsu.find(v); reduced.offset[v] = offset;
        if (root_class[root] == none) {
            root_class[root] = static_cast<U32>(reduced.cost.size());
            reduced.cost.push_back(0); reduced.keys.push_back({});
        }
        const U32 c = root_class[root]; reduced.raw_class[v] = c;
        reduced.cost[c] = narrow(Wide(reduced.cost[c]) + problem.cost[v]);
        constant = objective_add(constant, Wide(problem.cost[v]) * offset);
        Key key; std::memcpy(key.data(), keys[v].bytes, key.size());
        if (key != Key{} && (reduced.keys[c] == Key{} || key < reduced.keys[c])) reduced.keys[c] = key;
    }
    (void)narrow(constant);
    // Namespace block copies only after the raw semantic classes have been
    // checked once. Namespacing must not conceal duplicate class identities.
    size_t capacity = 2;
    while (capacity < 2 * reduced.keys.size() + 1) capacity *= 2;
    std::vector<U32> slots(capacity, none);
    for (U32 v = 0; v < reduced.keys.size(); ++v) {
        if (reduced.keys[v] == Key{}) continue;
        size_t slot = hash_key(reduced.keys[v]) & (capacity - 1);
        while (slots[slot] != none) {
            require(reduced.keys[slots[slot]] != reduced.keys[v], "duplicate equality-class identity");
            slot = (slot + 1) & (capacity - 1);
        }
        slots[slot] = v;
    }
    // The pair lives in reduced.rows already. Keep only its row index in a
    // flat table, reusing the class-key scratch after that check is complete.
    capacity = 2;
    while (capacity < 2 * size_t(problem.constraint_count) + 1) capacity *= 2;
    slots.assign(capacity, none);
    for (U32 e = 0; e < problem.constraint_count; ++e) {
        const auto &raw = problem.constraints[e];
        const U32 a = reduced.raw_class[raw.source], b = reduced.raw_class[raw.target];
        const I64 minimum = narrow(Wide(raw.minimum) + reduced.offset[raw.source] - reduced.offset[raw.target]);
        if (a == b) {
            if (minimum > 0) throw Failure(NETWORK_SIMPLEX_INFEASIBLE, "contracted self bound");
            continue;
        }
        const U64 pair = (U64(a) << 32) | b;
        size_t slot = PairHash{}(pair) & (capacity - 1);
        while (slots[slot] != none) {
            const auto &row = reduced.rows[slots[slot]];
            if (row.source == a && row.target == b) break;
            slot = (slot + 1) & (capacity - 1);
        }
        if (slots[slot] == none) {
            slots[slot] = static_cast<U32>(reduced.rows.size());
            reduced.rows.push_back({a, b, minimum, e});
        } else if (minimum > reduced.rows[slots[slot]].minimum) reduced.rows[slots[slot]] = {a, b, minimum, e};
    }
    std::sort(reduced.rows.begin(), reduced.rows.end(), [](const Row &a, const Row &b) { return a.original < b.original; });
    return reduced;
}

/* DAG relaxation, or at most V changed-frontier Bellman rounds. This proves
 * feasibility before any free translation direction is classified. */
std::vector<I64> feasible_labels(U32 n, const std::vector<Row> &rows) {
    std::vector<size_t> offsets(size_t(n) + 1, 0);
    std::vector<U32> indegree(n, 0), incident(rows.size()), frontier, next;
    for (const auto &row : rows) { ++offsets[size_t(row.source) + 1]; ++indegree[row.target]; }
    for (U32 v = 0; v < n; ++v) offsets[size_t(v) + 1] += offsets[v];
    auto cursor = offsets;
    for (U32 e = 0; e < rows.size(); ++e) incident[cursor[rows[e].source]++] = e;
    std::vector<I64> labels(n, 0);
    for (U32 v = 0; v < n; ++v) if (!indegree[v]) frontier.push_back(v);
    for (size_t i = 0; i < frontier.size(); ++i) {
        const U32 source = frontier[i];
        for (size_t k = offsets[source]; k < offsets[size_t(source) + 1]; ++k) {
            const auto &row = rows[incident[k]];
            labels[row.target] = std::max(labels[row.target], narrow(Wide(labels[source]) + row.minimum));
            if (--indegree[row.target] == 0) frontier.push_back(row.target);
        }
    }
    if (frontier.size() == n) return labels;
    frontier.resize(n); std::iota(frontier.begin(), frontier.end(), 0);
    std::vector<unsigned char> queued(n, 0);
    for (U32 pass = 0; pass < n; ++pass) {
        next.clear();
        for (U32 source : frontier)
            for (size_t k = offsets[source]; k < offsets[size_t(source) + 1]; ++k) {
                const auto &row = rows[incident[k]];
                const I64 candidate = narrow(Wide(labels[source]) + row.minimum);
                if (candidate > labels[row.target]) {
                    labels[row.target] = candidate;
                    if (!queued[row.target]) { queued[row.target] = 1; next.push_back(row.target); }
                }
            }
        if (next.empty()) return labels;
        for (U32 vertex : next) queued[vertex] = 0;
        frontier.swap(next);
    }
    throw Failure(NETWORK_SIMPLEX_INFEASIBLE, "positive constraint cycle");
}

struct Adj { U32 vertex, row; };

/* Iterative undirected lowlink forms the block-cut forest. Parallel directed
 * bounds are separate undirected edges; parent tests use row identities. */
Partition partition(const Reduced &problem) {
    const U32 n = static_cast<U32>(problem.cost.size());
    Partition result; result.components.assign(n, none);
    std::vector<size_t> offsets(size_t(n) + 1, 0);
    for (const auto &row : problem.rows) { ++offsets[size_t(row.source) + 1]; ++offsets[size_t(row.target) + 1]; }
    for (U32 v = 0; v < n; ++v) offsets[size_t(v) + 1] += offsets[v];
    std::vector<Adj> adjacency(offsets[n]); auto cursor = offsets;
    for (U32 e = 0; e < problem.rows.size(); ++e) {
        const auto &row = problem.rows[e];
        adjacency[cursor[row.source]++] = {row.target, e}; adjacency[cursor[row.target]++] = {row.source, e};
    }
    std::vector<int> discovery(n, -1), low(n, 0), parent(n, -1), parent_row(n, -1);
    auto next = offsets;
    std::vector<U32> stack, edge_stack;
    int sequence = 0;
    for (U32 seed = 0; seed < n; ++seed) {
        if (discovery[seed] >= 0) continue;
        discovery[seed] = low[seed] = sequence++; stack.push_back(seed);
        while (!stack.empty()) {
            const U32 u = stack.back();
            if (next[u] < offsets[size_t(u) + 1]) {
                const auto [v, edge] = adjacency[next[u]++];
                if (static_cast<int>(edge) == parent_row[u]) continue;
                if (discovery[v] < 0) {
                    edge_stack.push_back(edge); parent[v] = static_cast<int>(u); parent_row[v] = static_cast<int>(edge);
                    discovery[v] = low[v] = sequence++; stack.push_back(v);
                } else if (discovery[v] < discovery[u]) { edge_stack.push_back(edge); low[u] = std::min(low[u], discovery[v]); }
                continue;
            }
            stack.pop_back();
            if (parent[u] < 0) continue;
            const U32 p = static_cast<U32>(parent[u]); low[p] = std::min(low[p], low[u]);
            if (low[u] < discovery[p]) continue;
            result.blocks.emplace_back(); auto &block = result.blocks.back();
            do {
                const U32 edge = edge_stack.back(); edge_stack.pop_back(); block.rows.push_back(edge);
                if (static_cast<int>(edge) == parent_row[u]) break;
            } while (true);
            std::sort(block.rows.begin(), block.rows.end());
        }
    }
    std::vector<size_t> member_offsets(size_t(n) + 1, 0);
    std::vector<std::pair<U32, U32>> members;
    std::vector<U32> seen(n, none);
    for (U32 b = 0; b < result.blocks.size(); ++b)
        for (U32 e : result.blocks[b].rows) {
            const auto &row = problem.rows[e];
            for (U32 v : {row.source, row.target}) if (seen[v] != b) {
                seen[v] = b; members.emplace_back(v, b); ++member_offsets[size_t(v) + 1];
            }
        }
    for (U32 v = 0; v < n; ++v) if (!member_offsets[size_t(v) + 1]) {
        const U32 b = static_cast<U32>(result.blocks.size()); result.blocks.emplace_back();
        members.emplace_back(v, b); ++member_offsets[size_t(v) + 1];
    }
    for (U32 v = 0; v < n; ++v) member_offsets[size_t(v) + 1] += member_offsets[v];
    std::vector<U32> member_ids(members.size()); cursor = member_offsets;
    for (auto [v, b] : members) member_ids[cursor[v]++] = b;
    for (U32 v = 0; v < n; ++v)
        for (size_t k = member_offsets[v]; k < member_offsets[size_t(v) + 1]; ++k) result.blocks[member_ids[k]].vertices.push_back(v);
    auto count = [&](U32 v) { return member_offsets[size_t(v) + 1] - member_offsets[v]; };
    result.articulation.resize(n);
    for (U32 v = 0; v < n; ++v) result.articulation[v] = count(v) > 1;
    std::vector<unsigned char> visited(result.blocks.size(), 0);
    std::vector<U32> art_parent(n, none);
    for (U32 v = 0; v < n; ++v) {
        U32 root = none;
        for (size_t k = member_offsets[v]; k < member_offsets[size_t(v) + 1]; ++k) {
            const U32 b = member_ids[k]; if (visited[b]) continue;
            if (root == none || result.blocks[b].rows < result.blocks[root].rows) root = b;
        }
        if (root == none) continue;
        const U32 component = result.component_count++;
        visited[root] = 1; stack = {root};
        while (!stack.empty()) {
            const U32 b = stack.back(); stack.pop_back(); result.order.push_back(b);
            auto &block = result.blocks[b]; block.component = component;
            for (U32 w : block.vertices) {
                result.components[w] = component;
                if (count(w) <= 1 || block.parent_art == w) continue;
                art_parent[w] = b;
                for (size_t k = member_offsets[w]; k < member_offsets[size_t(w) + 1]; ++k) {
                    const U32 child = member_ids[k]; if (child == b) continue;
                    visited[child] = 1; result.blocks[child].parent_art = w; stack.push_back(child);
                }
            }
        }
    }
    std::vector<Wide> subtree(result.blocks.size(), 0), art_cost(n, 0);
    for (auto it = result.order.rbegin(); it != result.order.rend(); ++it) {
        const U32 b = *it;
        for (U32 v : result.blocks[b].vertices) {
            if (count(v) == 1) subtree[b] += problem.cost[v];
            else if (art_parent[v] == b) {
                Wide cost = problem.cost[v];
                for (size_t k = member_offsets[v]; k < member_offsets[size_t(v) + 1]; ++k) {
                    const U32 child = member_ids[k]; if (result.blocks[child].parent_art == v) cost += subtree[child];
                }
                art_cost[v] = cost; subtree[b] += cost;
            }
        }
        if (result.blocks[b].parent_art == none && subtree[b] != 0)
            throw Failure(NETWORK_SIMPLEX_UNBOUNDED, "nonzero weak-component cost");
    }
    for (U32 b = 0; b < result.blocks.size(); ++b) {
        auto &block = result.blocks[b];
        for (U32 v : block.vertices)
            block.cost.push_back(narrow(count(v) == 1 ? Wide(problem.cost[v]) : block.parent_art == v ? -subtree[b] : art_cost[v]));
        // Name the block from its canonical semantic row, not the minimum
        // digest of every row. Reduced ordered pairs are already unique.
        U32 owner = none;
        Key owner_fallback{};
        for (U32 e : block.rows) {
            const auto &row = problem.rows[e]; Key fallback{};
            if (problem.keys[row.source] == Key{} || problem.keys[row.target] == Key{})
                for (unsigned k = 0; k < 4; ++k) fallback[k] = static_cast<unsigned char>(row.original >> (8 * k));
            if (owner == none ||
                std::tie(problem.keys[row.source], problem.keys[row.target], fallback) <
                std::tie(problem.keys[problem.rows[owner].source], problem.keys[problem.rows[owner].target], owner_fallback)) {
                owner = e; owner_fallback = fallback;
            }
        }
        if (owner == none) block.key = problem.keys[block.vertices[0]];
        else {
            const auto &row = problem.rows[owner];
            // Tag 3 distinguishes this convention from the old minimum-hash
            // namespace. Old basis files remain valid, with fewer copy hits.
            block.key = arc_key(3, problem.keys[row.source], problem.keys[row.target], owner_fallback);
        }
    }
    return result;
}

Flow encode(const Reduced &problem, const Block &block, const std::vector<unsigned char> &articulation,
            std::vector<U32> &local) {
    Flow flow;
    const U32 n = static_cast<U32>(block.vertices.size());
    for (U32 v = 0; v < n; ++v) local[block.vertices[v]] = v;
    std::vector<Row> local_rows; local_rows.reserve(block.rows.size());
    for (U32 e : block.rows) {
        const auto &row = problem.rows[e];
        local_rows.push_back({local[row.source], local[row.target], row.minimum, row.original});
    }
    const auto labels = feasible_labels(n, local_rows);
    std::vector<U32> incoming(n, 0), outgoing(n, 0), first(n), second(n), node_index(n, none);
    for (U32 e : block.rows) {
        const auto &row = problem.rows[e]; const U32 target = local[row.target];
        ++outgoing[local[row.source]];
        if (incoming[target] == 0) first[target] = e;
        if (incoming[target] == 1) second[target] = e;
        ++incoming[target];
    }
    std::vector<unsigned char> removed(n, 0);
    for (U32 v = 0; v < n; ++v)
        if (block.cost[v] > 0 && outgoing[v] == 0 && incoming[v] == 2 &&
            problem.rows[first[v]].source != problem.rows[second[v]].source) removed[v] = 1;
    for (U32 v = 0; v < n; ++v) if (!removed[v]) {
        const U32 original = block.vertices[v];
        require(problem.keys[original] != Key{}, "missing retained class identity");
        node_index[v] = static_cast<U32>(flow.nodes.size());
        flow.nodes.push_back({narrow(-Wide(block.cost[v])), labels[v],
                              node_key(problem.keys[original], articulation[original] ? block.key : Key{})});
        flow.node_class.push_back(original);
    }
    for (U32 e : block.rows) {
        const auto &row = problem.rows[e]; if (removed[local[row.target]]) continue;
        const U32 a = node_index[local[row.source]], b = node_index[local[row.target]];
        const I64 cost = narrow(Wide(labels[local[row.target]]) - labels[local[row.source]] - row.minimum);
        flow.arcs.push_back({a, b, INT64_MAX, cost, Key{}, e, ordinary_arc});
    }
    for (U32 v = 0; v < n; ++v) if (removed[v]) {
        const auto &a = problem.rows[first[v]], &b = problem.rows[second[v]];
        const U32 source = node_index[local[a.source]], target = node_index[local[b.source]];
        const I64 cost = narrow(Wide(b.minimum) - a.minimum + labels[local[b.source]] - labels[local[a.source]]);
        const U32 arc = static_cast<U32>(flow.arcs.size()), original = block.vertices[v];
        Key owner = problem.keys[original];
        if (owner == Key{}) for (unsigned k = 0; k < 4; ++k) owner[k] = static_cast<unsigned char>(original >> (8 * k));
        flow.arcs.push_back({source, target, block.cost[v], cost, owner, none, gadget_arc});
        flow.nodes[target].supply = narrow(Wide(flow.nodes[target].supply) - block.cost[v]);
        flow.gadgets.push_back({original, first[v], second[v], arc});
    }
    Wide budget = 0, max_cost = 0;
    for (const auto &node : flow.nodes) budget += node.supply < 0 ? -Wide(node.supply) : Wide(node.supply);
    for (const auto &arc : flow.arcs) {
        if (arc.upper != INT64_MAX) budget += arc.upper;
        max_cost = std::max(max_cost, arc.cost < 0 ? -Wide(arc.cost) : Wide(arc.cost));
    }
    require(budget <= Wide(INT64_MAX) / 4, "flow arithmetic budget");
    const Wide guard = 8 * (Wide(flow.nodes.size()) + 1) * (max_cost + 1) + max_cost;
    (void)narrow(guard); flow.cost32 = guard <= INT32_MAX;
    dimensions(flow.nodes.size(), flow.arcs.size());
    for (U32 v : block.vertices) local[v] = none;
    return flow;
}

struct ResultOwner {
    network_simplex_result value{};
    ~ResultOwner() { free_network_simplex_result(&value); }
};
I64 *allocate(U32 count) {
    if (!count) return nullptr;
    auto *array = static_cast<I64 *>(calloc(count, sizeof(I64)));
    if (!array) throw std::bad_alloc();
    return array;
}

void recover_equalities(const level_problem &problem, const Reduced &reduced, network_simplex_result &result) {
    const U32 n = problem.variable_count;
    std::vector<size_t> offsets(size_t(n) + 1, 0);
    for (U32 e : reduced.equality_forest) {
        ++offsets[size_t(problem.equalities[e].source) + 1]; ++offsets[size_t(problem.equalities[e].target) + 1];
    }
    for (U32 v = 0; v < n; ++v) offsets[size_t(v) + 1] += offsets[v];
    auto cursor = offsets; std::vector<U32> incident(offsets[n]);
    for (U32 e : reduced.equality_forest) {
        incident[cursor[problem.equalities[e].source]++] = e; incident[cursor[problem.equalities[e].target]++] = e;
    }
    std::vector<U32> parent(n, none), edge(n, none), order;
    for (U32 seed = 0; seed < n; ++seed) {
        if (parent[seed] != none) continue;
        parent[seed] = seed; size_t scanned = order.size(); order.push_back(seed);
        while (scanned < order.size()) {
            const U32 v = order[scanned++];
            for (size_t k = offsets[v]; k < offsets[size_t(v) + 1]; ++k) {
                const U32 e = incident[k]; const auto &row = problem.equalities[e];
                const U32 other = row.source == v ? row.target : row.source;
                if (parent[other] != none) continue;
                parent[other] = v; edge[other] = e; order.push_back(other);
            }
        }
    }
    std::vector<Wide> balance(n, 0);
    for (U32 v = 0; v < n; ++v) balance[v] = problem.cost[v];
    for (U32 e = 0; e < problem.constraint_count; ++e) {
        const auto &row = problem.constraints[e];
        balance[row.source] += result.dual[e]; balance[row.target] -= result.dual[e];
    }
    for (auto it = order.rbegin(); it != order.rend(); ++it) {
        const U32 v = *it;
        if (parent[v] == v) { require(balance[v] == 0, "equality class dual balance"); continue; }
        const U32 e = edge[v];
        result.equality_dual[e] = narrow(problem.equalities[e].source == v ? -balance[v] : balance[v]);
        balance[parent[v]] += balance[v];
    }
}

void certify(const level_problem &problem, network_simplex_result &result) {
    std::vector<Wide> balance(problem.variable_count, 0);
    Wide primal = problem.constant, dual = problem.constant;
    for (U32 v = 0; v < problem.variable_count; ++v)
        primal = objective_add(primal, Wide(problem.cost[v]) * result.levels[v]);
    for (U32 e = 0; e < problem.constraint_count; ++e) {
        const auto &row = problem.constraints[e];
        const Wide gap = Wide(result.levels[row.target]) - result.levels[row.source] - row.minimum;
        require(gap >= 0 && result.dual[e] >= 0 && (result.dual[e] == 0 || gap == 0), "original inequality certificate");
        balance[row.source] -= result.dual[e]; balance[row.target] += result.dual[e];
        dual = objective_add(dual, Wide(row.minimum) * result.dual[e]);
    }
    for (U32 e = 0; e < problem.equality_count; ++e) {
        const auto &row = problem.equalities[e];
        require(Wide(result.levels[row.target]) - result.levels[row.source] == row.offset, "original equality certificate");
        balance[row.source] -= result.equality_dual[e]; balance[row.target] += result.equality_dual[e];
        dual = objective_add(dual, Wide(row.offset) * result.equality_dual[e]);
    }
    for (U32 v = 0; v < problem.variable_count; ++v) require(balance[v] == problem.cost[v], "original dual balance");
    require(primal == dual, "original primal/dual objective");
    result.objective = narrow(primal);
}

void solve(const level_problem &problem, const metric_key *keys, const State *prior,
           network_simplex_result &out, State &next, metric_solver_stats &stats) {
    auto reduced = reduce(problem, keys);
    (void)feasible_labels(static_cast<U32>(reduced.cost.size()), reduced.rows);
    stats.selected_rows = reduced.rows.size();
    auto parts = partition(reduced);
    stats.blocks = parts.blocks.size(); stats.components = parts.component_count;
    std::vector<Flow> flows; flows.reserve(parts.blocks.size());
    std::vector<U32> local(reduced.cost.size(), none);
    for (const auto &block : parts.blocks) {
        if (block.vertices.size() == 1) {
            require(reduced.keys[block.vertices[0]] != Key{}, "missing retained singleton identity");
            flows.emplace_back(); continue;
        }
        flows.push_back(encode(reduced, block, parts.articulation, local));
        stats.flow_nodes += flows.back().nodes.size(); stats.flow_arcs += flows.back().arcs.size();
        stats.gadgets += flows.back().gadgets.size();
    }
    dimensions(stats.flow_nodes, stats.flow_arcs);
    const State empty;
    match_basis(flows, prior ? *prior : empty, stats);
    ResultOwner result;
    auto &r = result.value;
    r.variable_count = problem.variable_count; r.constraint_count = problem.constraint_count; r.equality_count = problem.equality_count;
    r.levels = allocate(r.variable_count); r.dual = allocate(r.constraint_count); r.equality_dual = allocate(r.equality_count);
    std::vector<Wide> levels(reduced.cost.size(), 0);
    for (U32 b : parts.order) {
        const auto &block = parts.blocks[b]; const auto &flow = flows[b];
        if (flow.nodes.empty()) continue;
        auto solution = solve_flow(flow, prior != nullptr, stats);
        for (U32 u = 0; u < flow.nodes.size(); ++u)
            local[flow.node_class[u]] = u;
        std::vector<I64> block_levels(block.vertices.size());
        for (U32 v = 0; v < block.vertices.size(); ++v) {
            const U32 original = block.vertices[v];
            if (local[original] != none) block_levels[v] = narrow(Wide(flow.nodes[local[original]].label) - solution.potentials[local[original]]);
        }
        for (U32 e = 0; e < flow.arcs.size(); ++e)
            if (flow.arcs[e].row != none) r.dual[reduced.rows[flow.arcs[e].row].original] = solution.flows[e];
        for (const auto &gadget : flow.gadgets) {
            const auto &a = reduced.rows[gadget.first], &other = reduced.rows[gadget.second];
            const I64 amount = solution.flows[gadget.arc];
            const U32 v = static_cast<U32>(std::lower_bound(block.vertices.begin(), block.vertices.end(), gadget.vertex) - block.vertices.begin());
            r.dual[a.original] = amount; r.dual[other.original] = narrow(Wide(block.cost[v]) - amount);
            block_levels[v] = std::max(narrow(Wide(flow.nodes[local[a.source]].label) - solution.potentials[local[a.source]] + a.minimum),
                                       narrow(Wide(flow.nodes[local[other.source]].label) - solution.potentials[local[other.source]] + other.minimum));
        }
        Wide shift = 0;
        if (block.parent_art != none) {
            const auto attachment = std::lower_bound(block.vertices.begin(), block.vertices.end(), block.parent_art);
            shift = levels[block.parent_art] - block_levels[size_t(attachment - block.vertices.begin())];
        }
        for (U32 v = 0; v < block.vertices.size(); ++v) levels[block.vertices[v]] = Wide(block_levels[v]) + shift;
        for (U32 v : block.vertices) local[v] = none;
        append_state(next, std::move(solution.state));
    }
    std::vector<Wide> minimum(parts.component_count, 0); std::vector<unsigned char> have_minimum(parts.component_count, 0);
    for (U32 v = 0; v < problem.variable_count; ++v) {
        const U32 c = reduced.raw_class[v], component = parts.components[c];
        const Wide value = levels[c] + reduced.offset[v];
        if (!have_minimum[component] || value < minimum[component]) { minimum[component] = value; have_minimum[component] = 1; }
    }
    for (U32 v = 0; v < problem.variable_count; ++v) {
        const U32 c = reduced.raw_class[v]; r.levels[v] = narrow(levels[c] + reduced.offset[v] - minimum[parts.components[c]]);
    }
    recover_equalities(problem, reduced, r);
    r.pivots = stats.pivots; r.degenerate_pivots = stats.zero_pivots;
    certify(problem, r);
    out = r; r = {};
}
}  // namespace
}  // namespace metric_backend

extern "C" network_simplex_status solve_metric_problem(const level_problem *problem,
    const metric_key *keys, const metric_basis *prior, network_simplex_result *out,
    metric_basis **next, metric_solver_stats *stats_out) {
    metric_solver_stats stats{}; stats.resumed = prior != nullptr;
    network_simplex_status status = NETWORK_SIMPLEX_RANGE;
    try {
        metric_backend::require(problem && out && next && !*next && !out->levels && !out->dual && !out->equality_dual,
                                "invalid metric output owner");
        const auto &p = *problem;
        metric_backend::dimensions(p.variable_count, uint64_t(p.constraint_count) + p.equality_count);
        metric_backend::require((!p.variable_count || (p.cost && keys)) && (!p.constraint_count || p.constraints) &&
                                (!p.equality_count || p.equalities), "missing metric arrays");
        for (uint32_t e = 0; e < p.constraint_count; ++e)
            metric_backend::require(p.constraints[e].source < p.variable_count && p.constraints[e].target < p.variable_count,
                                    "constraint endpoint range");
        for (uint32_t e = 0; e < p.equality_count; ++e)
            metric_backend::require(p.equalities[e].source < p.variable_count && p.equalities[e].target < p.variable_count,
                                    "equality endpoint range");
        auto owner = std::make_unique<metric_basis>();
        metric_backend::solve(p, keys, prior ? &prior->state : nullptr, *out, owner->state, stats);
        *next = owner.release(); status = NETWORK_SIMPLEX_OK;
    } catch (const std::bad_alloc &) { status = NETWORK_SIMPLEX_NO_MEMORY;
    } catch (const metric_backend::Failure &failure) { status = failure.status;
    } catch (...) { status = NETWORK_SIMPLEX_RANGE; }
    if (stats_out) *stats_out = stats;
    return status;
}
