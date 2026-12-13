#include "../solver/metric_backend.hpp"

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <numeric>
#include <string>
#include <tuple>
#include <vector>
#include <unistd.h>

__extension__ using Wide = __int128;
static void check(bool condition, const char *message) {
    if (!condition) { std::fprintf(stderr, "metric solver test: %s\n", message); std::exit(1); }
}
struct Problem {
    std::vector<int64_t> cost;
    std::vector<level_constraint> rows;
    std::vector<level_equality> equalities;
    std::vector<metric_key> keys;
    int64_t constant = 0;
    Problem(std::vector<int64_t> coefficients, std::vector<level_constraint> bounds,
            std::vector<level_equality> equal = {}) : cost(std::move(coefficients)), rows(std::move(bounds)), equalities(std::move(equal)) {
        keys.resize(cost.size());
        for (size_t i = 0; i < keys.size(); ++i) {
            keys[i].bytes[0] = static_cast<unsigned char>(i + 1);
            keys[i].bytes[sizeof(metric_key)-1] = static_cast<unsigned char>(17 * (i + 1));
        }
    }
    level_problem view() {
        return {static_cast<uint32_t>(cost.size()), static_cast<uint32_t>(rows.size()), rows.data(), cost.data(), constant,
                static_cast<uint32_t>(equalities.size()), equalities.data()};
    }
};
struct Result {
    network_simplex_result value{};
    metric_basis *basis = nullptr;
    metric_solver_stats stats{};
    ~Result() { free_network_simplex_result(&value); free_metric_basis(basis); }
};

static void certificate(const level_problem &p, const network_simplex_result &r) {
    check(r.variable_count == p.variable_count && r.constraint_count == p.constraint_count && r.equality_count == p.equality_count,
          "certificate dimensions");
    std::vector<Wide> balance(p.variable_count, 0);
    Wide primal = p.constant, dual = p.constant;
    for (uint32_t v = 0; v < p.variable_count; ++v) primal += Wide(p.cost[v]) * r.levels[v];
    for (uint32_t e = 0; e < p.constraint_count; ++e) {
        const auto &a = p.constraints[e]; const Wide gap = Wide(r.levels[a.target]) - r.levels[a.source] - a.minimum;
        check(gap >= 0 && r.dual[e] >= 0 && (r.dual[e] == 0 || gap == 0), "inequality/slackness certificate");
        balance[a.source] -= r.dual[e]; balance[a.target] += r.dual[e]; dual += Wide(a.minimum) * r.dual[e];
    }
    for (uint32_t e = 0; e < p.equality_count; ++e) {
        const auto &a = p.equalities[e]; check(Wide(r.levels[a.target]) - r.levels[a.source] == a.offset, "equality certificate");
        balance[a.source] -= r.equality_dual[e]; balance[a.target] += r.equality_dual[e]; dual += Wide(a.offset) * r.equality_dual[e];
    }
    for (uint32_t v = 0; v < p.variable_count; ++v) check(balance[v] == p.cost[v], "dual balance certificate");
    check(primal == dual && primal == r.objective, "objective certificate");
}

static void solve(Problem &problem, Result &result, const metric_basis *prior = nullptr) {
    const auto p = problem.view();
    check(solve_metric_problem(&p, problem.keys.data(), prior, &result.value, &result.basis, &result.stats) == NETWORK_SIMPLEX_OK,
          "native solve status");
    certificate(p, result.value);
    network_simplex_result reference{};
    check(solve_network_simplex(&p, &reference) == NETWORK_SIMPLEX_OK, "reference solve status");
    certificate(p, reference); check(reference.objective == result.value.objective, "reference objective");
    free_network_simplex_result(&reference);
}
static void status(Problem &problem, network_simplex_status expected, bool compare = true) {
    const auto p = problem.view(); Result result;
    check(solve_metric_problem(&p, problem.keys.data(), nullptr, &result.value, &result.basis, &result.stats) == expected,
          "expected exceptional status");
    check(!result.value.levels && !result.value.dual && !result.value.equality_dual && !result.basis,
          "failure preserves output ownership");
    if (compare) {
        network_simplex_result reference{}; check(solve_network_simplex(&p, &reference) == expected, "reference exceptional status");
        free_network_simplex_result(&reference);
    }
}

