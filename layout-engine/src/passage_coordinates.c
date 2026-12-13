#include "../headers/passage_coordinates.h"

#include <limits.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

/* This encoder keeps inequalities and explicit offset equalities separate.
 * The simplex substitutes the equalities before optimizing difference bounds.
 * Graph/mesh structure is supplied by the preceding producers;
 * dimensions, tuning parameters and representable arithmetic are checked here. */

typedef struct {
    passage_metric_problem *problem;
    uint64_t next_variable;
    uint64_t constraints;
    uint64_t equalities;
    int writing;
} metric_encoder;

static int add_i64(int64_t a, int64_t b, int64_t *out){
    if ((b > 0 && a > INT64_MAX - b) || (b < 0 && a < INT64_MIN - b)) return 0;
    *out = a + b;
    return 1;
}

static int sub_i64(int64_t a, int64_t b, int64_t *out){
    if (b == INT64_MIN) return 0;
    return add_i64(a, -b, out);
}

static int mul_i64(int64_t a, int64_t b, int64_t *out){
    if (a == 0 || b == 0) { *out = 0; return 1; }
    if (a == -1) { if (b == INT64_MIN) return 0; *out = -b; return 1; }
    if (b == -1) { if (a == INT64_MIN) return 0; *out = -a; return 1; }
    if (a > 0) {
        if (b > 0) { if (a > INT64_MAX / b) return 0; }
        else if (b < INT64_MIN / a) return 0;
    } else {
        if (b > 0) { if (a < INT64_MIN / b) return 0; }
        else if (a < INT64_MAX / b) return 0;
    }
    *out = a * b;
    return 1;
}

static int u64_add(uint64_t a, uint64_t b, uint64_t *out){
    if (a > UINT64_MAX - b) return 0;
    *out = a + b;
    return 1;
}

static int u64_mul(uint64_t a, uint64_t b, uint64_t *out){
    if (a && b > UINT64_MAX / a) return 0;
    *out = a * b;
    return 1;
}

static void free_problem_arrays(passage_metric_problem *problem){
    free_level_problem(&problem->linear);
    free(problem->object_sides);
    free(problem->point_offsets);
    free(problem->point_variables);
    free(problem->segment_constraints);
    free(problem->segment_equalities);
    problem->object_sides = NULL;
    problem->point_offsets = NULL;
    problem->point_variables = NULL;
    problem->segment_constraints = NULL;
    problem->segment_equalities = NULL;
    problem->object_count = problem->point_count = problem->disk_count = 0;
}

void free_passage_metric_problem(passage_metric_problem *problem){
    if (!problem) return;
    free_problem_arrays(problem);
    *problem = (passage_metric_problem){0};
}

void free_passage_geometry(passage_geometry *geometry){
    if (!geometry) return;
    free_network_simplex_result(&geometry->solver);
    free(geometry->objects);
    free(geometry->points);
    *geometry = (passage_geometry){0};
}

passage_metric_parameters default_passage_metric_parameters(void){
    /* Eight integer ticks make one unit: the opening and the port pitch are a
     * quarter unit, 2 ticks. Objective weights are scaled by four to make the
     * wire-length weight one. */
    return (passage_metric_parameters){
        .passage_width = 12, .passage_height = 12, .event_gap = 12,
        .opening = 2, .wire_gap = 2, .wire_wall_gap = 4,
        .outer_width_weight = 4, .outer_height_weight = 4,
        .container_width_weight = 4, .alignment_weight = 4,
        .wire_length_weight = 1, .node_center_weight = 32,
        .wire_straightness_weight = 16,
        .cut_straightness_weight = LAYOUT_DEFAULT_CUT_STRAIGHTNESS_WEIGHT,
        .stage_padding = 0, .stage_header = 0,
        .goal_padding = 0, .goal_header = 0
    };
}

static int valid_side(passage_side side){ return side >= PASSAGE_BOTTOM && side <= PASSAGE_LEFT; }

static int valid_ptr(const void *p, uint64_t count){ return count == 0 || p != NULL; }

static int object_present(const passage_graph *graph, uint32_t object){
    return object != PASSAGE_NONE && object < graph->object_count &&
        graph->objects[object].begin != PASSAGE_NONE;
}

static int checked_size(uint64_t count, size_t item){
    return count <= SIZE_MAX / item;
}

static int add_cost(metric_encoder *encoder, uint32_t variable, int64_t value){
    if (!encoder->writing) return 1;
    if (!encoder->problem || variable >= encoder->problem->linear.variable_count) return 0;
    return add_i64(encoder->problem->linear.cost[variable], value,
                   &encoder->problem->linear.cost[variable]);
}

static int add_constant(metric_encoder *encoder, int64_t value){
    if (!encoder->writing) return 1;
    return add_i64(encoder->problem->linear.constant, value,
                   &encoder->problem->linear.constant);
}

static int emit_minimum(metric_encoder *encoder, uint32_t source,
                        uint32_t target, int64_t minimum){
    if (source == PASSAGE_NONE || target == PASSAGE_NONE ||
        source >= encoder->next_variable || target >= encoder->next_variable)
        return 0;
    if (source == target && minimum <= 0) return 1;
    if (encoder->constraints == UINT32_MAX) return 0;
    if (encoder->writing)
        encoder->problem->linear.constraints[encoder->constraints] =
            (level_constraint){source, target, minimum};
    ++encoder->constraints;
    return 1;
}

/* target = source + offset. */
static int emit_equal(metric_encoder *encoder, uint32_t source,
                      uint32_t target, int64_t offset){
    if (source == PASSAGE_NONE || target == PASSAGE_NONE ||
        source >= encoder->next_variable || target >= encoder->next_variable) return 0;
    if (source == target && offset == 0) return 1;
    if (encoder->equalities == UINT32_MAX) return 0;
    if (encoder->writing)
        encoder->problem->linear.equalities[encoder->equalities] =
            (level_equality){source, target, offset};
    ++encoder->equalities;
    return 1;
}

static int new_variable(metric_encoder *encoder, uint32_t *out){
    if (encoder->next_variable >= UINT32_MAX) return 0;
    *out = (uint32_t)encoder->next_variable++;
    return 1;
}

/* Add weight*abs(a-b+offset).  z is a common upper bound:
 * z >= a+offset, z >= b and the objective is weight*(2 z-a-b-offset). */
static int emit_absolute(metric_encoder *encoder, uint32_t a, uint32_t b,
                         int64_t offset, int64_t weight){
    uint32_t z;
    int64_t twice, negative_weight, constant;
    if (weight < 0 || !new_variable(encoder, &z) ||
        !mul_i64(weight, 2, &twice) || !sub_i64(0, weight, &negative_weight) ||
        !mul_i64(weight, offset, &constant) || !sub_i64(0, constant, &constant) ||
        !emit_minimum(encoder, a, z, offset) || !emit_minimum(encoder, b, z, 0)) return 0;
    return add_cost(encoder, a, negative_weight) &&
        add_cost(encoder, b, negative_weight) && add_cost(encoder, z, twice) &&
        add_constant(encoder, constant);
}

