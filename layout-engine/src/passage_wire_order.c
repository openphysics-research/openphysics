#include "../headers/passage_routes.h"

#include <limits.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

/* Membership construction scans each selected path once. Elimination keeps
 * signed rotations and performs local pair grouping; the insertion sorting of
 * replacement branches is quadratic in one eliminated degree, and emitted
 * interface orders are linear in total incidences. These are intentional
 * small-graph costs to profile before introducing a more elaborate index. */

typedef struct {
    int64_t *items;
    uint32_t count, capacity;
} signed_vector;

typedef struct {
    uint32_t other_position;
    int64_t child;
} replacement;

typedef struct {
    replacement *items;
    uint32_t count, capacity;
} replacement_vector;

typedef struct {
    uint32_t from, to;
    uint32_t *members;
    uint32_t member_count;
    unsigned char active;
    uint32_t *order;
    uint32_t order_count;
} working_edge;

typedef struct {
    int64_t a, b;
    uint32_t *members;
    uint32_t member_count, member_capacity;
} wire_pair;

typedef struct {
    int64_t old;
    int64_t *children;
    uint32_t child_count;
} elimination_record;

static uint32_t incidence_edge(int64_t incidence){
    uint64_t absolute = incidence < 0 ? (uint64_t)(-incidence) : (uint64_t)incidence;
    return (uint32_t)(absolute - 1);
}

static int64_t positive_incidence(uint32_t edge){
    return (int64_t)edge + 1;
}

/* The edge ID is passed explicitly in the callers; keeping this helper
 * separate makes the sign convention visible at every replacement. */
static int64_t signed_at(uint32_t edge, int at_from){
    int64_t result = positive_incidence(edge);
    return at_from ? result : -result;
}

static void free_signed_vector(signed_vector *vector){
    if (!vector) return;
    free(vector->items);
    *vector = (signed_vector){0};
}

static void free_replacement_vector(replacement_vector *vector){
    if (!vector) return;
    free(vector->items);
    *vector = (replacement_vector){0};
}

static passage_status reserve_signed(signed_vector *vector, uint32_t needed){
    if (needed <= vector->capacity) return PASSAGE_OK;
    uint32_t capacity = vector->capacity ? vector->capacity : 8;
    while (capacity < needed) {
        if (capacity > UINT32_MAX / 2) { capacity = needed; break; }
        capacity *= 2;
    }
#if SIZE_MAX <= UINT32_MAX
    if (capacity > SIZE_MAX / sizeof(*vector->items)) return PASSAGE_RANGE;
#endif
    int64_t *items = realloc(vector->items, (size_t)capacity * sizeof(*items));
    if (!items) return PASSAGE_NO_MEMORY;
    vector->items = items;
    vector->capacity = capacity;
    return PASSAGE_OK;
}

static passage_status reserve_replacements(replacement_vector *vector, uint32_t needed){
    if (needed <= vector->capacity) return PASSAGE_OK;
    uint32_t capacity = vector->capacity ? vector->capacity : 4;
    while (capacity < needed) {
        if (capacity > UINT32_MAX / 2) { capacity = needed; break; }
        capacity *= 2;
    }
#if SIZE_MAX <= UINT32_MAX
    if (capacity > SIZE_MAX / sizeof(*vector->items)) return PASSAGE_RANGE;
#endif
    replacement *items = realloc(vector->items, (size_t)capacity * sizeof(*items));
    if (!items) return PASSAGE_NO_MEMORY;
    vector->items = items;
    vector->capacity = capacity;
    return PASSAGE_OK;
}

static passage_status append_replacement(replacement_vector *vector,
                                         uint32_t other_position, int64_t child){
    passage_status status = reserve_replacements(vector, vector->count + 1);
    if (status != PASSAGE_OK) return status;
    vector->items[vector->count++] = (replacement){.other_position = other_position, .child = child};
    return PASSAGE_OK;
}

