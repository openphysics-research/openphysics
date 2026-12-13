#include "../headers/passage_routes.h"

#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* The finite-history state table is bounded by the reachable product of
 * incoming darts and the 5^2 axis-history alphabet. It grows on demand and
 * uses an indexed heap; route batches remain independent. Loop erasure scans
 * a selected state path quadratically in its length. */

typedef struct {
    uint32_t region;
    int last, horizontal, vertical;
    uint64_t distance;
    uint32_t predecessor;
    uint32_t entry_dart; /* traversed into region; NONE at the source */
    uint32_t heap_position;
    unsigned char settled;
} route_state;

typedef struct {
    route_state *states;
    uint32_t count, capacity;
    uint32_t *slots;
    size_t slot_capacity;
    uint32_t *heap;
    uint32_t heap_count, heap_capacity;
} route_search;

typedef struct {
    uint32_t *darts;
    uint32_t count;
    uint64_t cost;
} route_path;

void free_passage_route_chain(passage_route_chain *chain){
    if (!chain) return;
    free(chain->ranks);
    free(chain->source_chain);
    free(chain->target_chain);
    *chain = (passage_route_chain){0};
}

static void free_route_path(route_path *path){
    if (!path) return;
    free(path->darts);
    *path = (route_path){0};
}

void free_passage_routes(passage_routes *routes){
    if (!routes) return;
    free(routes->offsets);
    free(routes->darts);
    free(routes->cost);
    *routes = (passage_routes){0};
}

passage_route_parameters default_passage_route_parameters(void){
    return (passage_route_parameters){
        .vertical_reversal = 8,
        .horizontal_reversal = 4,
        .quarter_turn = 1,
        .top_bottom_only = 1
    };
}

static int side_direction(passage_side side){
    switch (side) {
        case PASSAGE_RIGHT: return 0;
        case PASSAGE_TOP: return 1;
        case PASSAGE_LEFT: return 2;
        case PASSAGE_BOTTOM: return 3;
    }
    return -1;
}

static int valid_side(passage_side side){
    return side >= PASSAGE_BOTTOM && side <= PASSAGE_LEFT;
}

static int add_u64(uint64_t a, uint64_t b, uint64_t *out){
    if (UINT64_MAX - a < b) return 0;
    *out = a + b;
    return 1;
}

static uint64_t mix_key(uint64_t key){
    key ^= key >> 30;
    key *= UINT64_C(0xbf58476d1ce4e5b9);
    key ^= key >> 27;
    key *= UINT64_C(0x94d049bb133111eb);
    return key ^ (key >> 31);
}

static uint64_t state_key(uint32_t entry_dart, int horizontal, int vertical){
    /* An incoming dart fixes both region and last crossing direction. */
    uint64_t key = entry_dart;
    key = key * 5u + (uint64_t)(horizontal + 1);
    key = key * 5u + (uint64_t)(vertical + 1);
    return key;
}

static passage_status rehash_states(route_search *search, size_t capacity){
    uint32_t *slots;
    if (capacity < 16 || capacity > SIZE_MAX / sizeof(*slots)) return PASSAGE_RANGE;
    slots = calloc(capacity, sizeof(*slots));
    if (!slots) return PASSAGE_NO_MEMORY;
    for (uint32_t i = 0; i < search->count; ++i) {
        uint64_t key = state_key(search->states[i].entry_dart,
                                 search->states[i].horizontal, search->states[i].vertical);
        size_t slot = (size_t)(mix_key(key) & (capacity - 1));
        while (slots[slot]) slot = (slot + 1) & (capacity - 1);
        if (i == UINT32_MAX) {
            free(slots);
            return PASSAGE_RANGE;
        }
        slots[slot] = i + 1;
    }
    free(search->slots);
    search->slots = slots;
    search->slot_capacity = capacity;
    return PASSAGE_OK;
}