static uint32_t object_side(const passage_metric_problem *problem,
                            uint32_t object, unsigned side){
    if (object == PASSAGE_NONE || object >= problem->object_count || side > 3) return PASSAGE_NONE;
    return problem->object_sides[4U*object + side];
}

static uint32_t event_variable(const passage_graph *graph,
                               const passage_metric_problem *problem,
                               uint32_t event){
    if (event >= graph->event_count) return PASSAGE_NONE;
    return problem->object_sides[4U * problem->object_count + event];
}

/* Region boxes share their side variables with their neighbours.
 * A cell's vertical sides are the opposite faces of its neighbouring object;
 * a NONE neighbour means the enclosing scope wall. */
static int region_variables(const passage_graph *graph,
                            const passage_metric_problem *problem,
                            uint32_t region, uint32_t box[4]){
    uint32_t nodes = graph->source.graph.vertex_count;
    if (region < nodes) {
        if (region >= problem->object_count || !object_present(graph, region)) return 0;
        for (unsigned i = 0; i < 4; ++i) box[i] = object_side(problem, region, i);
        return 1;
    }
    uint32_t cell_id = region - nodes;
    if (cell_id >= graph->cell_count) return 0;
    passage_cell cell = graph->cells[cell_id];
    if (cell.scope >= graph->object_count || !object_present(graph, cell.scope) ||
        cell.begin >= graph->event_count || cell.end >= graph->event_count || cell.begin >= cell.end)
        return 0;
    uint32_t left = cell.left == PASSAGE_NONE ? object_side(problem, cell.scope, 0) : object_side(problem, cell.left, 1);
    uint32_t right = cell.right == PASSAGE_NONE ? object_side(problem, cell.scope, 1) : object_side(problem, cell.right, 0);
    if (left == PASSAGE_NONE || right == PASSAGE_NONE) return 0;
    box[0] = left; box[1] = right;
    box[2] = event_variable(graph, problem, cell.begin);
    box[3] = event_variable(graph, problem, cell.end);
    return box[2] != PASSAGE_NONE && box[3] != PASSAGE_NONE;
}

static uint32_t representative(uint32_t *parent, uint32_t variable){
    uint32_t root = variable;
    while (parent[root] != root) root = parent[root];
    while (parent[variable] != variable) {
        uint32_t next = parent[variable]; parent[variable] = root; variable = next;
    }
    return root;
}

static uint32_t local_variable(uint32_t variable, uint32_t *parent,
                               uint32_t *index, uint32_t *touched, uint32_t *count){
    uint32_t root = representative(parent, variable);
    if (index[root] == PASSAGE_NONE) {
        index[root] = *count;
        touched[(*count)++] = root;
    }
    return index[root];
}

/* A positive signed segment path already supplies one wire_gap of clearance.
 * This proves the requested wall margin only when wire_wall_gap <= wire_gap.
 * For larger margins retain the direct bounds; reachability alone is not a
 * distance proof. The two parameters are independent.
 * Contract only the zero-offset boundary equalities; nonzero node dimensions
 * cannot be used as zero-length links. A self-representative never proves a
 * positive bound, even if a directed cycle appears in an infeasible mesh. */