static Problem permute(const Problem &source, const std::vector<uint32_t> &old_to_new) {
    Problem result(source.cost, source.rows, source.equalities); result.constant = source.constant;
    for (uint32_t v = 0; v < old_to_new.size(); ++v) {
        result.cost[old_to_new[v]] = source.cost[v]; result.keys[old_to_new[v]] = source.keys[v];
    }
    for (auto &row : result.rows) { row.source = old_to_new[row.source]; row.target = old_to_new[row.target]; }
    for (auto &row : result.equalities) { row.source = old_to_new[row.source]; row.target = old_to_new[row.target]; }
    return result;
}

static metric_backend::State legacy_state(metric_backend::State state) {
    for (auto &arc : state.arcs) {
        arc.identity = metric_backend::arc_key(arc.kind, state.nodes[arc.source].key,
                                               state.nodes[arc.target].key, arc.identity);
        arc.kind = 0;
    }
    state.legacy_arc_keys = true;
    return state;
}

static void reject_state_bytes(const std::vector<unsigned char> &bytes) {
    bool rejected = false;
    try { (void)metric_backend::parse_state(bytes); }
    catch (const metric_backend::Failure &) { rejected = true; }
    check(rejected, "reject malformed persistent forest");
}

static void arc_correspondence() {
    using namespace metric_backend;
    Key a{}, b{}, c{}, owner{}, other{};
    a[0] = 1; b[0] = 2; c[0] = 3;
    owner[0] = 9; owner[sizeof(Key)-1] = 1;
    other = owner; other[sizeof(Key)-1] = 2;  // Equal hash prefixes, distinct full owners.
    Flow flow;
    flow.nodes = {{0, 0, b}, {0, 0, c}, {0, 0, a}};
    flow.arcs = {{2, 0, 7, 91, owner, none, gadget_arc},
                 {0, 1, INT64_MAX, 0, Key{}, 0, ordinary_arc},
                 {2, 0, INT64_MAX, 0, Key{}, 1, ordinary_arc},
                 {2, 0, 11, 0, Key{}, none, gadget_arc},
                 {0, 1, 13, 0, other, none, gadget_arc}};
    Key changed = owner; changed[sizeof(Key)-1] = 3;
    flow.arcs.push_back({2, 0, 5, 0, changed, none, gadget_arc});
    State prior;
    prior.sparse = true; prior.original_arcs = 5;
    prior.nodes = {{c, 2, 3}, {a, -1, -1}, {b, 1, 0}};
    prior.arcs = {{Key{}, 1, 2, 0, ordinary_arc},
                  {Key{}, 1, 2, -1, gadget_arc},
                  {owner, 1, 2, -1, gadget_arc},
                  {other, 2, 0, 0, gadget_arc},
                  {Key{}, 2, 1, -1, ordinary_arc}};
    for (bool legacy : {false, true}) {
        State saved = legacy ? legacy_state(prior) : prior;
        for (bool sorted : {false, true}) {
            saved.sorted = sorted;
            if (sorted) {
                saved.node_order.resize(saved.nodes.size()); saved.arc_order.resize(saved.arcs.size());
                std::iota(saved.node_order.begin(), saved.node_order.end(), 0);
                std::iota(saved.arc_order.begin(), saved.arc_order.end(), 0);
                std::sort(saved.node_order.begin(), saved.node_order.end(), [&](U32 x, U32 y) {
                    return saved.nodes[x].key < saved.nodes[y].key;
                });
                std::sort(saved.arc_order.begin(), saved.arc_order.end(), [&](U32 x, U32 y) {
                    const auto &left = saved.arcs[x], &right = saved.arcs[y];
                    return legacy ? left.identity < right.identity :
                        std::tie(left.source, left.target, left.kind, left.identity) <
                        std::tie(right.source, right.target, right.kind, right.identity);
                });
            }
            const auto bytes = serialize_state(saved);
            const auto loaded = parse_state(bytes);
            check(serialize_state(loaded) == bytes && loaded.legacy_arc_keys == legacy,
                  "typed/legacy sorted/unsorted round trip");
            std::vector<Flow> flows{flow}; metric_solver_stats stats{}; stats.resumed = 1;
            match_basis(flows, loaded, stats);
            check(stats.matched_nodes == 3 && stats.matched_arcs == 4,
                  "typed/legacy arc correspondence count");
            check(flows[0].node_parent == std::vector<I64>({2, 0, -1}) &&
                  flows[0].node_pred == std::vector<I64>({2, 4, -1}) &&
                  flows[0].arc_state == std::vector<std::int8_t>({-1, 1, 0, -1, 0, 1}),
                  "typed/legacy exact imported forest after reindexing");
            if (sorted) {
                std::swap(saved.arc_order[0], saved.arc_order[1]);
                reject_state_bytes(serialize_state(saved));
            }
        }
    }
    std::vector<Flow> removed{flow}; removed[0].nodes[1].key[sizeof(Key)-1] = 99;
    metric_solver_stats stats{}; stats.resumed = 1;
    match_basis(removed, prior, stats);
    check(stats.matched_nodes == 2 && stats.matched_arcs == 3 && removed[0].node_pred[1] == -1,
          "unmapped endpoint rejects its old arc");
    std::vector<Flow> duplicate{flow}; duplicate[0].arcs.push_back(flow.arcs[0]);
    bool rejected = false;
    try { match_basis(duplicate, State{}, stats); }
    catch (const Failure &) { rejected = true; }
    check(rejected, "reject duplicate current structural tuple");
    State bad = prior; bad.arcs.push_back(prior.arcs[1]); ++bad.original_arcs;
    reject_state_bytes(serialize_state(bad));
    bad = prior; bad.arcs[0].source = static_cast<U32>(prior.nodes.size());
    reject_state_bytes(serialize_state(bad));
    bad = prior; bad.arcs[0].kind = 99;
    reject_state_bytes(serialize_state(bad));
    bad = prior; bad.arcs[0].identity = owner;
    reject_state_bytes(serialize_state(bad));
    auto bytes = serialize_state(prior);
    bytes[8] = 1; reject_state_bytes(bytes);  // V4 magic must accompany version 4.
    bytes = serialize_state(prior);
    bytes[40 + (sizeof(Key)+16) * prior.nodes.size() + sizeof(Key)+10] = 1; reject_state_bytes(bytes);
    bytes = serialize_state(legacy_state(prior));
    bytes[40 + (sizeof(Key)+16) * prior.nodes.size() + sizeof(Key)+9] = 12; reject_state_bytes(bytes);
}