static uint32_t find_state(const route_search *search, uint64_t key){
    if (!search->slot_capacity) return UINT32_MAX;
    size_t slot = (size_t)(mix_key(key) & (search->slot_capacity - 1));
    while (search->slots[slot]) {
        uint32_t index = search->slots[slot] - 1;
        const route_state *state = &search->states[index];
        uint64_t stored = state_key(state->entry_dart, state->horizontal, state->vertical);
        if (stored == key) return index;
        slot = (slot + 1) & (search->slot_capacity - 1);
    }
    return UINT32_MAX;
}

static passage_status reserve_states(route_search *search, uint32_t needed){
    if (needed <= search->capacity) return PASSAGE_OK;
    uint32_t capacity = search->capacity ? search->capacity : 64;
    while (capacity < needed) {
        if (capacity > UINT32_MAX / 2) {
            capacity = needed;
            break;
        }
        capacity *= 2;
    }
#if SIZE_MAX <= UINT32_MAX
    if (capacity > SIZE_MAX / sizeof(*search->states)) return PASSAGE_RANGE;
#endif
    route_state *states = realloc(search->states, (size_t)capacity * sizeof(*states));
    if (!states) return PASSAGE_NO_MEMORY;
    search->states = states;
    search->capacity = capacity;
    return PASSAGE_OK;
}

static passage_status get_state(route_search *search, uint32_t region, uint32_t entry_dart,
                                int last, int horizontal, int vertical,
                                uint32_t *index){
    uint64_t key = state_key(entry_dart, horizontal, vertical);
    uint32_t found = find_state(search, key);
    if (found != UINT32_MAX) {
        *index = found;
        return PASSAGE_OK;
    }
    if (search->count == UINT32_MAX) return PASSAGE_RANGE;
    if (!search->slot_capacity) {
        passage_status status = rehash_states(search, 64);
        if (status != PASSAGE_OK) return status;
    } else if ((uint64_t)(search->count + 1) * 10 >=
               (uint64_t)search->slot_capacity * 7) {
        if (search->slot_capacity > SIZE_MAX / 2) return PASSAGE_RANGE;
        passage_status status = rehash_states(search, search->slot_capacity * 2);
        if (status != PASSAGE_OK) return status;
    }
    passage_status status = reserve_states(search, search->count + 1);
    if (status != PASSAGE_OK) return status;
    uint32_t new_index = search->count++;
    route_state *state = &search->states[new_index];
    *state = (route_state){
        .region = region, .last = last, .horizontal = horizontal,
        .vertical = vertical, .distance = UINT64_MAX,
        .predecessor = UINT32_MAX, .entry_dart = entry_dart,
        .heap_position = UINT32_MAX
    };
    size_t slot = (size_t)(mix_key(key) & (search->slot_capacity - 1));
    while (search->slots[slot]) slot = (slot + 1) & (search->slot_capacity - 1);
    search->slots[slot] = new_index + 1;
    *index = new_index;
    return PASSAGE_OK;
}

static int heap_less(const route_search *search, uint32_t a, uint32_t b){
    const route_state *left = &search->states[a];
    const route_state *right = &search->states[b];
    if (left->distance != right->distance) return left->distance < right->distance;
    return a < b;
}

static passage_status reserve_heap(route_search *search, uint32_t needed){
    if (needed <= search->heap_capacity) return PASSAGE_OK;
    uint32_t capacity = search->heap_capacity ? search->heap_capacity : 64;
    while (capacity < needed) {
        if (capacity > UINT32_MAX / 2) {
            capacity = needed;
            break;
        }
        capacity *= 2;
    }
#if SIZE_MAX <= UINT32_MAX
    if (capacity > SIZE_MAX / sizeof(*search->heap)) return PASSAGE_RANGE;
#endif
    uint32_t *heap = realloc(search->heap, (size_t)capacity * sizeof(*heap));
    if (!heap) return PASSAGE_NO_MEMORY;
    search->heap = heap;
    search->heap_capacity = capacity;
    return PASSAGE_OK;
}