static passage_status interior_clearance_masks(const passage_graph *graph,
                                               const passage_rectangles *rectangles,
                                               const passage_metric_problem *metric,
                                               uint32_t base_variables,
                                               const passage_metric_parameters *p,
                                               unsigned char *mask){
    if (!rectangles->disk_count) return PASSAGE_OK;
    uint32_t max_vertices = 0, max_segments = 0;
    for (uint32_t r = 0; r < rectangles->disk_count; ++r) {
        const passage_mesh *m = rectangles->disks + r;
        if (m->vertex_count > max_vertices) max_vertices = m->vertex_count;
        if (m->segment_count > max_segments) max_segments = m->segment_count;
        if (m->boundary_segment_count > m->segment_count) return PASSAGE_RANGE;
        uint32_t base = metric->point_offsets[r];
        if (m->vertex_count) memset(mask + base, 0, m->vertex_count);
        for (uint32_t s = 0; s < m->segment_count; ++s) {
            passage_segment seg = m->segments[s];
            if (seg.from >= m->vertex_count || seg.to >= m->vertex_count || seg.direction > 3)
                return PASSAGE_RANGE;
            unsigned char incidence = (s < m->boundary_segment_count ? 2U : 0U) |
                                      (seg.wire != PASSAGE_NONE ? 1U : 0U);
            mask[base + seg.from] |= incidence;
            mask[base + seg.to] |= incidence;
        }
        for (uint32_t v = 0; v < m->vertex_count; ++v)
            mask[base + v] = mask[base + v] == 1U ? 15U : 0U;
    }
    if (p->wire_wall_gap > p->wire_gap) return PASSAGE_OK;
    uint64_t capacity64 = 2U*(uint64_t)max_vertices + 4U;
    if (capacity64 > base_variables) capacity64 = base_variables;
    if (!checked_size(base_variables, sizeof(uint32_t)) ||
        !checked_size(capacity64*2U, sizeof(uint32_t)) ||
        !checked_size(max_segments, sizeof(uint32_t))) return PASSAGE_RANGE;
    size_t capacity = (size_t)capacity64;
    size_t segment_capacity = max_segments ? max_segments : 1U;
    uint32_t *parent = malloc((size_t)base_variables*sizeof *parent);
    uint32_t *index = malloc((size_t)base_variables*sizeof *index);
    uint32_t *touched = malloc(capacity*sizeof *touched);
    uint32_t *out = malloc(2U*capacity*sizeof *out);
    uint32_t *in = malloc(2U*capacity*sizeof *in);
    uint32_t *next_out = malloc(segment_capacity*sizeof *next_out);
    uint32_t *next_in = malloc(segment_capacity*sizeof *next_in);
    uint32_t *from = malloc(segment_capacity*sizeof *from);
    uint32_t *to = malloc(segment_capacity*sizeof *to);
    uint8_t *axis = malloc(segment_capacity);
    uint32_t *seen = malloc(capacity*sizeof *seen);
    uint32_t *stack = malloc(capacity*sizeof *stack);
    int allocated = parent && index && touched && out && in && next_out && next_in &&
        from && to && axis && seen && stack;
    passage_status status = allocated ? PASSAGE_OK : PASSAGE_NO_MEMORY;
    if (!allocated) goto done;
    for (uint32_t v = 0; v < base_variables; ++v) { parent[v] = v; index[v] = PASSAGE_NONE; }

    for (uint32_t r = 0; r < rectangles->disk_count; ++r) {
        const passage_mesh *m = rectangles->disks + r;
        uint32_t base = metric->point_offsets[r];
        for (uint32_t s = 0; s < m->boundary_segment_count; ++s) {
            passage_segment seg = m->segments[s];
            if (seg.wire != PASSAGE_NONE) continue;
            unsigned perpendicular = (seg.direction & 1U) ? 0U : 1U;
            uint32_t a = metric->point_variables[2U*(base+seg.from)+perpendicular];
            uint32_t b = metric->point_variables[2U*(base+seg.to)+perpendicular];
            parent[representative(parent,a)] = representative(parent,b);
        }
    }

    for (uint32_t r = 0; r < rectangles->disk_count; ++r) {
        const passage_mesh *m = rectangles->disks + r;
        uint32_t base = metric->point_offsets[r], box[4], count = 0;
        if (!region_variables(graph,metric,r,box)) { status = PASSAGE_RANGE; goto done; }
        uint32_t wall[4] = {box[0],box[1],box[2],box[3]};
        uint32_t wall_node[4];
        for (unsigned side = 0; side < 4; ++side)
            wall_node[side] = local_variable(wall[side],parent,index,touched,&count);
        for (uint32_t s = 0; s < m->segment_count; ++s) {
            passage_segment seg = m->segments[s];
            unsigned coordinate = seg.direction & 1U;
            uint32_t a = metric->point_variables[2U*(base+seg.from)+coordinate];
            uint32_t b = metric->point_variables[2U*(base+seg.to)+coordinate];
            if (seg.direction >= 2) { uint32_t swap = a; a = b; b = swap; }
            from[s] = local_variable(a,parent,index,touched,&count);
            to[s] = local_variable(b,parent,index,touched,&count);
            axis[s] = (uint8_t)coordinate;
        }
        for (uint32_t n = 0; n < count; ++n) {
            out[2U*(size_t)n] = out[2U*(size_t)n+1U] = PASSAGE_NONE;
            in[2U*(size_t)n] = in[2U*(size_t)n+1U] = PASSAGE_NONE;
            seen[n] = 0;
        }
        for (uint32_t s = 0; s < m->segment_count; ++s) {
            size_t a = 2U*(size_t)from[s]+axis[s], b = 2U*(size_t)to[s]+axis[s];
            next_out[s] = out[a]; out[a] = s;
            next_in[s] = in[b]; in[b] = s;
        }
        for (unsigned side = 0; side < 4; ++side) {
            unsigned coordinate = side < 2 ? 0U : 1U;
            uint32_t start = wall_node[side];
            uint32_t top = 0;
            stack[top++] = start; seen[start] = side+1U;
            while (top) {
                uint32_t node = stack[--top];
                size_t slot = 2U*(size_t)node+coordinate;
                uint32_t edge = (side & 1U) ? in[slot] : out[slot];
                while (edge != PASSAGE_NONE) {
                    uint32_t next = (side & 1U) ? from[edge] : to[edge];
                    if (seen[next] != side+1U) { seen[next] = side+1U; stack[top++] = next; }
                    edge = (side & 1U) ? next_in[edge] : next_out[edge];
                }
            }
            for (uint32_t v = 0; v < m->vertex_count; ++v) {
                if (!(mask[base+v] & (1U<<side))) continue;
                uint32_t variable = metric->point_variables[2U*(base+v)+coordinate];
                uint32_t root = representative(parent,variable);
                if (root != touched[start] && index[root] != PASSAGE_NONE &&
                    seen[index[root]] == side+1U) mask[base+v] &= (unsigned char)~(1U<<side);
            }
        }
        for (uint32_t n = 0; n < count; ++n) index[touched[n]] = PASSAGE_NONE;
    }
done:
    free(parent); free(index); free(touched); free(out); free(in);
    free(next_out); free(next_in); free(from); free(to); free(axis);
    free(seen); free(stack);
    return status;
}

static int object_variables(const passage_graph *graph,
                            const passage_metric_problem *problem,
                            uint32_t object, uint32_t box[4]){
    if (object >= graph->object_count || !object_present(graph, object)) return 0;
    for (unsigned i = 0; i < 4; ++i) {
        box[i] = object_side(problem, object, i);
        if (box[i] == PASSAGE_NONE) return 0;
    }
    return 1;
}

static int interface_interval(const passage_graph *graph,
                              const passage_metric_problem *problem,
                              uint32_t id, uint32_t *low, uint32_t *high,
                              uint32_t *fixed, unsigned *axis){
    if (id >= graph->interface_count) return 0;
    const passage_interface *in = &graph->interfaces[id];
    if (in->object == PASSAGE_NONE) {
        if (in->scope >= graph->object_count || !object_present(graph, in->scope) ||
            in->at >= graph->event_count) return 0;
        *axis = 1; /* y is fixed, x is the port coordinate */
        *fixed = event_variable(graph, problem, in->at);
        if (*fixed == PASSAGE_NONE) return 0;
        *low = in->left == PASSAGE_NONE ? object_side(problem, in->scope, 0) : object_side(problem, in->left, 1);
        *high = in->right == PASSAGE_NONE ? object_side(problem, in->scope, 1) : object_side(problem, in->right, 0);
        return *low != PASSAGE_NONE && *high != PASSAGE_NONE;
    }
    if (in->object >= graph->object_count || !object_present(graph, in->object) ||
        in->scope >= graph->object_count || !object_present(graph, in->scope) ||
        !valid_side(in->side[0])) return 0;
    if (in->side[0] == PASSAGE_BOTTOM || in->side[0] == PASSAGE_TOP) {
        *axis = 1;
        *fixed = object_side(problem, in->object,
                             in->side[0] == PASSAGE_BOTTOM ? 2U : 3U);
        *low = object_side(problem, in->object, 0);
        *high = object_side(problem, in->object, 1);
        return *fixed != PASSAGE_NONE && *low != PASSAGE_NONE && *high != PASSAGE_NONE;
    }
    *axis = 0;
    *fixed = object_side(problem, in->object,
                         in->side[0] == PASSAGE_LEFT ? 0U : 1U);
    *low = event_variable(graph, problem, in->lo);
    *high = event_variable(graph, problem, in->hi);
    return *fixed != PASSAGE_NONE && *low != PASSAGE_NONE && *high != PASSAGE_NONE;
}

static int add_object_cost(metric_encoder *encoder, uint32_t left,
                           uint32_t right, int64_t weight){
    int64_t negative;
    if (!sub_i64(0, weight, &negative)) return 0;
    return add_cost(encoder, left, negative) && add_cost(encoder, right, weight);
}