static passage_status append_pair_member(wire_pair *pair, uint32_t wire){
    if (pair->member_count == pair->member_capacity) {
        uint32_t capacity;
        if (pair->member_capacity > UINT32_MAX / 2) capacity = UINT32_MAX;
        else capacity = pair->member_capacity ? pair->member_capacity * 2 : 4;
        if (capacity < pair->member_count + 1 || capacity > UINT32_MAX / sizeof(*pair->members)) return PASSAGE_RANGE;
        uint32_t *members = realloc(pair->members, (size_t)capacity * sizeof(*members));
        if (!members) return PASSAGE_NO_MEMORY;
        pair->members = members;
        pair->member_capacity = capacity;
    }
    pair->members[pair->member_count++] = wire;
    return PASSAGE_OK;
}

static void free_working_edges(working_edge *edges, uint32_t count){
    if (!edges) return;
    for (uint32_t i = 0; i < count; ++i) {
        free(edges[i].members);
        free(edges[i].order);
    }
    free(edges);
}

static passage_status reserve_working_edges(working_edge **edges, uint32_t *capacity,
                                            uint32_t needed){
    if (needed <= *capacity) return PASSAGE_OK;
    uint32_t next = *capacity ? *capacity : 16;
    while (next < needed) {
        if (next > UINT32_MAX / 2) { next = needed; break; }
        next *= 2;
    }
#if SIZE_MAX <= UINT32_MAX
    if (next > SIZE_MAX / sizeof(**edges)) return PASSAGE_RANGE;
#endif
    working_edge *result = realloc(*edges, (size_t)next * sizeof(*result));
    if (!result) return PASSAGE_NO_MEMORY;
    *edges = result;
    *capacity = next;
    return PASSAGE_OK;
}

static passage_status append_record(elimination_record **records, uint32_t *count,
                                    uint32_t *capacity, int64_t old,
                                    const replacement_vector *replacements){
    if (*count == *capacity) {
        uint32_t next = *capacity > UINT32_MAX / 2 ? UINT32_MAX :
                        (*capacity ? *capacity * 2 : 16);
        if (next < *count + 1 || next > UINT32_MAX / sizeof(**records)) return PASSAGE_RANGE;
        elimination_record *grown = realloc(*records, (size_t)next * sizeof(*grown));
        if (!grown) return PASSAGE_NO_MEMORY;
        *records = grown;
        *capacity = next;
    }
    elimination_record *record = &(*records)[(*count)++];
    record->old = old;
    record->child_count = replacements->count;
    record->children = replacements->count ?
        malloc((size_t)replacements->count * sizeof(*record->children)) : NULL;
    if (replacements->count && !record->children) {
        --*count;
        return PASSAGE_NO_MEMORY;
    }
    for (uint32_t i = 0; i < replacements->count; ++i)
        record->children[i] = replacements->items[i].child;
    return PASSAGE_OK;
}

static void free_records(elimination_record *records, uint32_t count){
    if (!records) return;
    for (uint32_t i = 0; i < count; ++i) free(records[i].children);
    free(records);
}

static uint32_t find_signed(const signed_vector *vector, int64_t value){
    for (uint32_t i = 0; i < vector->count; ++i)
        if (vector->items[i] == value) return i;
    return UINT32_MAX;
}

static passage_status replace_signed(signed_vector *vector, int64_t old,
                                     const int64_t *children, uint32_t child_count){
    uint32_t position = find_signed(vector, old);
    if (position == UINT32_MAX) return PASSAGE_INVALID;
    if (child_count > UINT32_MAX - vector->count + 1) return PASSAGE_RANGE;
    passage_status status = reserve_signed(vector, vector->count - 1 + child_count);
    if (status != PASSAGE_OK) return status;
    if (child_count != 1) {
        size_t tail = vector->count - position - 1;
        memmove(&vector->items[position + child_count], &vector->items[position + 1],
                tail * sizeof(*vector->items));
    }
    if (child_count) memcpy(&vector->items[position], children,
                            (size_t)child_count * sizeof(*vector->items));
    vector->count = vector->count - 1 + child_count;
    return PASSAGE_OK;
}

static int compare_uint32(const void *a, const void *b){
    uint32_t left = *(const uint32_t *)a, right = *(const uint32_t *)b;
    return left < right ? -1 : left > right;
}