int main(int argc, char **) {
    check(argc == 1, "unexpected test arguments");
    arc_correspondence();
    Problem empty({}, {}); empty.constant = 23; Result empty_result; solve(empty, empty_result);
    check(empty_result.value.objective == 23, "empty objective");
    Problem one({-2, 2}, {{0, 1, 3}}); Result one_result; solve(one, one_result);
    check(one_result.value.levels[0] == 0 && one_result.value.levels[1] == 3 && one_result.value.dual[0] == 2,
          "analytic bound");
    Problem equality({-4, 1, 3}, {{1, 2, 5}}, {{0, 1, 2}}); Result eq_result; solve(equality, eq_result);
    check(eq_result.value.objective == 23 && eq_result.value.equality_dual[0] == 4, "analytic equality dual");
    Problem negative({-1, 1}, {}, {{0, 1, -4}}); Result negative_result; solve(negative, negative_result);
    check(negative_result.value.levels[0] == 4 && negative_result.value.levels[1] == 0, "negative equality normalization");
    Problem eq_cycle({-3, 1, 2}, {}, {{0, 1, 2}, {1, 2, 3}, {0, 2, 5}}); Result cycle_result; solve(eq_cycle, cycle_result);
    check(cycle_result.value.equality_dual[2] == 0, "redundant equality dual");
    Problem parallel({-1, 1}, {{0, 1, 2}, {0, 1, 5}, {0, 1, 5}, {0, 0, -1}}); Result parallel_result; solve(parallel, parallel_result);
    check(parallel_result.value.dual[0] == 0 && parallel_result.value.dual[1] == 1 && parallel_result.value.dual[2] == 0,
          "strongest row and earliest tie");
    // Distinct raw endpoints become parallel only after equality substitution.
    // The earliest strongest translated bound must own the recovered dual.
    Problem aliases({-1, 0, 0, 1}, {{0, 2, 5}, {1, 2, 4}, {0, 3, 9}, {1, 3, 6}},
                    {{0, 1, 2}, {2, 3, 3}});
    Result alias_result; solve(aliases, alias_result);
    check(alias_result.stats.selected_rows == 1 && alias_result.value.objective == 9 &&
          alias_result.value.dual[0] == 0 && alias_result.value.dual[1] == 1 &&
          alias_result.value.dual[2] == 0 && alias_result.value.dual[3] == 0,
          "contracted parallel bounds retain strongest earliest row");
    Problem before_aliases(aliases.cost, aliases.rows); Result before_alias_result;
    solve(before_aliases, before_alias_result);
    Result contracted_typed; solve(aliases, contracted_typed, before_alias_result.basis);
    metric_basis alias_legacy{legacy_state(before_alias_result.basis->state)};
    Result contracted_legacy; solve(aliases, contracted_legacy, &alias_legacy);
    check(contracted_typed.stats.matched_nodes > 0 &&
          contracted_typed.stats.matched_nodes == contracted_legacy.stats.matched_nodes &&
          contracted_typed.stats.matched_arcs == contracted_legacy.stats.matched_arcs &&
          contracted_typed.stats.pivots == contracted_legacy.stats.pivots &&
          std::equal(contracted_typed.value.levels, contracted_typed.value.levels + aliases.cost.size(),
                     contracted_legacy.value.levels),
          "typed and legacy matching preserve equality-contraction trajectory");
    Problem feasible_cycle({-1, 0, 1}, {{0, 1, 4}, {1, 2, -2}, {2, 0, -2}}); Result feasible_result; solve(feasible_cycle, feasible_result);
    check(feasible_result.value.objective == 2, "feasible cycle objective");
    Problem bad_cycle({1, 0, 0}, {{0, 1, 4}, {1, 2, -2}, {2, 0, -1}}); status(bad_cycle, NETWORK_SIMPLEX_INFEASIBLE);
    Problem bad_equality({0, 0}, {}, {{0, 1, 2}, {1, 0, -3}}); status(bad_equality, NETWORK_SIMPLEX_INFEASIBLE);
    Problem unbounded({1, -1}, {{0, 1, 0}}); status(unbounded, NETWORK_SIMPLEX_UNBOUNDED);
    Problem translation({0, 1}, {{0, 1, 2}}); status(translation, NETWORK_SIMPLEX_UNBOUNDED);
    Problem disconnected({-1, 1, -2, 2}, {{0, 1, 3}, {2, 3, 4}}); Result disconnected_result; solve(disconnected, disconnected_result);
    check(disconnected_result.stats.components == 2 && disconnected_result.value.objective == 11, "weak components");
    Problem bridge({-1, 2, -1}, {{0, 1, 0}, {2, 1, INT64_C(500000000000000000)}}); Result bridge_result;
    solve(bridge, bridge_result);
    check(bridge_result.value.objective == INT64_C(500000000000000000) && bridge_result.stats.cost32_blocks == 2 &&
          bridge_result.stats.cost64_blocks == 0, "local block labels preserve range and narrow costs");

    Problem gadget({-3, 1, 2}, {{0, 1, 2}, {0, 2, 5}, {1, 2, 0}}); Result gadget_result; solve(gadget, gadget_result);
    check(gadget_result.stats.gadgets == 1 && gadget_result.stats.cost32_blocks == 1 && gadget_result.value.objective == 12,
          "compact gadget and narrow costs");
    auto reordered_gadget = permute(gadget, {2, 0, 1}); Result reordered_result; solve(reordered_gadget, reordered_result, gadget_result.basis);
    check(reordered_result.stats.pivots == 0 && reordered_result.stats.matched_nodes == gadget_result.stats.flow_nodes,
          "reindexed unchanged gadget basis");
    gadget.cost = {-5, 1, 4}; Result changed_capacity; solve(gadget, changed_capacity, reordered_result.basis);
    gadget.rows[1].minimum = 7; Result changed_bound; solve(gadget, changed_bound, changed_capacity.basis);
    Problem wide({-3, 1, 2}, {{0, 1, 0}, {0, 2, 1000000000}, {1, 2, 0}}); Result wide_result; solve(wide, wide_result);
    check(wide_result.stats.cost64_blocks == 1, "wide guarded costs");
    Problem zero_key({-3, 1, 2}, {{0, 1, 2}, {0, 2, 5}, {1, 2, 0}}); zero_key.keys[2] = {};
    Result zero_key_result; solve(zero_key, zero_key_result);

    Problem chain({-1, 0, 0, 1}, {{0, 1, 2}, {1, 2, 3}, {2, 3, 5}}); Result split; solve(chain, split);
    check(split.stats.blocks == 3 && split.value.objective == 10, "articulation split");
    auto reordered = permute(chain, {3, 2, 0, 1}); Result reindexed; solve(reordered, reindexed, split.basis);
    check(reindexed.stats.pivots == 0 && reindexed.stats.matched_nodes == split.stats.flow_nodes, "reindexed split basis");
    // Multiple rows compete for each block's semantic namespace owner.
    // Renumbering variables must not change the chosen owner or retained basis.
    Problem triangles({-1, 0, 0, 0, 1}, {{0, 1, 2}, {1, 2, 3}, {0, 2, 4},
                                      {2, 3, 2}, {3, 4, 3}, {2, 4, 4}});
    Result triangles_result; solve(triangles, triangles_result);
    auto shuffled_triangles = permute(triangles, {4, 2, 0, 3, 1});
    Result shuffled_triangles_result; solve(shuffled_triangles, shuffled_triangles_result, triangles_result.basis);
    check(triangles_result.stats.blocks == 2 && shuffled_triangles_result.stats.pivots == 0 &&
          shuffled_triangles_result.stats.matched_nodes == triangles_result.stats.flow_nodes,
          "canonical multirow block owners survive reindexing");
    chain.rows.push_back({0, 3, 11}); Result merged; solve(chain, merged, reindexed.basis);
    check(merged.stats.blocks == 1 && merged.value.objective == 11, "block merge");
    chain.rows.pop_back(); Result resplit; solve(chain, resplit, merged.basis);
    check(resplit.stats.blocks == 3 && resplit.value.objective == 10, "block split");
    chain.cost.push_back(0); metric_key isolated{}; isolated.bytes[0] = 5; chain.keys.push_back(isolated);
    Result inserted; solve(chain, inserted, resplit.basis); check(inserted.stats.components == 2, "insert isolated variable");
    chain.cost.pop_back(); chain.keys.pop_back(); Result deleted; solve(chain, deleted, inserted.basis);

    const std::string path = "/tmp/metric-basis-test-" + std::to_string(getpid());
    check(save_metric_basis(path.c_str(), deleted.basis) == METRIC_BASIS_OK, "save binary basis");
    metric_basis *loaded = nullptr; check(load_metric_basis(path.c_str(), &loaded) == METRIC_BASIS_OK, "load binary basis");
    Result persisted; solve(chain, persisted, loaded); check(persisted.stats.pivots == 0, "persisted unchanged basis");
    check(!loaded->state.legacy_arc_keys, "new basis uses typed v4 representation");
    free_metric_basis(loaded); loaded = nullptr;
    metric_basis legacy{legacy_state(deleted.basis->state)};
    check(save_metric_basis(path.c_str(), &legacy) == METRIC_BASIS_OK &&
          load_metric_basis(path.c_str(), &loaded) == METRIC_BASIS_OK && loaded->state.legacy_arc_keys,
          "read digest v3 basis");
    Result migrated; solve(chain, migrated, loaded);
    check(migrated.stats.pivots == persisted.stats.pivots &&
          migrated.stats.matched_nodes == persisted.stats.matched_nodes &&
          migrated.stats.matched_arcs == persisted.stats.matched_arcs,
          "legacy digest matching preserves typed correspondence");
    free_metric_basis(loaded); loaded = nullptr;
    check(save_metric_basis(path.c_str(), migrated.basis) == METRIC_BASIS_OK &&
          load_metric_basis(path.c_str(), &loaded) == METRIC_BASIS_OK && !loaded->state.legacy_arc_keys,
          "legacy solve migrates to typed v4 basis");
    Result reloaded; solve(chain, reloaded, loaded);
    check(reloaded.stats.pivots == 0 &&
          std::equal(reloaded.value.levels, reloaded.value.levels + chain.cost.size(), persisted.value.levels),
          "reload migrated basis preserves unchanged solution");
    free_metric_basis(loaded);
    { std::ofstream invalid(path, std::ios::binary | std::ios::trunc); invalid << "bad basis"; }
    loaded = nullptr; check(load_metric_basis(path.c_str(), &loaded) == METRIC_BASIS_INVALID && !loaded, "reject malformed basis");
    unlink(path.c_str());
    check(save_metric_basis("/directory-does-not-exist/basis", deleted.basis) == METRIC_BASIS_IO_ERROR, "basis IO status");
    check(save_metric_basis(nullptr, deleted.basis) == METRIC_BASIS_INVALID, "basis invalid arguments");

    Problem duplicate({-1, 1}, {{0, 1, 2}}); duplicate.keys[1] = duplicate.keys[0]; status(duplicate, NETWORK_SIMPLEX_RANGE, false);
    Problem cross_component({-1, 1, -1, 1}, {{0, 1, 2}, {2, 3, 4}});
    cross_component.keys[2] = cross_component.keys[0]; status(cross_component, NETWORK_SIMPLEX_RANGE, false);
    Problem missing({-1, 1}, {{0, 1, 2}}); missing.keys[0] = {}; status(missing, NETWORK_SIMPLEX_RANGE, false);
    Problem singleton({0}, {}); singleton.keys[0] = {}; status(singleton, NETWORK_SIMPLEX_RANGE, false);
    Problem huge_supply({-INT64_MAX, INT64_MAX}, {{0, 1, 1}}); status(huge_supply, NETWORK_SIMPLEX_RANGE, false);
    Problem huge_offset({0, 0}, {}, {{0, 1, INT64_MIN}}); status(huge_offset, NETWORK_SIMPLEX_RANGE);
    Problem bad_endpoint({-1, 1}, {{0, 2, 1}}); status(bad_endpoint, NETWORK_SIMPLEX_RANGE, false);
    std::puts("metric solver focused checks passed");
}