static int add_segment_cost(metric_encoder *encoder, uint32_t from_x,
                            uint32_t from_y, uint32_t to_x, uint32_t to_y,
                            unsigned axis, int reverse,
                            int64_t weight){
    int64_t negative;
    if (!sub_i64(0, weight, &negative)) return 0;
    uint32_t from = axis ? from_y : from_x, to = axis ? to_y : to_x;
    if (reverse) { uint32_t swap = from; from = to; to = swap; }
    return add_cost(encoder, from, negative) && add_cost(encoder, to, weight);
}

/* A known chain of count gaps already supplies this minimum. Compare by
 * division so large valid parameter values never overflow a product. */
static int gaps_imply(uint64_t count, int64_t gap, int64_t minimum){
    return count >= (uint64_t)(minimum/gap)+(uint64_t)(minimum%gap != 0);
}

/* Two end margins and the consecutive-port pitch bound an occupied opening. */
static int port_span(uint32_t count, const passage_metric_parameters *p, int64_t *span){
    int64_t margins, gaps;
    if (!count) { *span = 0; return 1; }
    return mul_i64(2, p->wire_wall_gap, &margins) &&
           mul_i64((int64_t)count - 1, p->wire_gap, &gaps) &&
           add_i64(margins, gaps, span);
}

static int encode_metric(const passage_graph *graph,
                         const passage_wire_order *order,
                         const passage_rectangles *rectangles,
                         const coordinate_size *node_sizes,
                         const passage_metric_parameters *p,
                         passage_metric_problem *metric,
                         uint32_t *slot_variables,
                         unsigned char *height_written,
                         const unsigned char *clearance_mask,
                         uint32_t base_variables,
                         metric_encoder *summary){
    metric_encoder e = {.problem = metric, .next_variable = base_variables,
                        .writing = metric->linear.cost != NULL};
    uint32_t nodes = graph->source.graph.vertex_count;
    if (graph->event_count) memset(height_written,0,graph->event_count);
    uint32_t root[4];
    if (!object_variables(graph, metric, graph->root, root)) return 0;

    /* Event classes are ordered exactly as their producer's event IDs. */
    for (uint32_t i = 0; i + 1 < graph->event_count; ++i)
        if (!emit_minimum(&e, event_variable(graph, metric, i),
                          event_variable(graph, metric, i + 1), p->event_gap)) return 0;

    for (uint32_t object = 0; object < graph->object_count; ++object) {
        if (!object_present(graph, object)) continue;
        uint32_t sides[4];
        if (!object_variables(graph, metric, object, sides)) return 0;
        const passage_object *o = &graph->objects[object];
        if (o->kind == PASSAGE_NODE) {
            if (object >= nodes || node_sizes[object].width <= 0 || node_sizes[object].height <= 0 ||
                !emit_equal(&e, sides[0], sides[1], node_sizes[object].width)) return 0;
            /* Nodes on one row share both events and have validated heights. */
            if (!height_written[o->begin] &&
                !emit_equal(&e, sides[2], sides[3], node_sizes[object].height)) return 0;
            height_written[o->begin]=1;
        }
    }

    /* Event separation already supplies a passage's height when strong enough. */
    for (uint32_t cell = 0; cell < graph->cell_count; ++cell) {
        uint32_t box[4];
        if (!region_variables(graph, metric, nodes + cell, box) ||
            !emit_minimum(&e, box[0], box[1], p->passage_width)) return 0;
        passage_cell c=graph->cells[cell];
        if (!gaps_imply((uint64_t)c.end-c.begin,p->event_gap,p->passage_height) &&
            !emit_minimum(&e, box[2], box[3], p->passage_height)) return 0;
    }

    /* Child boxes are enclosed by their scope. Header space
     * is a top inset; with the default zero values this is the reference LP. */
    for (uint32_t object = 0; object < graph->object_count; ++object) {
        if (!object_present(graph, object)) continue;
        const passage_object *scope = &graph->objects[object];
        uint32_t parent[4];
        if (!object_variables(graph, metric, object, parent)) return 0;
        int64_t padding = 0, header = 0, top_gap;
        if (scope->kind == PASSAGE_STAGE) { padding = p->stage_padding; header = p->stage_header; }
        else if (scope->kind == PASSAGE_GOAL) { padding = p->goal_padding; header = p->goal_header; }
        if (!add_i64(padding, header, &top_gap)) return 0;
        for (uint32_t j = scope->child_begin; j < scope->child_end; ++j) {
            uint32_t child = graph->children[j];
            if (!object_present(graph, child)) continue;
            uint32_t box[4];
            if (!object_variables(graph, metric, child, box) ||
                !emit_minimum(&e, parent[0], box[0], padding) ||
                !emit_minimum(&e, box[1], parent[1], padding)) return 0;
            const passage_object *c=graph->objects+child;
            if (!gaps_imply((uint64_t)c->begin-scope->begin,p->event_gap,padding) &&
                !emit_minimum(&e, parent[2], box[2], padding)) return 0;
            if (!gaps_imply((uint64_t)scope->end-c->end,p->event_gap,top_gap) &&
                !emit_minimum(&e, box[3], parent[3], top_gap)) return 0;
        }
    }

    /* Interface intervals are shared by both local disks. */
    for (uint32_t id = 0; id < graph->interface_count; ++id) {
        uint32_t low, high, fixed; unsigned axis;
        if (!interface_interval(graph, metric, id, &low, &high, &fixed, &axis)) return 0;
        uint32_t begin = order->offsets[id], end = order->offsets[id + 1];
        if (end < begin || end > order->incidence_count) return 0;
        const passage_interface *in = graph->interfaces + id;
        passage_side physical_side = in->side[0];
        uint32_t count = end - begin;
        int64_t span;
        if (!port_span(count, p, &span)) return 0;
        /* With ports, the two margins and boundary-piece chains span the opening.
         * An unused interface has no such chain and retains its own bound. */
        if ((!count || span < p->opening) &&
            !emit_minimum(&e, low, high, p->opening)) return 0;
        for (uint32_t k = 0; k < count; ++k) {
            uint32_t slot = physical_side == PASSAGE_TOP || physical_side == PASSAGE_LEFT
                ? end - 1U - k : begin + k;
            uint32_t q = slot_variables[slot];
            if (k == 0 && !emit_minimum(&e, low, q, p->wire_wall_gap)) return 0;
            if (k + 1 == count && !emit_minimum(&e, q, high, p->wire_wall_gap)) return 0;
            /* Slots of one interface are consecutive on both disk boundaries.
             * Each boundary piece below has positive length, even after cuts;
             * their chain already supplies the adjacent-port pitch. */
            if (p->node_center_weight) {
                uint32_t node = PASSAGE_NONE;
                if (in->from < nodes) node = in->from;
                else if (in->to < nodes) node = in->to;
                if (node != PASSAGE_NONE) {
                    unsigned tangent = axis ? 0U : 1U;
                    uint32_t node_left = object_side(metric, node, tangent == 0 ? 0U : 2U);
                    int64_t size = tangent == 0 ? node_sizes[node].width : node_sizes[node].height;
                    int64_t twice_index, term, center_offset;
                    int64_t target_offset;
                    if (!sub_i64((int64_t)2 * (int64_t)k, (int64_t)(count - 1U), &twice_index) ||
                        !mul_i64(twice_index, p->wire_gap, &term) || (term & 1) ||
                        !add_i64(size / 2, term / 2, &center_offset) ||
                        !sub_i64(0, center_offset, &target_offset) ||
                        !emit_absolute(&e, q, node_left, target_offset, p->node_center_weight)) return 0;
                }
            }
        }
        (void)fixed;
    }

    /* The four boundary terms and the sum of Stage/Goal widths. */
    if (!add_object_cost(&e, root[0], root[1], p->outer_width_weight) ||
        !add_object_cost(&e, root[2], root[3], p->outer_height_weight)) return 0;
    for (uint32_t object = 0; object < graph->object_count; ++object) {
        passage_kind kind = graph->objects[object].kind;
        if (!object_present(graph, object) || (kind != PASSAGE_STAGE && kind != PASSAGE_GOAL)) continue;
        uint32_t box[4];
        if (!object_variables(graph, metric, object, box) ||
            !add_object_cost(&e, box[0], box[1], p->container_width_weight)) return 0;
    }
    for (uint32_t i = 0; i < graph->source.graph.edge_count; ++i) {
        directed_edge edge = graph->source.graph.edges[i];
        if (edge.source >= nodes || edge.target >= nodes) return 0;
        uint32_t aw = object_side(metric, edge.source, 0), bw = object_side(metric, edge.target, 0);
        int64_t width_delta;
        if (!sub_i64(node_sizes[edge.source].width, node_sizes[edge.target].width, &width_delta) ||
            (width_delta & 1) || !emit_absolute(&e, aw, bw, width_delta / 2, p->alignment_weight)) return 0;
    }

    /* Keep clearance rows ahead of all segment rows so the per-region segment
     * slices still decode only the signed-progress and soft-axis rows. */
    for (uint32_t region = 0; region < rectangles->disk_count; ++region) {
        uint32_t box[4];
        if (!region_variables(graph,metric,region,box)) return 0;
        uint32_t base = metric->point_offsets[region];
        const passage_mesh *mesh = rectangles->disks + region;
        for (uint32_t v = 0; v < mesh->vertex_count; ++v) {
            unsigned char sides = clearance_mask[base+v];
            uint32_t x = metric->point_variables[2U*(base+v)];
            uint32_t y = metric->point_variables[2U*(base+v)+1U];
            if ((sides & 1U) && !emit_minimum(&e,box[0],x,p->wire_wall_gap)) return 0;
            if ((sides & 2U) && !emit_minimum(&e,x,box[1],p->wire_wall_gap)) return 0;
            if ((sides & 4U) && !emit_minimum(&e,box[2],y,p->wire_wall_gap)) return 0;
            if ((sides & 8U) && !emit_minimum(&e,y,box[3],p->wire_wall_gap)) return 0;
        }
    }

    /* Ports and all inserted cut/bend points are already aliases or fresh
     * integer variables in point_variables. Keep signed progress, but allow
     * wires to slant by penalizing their perpendicular displacement. The
     * real boundary segments retain their chosen axes. Artificial cuts keep
     * signed progress but impose no perpendicular coordinate equality.
     * Their optional alignment cost uses the same absolute-value encoding. */
    for (uint32_t region = 0; region < rectangles->disk_count; ++region) {
        const passage_mesh *mesh = &rectangles->disks[region];
        if (e.writing) {
            metric->segment_constraints[region] = (uint32_t)e.constraints;
            metric->segment_equalities[region] = (uint32_t)e.equalities;
        }
        if (mesh->boundary_segment_count > mesh->segment_count) return 0;
        for (uint32_t s = 0; s < mesh->segment_count; ++s) {
            passage_segment segment = mesh->segments[s];
            if (segment.from >= mesh->vertex_count || segment.to >= mesh->vertex_count || segment.direction > 3) return 0;
            uint32_t from_x = metric->point_variables[2U * (metric->point_offsets[region] + segment.from)];
            uint32_t from_y = metric->point_variables[2U * (metric->point_offsets[region] + segment.from) + 1U];
            uint32_t to_x = metric->point_variables[2U * (metric->point_offsets[region] + segment.to)];
            uint32_t to_y = metric->point_variables[2U * (metric->point_offsets[region] + segment.to) + 1U];
            unsigned axis = segment.direction & 1U;
            int reverse = segment.direction >= 2;
            uint32_t along_from = axis ? from_y : from_x, along_to = axis ? to_y : to_x;
            uint32_t perp_from = axis ? from_x : from_y, perp_to = axis ? to_x : to_y;
            if (segment.wire != PASSAGE_NONE) {
                if (!emit_absolute(&e, perp_from, perp_to, 0, p->wire_straightness_weight)) return 0;
            } else if (s < mesh->boundary_segment_count) {
                if (!emit_equal(&e, perp_from, perp_to, 0)) return 0;
            } else if (p->cut_straightness_weight && perp_from != perp_to) {
                if (!emit_absolute(&e, perp_from, perp_to, 0, p->cut_straightness_weight)) return 0;
            }
            if (!emit_minimum(&e, reverse ? along_to : along_from,
                              reverse ? along_from : along_to, p->wire_gap)) return 0;
            if (segment.wire != PASSAGE_NONE &&
                !add_segment_cost(&e, from_x, from_y, to_x, to_y,
                                  axis, reverse, p->wire_length_weight)) return 0;
        }
    }
    if (e.writing) {
        metric->segment_constraints[rectangles->disk_count] = (uint32_t)e.constraints;
        metric->segment_equalities[rectangles->disk_count] = (uint32_t)e.equalities;
    }
    if (e.next_variable > UINT32_MAX || e.constraints > UINT32_MAX || e.equalities > UINT32_MAX) return 0;
    if (summary) *summary = e;
    return 1;
}

