#include "../headers/passage_identity.h"

#define XXH_INLINE_ALL
#include <xxhash.h>
#include <algorithm>
#include <array>
#include <cstdlib>
#include <cstring>
#include <new>
#include <stdexcept>
#include <unordered_map>
#include <vector>

namespace {
using Key = std::array<unsigned char, sizeof(metric_key)>;
enum Tag : uint32_t {
    NONE, OBJECT, EVENT, BOUNDARY, NODE_REGION, CELL, INTERFACE, SLOT,
    STAR, MESH, LOCAL_STAR, LOCAL_MESH, AUTHORED_WIRE, INFERRED_WIRE,
    STRUCTURAL_WIRE, AUXILIARY
};

/* Fixed-width integers and length-prefixed strings make every tuple unambiguous.
 * Child digests keep nested identities small without materializing their data. */
struct Hash {
    XXH3_state_t context;
    explicit Hash(Tag tag) {
        XXH3_INITSTATE(&context);
        XXH3_128bits_reset(&context);
        XXH3_128bits_update(&context, "OPPMKEY2", 8);
        u32(tag);
    }
    void u32(uint32_t value) {
        unsigned char bytes[4];
        for (unsigned i = 0; i < 4; ++i) bytes[i] = static_cast<unsigned char>(value >> (8U*i));
        XXH3_128bits_update(&context, bytes, sizeof bytes);
    }
    void u64(uint64_t value) {
        unsigned char bytes[8];
        for (unsigned i = 0; i < 8; ++i) bytes[i] = static_cast<unsigned char>(value >> (8U*i));
        XXH3_128bits_update(&context, bytes, sizeof bytes);
    }
    void text(const char *value) {
        size_t length = std::strlen(value);
        u64(length);
        XXH3_128bits_update(&context, value, length);
    }
    void key(const Key &value) { XXH3_128bits_update(&context, value.data(), value.size()); }
    Key done() {
        Key result;
        XXH128_canonical_t canonical;
        XXH128_canonicalFromHash(&canonical, XXH3_128bits_digest(&context));
        static_assert(sizeof canonical.digest == sizeof result);
        std::memcpy(result.data(), canonical.digest, result.size());
        return result;
    }
};

struct KeyHash {
    size_t operator()(const Key &key) const {
        uint64_t value;
        std::memcpy(&value, key.data(), sizeof value);
        return static_cast<size_t>(value);
    }
};
using Pair = std::array<Key, 2>;
struct PairHash {
    size_t operator()(const Pair &pair) const {
        return KeyHash{}(pair[0]) ^ (KeyHash{}(pair[1]) << 1U);
    }
};
struct StarEntry { uint32_t wire, direction; };

/* Compare precisely the producer fields consumed by STAR and MESH, using
 * semantic keys wherever source IDs may move between generations. The full
 * scan is cheaper than rebuilding and sorting every vertex star on a hit. */
bool same_local_inputs(const passage_mesh &mesh, uint32_t region,
    const passage_metric_problem &problem, const std::vector<Key> &keys,
    uint32_t external_count, const std::vector<Key> &wires,
    const Key &structural_wire,
    const passage_mesh &old_mesh, uint32_t old_region,
    const passage_metric_problem &old_problem,
    const passage_metric_identities &old_keys) {
    if (mesh.vertex_count != old_mesh.vertex_count ||
        mesh.segment_count != old_mesh.segment_count ||
        mesh.path_count != old_mesh.path_count ||
        (mesh.path_count && std::memcmp(mesh.path_offsets, old_mesh.path_offsets,
                    (size_t(mesh.path_count)+1U)*sizeof(uint32_t)))) return false;
    for (uint32_t s = 0; s < mesh.segment_count; ++s) {
        const passage_segment &a = mesh.segments[s], &b = old_mesh.segments[s];
        if (a.from != b.from || a.to != b.to || a.direction != b.direction) return false;
        const unsigned char *current = a.wire == PASSAGE_NONE
            ? structural_wire.data() : wires[a.wire].data();
        const unsigned char *previous = b.wire == PASSAGE_NONE
            ? structural_wire.data() : old_keys.wires[b.wire].bytes;
        if (std::memcmp(current, previous, sizeof(Key))) return false;
    }
    const uint32_t base = problem.point_offsets[region];
    const uint32_t old_base = old_problem.point_offsets[old_region];
    for (uint32_t vertex = 0; vertex < mesh.vertex_count; ++vertex) {
        for (uint32_t axis = 0; axis < 2; ++axis) {
            uint32_t variable = problem.point_variables[2U*(base+vertex)+axis];
            uint32_t old_variable = old_problem.point_variables[2U*(old_base+vertex)+axis];
            bool external = variable < external_count;
            if (external != (old_variable < old_keys.external_count)) return false;
            if (external && std::memcmp(keys[variable].data(),
                                        old_keys.variables[old_variable].bytes,
                                        sizeof(Key))) return false;
        }
    }
    return true;
}

passage_status build_keys(const passage_graph &graph,
    const passage_wire_order &order, const passage_rectangles &rectangles,
    const passage_metric_problem &problem,
    const passage_authored_identities &identities, std::vector<Key> &keys,
    std::vector<Key> &regions, std::vector<Key> &wires,
    const passage_rectangles *old_rectangles,
    const passage_metric_problem *old_problem,
    const passage_metric_identities *old_keys,
    uint32_t &external_count, uint32_t &reused_regions,
    uint32_t &reused_local_coordinates) {
    const uint32_t nodes = graph.source.graph.vertex_count;
    const uint32_t metric_variables = problem.linear.variable_count;
    const Key none = Hash(NONE).done();
    const Key structural_wire = Hash(STRUCTURAL_WIRE).done();
    std::vector<Key> objects(graph.object_count), events(graph.event_count);
    std::vector<Key> interfaces(graph.interface_count);
    std::vector<unsigned char> assigned(keys.size(), 0), event_seen(graph.event_count, 0);
    auto object_key = [&](uint32_t object) -> const Key & {
        return object == PASSAGE_NONE ? none : objects[object];
    };
    auto event_key = [&](uint32_t event) -> const Key & {
        return event == PASSAGE_NONE ? none : events[event];
    };
    auto wire_key = [&](uint32_t wire) -> const Key & {
        return wire == PASSAGE_NONE ? structural_wire : wires[wire];
    };
    auto choose = [&](uint32_t variable, const Key &key) {
        if (!assigned[variable] || key < keys[variable]) keys[variable] = key;
        assigned[variable] = 1;
    };

    for (uint32_t i = 0; i < graph.object_count; ++i) {
        const passage_object &object = graph.objects[i];
        const char *id = "root";
        if (object.kind == PASSAGE_NODE) id = identities.nodes[object.id];
        else if (object.kind == PASSAGE_STAGE) id = identities.stages[object.id];
        else if (object.kind == PASSAGE_GOAL) id = identities.goals[object.id];
        Hash hash(OBJECT); hash.u32(object.kind); hash.text(id); objects[i] = hash.done();
        if (object.begin == PASSAGE_NONE) continue;
        for (uint32_t side = 0; side < 4; ++side) {
            Hash boundary(BOUNDARY); boundary.key(objects[i]); boundary.u32(side);
            const Key key = boundary.done();
            choose(problem.object_sides[4U*i+side], key);
            if (side < 2) continue;
            uint32_t event = side == 2 ? object.begin : object.end;
            /* Shared events choose by semantic boundary key, independent of IDs. */
            if (!event_seen[event] || key < events[event]) events[event] = key;
            event_seen[event] = 1;
        }
    }
    for (uint32_t event = 0; event < graph.event_count; ++event) {
        Hash hash(EVENT); hash.key(events[event]); events[event] = hash.done();
    }

    std::unordered_map<uint64_t, uint64_t> wire_occurrences;
    for (uint32_t wire = 0; wire < graph.source.graph.edge_count; ++wire) {
        if (identities.wires) {
            Hash hash(AUTHORED_WIRE); hash.text(identities.wires[wire]); wires[wire] = hash.done();
        } else {
            directed_edge edge = graph.source.graph.edges[wire];
            const uint64_t pair = (uint64_t(edge.source) << 32U) | edge.target;
            Hash hash(INFERRED_WIRE); hash.key(objects[edge.source]); hash.key(objects[edge.target]);
            hash.u64(wire_occurrences[pair]++); wires[wire] = hash.done();
        }
    }
    for (uint32_t node = 0; node < nodes; ++node) {
        Hash hash(NODE_REGION); hash.key(objects[node]); regions[node] = hash.done();
    }
    for (uint32_t cell = 0; cell < graph.cell_count; ++cell) {
        const passage_cell &source = graph.cells[cell];
        Hash hash(CELL); hash.key(object_key(source.scope));
        hash.key(object_key(source.left)); hash.key(object_key(source.right));
        hash.key(event_key(source.begin)); hash.key(event_key(source.end));
        regions[nodes+cell] = hash.done();
    }
    for (uint32_t i = 0; i < graph.interface_count; ++i) {
        const passage_interface &source = graph.interfaces[i];
        Hash hash(INTERFACE); hash.key(regions[source.from]); hash.key(regions[source.to]);
        hash.key(object_key(source.object)); hash.key(object_key(source.scope));
        hash.u32(source.side[0]); hash.u32(source.side[1]); hash.key(event_key(source.at));
        hash.key(object_key(source.left)); hash.key(object_key(source.right));
        hash.key(event_key(source.lo)); hash.key(event_key(source.hi)); interfaces[i] = hash.done();
    }

    /* Metric slots follow all distinct boundary variables, in order.wires order. */
    uint32_t boundary_count = 0;
    for (uint32_t variable = 0; variable < problem.linear.variable_count; ++variable)
        if (assigned[variable]) boundary_count = variable+1U;
    for (uint32_t interface = 0; interface < graph.interface_count; ++interface) {
        for (uint32_t slot = order.offsets[interface]; slot < order.offsets[interface+1U]; ++slot) {
            Hash hash(SLOT); hash.key(interfaces[interface]); hash.key(wire_key(order.wires[slot]));
            choose(boundary_count+slot, hash.done());
        }
    }
    external_count = boundary_count + order.incidence_count;

    std::unordered_map<Key, uint32_t, KeyHash> old_region_index;
    if (old_keys) {
        old_region_index.reserve(old_keys->region_count);
        for (uint32_t region = 0; region < old_keys->region_count; ++region) {
            Key key;
            std::memcpy(key.data(), old_keys->regions[region].bytes, sizeof(Key));
            auto inserted = old_region_index.emplace(key, region);
            if (!inserted.second) inserted.first->second = PASSAGE_NONE;
        }
    }

    for (uint32_t region = 0; region < rectangles.disk_count; ++region) {
        const passage_mesh &mesh = rectangles.disks[region];
        const uint32_t point_base = problem.point_offsets[region];
        if (old_keys) {
            auto found = old_region_index.find(regions[region]);
            if (found != old_region_index.end() && found->second != PASSAGE_NONE) {
                uint32_t old_region = found->second;
                if (same_local_inputs(mesh, region, problem, keys, external_count, wires,
                                      structural_wire,
                                      old_rectangles->disks[old_region], old_region,
                                      *old_problem, *old_keys)) {
                    uint32_t old_base = old_problem->point_offsets[old_region];
                    for (uint32_t vertex = 0; vertex < mesh.vertex_count; ++vertex) {
                        for (uint32_t axis = 0; axis < 2; ++axis) {
                            uint32_t variable = problem.point_variables[2U*(point_base+vertex)+axis];
                            if (variable < external_count) continue;
                            uint32_t old_variable = old_problem->point_variables[2U*(old_base+vertex)+axis];
                            std::memcpy(keys[variable].data(), old_keys->variables[old_variable].bytes,
                                        sizeof(Key));
                            assigned[variable] = 1;
                            ++reused_local_coordinates;
                        }
                    }
                    ++reused_regions;
                    continue;
                }
            }
        }
        std::vector<std::vector<StarEntry>> stars(mesh.vertex_count);
        for (uint32_t s = 0; s < mesh.segment_count; ++s) {
            const passage_segment &segment = mesh.segments[s];
            stars[segment.from].push_back({segment.wire, segment.direction});
            stars[segment.to].push_back({segment.wire, (segment.direction+2U)%4U});
        }
        std::vector<Key> labels(mesh.vertex_count);
        std::unordered_map<Key, uint32_t, KeyHash> occurrences;
        for (uint32_t vertex = 0; vertex < mesh.vertex_count; ++vertex) {
            auto &star = stars[vertex];
            std::sort(star.begin(), star.end(), [&](const StarEntry &a, const StarEntry &b) {
                const Key &x = wire_key(a.wire), &y = wire_key(b.wire);
                return x < y || (x == y && a.direction < b.direction);
            });
            Hash hash(STAR); hash.key(regions[region]); hash.u64(star.size());
            for (const auto &entry : star) { hash.key(wire_key(entry.wire)); hash.u32(entry.direction); }
            labels[vertex] = hash.done(); ++occurrences[labels[vertex]];
        }
        bool strict_needed = false;
        for (uint32_t vertex = 0; vertex < mesh.vertex_count; ++vertex) {
            const uint32_t *variables = problem.point_variables + 2U*(point_base+vertex);
            if ((variables[0] >= external_count || variables[1] >= external_count) &&
                occurrences[labels[vertex]] != 1) strict_needed = true;
        }
        Key topology{};
        if (strict_needed) {
            Hash hash(MESH); hash.key(regions[region]); hash.u32(mesh.vertex_count);
            for (uint32_t vertex = 0; vertex < mesh.vertex_count; ++vertex) {
                hash.u32(vertex);
                for (uint32_t axis = 0; axis < 2; ++axis) {
                    uint32_t variable = problem.point_variables[2U*(point_base+vertex)+axis];
                    if (variable < external_count) { hash.u32(0); hash.key(keys[variable]); }
                    else { hash.u32(1); hash.u32(vertex); hash.u32(axis); }
                }
            }
            hash.u32(mesh.path_count); hash.u32(mesh.segment_count);
            for (uint32_t path = 0; path < mesh.path_count; ++path) {
                hash.u32(path); hash.u32(mesh.path_offsets[path+1U]-mesh.path_offsets[path]);
                for (uint32_t s = mesh.path_offsets[path]; s < mesh.path_offsets[path+1U]; ++s) {
                    const passage_segment &segment = mesh.segments[s];
                    hash.key(wire_key(segment.wire)); hash.u32(segment.from);
                    hash.u32(segment.to); hash.u32(segment.direction);
                }
            }
            topology = hash.done();
        }
        for (uint32_t vertex = 0; vertex < mesh.vertex_count; ++vertex) {
            for (uint32_t axis = 0; axis < 2; ++axis) {
                uint32_t variable = problem.point_variables[2U*(point_base+vertex)+axis];
                if (variable < external_count) continue;
                const bool unique = occurrences[labels[vertex]] == 1;
                Hash hash(unique ? LOCAL_STAR : LOCAL_MESH);
                hash.key(unique ? labels[vertex] : topology);
                if (!unique) hash.u32(vertex);
                hash.u32(axis); keys[variable] = hash.done(); assigned[variable] = 1;
            }
        }
    }

    /* Auxiliaries are the metric encoder's common upper-bound variables. Their
     * two incoming bounds supply the semantic inputs; values and cost are free
     * to change on a later solve. Retain occurrences for repeated input pairs. */
    uint32_t physical_count = external_count;
    for (uint32_t variable = external_count; variable < metric_variables; ++variable)
        if (assigned[variable]) physical_count = variable+1U;
    const uint32_t auxiliary_count = metric_variables-physical_count;
    std::vector<Pair> inputs(auxiliary_count);
    std::vector<unsigned char> input_count(auxiliary_count, 0);
    for (uint32_t row = 0; row < problem.linear.constraint_count; ++row) {
        const level_constraint &constraint = problem.linear.constraints[row];
        if (constraint.target < physical_count) continue;
        const uint32_t auxiliary = constraint.target-physical_count;
        if (constraint.source >= physical_count || input_count[auxiliary] == 2) return PASSAGE_INVALID;
        inputs[auxiliary][input_count[auxiliary]++] = keys[constraint.source];
    }
    std::unordered_map<Pair, uint64_t, PairHash> auxiliary_occurrences;
    for (uint32_t auxiliary = 0; auxiliary < auxiliary_count; ++auxiliary) {
        if (input_count[auxiliary] != 2) return PASSAGE_INVALID;
        Pair &pair = inputs[auxiliary];
        if (pair[1] < pair[0]) std::swap(pair[0], pair[1]);
        Hash hash(AUXILIARY); hash.key(pair[0]); hash.key(pair[1]);
        hash.u64(auxiliary_occurrences[pair]++); keys[physical_count+auxiliary] = hash.done();
    }
    return PASSAGE_OK;
}
} // namespace