static passage_status set_base_orders(working_edge *edges, uint32_t edge_count){
    for (uint32_t i = 0; i < edge_count; ++i) {
        if (!edges[i].active || edges[i].order) continue;
        if (edges[i].member_count) {
            edges[i].order = malloc((size_t)edges[i].member_count * sizeof(*edges[i].order));
            if (!edges[i].order) return PASSAGE_NO_MEMORY;
            memcpy(edges[i].order, edges[i].members,
                   (size_t)edges[i].member_count * sizeof(*edges[i].order));
            /* Original and virtual memberships are appended in ascending wire order. */
        }
        edges[i].order_count = edges[i].member_count;
    }
    return PASSAGE_OK;
}

static passage_status append_order(uint32_t **values, uint32_t *count,
                                   uint32_t *capacity, uint32_t value){
    if (*count == *capacity) {
        uint32_t next = *capacity ? *capacity * 2 : 8;
        if (next < *count + 1 || next > UINT32_MAX / sizeof(**values)) return PASSAGE_RANGE;
        uint32_t *grown = realloc(*values, (size_t)next * sizeof(*grown));
        if (!grown) return PASSAGE_NO_MEMORY;
        *values = grown;
        *capacity = next;
    }
    (*values)[(*count)++] = value;
    return PASSAGE_OK;
}

static passage_status reconstruct_orders(working_edge *edges, uint32_t edge_count,
                                         elimination_record *records, uint32_t record_count){
    passage_status status = set_base_orders(edges, edge_count);
    if (status != PASSAGE_OK) return status;
    for (uint32_t ri = record_count; ri; --ri) {
        elimination_record *record = &records[ri - 1];
        uint32_t edge_id = incidence_edge(record->old);
        if (edge_id >= edge_count) return PASSAGE_INVALID;
        uint32_t *concatenated = NULL, concatenated_count = 0, concatenated_capacity = 0;
        for (uint32_t i = 0; i < record->child_count; ++i) {
            int64_t child = record->children[i];
            uint32_t child_id = incidence_edge(child);
            if (child_id >= edge_count ||
                (!edges[child_id].order && edges[child_id].order_count)) {
                free(concatenated); return PASSAGE_INVALID;
            }
            const working_edge *source = &edges[child_id];
            for (uint32_t j = 0; j < source->order_count; ++j) {
                uint32_t index = child > 0 ? j : source->order_count - j - 1;
                status = append_order(&concatenated, &concatenated_count,
                                      &concatenated_capacity, source->order[index]);
                if (status != PASSAGE_OK) { free(concatenated); return status; }
            }
        }
        free(edges[edge_id].order);
        edges[edge_id].order = concatenated;
        edges[edge_id].order_count = concatenated_count;
        if (record->old < 0 && concatenated_count > 1) {
            for (uint32_t i = 0; i < concatenated_count / 2; ++i) {
                uint32_t swap = concatenated[i];
                concatenated[i] = concatenated[concatenated_count - i - 1];
                concatenated[concatenated_count - i - 1] = swap;
            }
        }
    }
    return PASSAGE_OK;
}