static passage_status validate_inputs(const passage_graph *graph,
                                      const passage_wire_order *order,
                                      const passage_rectangles *rectangles,
                                      const coordinate_size *node_sizes,
                                      const passage_metric_parameters *p){
    uint32_t nodes = graph ? graph->source.graph.vertex_count : 0;
    if (!graph || !order || !rectangles || (nodes && !node_sizes) || !p ||
        !valid_ptr(graph->objects, graph->object_count) ||
        !valid_ptr(graph->events, graph->event_count) ||
        !valid_ptr(graph->cells, graph->cell_count) ||
        !valid_ptr(graph->interfaces, graph->interface_count) ||
        !valid_ptr(order->offsets, (uint64_t)graph->interface_count + 1) ||
        !valid_ptr(order->wires, order->incidence_count) ||
        !valid_ptr(rectangles->disks, rectangles->disk_count)) return PASSAGE_INVALID;
    if (graph->cell_count > UINT32_MAX - nodes ||
        graph->region_count != nodes + graph->cell_count || graph->root >= graph->object_count ||
        graph->objects[graph->root].kind != PASSAGE_ROOT || rectangles->disk_count != graph->region_count ||
        order->offsets[graph->interface_count] != order->incidence_count) return PASSAGE_INVALID;
    if (graph->object_count > UINT32_MAX / 4U || graph->object_count + graph->event_count < graph->event_count) return PASSAGE_RANGE;
    if (p->passage_width <= 0 || p->passage_height <= 0 || p->event_gap <= 0 ||
        p->opening <= 0 || p->wire_gap <= 0 || p->wire_wall_gap <= 0 ||
        p->outer_width_weight < 0 || p->outer_height_weight < 0 || p->container_width_weight < 0 ||
        p->alignment_weight < 0 || p->wire_length_weight < 0 || p->node_center_weight < 0 ||
        p->wire_straightness_weight < 0 || p->cut_straightness_weight < 0 ||
        p->stage_padding < 0 || p->stage_header < 0 || p->goal_padding < 0 || p->goal_header < 0)
        return PASSAGE_INVALID;
    if ((p->wire_gap & 1) != 0) return PASSAGE_INVALID;
    /* One node-close event is shared by a row. Check supplied heights once
     * per event, rather than comparing all pairs of nodes on that row. */
    int64_t *heights = calloc(graph->event_count, sizeof *heights);
    if (graph->event_count && !heights) return PASSAGE_NO_MEMORY;
    for (uint32_t n = 0; n < nodes; ++n) {
        uint32_t event = graph->objects[n].begin;
        if (node_sizes[n].width <= 0 || node_sizes[n].height <= 0 ||
            (node_sizes[n].width & 1) || (node_sizes[n].height & 1) ||
            (heights[event] && heights[event] != node_sizes[n].height)) {
            free(heights); return PASSAGE_INVALID;
        }
        heights[event] = node_sizes[n].height;
    }
    free(heights);
    for (uint32_t i = 0; i < graph->interface_count; ++i) {
        const passage_interface *in = graph->interfaces + i;
        for (unsigned endpoint = 0; endpoint < 2; ++endpoint) {
            uint32_t node = endpoint == 0 ? in->from : in->to;
            if (node >= nodes) continue;
            passage_side side = in->side[endpoint];
            uint32_t count = order->offsets[i+1] - order->offsets[i];
            int64_t tangent = (side == PASSAGE_BOTTOM || side == PASSAGE_TOP)
                ? node_sizes[node].width : node_sizes[node].height;
            int64_t span;
            if (!port_span(count, p, &span) || span > tangent) return PASSAGE_INFEASIBLE;
        }
    }
    return PASSAGE_OK;
}

