#pragma once
#include "metric_solver.h"

#include <algorithm>
#include <array>
#include <cstdint>
#include <filesystem>
#include <stdexcept>
#include <vector>

namespace metric_backend {
using I64 = std::int64_t;
using U32 = std::uint32_t;
using U64 = std::uint64_t;
__extension__ using Wide = __int128;
using Key = std::array<unsigned char, sizeof(metric_key)>;
constexpr U32 none = UINT32_MAX;
constexpr U64 max_nodes = 2000000, max_arcs = 8000000;

struct Failure : std::runtime_error {
    network_simplex_status status;
    Failure(network_simplex_status code, const char *message)
        : std::runtime_error(message), status(code) {}
};
inline void require(bool condition, const char *message) {
    if (!condition) throw Failure(NETWORK_SIMPLEX_RANGE, message);
}
inline I64 narrow(Wide value) {
    require(value >= INT64_MIN && value <= INT64_MAX, "integer range");
    return static_cast<I64>(value);
}
inline Wide objective_add(Wide left, Wide right) {
    Wide sum;
    require(!__builtin_add_overflow(left, right, &sum), "objective accumulator range");
    return sum;
}
inline void dimensions(U64 nodes, U64 arcs) {
    require(nodes <= max_nodes && arcs <= max_arcs && arcs + 2 * nodes <= INT32_MAX,
            "bounded solver dimensions");
}
U64 hash_key(const Key &key);
U64 hash_arc(U32 source, U32 target, std::uint8_t kind, const Key &owner);
Key arc_key(U32 tag, const Key &source, const Key &target, const Key &owner);
Key node_key(const Key &variable, const Key &block);
constexpr std::uint8_t ordinary_arc = 12, gadget_arc = 13;

/* One serialized forest. Its indices refer to these arrays, never a LEMON
 * graph. Multiple independently solved block forests are concatenated. */
struct StateNode { Key key; I64 parent = -1, pred = -1; };
struct StateArc {
    Key identity;  // Typed owner, or an opaque arc digest in an INCSTA03 state.
    U32 source, target;
    std::int8_t state;
    std::uint8_t kind = 0;
};
struct State {
    bool sparse = false, sorted = false, legacy_arc_keys = false;
    U64 original_arcs = 0;
    std::vector<StateNode> nodes;
    std::vector<StateArc> arcs;
    std::vector<U32> node_order, arc_order;
};
State parse_state(const std::vector<unsigned char> &bytes);
std::vector<unsigned char> serialize_state(const State &state);
std::vector<unsigned char> read_bytes(const std::filesystem::path &path);
void write_bytes(const std::filesystem::path &path,
                    const std::vector<unsigned char> &bytes);

struct Row { U32 source, target; I64 minimum; U32 original; };
struct Reduced {
    std::vector<U32> raw_class, equality_forest;
    std::vector<I64> offset, cost;
    std::vector<Key> keys;
    std::vector<Row> rows;
};
struct Block {
    std::vector<U32> vertices, rows;
    std::vector<I64> cost;
    U32 parent_art = none, component = none;
    Key key{};
};
struct Partition {
    std::vector<Block> blocks;
    std::vector<U32> order, components;
    std::vector<unsigned char> articulation;
    U32 component_count = 0;
};

struct FlowNode { I64 supply, label; Key key; };
struct FlowArc {
    U32 source, target;
    I64 upper, cost;
    Key owner;
    U32 row;
    std::uint8_t kind;
};
struct Gadget { U32 vertex, first, second, arc; };
struct Flow {
    std::vector<FlowNode> nodes;
    std::vector<FlowArc> arcs;
    std::vector<U32> node_class;
    std::vector<Gadget> gadgets;
    std::vector<I64> node_parent, node_pred;
    std::vector<std::int8_t> arc_state;
    bool cost32 = false;
};
struct FlowSolution {
    std::vector<I64> potentials, flows;
    State state;
};
void match_basis(std::vector<Flow> &flows, const State &prior, metric_solver_stats &stats);
FlowSolution solve_flow(const Flow &flow, bool resume, metric_solver_stats &stats);
void append_state(State &target, State &&part);
}  // namespace metric_backend

struct metric_basis { metric_backend::State state; };