static void heap_swap(route_search *search, uint32_t a, uint32_t b){
    uint32_t left = search->heap[a], right = search->heap[b];
    search->heap[a] = right;
    search->heap[b] = left;
    search->states[left].heap_position = b;
    search->states[right].heap_position = a;
}

static void heap_up(route_search *search, uint32_t position){
    while (position) {
        uint32_t parent = (position - 1) / 2;
        if (!heap_less(search, search->heap[position], search->heap[parent])) break;
        heap_swap(search, position, parent);
        position = parent;
    }
}

static void heap_down(route_search *search, uint32_t position){
    while (position < search->heap_count) {
        uint32_t left = position * 2 + 1;
        uint32_t right = left + 1;
        uint32_t best = position;
        if (left < search->heap_count && heap_less(search, search->heap[left], search->heap[best])) best = left;
        if (right < search->heap_count && heap_less(search, search->heap[right], search->heap[best])) best = right;
        if (best == position) break;
        heap_swap(search, position, best);
        position = best;
    }
}

static passage_status heap_insert(route_search *search, uint32_t index){
    passage_status status = reserve_heap(search, search->heap_count + 1);
    if (status != PASSAGE_OK) return status;
    uint32_t position = search->heap_count++;
    search->heap[position] = index;
    search->states[index].heap_position = position;
    heap_up(search, position);
    return PASSAGE_OK;
}

static uint32_t heap_pop(route_search *search){
    uint32_t result = search->heap[0];
    search->states[result].heap_position = UINT32_MAX;
    --search->heap_count;
    if (search->heap_count) {
        search->heap[0] = search->heap[search->heap_count];
        search->states[search->heap[0]].heap_position = 0;
        heap_down(search, 0);
    }
    return result;
}

static void free_route_search(route_search *search){
    if (!search) return;
    free(search->states);
    free(search->slots);
    free(search->heap);
    *search = (route_search){0};
}

static int direction_step(const route_state *state, int direction,
                          int *last, int *horizontal, int *vertical,
                          uint64_t *cost, const passage_route_parameters *parameters){
    int next_horizontal = state->horizontal;
    int next_vertical = state->vertical;
    int axis_value = direction & 1 ? next_vertical : next_horizontal;
    int reversal = axis_value != -1 && axis_value != direction;
    int turn = state->last == -1 ? 0 :
        ((direction - state->last + 4) % 4 < (state->last - direction + 4) % 4 ?
         (direction - state->last + 4) % 4 : (state->last - direction + 4) % 4);
    uint64_t amount = (uint64_t)turn * parameters->quarter_turn;
    if (reversal) {
        uint64_t reversal_cost = direction & 1 ? parameters->vertical_reversal : parameters->horizontal_reversal;
        if (!add_u64(amount, reversal_cost, &amount)) return 0;
    }
    if (direction & 1) next_vertical = direction;
    else next_horizontal = direction;
    *last = direction;
    *horizontal = next_horizontal;
    *vertical = next_vertical;
    *cost = amount;
    return 1;
}

static int interface_direction(const passage_interface *interface, int native){
    if (interface->object == PASSAGE_NONE) return native ? 1 : 3;
    int direction = side_direction(interface->side[0]);
    if (direction < 0) return -1;
    return native ? direction : (direction + 2) % 4;
}

/* Vertical wall openings use the common event order. A disjoint pair forces
 * a vertical leg even when both crossings point east/west. Horizontal wall
 * ordinals are local sibling ranks, so they cannot establish an analogous
 * horizontal leg across different rows in an additive layout. */