static passage_status validate_order_inputs(const passage_graph *graph,
                                            const passage_routes *routes,
                                            uint32_t *node_count_out){
    if (!graph || !routes || !graph->source.order) return PASSAGE_INVALID;
    uint32_t nodes = graph->source.order->node_count;
    if (graph->source.graph.vertex_count != nodes ||
        (uint64_t)nodes + graph->cell_count != graph->region_count ||
        routes->wire_count != graph->source.graph.edge_count ||
        (graph->interface_count && !graph->interfaces) || !graph->region_offsets ||
        (graph->interface_count && !graph->region_darts)) return PASSAGE_INVALID;
    if (routes->wire_count && !routes->offsets) return PASSAGE_INVALID;
    if (routes->step_count && !routes->darts) return PASSAGE_INVALID;
    if (graph->source.graph.edge_count && !graph->source.graph.edges) return PASSAGE_INVALID;
    uint64_t dart_count = (uint64_t)graph->interface_count * 2;
    uint32_t previous = 0;
    for (uint32_t region = 0; region <= graph->region_count; ++region) {
        uint32_t offset = graph->region_offsets[region];
        if (offset < previous || offset > dart_count) return PASSAGE_INVALID;
        previous = offset;
    }
    if (previous != dart_count) return PASSAGE_INVALID;
    unsigned char *seen = dart_count ? calloc((size_t)dart_count, 1) : NULL;
    if (dart_count && !seen) return PASSAGE_NO_MEMORY;
    passage_status status = PASSAGE_INVALID;
    for (uint32_t i = 0; i < graph->interface_count; ++i) {
        const passage_interface *interface = &graph->interfaces[i];
        if (interface->from >= graph->region_count || interface->to >= graph->region_count) goto cleanup;
    }
    for (uint32_t region = 0; region < graph->region_count; ++region) {
        for (uint32_t p = graph->region_offsets[region]; p < graph->region_offsets[region + 1]; ++p) {
            uint32_t dart = graph->region_darts[p];
            if (dart >= dart_count || seen[dart]) goto cleanup;
            uint32_t edge = dart / 2;
            uint32_t endpoint = dart & 1 ? graph->interfaces[edge].to : graph->interfaces[edge].from;
            if (endpoint != region) goto cleanup;
            seen[dart] = 1;
        }
    }
    for (uint64_t dart = 0; dart < dart_count; ++dart) if (!seen[dart]) goto cleanup;
    if (routes->wire_count) {
        if (routes->offsets[0] != 0 || routes->offsets[routes->wire_count] != routes->step_count) goto cleanup;
        for (uint32_t wire = 0; wire < routes->wire_count; ++wire)
            if (routes->offsets[wire] > routes->offsets[wire + 1]) goto cleanup;
    } else if (routes->step_count) goto cleanup;
    status = PASSAGE_OK;
cleanup:
    free(seen);
    if (status == PASSAGE_OK) *node_count_out = nodes;
    return status;
}

void free_passage_wire_order(passage_wire_order *order){
    if (!order) return;
    free(order->offsets);
    free(order->wires);
    *order = (passage_wire_order){0};
}