extern "C" passage_status build_passage_metric_identities_after(const passage_graph *graph,
    const passage_wire_order *order, const passage_rectangles *rectangles,
    const passage_metric_problem *problem,
    const passage_authored_identities *identities,
    const passage_rectangles *previous_rectangles,
    const passage_metric_problem *previous_problem,
    const passage_metric_identities *previous_identities,
    passage_metric_identities *out) {
    if (!graph || !order || !rectangles || !problem || !identities || !out ||
        !graph->source.order || problem->object_count != graph->object_count ||
        problem->disk_count != graph->region_count || rectangles->disk_count != graph->region_count ||
        order->interface_count != graph->interface_count ||
        (graph->source.graph.vertex_count && !identities->nodes) ||
        (graph->source.order->stage_count && !identities->stages) ||
        (graph->source.order->goal_count && !identities->goals)) return PASSAGE_INVALID;
    if (previous_rectangles || previous_problem || previous_identities) {
        if (!previous_rectangles || !previous_problem || !previous_identities ||
            previous_rectangles->disk_count != previous_problem->disk_count ||
            previous_identities->region_count != previous_rectangles->disk_count ||
            previous_identities->variable_count != previous_problem->linear.variable_count ||
            previous_identities->external_count > previous_identities->variable_count ||
            (previous_identities->region_count && !previous_identities->regions) ||
            (previous_identities->wire_count && !previous_identities->wires) ||
            (previous_identities->variable_count && !previous_identities->variables))
            return PASSAGE_INVALID;
    }
    if (problem->linear.variable_count > SIZE_MAX / sizeof(metric_key) ||
        graph->region_count > SIZE_MAX / sizeof(metric_key) ||
        graph->source.graph.edge_count > SIZE_MAX / sizeof(metric_key)) return PASSAGE_RANGE;
    try {
        std::vector<Key> keys(problem->linear.variable_count);
        std::vector<Key> regions(graph->region_count), wires(graph->source.graph.edge_count);
        uint32_t external_count = 0, reused_regions = 0, reused_local_coordinates = 0;
        passage_status status = build_keys(*graph, *order, *rectangles, *problem,
            *identities, keys, regions, wires, previous_rectangles,
            previous_problem, previous_identities, external_count,
            reused_regions, reused_local_coordinates);
        if (status != PASSAGE_OK) return status;
        passage_metric_identities result{};
        result.variable_count = problem->linear.variable_count;
        result.region_count = graph->region_count;
        result.wire_count = graph->source.graph.edge_count;
        result.external_count = external_count;
        result.reused_regions = reused_regions;
        result.reused_local_coordinates = reused_local_coordinates;
        auto copy = [](const std::vector<Key> &source, metric_key **destination) {
            if (source.empty()) return true;
            *destination = static_cast<metric_key *>(std::malloc(source.size()*sizeof(metric_key)));
            if (!*destination) return false;
            for (size_t i = 0; i < source.size(); ++i)
                std::memcpy((*destination)[i].bytes, source[i].data(), sizeof(Key));
            return true;
        };
        if (!copy(keys, &result.variables) || !copy(regions, &result.regions) ||
            !copy(wires, &result.wires)) {
            free_passage_metric_identities(&result);
            return PASSAGE_NO_MEMORY;
        }
        *out = result;
        return PASSAGE_OK;
    } catch (const std::bad_alloc &) {
        return PASSAGE_NO_MEMORY;
    } catch (const std::length_error &) {
        return PASSAGE_RANGE;
    }
}

extern "C" passage_status build_passage_metric_identities(const passage_graph *graph,
    const passage_wire_order *order, const passage_rectangles *rectangles,
    const passage_metric_problem *problem,
    const passage_authored_identities *identities, passage_metric_identities *out) {
    return build_passage_metric_identities_after(graph, order, rectangles, problem,
        identities, nullptr, nullptr, nullptr, out);
}

extern "C" void free_passage_metric_identities(passage_metric_identities *identities) {
    if (!identities) return;
    std::free(identities->variables);
    std::free(identities->regions);
    std::free(identities->wires);
    *identities = {};
}