static int passage_vertical_step(const passage_graph *graph, uint32_t incoming,
                                 uint32_t outgoing){
    if (incoming == PASSAGE_NONE) return -1;
    const passage_interface *entry = &graph->interfaces[incoming / 2];
    const passage_interface *exit = &graph->interfaces[outgoing / 2];
    unsigned a = 1u - (incoming & 1u), b = outgoing & 1u;
    if ((entry->side[a] != PASSAGE_LEFT && entry->side[a] != PASSAGE_RIGHT) ||
        (exit->side[b] != PASSAGE_LEFT && exit->side[b] != PASSAGE_RIGHT)) return -1;
    /* Empty intervals do not specify a usable opening. */
    if (entry->low[a] >= entry->high[a] || exit->low[b] >= exit->high[b]) return -1;
    if (entry->high[a] <= exit->low[b]) return 1;
    if (exit->high[b] <= entry->low[a]) return 3;
    return -1;
}

static int route_step(const passage_graph *graph, const route_state *state,
                      uint32_t dart, int direction,
                      int *last, int *horizontal, int *vertical,
                      uint64_t *cost, const passage_route_parameters *parameters){
    route_state history = *state;
    uint64_t inside = 0, crossing;
    int tangent = passage_vertical_step(graph, state->entry_dart, dart);
    if (tangent != -1 &&
        !direction_step(&history, tangent, &history.last, &history.horizontal,
                        &history.vertical, &inside, parameters)) return 0;
    if (!direction_step(&history, direction, last, horizontal, vertical,
                        &crossing, parameters)) return 0;
    return add_u64(inside, crossing, cost);
}

int passage_route_gate_allowed(const passage_graph *graph, const uint32_t *ranks,
                             uint32_t source, uint32_t target,
                             const passage_route_parameters *parameters,
                             uint32_t interface_id, int native){
    const passage_interface *interface = &graph->interfaces[interface_id];
    if (interface->object == PASSAGE_NONE) return ranks[interface->scope] != UINT32_MAX;
    const passage_object *object = &graph->objects[interface->object];
    if (object->kind == PASSAGE_NODE) {
        if (source == target ||
            !((object->id == source && native) ||
              (object->id == target && !native))) return 0;
        if (!parameters->top_bottom_only) return 1;
        /* Endpoint coherence is admissibility, independent of route cost.
         * Lower nodes use their top; upper nodes use their bottom, including
         * original edges that run downward after cycle removal. */
        uint32_t other = object->id == source ? target : source;
        uint32_t row = graph->node_rows[object->id], other_row = graph->node_rows[other];
        return (interface->side[0] == PASSAGE_TOP && row < other_row) ||
               (interface->side[0] == PASSAGE_BOTTOM && row > other_row);
    }
    if (object->parent >= graph->object_count || ranks[interface->object] == UINT32_MAX ||
        ranks[object->parent] == UINT32_MAX) return 0;
    return native == (ranks[interface->object] < ranks[object->parent]);
}

passage_status build_passage_route_chain(const passage_graph *graph, uint32_t source,
                                        uint32_t target, passage_route_chain *chain){
    if (!chain->ranks) {
        if (!graph->object_count) return PASSAGE_RANGE;
#if SIZE_MAX <= UINT32_MAX
        if (graph->object_count > SIZE_MAX / sizeof(*chain->ranks)) return PASSAGE_RANGE;
#endif
        chain->ranks = malloc((size_t)graph->object_count * sizeof(*chain->ranks));
        chain->source_chain = malloc((size_t)graph->object_count * sizeof(*chain->source_chain));
        chain->target_chain = malloc((size_t)graph->object_count * sizeof(*chain->target_chain));
        if (!chain->ranks || !chain->source_chain || !chain->target_chain) return PASSAGE_NO_MEMORY;
        for (uint32_t i = 0; i < graph->object_count; ++i) chain->ranks[i] = UINT32_MAX;
    }
    for (uint32_t i = 0; i < chain->source_scope_count; ++i)
        chain->ranks[chain->source_chain[i]] = UINT32_MAX;
    for (uint32_t i = 0; i < chain->target_scope_count; ++i)
        chain->ranks[chain->target_chain[i]] = UINT32_MAX;
    uint32_t *source_chain = chain->source_chain, *target_chain = chain->target_chain;
    uint32_t source_count = 0, target_count = 0;
    /* The public caller validates bounded, acyclic parent chains once. The
     * reusable buffers retain the full accepted depth rather than a fixed limit. */
    uint32_t current = graph->objects[source].parent;
    while (current != PASSAGE_NONE) {
        source_chain[source_count++] = current;
        current = graph->objects[current].parent;
    }
    current = graph->objects[target].parent;
    while (current != PASSAGE_NONE) {
        target_chain[target_count++] = current;
        current = graph->objects[current].parent;
    }
    uint32_t source_common = UINT32_MAX;
    for (uint32_t i = 0; i < source_count && source_common == UINT32_MAX; ++i)
        for (uint32_t j = 0; j < target_count; ++j)
            if (source_chain[i] == target_chain[j]) { source_common = i; break; }
    if (source_common == UINT32_MAX) return PASSAGE_INVALID;
    uint32_t target_common = 0;
    while (target_chain[target_common] != source_chain[source_common]) ++target_common;
    if (source_common + 1 > UINT32_MAX - target_common) return PASSAGE_RANGE;
    chain->source_scope_count = source_common + 1;
    chain->target_scope_count = target_common;
    uint32_t rank = 0;
    for (uint32_t i = 0; i < chain->source_scope_count; ++i) chain->ranks[source_chain[i]] = rank++;
    for (uint32_t i = target_common; i; --i) chain->ranks[target_chain[i - 1]] = rank++;
    return PASSAGE_OK;
}