passage_status order_passage_wires(const passage_graph *graph,
    const passage_routes *routes, passage_wire_order *out){
    if (!out) return PASSAGE_INVALID;
    uint32_t node_count = 0;
    passage_status status = validate_order_inputs(graph, routes, &node_count);
    if (status != PASSAGE_OK) return status;
    uint32_t interface_count = graph->interface_count;
    uint32_t wire_count = routes->wire_count;
    uint32_t **interface_members = interface_count ? calloc(interface_count, sizeof(*interface_members)) : NULL;
    uint32_t *interface_member_counts = interface_count ? calloc(interface_count, sizeof(*interface_member_counts)) : NULL;
    uint32_t *interface_member_capacities = interface_count ? calloc(interface_count, sizeof(*interface_member_capacities)) : NULL;
    unsigned char *seen_interfaces = interface_count ? calloc(interface_count, 1) : NULL;
    working_edge *edges = NULL;
    uint32_t edge_count = 0, edge_capacity = 0;
    signed_vector *around = NULL;
    elimination_record *records = NULL;
    uint32_t record_count = 0, record_capacity = 0;
    uint32_t *pair_a = NULL, *touched_wires = NULL;
    int64_t *pair_first = NULL, *pair_second = NULL;
    if ((interface_count && (!interface_members || !interface_member_counts ||
                             !interface_member_capacities || !seen_interfaces))) {
        status = PASSAGE_NO_MEMORY; goto cleanup;
    }
    for (uint32_t wire = 0; wire < wire_count; ++wire) {
        uint32_t current = graph->source.graph.edges[wire].source;
        uint32_t begin = routes->offsets[wire], end = routes->offsets[wire + 1];
        for (uint32_t p = begin; p < end; ++p) {
            uint32_t dart = routes->darts[p];
            uint32_t interface_id = dart / 2;
            if (dart >= (uint64_t)interface_count * 2 || seen_interfaces[interface_id]) {
                status = PASSAGE_INVALID; goto cleanup;
            }
            const passage_interface *interface = &graph->interfaces[interface_id];
            uint32_t start = dart & 1 ? interface->to : interface->from;
            uint32_t finish = dart & 1 ? interface->from : interface->to;
            if (start != current) { status = PASSAGE_INVALID; goto cleanup; }
            current = finish;
            seen_interfaces[interface_id] = 1;
            uint32_t count = interface_member_counts[interface_id];
            if (count == interface_member_capacities[interface_id]) {
                uint32_t capacity = interface_member_capacities[interface_id] ?
                    interface_member_capacities[interface_id] * 2 : 4;
                if (capacity < count + 1 || capacity > UINT32_MAX / sizeof(uint32_t)) {
                    status = PASSAGE_RANGE; goto cleanup;
                }
                uint32_t *grown = realloc(interface_members[interface_id],
                                          (size_t)capacity * sizeof(uint32_t));
                if (!grown) { status = PASSAGE_NO_MEMORY; goto cleanup; }
                interface_members[interface_id] = grown;
                interface_member_capacities[interface_id] = capacity;
            }
            interface_members[interface_id][interface_member_counts[interface_id]++] = wire;
        }
        if (current != graph->source.graph.edges[wire].target) { status = PASSAGE_INVALID; goto cleanup; }
        for (uint32_t p = begin; p < end; ++p) seen_interfaces[routes->darts[p] / 2] = 0;
    }
    if (interface_count > UINT32_MAX / sizeof(working_edge)) { status = PASSAGE_RANGE; goto cleanup; }
    status = reserve_working_edges(&edges, &edge_capacity, interface_count);
    if (status != PASSAGE_OK) goto edge_cleanup;
    edge_count = interface_count;
    for (uint32_t i = 0; i < interface_count; ++i) {
        edges[i] = (working_edge){
            .from = graph->interfaces[i].from, .to = graph->interfaces[i].to,
            .members = interface_members[i], .member_count = interface_member_counts[i],
            .active = interface_member_counts[i] != 0
        };
        interface_members[i] = NULL;
    }
    around = graph->region_count ? calloc(graph->region_count, sizeof(*around)) : NULL;
    if (graph->region_count && !around) { status = PASSAGE_NO_MEMORY; goto edge_cleanup; }
    for (uint32_t region = 0; region < graph->region_count; ++region) {
        for (uint32_t p = graph->region_offsets[region]; p < graph->region_offsets[region + 1]; ++p) {
            uint32_t dart = graph->region_darts[p], edge = dart / 2;
            if (edges[edge].active) {
                status = reserve_signed(&around[region], around[region].count + 1);
                if (status != PASSAGE_OK) goto working_cleanup;
                around[region].items[around[region].count++] = signed_at(edge, !(dart & 1));
            }
        }
    }
    pair_a = wire_count ? malloc((size_t)wire_count * sizeof(*pair_a)) : NULL;
    touched_wires = wire_count ? malloc((size_t)wire_count * sizeof(*touched_wires)) : NULL;
    pair_first = wire_count ? malloc((size_t)wire_count * sizeof(*pair_first)) : NULL;
    pair_second = wire_count ? malloc((size_t)wire_count * sizeof(*pair_second)) : NULL;
    if (wire_count && (!pair_a || !touched_wires || !pair_first || !pair_second)) {
        status = PASSAGE_NO_MEMORY; goto working_cleanup;
    }
    for (uint32_t wire = 0; wire < wire_count; ++wire) pair_a[wire] = UINT32_MAX;
    for (uint32_t region = node_count; region < graph->region_count; ++region) {
        signed_vector *rotation = &around[region];
        if (!rotation->count) continue;
        uint32_t touched_count = 0;
        for (uint32_t position = 0; position < rotation->count; ++position) {
            int64_t incidence = rotation->items[position];
            uint32_t edge = incidence_edge(incidence);
            if (edge >= edge_count) { status = PASSAGE_INVALID; goto working_cleanup; }
            for (uint32_t m = 0; m < edges[edge].member_count; ++m) {
                uint32_t wire = edges[edge].members[m];
                if (wire >= wire_count) { status = PASSAGE_INVALID; goto working_cleanup; }
                if (pair_a[wire] == UINT32_MAX) {
                    touched_wires[touched_count++] = wire;
                    pair_a[wire] = position;
                    pair_first[wire] = 0;
                    pair_second[wire] = 0;
                } else if (pair_first[wire] == 0 && pair_second[wire] == 0) {
                    pair_first[wire] = rotation->items[pair_a[wire]];
                    pair_second[wire] = incidence;
                } else {
                    /* A wire may visit a passage exactly twice in the ordered-bundle input. */
                    status = PASSAGE_INVALID; goto working_cleanup;
                }
            }
        }
        /* Preserve the global scan's pair creation order and ascending memberships. */
        qsort(touched_wires, touched_count, sizeof(*touched_wires), compare_uint32);
        uint32_t pair_count = 0, pair_capacity = 0;
        wire_pair *pairs = NULL;
        for (uint32_t touched = 0; touched < touched_count; ++touched) {
            uint32_t wire = touched_wires[touched];
            if (pair_first[wire] == 0 && pair_second[wire] == 0) {
                pair_first[wire] = rotation->items[pair_a[wire]];
                status = PASSAGE_INVALID; goto pair_cleanup;
            }
            uint32_t pair = UINT32_MAX;
            for (uint32_t i = 0; i < pair_count; ++i)
                if (pairs[i].a == pair_first[wire] && pairs[i].b == pair_second[wire]) { pair = i; break; }
            if (pair == UINT32_MAX) {
                if (pair_count == pair_capacity) {
                    uint32_t next = pair_capacity ? pair_capacity * 2 : 8;
                    if (next < pair_count + 1 || next > UINT32_MAX / sizeof(*pairs)) {
                        status = PASSAGE_RANGE; goto pair_cleanup;
                    }
                    wire_pair *grown = realloc(pairs, (size_t)next * sizeof(*grown));
                    if (!grown) { status = PASSAGE_NO_MEMORY; goto pair_cleanup; }
                    pairs = grown; pair_capacity = next;
                }
                pair = pair_count++;
                pairs[pair] = (wire_pair){.a = pair_first[wire], .b = pair_second[wire]};
            }
            status = append_pair_member(&pairs[pair], wire);
            if (status != PASSAGE_OK) goto pair_cleanup;
            pair_a[wire] = UINT32_MAX;
        }
        replacement_vector *replacements = calloc(rotation->count, sizeof(*replacements));
        if (!replacements) { status = PASSAGE_NO_MEMORY; goto pair_cleanup; }
        uint32_t rotation_count = rotation->count;
        for (uint32_t pair = 0; pair < pair_count; ++pair) {
            int64_t a = pairs[pair].a, b = pairs[pair].b;
            uint32_t a_edge = incidence_edge(a), b_edge = incidence_edge(b);
            if (a_edge >= edge_count || b_edge >= edge_count || edge_count == UINT32_MAX) {
                status = PASSAGE_RANGE; goto replacement_cleanup;
            }
            uint32_t u = a > 0 ? edges[a_edge].to : edges[a_edge].from;
            uint32_t w = b > 0 ? edges[b_edge].to : edges[b_edge].from;
            status = reserve_working_edges(&edges, &edge_capacity, edge_count + 1);
            if (status != PASSAGE_OK) goto replacement_cleanup;
            uint32_t new_edge = edge_count++;
            edges[new_edge] = (working_edge){
                .from = u, .to = w, .members = pairs[pair].members,
                .member_count = pairs[pair].member_count, .active = 1
            };
            pairs[pair].members = NULL;
            uint32_t a_position = find_signed(rotation, a), b_position = find_signed(rotation, b);
            if (a_position == UINT32_MAX || b_position == UINT32_MAX) { status = PASSAGE_INVALID; goto replacement_cleanup; }
            status = append_replacement(&replacements[a_position], b_position, positive_incidence(new_edge));
            if (status != PASSAGE_OK) goto replacement_cleanup;
            status = append_replacement(&replacements[b_position], a_position, -positive_incidence(new_edge));
            if (status != PASSAGE_OK) goto replacement_cleanup;
        }
        /* Simple producer paths have no edge back to this region. Neighbor
         * rewrites therefore leave these rotation positions unchanged. */
        for (uint32_t position = 0; position < rotation->count; ++position) {
            replacement_vector *vector = &replacements[position];
            int64_t a = rotation->items[position];
            for (uint32_t i = 1; i < vector->count; ++i) {
                replacement value = vector->items[i];
                uint32_t value_position = value.other_position;
                uint32_t value_distance = value_position >= position ?
                    value_position - position : rotation->count - position + value_position;
                uint32_t j = i;
                while (j) {
                    uint32_t previous_position = vector->items[j - 1].other_position;
                    uint32_t previous_distance = previous_position >= position ?
                        previous_position - position : rotation->count - position + previous_position;
                    if (previous_distance <= value_distance) break;
                    vector->items[j] = vector->items[j - 1]; --j;
                }
                vector->items[j] = value;
            }
            int64_t *children = vector->count ? malloc((size_t)vector->count * sizeof(*children)) : NULL;
            if (vector->count && !children) { status = PASSAGE_NO_MEMORY; goto replacement_cleanup; }
            for (uint32_t i = 0; i < vector->count; ++i) children[i] = vector->items[i].child;
            uint32_t edge = incidence_edge(a);
            uint32_t far = a > 0 ? edges[edge].to : edges[edge].from;
            status = replace_signed(&around[far], -a, children, vector->count);
            if (status == PASSAGE_OK) status = append_record(&records, &record_count, &record_capacity,
                                                               -a, vector);
            free(children);
            if (status != PASSAGE_OK) goto replacement_cleanup;
        }
        for (uint32_t position = 0; position < rotation_count; ++position)
            edges[incidence_edge(rotation->items[position])].active = 0;
        rotation->count = 0;
replacement_cleanup:
        /* The vectors are local to this elimination and are always freed here. */
        for (uint32_t i = 0; i < rotation_count; ++i) free_replacement_vector(&replacements[i]);
        free(replacements);
pair_cleanup:
        for (uint32_t i = 0; i < pair_count; ++i) free(pairs[i].members);
        free(pairs);
        if (status != PASSAGE_OK) goto working_cleanup;
    }
    status = reconstruct_orders(edges, edge_count, records, record_count);
    if (status != PASSAGE_OK) goto working_cleanup;
    passage_wire_order result = {.interface_count = interface_count};
    result.offsets = calloc((size_t)interface_count + 1, sizeof(*result.offsets));
    if (!result.offsets) { status = PASSAGE_NO_MEMORY; goto working_cleanup; }
    uint64_t incidence_count64 = 0;
    for (uint32_t i = 0; i < interface_count; ++i) {
        if (edges[i].member_count != edges[i].order_count ||
            (uint64_t)edges[i].order_count + incidence_count64 > UINT32_MAX) {
            free_passage_wire_order(&result); status = PASSAGE_INVALID; goto working_cleanup;
        }
        incidence_count64 += edges[i].order_count;
        result.offsets[i + 1] = (uint32_t)incidence_count64;
    }
    result.incidence_count = (uint32_t)incidence_count64;
    result.wires = result.incidence_count ? malloc((size_t)result.incidence_count * sizeof(*result.wires)) : NULL;
    if (result.incidence_count && !result.wires) {
        free_passage_wire_order(&result); status = PASSAGE_NO_MEMORY; goto working_cleanup;
    }
    for (uint32_t i = 0; i < interface_count; ++i)
        if (edges[i].order_count) memcpy(&result.wires[result.offsets[i]], edges[i].order,
                                         (size_t)edges[i].order_count * sizeof(*result.wires));
    *out = result;
    status = PASSAGE_OK;
working_cleanup:
    free(pair_a); free(touched_wires); free(pair_first); free(pair_second);
    for (uint32_t i = 0; i < graph->region_count; ++i) free_signed_vector(&around[i]);
    free(around);
    free_records(records, record_count);
edge_cleanup:
    free_working_edges(edges, edge_count);
cleanup:
    if (interface_members) {
        for (uint32_t i = 0; i < interface_count; ++i) free(interface_members[i]);
    }
    free(interface_members); free(interface_member_counts); free(interface_member_capacities);
    free(seen_interfaces);
    return status;
}