passage_status build_passage_metric_problem(const passage_graph *graph,
    const passage_wire_order *order, const passage_rectangles *rectangles,
    const coordinate_size *node_sizes, const passage_metric_parameters *parameters,
    passage_metric_problem *out){
    if (!out) return PASSAGE_INVALID;
    passage_metric_parameters defaults = default_passage_metric_parameters();
    const passage_metric_parameters *p = parameters ? parameters : &defaults;
    passage_status valid = validate_inputs(graph, order, rectangles, node_sizes, p);
    if (valid != PASSAGE_OK) return valid;
    passage_metric_problem result = {0};
    result.soft_cut_alignment = p->cut_straightness_weight != 0;
    uint64_t point_count = 0, base = 0, tmp;
    uint32_t *slot = NULL, *slot_interface = NULL;
    unsigned char *clearance_mask = NULL;
    unsigned char *height_written = NULL;
    if (!u64_mul(graph->object_count, 4, &tmp) || !checked_size(tmp, sizeof(uint32_t))) return PASSAGE_RANGE;
    result.object_count = graph->object_count; result.disk_count = rectangles->disk_count;
    uint64_t side_storage;
    if (!u64_add(tmp, graph->event_count, &side_storage) || !checked_size(side_storage, sizeof(uint32_t))) return PASSAGE_RANGE;
    result.object_sides = calloc((size_t)side_storage, sizeof *result.object_sides);
    result.point_offsets = calloc((size_t)rectangles->disk_count + 1U, sizeof *result.point_offsets);
    result.segment_constraints = calloc((size_t)rectangles->disk_count + 1U, sizeof *result.segment_constraints);
    result.segment_equalities = calloc((size_t)rectangles->disk_count + 1U, sizeof *result.segment_equalities);
    if ((tmp && !result.object_sides) || !result.point_offsets ||
        !result.segment_constraints || !result.segment_equalities) goto no_memory;
    for (uint32_t r = 0; r < rectangles->disk_count; ++r) {
        const passage_mesh *m = rectangles->disks + r;
        result.point_offsets[r] = (uint32_t)point_count;
        if (!u64_add(point_count, m->vertex_count, &point_count) || point_count > UINT32_MAX/2) { valid = PASSAGE_RANGE; goto cleanup; }
    }
    result.point_offsets[rectangles->disk_count] = (uint32_t)point_count;
    result.point_count = (uint32_t)point_count;
    if (!u64_mul(point_count, 2, &tmp) || !checked_size(tmp, sizeof(uint32_t))) { valid = PASSAGE_RANGE; goto cleanup; }
    result.point_variables = tmp ? malloc((size_t)tmp * sizeof *result.point_variables) : NULL;
    if (tmp && !result.point_variables) goto no_memory;
    if (!u64_mul(graph->object_count, 2, &base) || !u64_add(base, graph->event_count, &base) ||
        !u64_add(base, order->incidence_count, &base) || base > UINT32_MAX) { valid = PASSAGE_RANGE; goto cleanup; }
    uint32_t next = 0;
    for (uint32_t object = 0; object < graph->object_count; ++object) {
        if (object_present(graph, object)) {
            result.object_sides[4U*object] = next++;
            result.object_sides[4U*object+1] = next++;
            result.object_sides[4U*object+2] = PASSAGE_NONE;
            result.object_sides[4U*object+3] = PASSAGE_NONE;
        } else memset(result.object_sides + 4U*object, 0xff, 4*sizeof(uint32_t));
    }
    for (uint32_t e = 0; e < graph->event_count; ++e) result.object_sides[4U*graph->object_count + e] = next++;
    for (uint32_t object = 0; object < graph->object_count; ++object) {
        if (!object_present(graph, object)) continue;
        result.object_sides[4U*object+2] = event_variable(graph, &result, graph->objects[object].begin);
        result.object_sides[4U*object+3] = event_variable(graph, &result, graph->objects[object].end);
    }
    slot = order->incidence_count ? malloc((size_t)order->incidence_count*sizeof *slot) : NULL;
    slot_interface = order->incidence_count ? malloc((size_t)order->incidence_count*sizeof *slot_interface) : NULL;
    if (order->incidence_count && (!slot || !slot_interface)) goto no_memory;
    for (uint32_t i=0; i<graph->interface_count; ++i)
        for (uint32_t s=order->offsets[i]; s<order->offsets[i+1]; ++s) slot_interface[s]=i;
    for (uint32_t s = 0; s < order->incidence_count; ++s) slot[s] = next++;
    for (uint32_t r = 0; r < rectangles->disk_count; ++r) {
        const passage_mesh *m = rectangles->disks + r;
        for (uint32_t v = 0; v < m->vertex_count; ++v) {
            passage_vertex pv = m->vertices[v]; uint32_t x = PASSAGE_NONE, y = PASSAGE_NONE;
            if (pv.kind == PASSAGE_CORNER) {
                uint32_t box[4]; if (!region_variables(graph, &result, r, box)) { valid = PASSAGE_INVALID; goto cleanup; }
                if (pv.side == PASSAGE_BOTTOM) { x=box[0]; y=box[2]; }
                else if (pv.side == PASSAGE_RIGHT) { x=box[1]; y=box[2]; }
                else if (pv.side == PASSAGE_TOP) { x=box[1]; y=box[3]; }
                else if (pv.side == PASSAGE_LEFT) { x=box[0]; y=box[3]; }
                else { valid = PASSAGE_INVALID; goto cleanup; }
            } else if (pv.kind == PASSAGE_ATTACHMENT) {
                if (pv.slot >= order->incidence_count) { valid = PASSAGE_INVALID; goto cleanup; }
                uint32_t id = slot_interface[pv.slot];
                uint32_t low, high, fixed; unsigned axis;
                if (id==PASSAGE_NONE || !interface_interval(graph,&result,id,&low,&high,&fixed,&axis)) { valid=PASSAGE_INVALID; goto cleanup; }
                const passage_interface *in=graph->interfaces+id; passage_side side = (r==in->from)?in->side[0]:(r==in->to)?in->side[1]:PASSAGE_BOTTOM;
                if ((r!=in->from && r!=in->to) || !valid_side(side)) { valid=PASSAGE_INVALID; goto cleanup; }
                if (axis) { x=slot[pv.slot]; y=fixed; } else { x=fixed; y=slot[pv.slot]; }
            } else {
                if (next > UINT32_MAX-2) { valid=PASSAGE_RANGE; goto cleanup; }
                x=next++; y=next++;
            }
            result.point_variables[2U*(result.point_offsets[r]+v)] = x;
            result.point_variables[2U*(result.point_offsets[r]+v)+1] = y;
        }
    }
    height_written = graph->event_count ? malloc(graph->event_count) : NULL;
    if (graph->event_count && !height_written) goto no_memory;
    uint32_t base_variables = next;
    clearance_mask = calloc(point_count ? (size_t)point_count : 1U, sizeof *clearance_mask);
    if (!clearance_mask) goto no_memory;
    valid=interior_clearance_masks(graph,rectangles,&result,base_variables,p,clearance_mask);
    if (valid!=PASSAGE_OK) goto cleanup;
    result.linear.variable_count = base_variables;
    metric_encoder count = {.problem=&result,.next_variable=base_variables,.writing=0};
    if (!encode_metric(graph,order,rectangles,node_sizes,p,&result,slot,height_written,
                       clearance_mask,base_variables,&count)) { valid=PASSAGE_RANGE; goto cleanup; }
    result.linear.variable_count = (uint32_t)count.next_variable;
    result.linear.constraint_count = (uint32_t)count.constraints;
    result.linear.equality_count = (uint32_t)count.equalities;
    if (!checked_size(result.linear.variable_count,sizeof(int64_t)) ||
        !checked_size(result.linear.constraint_count,sizeof(level_constraint)) ||
        !checked_size(result.linear.equality_count,sizeof(level_equality))) { valid=PASSAGE_RANGE; goto cleanup; }
    result.linear.cost=result.linear.variable_count ? calloc(result.linear.variable_count,sizeof *result.linear.cost) : NULL;
    result.linear.constraints=result.linear.constraint_count?malloc((size_t)result.linear.constraint_count*sizeof *result.linear.constraints):NULL;
    result.linear.equalities=result.linear.equality_count?malloc((size_t)result.linear.equality_count*sizeof *result.linear.equalities):NULL;
    if ((result.linear.variable_count && !result.linear.cost) ||
        (result.linear.constraint_count&&!result.linear.constraints) ||
        (result.linear.equality_count&&!result.linear.equalities)) { goto no_memory; }
    metric_encoder write={.problem=&result,.next_variable=base_variables,.writing=1};
    if (!encode_metric(graph,order,rectangles,node_sizes,p,&result,slot,height_written,
                       clearance_mask,base_variables,&write) ||
        write.next_variable != result.linear.variable_count || write.constraints != result.linear.constraint_count ||
        write.equalities != result.linear.equality_count) { valid=PASSAGE_RANGE; goto cleanup; }
    free(clearance_mask); free(height_written); free(slot_interface); free(slot); *out=result; return PASSAGE_OK;
no_memory: valid=PASSAGE_NO_MEMORY;
cleanup: free(clearance_mask); free(height_written); free(slot_interface); free(slot); free_problem_arrays(&result); return valid;
}