static passage_status validate_passage_graph(const passage_graph *graph, uint32_t *node_count_out){
    if (!graph || !graph->source.order) return PASSAGE_INVALID;
    uint32_t nodes = graph->source.order->node_count;
    if (graph->source.graph.vertex_count != nodes || graph->object_count < nodes ||
        (uint64_t)graph->region_count != (uint64_t)nodes + graph->cell_count) return PASSAGE_INVALID;
    if (nodes && (!graph->node_rows || !graph->objects)) return PASSAGE_INVALID;
    if (graph->object_count && !graph->objects) return PASSAGE_INVALID;
    if (!graph->region_offsets || (graph->interface_count && !graph->interfaces)) return PASSAGE_INVALID;
    uint64_t dart_count64 = (uint64_t)graph->interface_count * 2;
    if (dart_count64 > SIZE_MAX || (dart_count64 && !graph->region_darts)) return PASSAGE_INVALID;
    if (graph->source.graph.edge_count && !graph->source.graph.edges) return PASSAGE_INVALID;
    for (uint32_t n = 0; n < nodes; ++n) {
        if (graph->objects[n].kind != PASSAGE_NODE ||
            graph->objects[n].parent >= graph->object_count) return PASSAGE_INVALID;
    }
    for (uint32_t i = 0; i < graph->object_count; ++i) {
        const passage_object *object = &graph->objects[i];
        if (object->kind == PASSAGE_ROOT) {
            if (object->parent != PASSAGE_NONE) return PASSAGE_INVALID;
        } else if (object->parent >= graph->object_count) return PASSAGE_INVALID;
    }
    /* Establish every parent bound before traversing through later objects. */
    for (uint32_t i = 0; i < graph->object_count; ++i) {
        uint32_t current = i;
        for (uint32_t steps = 0; steps <= graph->object_count; ++steps) {
            if (graph->objects[current].parent == PASSAGE_NONE) break;
            current = graph->objects[current].parent;
            if (steps == graph->object_count) return PASSAGE_INVALID;
        }
    }
    uint32_t previous = 0;
    for (uint32_t r = 0; r <= graph->region_count; ++r) {
        uint32_t offset = graph->region_offsets[r];
        if (offset < previous || offset > dart_count64) return PASSAGE_INVALID;
        previous = offset;
    }
    if (previous != dart_count64) return PASSAGE_INVALID;
    unsigned char *seen = dart_count64 ? calloc((size_t)dart_count64, 1) : NULL;
    if (dart_count64 && !seen) return PASSAGE_NO_MEMORY;
    passage_status status = PASSAGE_INVALID;
    for (uint32_t i = 0; i < graph->interface_count; ++i) {
        const passage_interface *interface = &graph->interfaces[i];
        if (interface->from >= graph->region_count || interface->to >= graph->region_count ||
            !valid_side(interface->side[0]) || !valid_side(interface->side[1])) goto cleanup;
        if (interface->object != PASSAGE_NONE &&
            (interface->object >= graph->object_count || interface->scope >= graph->object_count ||
             graph->objects[interface->object].kind == PASSAGE_ROOT)) goto cleanup;
        if (interface->object == PASSAGE_NONE && interface->scope >= graph->object_count) goto cleanup;
        if (interface->object != PASSAGE_NONE &&
            graph->objects[interface->object].parent != interface->scope) goto cleanup;
    }
    for (uint32_t region = 0; region < graph->region_count; ++region) {
        for (uint32_t p = graph->region_offsets[region]; p < graph->region_offsets[region + 1]; ++p) {
            uint32_t dart = graph->region_darts[p];
            if (dart >= dart_count64 || seen[dart]) goto cleanup;
            uint32_t interface_id = dart / 2;
            const passage_interface *interface = &graph->interfaces[interface_id];
            uint32_t endpoint = dart % 2 ? interface->to : interface->from;
            if (endpoint != region) goto cleanup;
            seen[dart] = 1;
        }
    }
    for (uint64_t dart = 0; dart < dart_count64; ++dart) if (!seen[dart]) goto cleanup;
    status = PASSAGE_OK;
cleanup:
    free(seen);
    if (status == PASSAGE_OK) *node_count_out = nodes;
    return status;
}

static passage_status route_one(const passage_graph *graph, uint32_t node_count,
                                uint32_t source, uint32_t target,
                                const passage_route_parameters *parameters,
                                passage_route_chain *chain,
                                route_path *path, uint64_t *settled_out,
                                uint64_t *transitions_out){
    *path = (route_path){0};
    if (source >= node_count || target >= node_count) return PASSAGE_INVALID;
    if (source == target) return PASSAGE_OK;
    passage_status status = build_passage_route_chain(graph, source, target, chain);
    if (status != PASSAGE_OK) return status;
    int desired = graph->node_rows[target] > graph->node_rows[source] ? 1 :
                  graph->node_rows[target] < graph->node_rows[source] ? 3 : -1;
    route_search search = {0};
    uint32_t initial = UINT32_MAX;
    status = get_state(&search, source, PASSAGE_NONE, -1, -1, desired, &initial);
    if (status != PASSAGE_OK) goto cleanup;
    search.states[initial].distance = 0;
    status = heap_insert(&search, initial);
    if (status != PASSAGE_OK) goto cleanup;
    uint64_t best_total = UINT64_MAX;
    uint32_t best_state = UINT32_MAX;
    while (search.heap_count) {
        if (best_total != UINT64_MAX && search.states[search.heap[0]].distance > best_total) break;
        uint32_t state_index = heap_pop(&search);
        if (search.states[state_index].settled) continue;
        search.states[state_index].settled = 1;
        /* get_state can realloc the array while expanding this vertex. */
        const route_state state = search.states[state_index];
        ++*settled_out;
        if (state.region == target) {
            uint64_t terminal = (desired != -1 && state.vertical != -1 && state.vertical != desired)
                ? parameters->vertical_reversal : 0;
            uint64_t total;
            if (!add_u64(state.distance, terminal, &total)) { status = PASSAGE_RANGE; goto cleanup; }
            if (total < best_total || (total == best_total && state_index < best_state)) {
                best_total = total;
                best_state = state_index;
            }
        }
        uint32_t begin = graph->region_offsets[state.region];
        uint32_t end = graph->region_offsets[state.region + 1];
        for (uint32_t p = begin; p < end; ++p) {
            uint32_t dart = graph->region_darts[p];
            uint32_t interface_id = dart / 2;
            const passage_interface *interface = &graph->interfaces[interface_id];
            int native = !(dart & 1u);
            if (!passage_route_gate_allowed(graph, chain->ranks, source, target, parameters, interface_id, native)) continue;
            int direction = interface_direction(interface, native);
            if (direction < 0) { status = PASSAGE_INVALID; goto cleanup; }
            ++*transitions_out;
            int last, horizontal, vertical;
            uint64_t step_cost;
            if (!route_step(graph, &state, dart, direction, &last, &horizontal, &vertical,
                            &step_cost, parameters)) { status = PASSAGE_RANGE; goto cleanup; }
            uint64_t distance;
            if (!add_u64(state.distance, step_cost, &distance)) { status = PASSAGE_RANGE; goto cleanup; }
            uint32_t neighbor = native ? interface->to : interface->from;
            uint32_t next;
            status = get_state(&search, neighbor, dart, last, horizontal, vertical, &next);
            if (status != PASSAGE_OK) goto cleanup;
            route_state *candidate = &search.states[next];
            if (candidate->settled || distance >= candidate->distance) continue;
            candidate->distance = distance;
            candidate->predecessor = state_index;
            if (candidate->heap_position == UINT32_MAX) status = heap_insert(&search, next);
            else heap_up(&search, candidate->heap_position);
            if (status != PASSAGE_OK) goto cleanup;
        }
    }
    if (best_state == UINT32_MAX) { status = PASSAGE_INFEASIBLE; goto cleanup; }
    uint32_t raw_count = 0;
    for (uint32_t cursor = best_state; search.states[cursor].predecessor != UINT32_MAX;
         cursor = search.states[cursor].predecessor) {
        if (raw_count == UINT32_MAX) { status = PASSAGE_RANGE; goto cleanup; }
        ++raw_count;
    }
    uint32_t *raw_darts = raw_count ? malloc((size_t)raw_count * sizeof(*raw_darts)) : NULL;
    uint32_t *raw_regions = malloc((size_t)(raw_count + 1) * sizeof(*raw_regions));
    if ((raw_count && !raw_darts) || !raw_regions) {
        free(raw_darts); free(raw_regions); status = PASSAGE_NO_MEMORY; goto cleanup;
    }
    uint32_t cursor = best_state;
    raw_regions[raw_count] = target;
    for (uint32_t i = raw_count; i; --i) {
        raw_darts[i - 1] = search.states[cursor].entry_dart;
        cursor = search.states[cursor].predecessor;
        raw_regions[i - 1] = search.states[cursor].region;
    }
    uint32_t *simple_darts = raw_count ? malloc((size_t)raw_count * sizeof(*simple_darts)) : NULL;
    uint32_t *simple_regions = malloc((size_t)(raw_count + 1) * sizeof(*simple_regions));
    if ((raw_count && !simple_darts) || !simple_regions) {
        free(raw_darts); free(raw_regions); free(simple_darts); free(simple_regions);
        status = PASSAGE_NO_MEMORY; goto cleanup;
    }
    /* A closed subwalk cannot cross container gates: they advance strictly
     * along the containment chain. Its ordinary links contain both N and S.
     * Any vertical tangent introduced by erasing it is therefore already in
     * that removed direction word. Turn distance and axis reversal counts
     * cannot increase under this deletion (for graphs from passage_graph.c). */
    uint32_t simple_count = 0;
    simple_regions[0] = raw_regions[0];
    for (uint32_t i = 0; i < raw_count; ++i) {
        uint32_t found = UINT32_MAX;
        for (uint32_t j = 0; j <= simple_count; ++j)
            if (simple_regions[j] == raw_regions[i + 1]) { found = j; break; }
        if (found != UINT32_MAX) {
            simple_count = found;
        } else {
            simple_darts[simple_count] = raw_darts[i];
            simple_regions[++simple_count] = raw_regions[i + 1];
        }
    }
    free(raw_darts); free(raw_regions); free(simple_regions);
    path->darts = simple_darts;
    path->count = simple_count;
    int last = -1, horizontal = -1, vertical = desired;
    uint64_t cost = 0;
    for (uint32_t i = 0; i < simple_count; ++i) {
        uint32_t dart = simple_darts[i];
        int direction = interface_direction(&graph->interfaces[dart / 2], !(dart & 1u));
        uint64_t step;
        route_state state = {.last = last, .horizontal = horizontal, .vertical = vertical,
                             .entry_dart = i ? simple_darts[i - 1] : PASSAGE_NONE};
        if (direction < 0 || !route_step(graph, &state, dart, direction, &last, &horizontal, &vertical,
                                    &step, parameters) || !add_u64(cost, step, &cost)) {
            free_route_path(path); status = PASSAGE_RANGE; goto cleanup;
        }
    }
    if (desired != -1 && vertical != -1 && vertical != desired &&
        !add_u64(cost, parameters->vertical_reversal, &cost)) {
        free_route_path(path); status = PASSAGE_RANGE; goto cleanup;
    }
    path->cost = cost;
    status = PASSAGE_OK;
cleanup:
    free_route_search(&search);
    if (status != PASSAGE_OK) free_route_path(path);
    return status;
}