int passage_metric_segment(const passage_metric_problem *problem,
    const passage_rectangles *rectangles, uint32_t row,
    uint32_t *region, uint32_t *segment, uint32_t *part){
    uint32_t lo = 0, hi = problem->disk_count;
    int equality = row >= problem->linear.constraint_count;
    uint32_t direction = equality ? (row-problem->linear.constraint_count)%2 : 0;
    uint32_t id = equality ? (row-problem->linear.constraint_count)/2 : row;
    const uint32_t *offsets = equality ? problem->segment_equalities : problem->segment_constraints;
    if (!hi || id < offsets[0] || id >= offsets[hi]) return 0;
    while (lo < hi) {
        uint32_t mid = lo+(hi-lo)/2;
        if (offsets[mid+1] <= id) lo = mid+1;
        else hi = mid;
    }
    uint32_t relative = id-offsets[lo];
    const passage_mesh *mesh = rectangles->disks+lo;
    for (uint32_t s = 0; s < mesh->segment_count; ++s) {
        passage_segment seg = mesh->segments[s];
        unsigned perpendicular = (seg.direction&1U) ? 0 : 1;
        uint32_t base = problem->point_offsets[lo];
        uint32_t from = problem->point_variables[2*(base+seg.from)+perpendicular];
        uint32_t to = problem->point_variables[2*(base+seg.to)+perpendicular];
        uint32_t count = seg.wire != PASSAGE_NONE ||
            (s >= mesh->boundary_segment_count && problem->soft_cut_alignment && from != to) ? 3 : 1;
        if (equality) {
            count = s < mesh->boundary_segment_count && seg.wire == PASSAGE_NONE && from != to ? 1 : 0;
        }
        if (relative < count) {
            *region = lo; *segment = s;
            *part = equality ? direction : count == 1 ? 2 : relative;
            return 1;
        }
        relative -= count;
    }
    return 0;
}

static passage_status simplex_status(network_simplex_status status){
    if (status == NETWORK_SIMPLEX_OK) return PASSAGE_OK;
    if (status == NETWORK_SIMPLEX_NO_MEMORY) return PASSAGE_NO_MEMORY;
    if (status == NETWORK_SIMPLEX_RANGE) return PASSAGE_RANGE;
    return status == NETWORK_SIMPLEX_INFEASIBLE ? PASSAGE_INFEASIBLE : PASSAGE_INVALID;
}

static int check_simplex_certificate(const level_problem *problem,
                                     const network_simplex_result *solved){
    if (!problem || !solved || solved->variable_count != problem->variable_count ||
        solved->constraint_count != problem->constraint_count ||
        solved->equality_count != problem->equality_count ||
        !valid_ptr(solved->levels, problem->variable_count) ||
        !valid_ptr(solved->dual, problem->constraint_count) ||
        !valid_ptr(solved->equality_dual, problem->equality_count)) return 0;
    int64_t objective = problem->constant;
    int64_t *balance = problem->variable_count
        ? calloc(problem->variable_count, sizeof *balance) : NULL;
    if (problem->variable_count && !balance) return -1;
    for (uint32_t i = 0; i < problem->variable_count; ++i) {
        int64_t term;
        if (!mul_i64(problem->cost[i], solved->levels[i], &term) ||
            !add_i64(objective, term, &objective)) { free(balance); return 0; }
    }
    for (uint32_t i = 0; i < problem->constraint_count; ++i) {
        level_constraint c = problem->constraints[i];
        int64_t difference;
        if (c.source >= problem->variable_count || c.target >= problem->variable_count ||
            solved->dual[i] < 0 || !sub_i64(solved->levels[c.target], solved->levels[c.source], &difference) ||
            difference < c.minimum || (solved->dual[i] && difference != c.minimum)) {
            free(balance); return 0;
        }
        if (!add_i64(balance[c.target], solved->dual[i], &balance[c.target]) ||
            !sub_i64(balance[c.source], solved->dual[i], &balance[c.source])) {
            free(balance); return 0;
        }
    }
    for (uint32_t i = 0; i < problem->equality_count; ++i) {
        level_equality e = problem->equalities[i];
        int64_t difference;
        if (!sub_i64(solved->levels[e.target], solved->levels[e.source], &difference) ||
            difference != e.offset ||
            !add_i64(balance[e.target], solved->equality_dual[i], &balance[e.target]) ||
            !sub_i64(balance[e.source], solved->equality_dual[i], &balance[e.source])) {
            free(balance); return 0;
        }
    }
    for (uint32_t i = 0; i < problem->variable_count; ++i)
        if (balance[i] != problem->cost[i]) { free(balance); return 0; }
    free(balance);
    return objective == solved->objective;
}

passage_status build_passage_geometry(const passage_graph *graph,
    const passage_metric_problem *problem, network_simplex_result *input,
    passage_geometry *out){
    if (!graph || !problem || !input || !out || problem->object_count != graph->object_count ||
        problem->disk_count != graph->region_count) return PASSAGE_INVALID;
    network_simplex_result solved=*input;
    int certificate = check_simplex_certificate(&problem->linear, &solved);
    if (certificate < 0) return PASSAGE_NO_MEMORY;
    if (!certificate) return PASSAGE_INVALID;
    uint32_t root_left=object_side(problem,graph->root,0);
    uint32_t root_bottom=object_side(problem,graph->root,2);
    if(root_left==PASSAGE_NONE||root_bottom==PASSAGE_NONE)return PASSAGE_INVALID;
    passage_geometry result={0}; result.object_count=problem->object_count; result.point_count=problem->point_count;
    result.objects=result.object_count?calloc(result.object_count,sizeof *result.objects):NULL; result.points=result.point_count?malloc((size_t)result.point_count*sizeof *result.points):NULL;
    if((result.object_count&&!result.objects)||(result.point_count&&!result.points)){free_passage_geometry(&result);return PASSAGE_NO_MEMORY;}
    int64_t sx=solved.levels[root_left], sy=solved.levels[root_bottom];
    for(uint32_t o=0;o<problem->object_count;++o){uint32_t *b=problem->object_sides+4U*o;if(b[0]==PASSAGE_NONE)continue;int64_t x,y,w,h;if(!sub_i64(solved.levels[b[0]],sx,&x)||!sub_i64(solved.levels[b[2]],sy,&y)||!sub_i64(solved.levels[b[1]],solved.levels[b[0]],&w)||!sub_i64(solved.levels[b[3]],solved.levels[b[2]],&h)){free_passage_geometry(&result);return PASSAGE_RANGE;}result.objects[o]=(coordinate_rect){{x,y},{w,h}};}
    for(uint32_t i=0;i<problem->point_count;++i){int64_t x,y;if(!sub_i64(solved.levels[problem->point_variables[2U*i]],sx,&x)||!sub_i64(solved.levels[problem->point_variables[2U*i+1]],sy,&y)){free_passage_geometry(&result);return PASSAGE_RANGE;}result.points[i]=(coordinate_point){x,y};}
    result.solver=solved;
    *input=(network_simplex_result){0};
    *out=result; return PASSAGE_OK;
}

passage_status solve_passage_coordinates(const passage_graph *graph,
    const passage_metric_problem *problem, passage_geometry *out){
    if (!graph || !problem || !out || problem->object_count != graph->object_count ||
        problem->disk_count != graph->region_count) return PASSAGE_INVALID;
    network_simplex_result solved={0};
    passage_status status=simplex_status(solve_network_simplex(&problem->linear,&solved));
    if (status==PASSAGE_OK) status=build_passage_geometry(graph,problem,&solved,out);
    free_network_simplex_result(&solved);
    return status;
}