passage_status route_passage_wires(const passage_graph *graph,
    const passage_route_parameters *parameters, passage_routes *out){
    if (!out) return PASSAGE_INVALID;
    passage_route_parameters defaults = default_passage_route_parameters();
    if (!parameters) parameters = &defaults;
    uint32_t node_count = 0;
    passage_status status = validate_passage_graph(graph, &node_count);
    if (status != PASSAGE_OK) return status;
    uint32_t wire_count = graph->source.graph.edge_count;
#if SIZE_MAX <= UINT32_MAX
    if (wire_count > (SIZE_MAX / sizeof(uint32_t)) - 1 ||
        wire_count > SIZE_MAX / sizeof(uint64_t)) return PASSAGE_RANGE;
#endif
    passage_routes result = {.wire_count = wire_count};
    result.offsets = calloc((size_t)wire_count + 1, sizeof(*result.offsets));
    result.cost = wire_count ? malloc((size_t)wire_count * sizeof(*result.cost)) : NULL;
    if (!result.offsets || (wire_count && !result.cost)) {
        free_passage_routes(&result); return PASSAGE_NO_MEMORY;
    }
    passage_route_chain chain = {0};
    uint32_t dart_total = 0;
    for (uint32_t wire = 0; wire < wire_count; ++wire) {
        route_path path = {0};
        status = route_one(graph, node_count, graph->source.graph.edges[wire].source,
                           graph->source.graph.edges[wire].target, parameters, &chain, &path,
                           &result.states_settled, &result.transitions);
        if (status != PASSAGE_OK) { free_route_path(&path); goto cleanup; }
        if (path.count > UINT32_MAX - dart_total) {
            free_route_path(&path); status = PASSAGE_RANGE; goto cleanup;
        }
        result.offsets[wire] = dart_total;
        result.cost[wire] = path.cost;
        dart_total += path.count;
        if (path.count) {
#if SIZE_MAX <= UINT32_MAX
            if (dart_total > SIZE_MAX / sizeof(*result.darts)) {
                free_route_path(&path); status = PASSAGE_RANGE; goto cleanup;
            }
#endif
            uint32_t *darts = realloc(result.darts, (size_t)dart_total * sizeof(*darts));
            if (!darts) {
                free_route_path(&path); status = PASSAGE_NO_MEMORY; goto cleanup;
            }
            result.darts = darts;
            memcpy(&result.darts[result.offsets[wire]], path.darts,
                   (size_t)path.count * sizeof(*result.darts));
        }
        free_route_path(&path);
    }
    result.offsets[wire_count] = dart_total;
    result.step_count = dart_total;
    *out = result;
    status = PASSAGE_OK;
cleanup:
    free_passage_route_chain(&chain);
    if (status != PASSAGE_OK) free_passage_routes(&result);
    return status;
}
