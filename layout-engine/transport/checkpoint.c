#include "checkpoint.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

enum { CACHE_VERSION = 3 };
static const uint8_t CACHE_MAGIC[8] = {'O','P','C','A','C','H','E','3'};

static void *array(lb_reader *r, uint64_t count, size_t size, size_t wire) {
    if (count > SIZE_MAX) { r->error = 1; return NULL; }
    return lb_read_alloc(r, (size_t)count, size, wire);
}
static uint32_t *ru32s(lb_reader *r, uint64_t count) {
    uint32_t *v = array(r, count, sizeof *v, 4);
    for (uint64_t i = 0; v && i < count; ++i) v[i] = lb_read_u32(r);
    return v;
}
static int64_t *ri64s(lb_reader *r, uint64_t count) {
    int64_t *v = array(r, count, sizeof *v, 8);
    for (uint64_t i = 0; v && i < count; ++i) v[i] = lb_read_i64(r);
    return v;
}
static uint8_t *ru8s(lb_reader *r, uint64_t count) {
    uint8_t *v = array(r, count, 1, 1);
    if (v) lb_read_bytes(r, v, (size_t)count);
    return v;
}
static void wu32s(lb_writer *w, const uint32_t *v, uint64_t count) {
    for (uint64_t i = 0; i < count; ++i) lb_write_u32(w, v[i]);
}
static void wi64s(lb_writer *w, const int64_t *v, uint64_t count) {
    for (uint64_t i = 0; i < count; ++i) lb_write_i64(w, v[i]);
}
static void wu8s(lb_writer *w, const uint8_t *v, uint64_t count) {
    if (count) lb_write_bytes(w, v, (size_t)count);
}
static int offsets(const uint32_t *v, uint32_t count, uint32_t total) {
    if (!v || v[0] || v[count] != total) return 0;
    for (uint32_t i = 0; i < count; ++i) if (v[i] > v[i + 1]) return 0;
    return 1;
}
static int product_fits(uint64_t a, uint64_t b) { return a <= UINT32_MAX / b; }

static void write_order(lb_writer *w, const horizontal_order_result *o) {
    lb_write_u32(w, o->goal_count); lb_write_u32(w, o->stage_count);
    lb_write_u32(w, o->row_count); lb_write_u32(w, o->node_count);
    wu32s(w, o->goals, o->goal_count);
    wu32s(w, o->stage_offsets, (uint64_t)o->goal_count + 1);
    wu32s(w, o->stages, o->stage_count);
    wi64s(w, o->row_levels, o->row_count);
    wu32s(w, o->row_offsets, (uint64_t)o->row_count + 1);
    wu32s(w, o->nodes, o->node_count);
}

static int permutation(const uint32_t *ids, uint32_t count) {
    uint8_t *seen = count ? calloc(count, 1) : NULL;
    if (count && !seen) return 0;
    int ok = 1;
    for (uint32_t i = 0; i < count; ++i)
        if (ids[i] >= count || seen[ids[i]]) { ok = 0; break; }
        else seen[ids[i]] = 1;
    free(seen);
    return ok;
}

static int read_order(lb_reader *r, const layout_request *q,
                      const hierarchical_assignment_result *levels,
                      horizontal_order_result *o) {
    o->goal_count = lb_read_u32(r); o->stage_count = lb_read_u32(r);
    o->row_count = lb_read_u32(r); o->node_count = lb_read_u32(r);
    if (r->error || o->goal_count != q->graph.goalArrLen ||
        o->stage_count != q->graph.stageArrLen || o->node_count != q->graph.nodeArrLen ||
        o->row_count > o->node_count) return 1;
    o->goals = ru32s(r, o->goal_count);
    o->stage_offsets = ru32s(r, (uint64_t)o->goal_count + 1);
    o->stages = ru32s(r, o->stage_count);
    o->row_levels = ri64s(r, o->row_count);
    o->row_offsets = ru32s(r, (uint64_t)o->row_count + 1);
    o->nodes = ru32s(r, o->node_count);
    if (r->error || !offsets(o->stage_offsets, o->goal_count, o->stage_count) ||
        !offsets(o->row_offsets, o->row_count, o->node_count) ||
        !permutation(o->goals, o->goal_count) ||
        !permutation(o->stages, o->stage_count) ||
        !permutation(o->nodes, o->node_count)) return 1;
    for (uint32_t g = 0; g < o->goal_count; ++g)
        for (uint32_t i = o->stage_offsets[g]; i < o->stage_offsets[g+1]; ++i)
            if (q->graph.stageArr[o->stages[i]].parent_goal != g) return 1;
    for (uint32_t row = 0; row < o->row_count; ++row) {
        if (row && o->row_levels[row-1] >= o->row_levels[row]) return 1;
        for (uint32_t i = o->row_offsets[row]; i < o->row_offsets[row+1]; ++i)
            if (levels->node_levels[o->nodes[i]] != o->row_levels[row]) return 1;
    }
    return 0;
}

static void write_disk(lb_writer *w, const passage_disk *d) {
    lb_write_u32(w, d->boundary_count); lb_write_u32(w, d->vertex_count);
    lb_write_u32(w, d->edge_count); lb_write_u32(w, d->strand_count);
    lb_write_u32(w, d->face_count); lb_write_u32(w, d->outer_face);
    for (uint32_t i = 0; i < d->vertex_count; ++i) {
        lb_write_u32(w, d->vertices[i].kind); lb_write_u32(w, d->vertices[i].side);
        lb_write_u32(w, d->vertices[i].slot);
    }
    for (uint32_t i = 0; i < d->edge_count; ++i) {
        lb_write_u32(w, d->edges[i].from); lb_write_u32(w, d->edges[i].to);
        lb_write_u32(w, d->edges[i].wire);
    }
    for (uint32_t i = 0; i < d->strand_count; ++i) {
        lb_write_u32(w, d->strands[i].wire); lb_write_u32(w, d->strands[i].edge_begin);
        lb_write_u32(w, d->strands[i].edge_end);
    }
    wu32s(w, d->rotation_offsets, (uint64_t)d->vertex_count + 1);
    wu32s(w, d->rotation_darts, (uint64_t)d->edge_count * 2);
    wu32s(w, d->face_offsets, (uint64_t)d->face_count + 1);
    wu32s(w, d->face_darts, (uint64_t)d->edge_count * 2);
    wu32s(w, d->dart_face, (uint64_t)d->edge_count * 2);
}

static int read_disk(lb_reader *r, uint32_t wire_count, passage_disk *d) {
    d->boundary_count = lb_read_u32(r); d->vertex_count = lb_read_u32(r);
    d->edge_count = lb_read_u32(r); d->strand_count = lb_read_u32(r);
    d->face_count = lb_read_u32(r); d->outer_face = lb_read_u32(r);
    if (r->error || !product_fits(d->edge_count, 2) ||
        d->boundary_count > d->edge_count || d->boundary_count > d->vertex_count ||
        !d->vertex_count || !d->face_count || d->outer_face >= d->face_count) return 1;
    d->vertices = array(r, d->vertex_count, sizeof *d->vertices, 12);
    for (uint32_t i = 0; d->vertices && i < d->vertex_count; ++i) {
        uint32_t kind = lb_read_u32(r), side = lb_read_u32(r);
        d->vertices[i].slot = lb_read_u32(r);
        if (kind > PASSAGE_CUT || side > PASSAGE_LEFT) return 1;
        d->vertices[i].kind = (passage_vertex_kind)kind;
        d->vertices[i].side = (passage_side)side;
    }
    d->edges = array(r, d->edge_count, sizeof *d->edges, 12);
    for (uint32_t i = 0; d->edges && i < d->edge_count; ++i) {
        d->edges[i].from = lb_read_u32(r); d->edges[i].to = lb_read_u32(r);
        d->edges[i].wire = lb_read_u32(r);
        if (d->edges[i].from >= d->vertex_count || d->edges[i].to >= d->vertex_count ||
            (d->edges[i].wire != PASSAGE_NONE && d->edges[i].wire >= wire_count)) return 1;
    }
    d->strands = array(r, d->strand_count, sizeof *d->strands, 12);
    for (uint32_t i = 0; d->strands && i < d->strand_count; ++i) {
        d->strands[i].wire = lb_read_u32(r); d->strands[i].edge_begin = lb_read_u32(r);
        d->strands[i].edge_end = lb_read_u32(r);
        if (d->strands[i].wire >= wire_count ||
            d->strands[i].edge_begin >= d->strands[i].edge_end ||
            d->strands[i].edge_end > d->edge_count) return 1;
    }
    d->rotation_offsets = ru32s(r, (uint64_t)d->vertex_count + 1);
    d->rotation_darts = ru32s(r, (uint64_t)d->edge_count * 2);
    d->face_offsets = ru32s(r, (uint64_t)d->face_count + 1);
    d->face_darts = ru32s(r, (uint64_t)d->edge_count * 2);
    d->dart_face = ru32s(r, (uint64_t)d->edge_count * 2);
    uint32_t darts = d->edge_count * 2;
    if (r->error || !offsets(d->rotation_offsets, d->vertex_count, darts) ||
        !offsets(d->face_offsets, d->face_count, darts)) return 1;
    for (uint32_t i = 0; i < darts; ++i)
        if (d->rotation_darts[i] >= darts || d->face_darts[i] >= darts ||
            d->dart_face[i] >= d->face_count) return 1;
    return 0;
}

static void write_subdivision(lb_writer *w, const passage_subdivision *s) {
    lb_write_u32(w, s->disk_count); lb_write_u64(w, s->crossing_count);
    lb_write_u64(w, s->vertex_count); lb_write_u64(w, s->edge_count);
    lb_write_u64(w, s->face_count);
    for (uint32_t i = 0; i < s->disk_count; ++i) write_disk(w, &s->disks[i]);
}
static int read_subdivision(lb_reader *r, uint32_t wires, passage_subdivision *s) {
    uint32_t disks = lb_read_u32(r);
    s->crossing_count = lb_read_u64(r); s->vertex_count = lb_read_u64(r);
    s->edge_count = lb_read_u64(r); s->face_count = lb_read_u64(r);
    if (r->error) return 1;
    s->disks = array(r, disks, sizeof *s->disks, 24);
    if (r->error) return 1;
    s->disk_count = disks;
    uint64_t vertices = 0, edges = 0, faces = 0;
    for (uint32_t i = 0; i < disks; ++i) {
        if (read_disk(r, wires, &s->disks[i])) return 1;
        vertices += s->disks[i].vertex_count;
        edges += s->disks[i].edge_count;
        faces += s->disks[i].face_count;
    }
    return vertices != s->vertex_count || edges != s->edge_count || faces != s->face_count;
}

static void write_shape(lb_writer *w, const passage_subdivision *s, const passage_shape *shape) {
    lb_write_u32(w, shape->disk_count); lb_write_u64(w, shape->bends);
    lb_write_u64(w, shape->pivots); lb_write_u32(w, shape->reused_disks);
    for (uint32_t i = 0; i < shape->disk_count; ++i) {
        const passage_disk_shape *d = &shape->disks[i];
        uint32_t edges = s->disks[i].edge_count;
        wu32s(w, d->turn_offsets, (uint64_t)edges + 1);
        for (uint32_t j = 0; j < d->turn_offsets[edges]; ++j)
            lb_write_u8(w, (uint8_t)d->turns[j]);
        wu8s(w, d->directions, (uint64_t)edges * 2);
    }
}
static int read_shape(lb_reader *r, const passage_subdivision *s, passage_shape *shape) {
    uint32_t disks = lb_read_u32(r);
    shape->bends = lb_read_u64(r); shape->pivots = lb_read_u64(r);
    shape->reused_disks = lb_read_u32(r);
    if (r->error || disks != s->disk_count || shape->reused_disks > disks) return 1;
    shape->disks = array(r, disks, sizeof *shape->disks, 4);
    if (r->error) return 1;
    shape->disk_count = disks;
    uint64_t bends = 0;
    for (uint32_t i = 0; i < disks; ++i) {
        passage_disk_shape *d = &shape->disks[i];
        uint32_t edges = s->disks[i].edge_count;
        d->turn_offsets = ru32s(r, (uint64_t)edges + 1);
        if (r->error || !d->turn_offsets || d->turn_offsets[0]) return 1;
        uint32_t turns = d->turn_offsets[edges];
        for (uint32_t j = 0; j < edges; ++j)
            if (d->turn_offsets[j] > d->turn_offsets[j+1]) return 1;
        d->turns = array(r, turns, sizeof *d->turns, 1);
        for (uint32_t j = 0; d->turns && j < turns; ++j) {
            uint8_t turn = lb_read_u8(r);
            if (turn != 1 && turn != UINT8_MAX) return 1;
            d->turns[j] = turn == UINT8_MAX ? -1 : 1;
        }
        d->directions = ru8s(r, (uint64_t)edges * 2);
        if (r->error) return 1;
        for (uint32_t j = 0; j < edges * 2; ++j)
            if (d->directions[j] > 3) return 1;
        bends += turns;
    }
    return bends != shape->bends;
}

static void write_mesh(lb_writer *w, const passage_mesh *m) {
    lb_write_u32(w, m->vertex_count); lb_write_u32(w, m->segment_count);
    lb_write_u32(w, m->path_count); lb_write_u32(w, m->face_count);
    lb_write_u32(w, m->boundary_segment_count);
    for (uint32_t i = 0; i < m->vertex_count; ++i) {
        lb_write_u32(w, m->vertices[i].kind); lb_write_u32(w, m->vertices[i].side);
        lb_write_u32(w, m->vertices[i].slot);
    }
    for (uint32_t i = 0; i < m->segment_count; ++i) {
        lb_write_u32(w, m->segments[i].from); lb_write_u32(w, m->segments[i].to);
        lb_write_u32(w, m->segments[i].wire); lb_write_u8(w, m->segments[i].direction);
    }
    wu32s(w, m->path_offsets, (uint64_t)m->path_count + 1);
    wu32s(w, m->face_offsets, (uint64_t)m->face_count + 1);
    wu32s(w, m->face_vertices, m->face_offsets[m->face_count]);
}
static int read_mesh(lb_reader *r, uint32_t wires, passage_mesh *m) {
    m->vertex_count = lb_read_u32(r); m->segment_count = lb_read_u32(r);
    m->path_count = lb_read_u32(r); m->face_count = lb_read_u32(r);
    m->boundary_segment_count = lb_read_u32(r);
    if (r->error || !m->vertex_count || m->boundary_segment_count > m->segment_count ||
        !product_fits(m->segment_count, 2)) return 1;
    m->vertices = array(r, m->vertex_count, sizeof *m->vertices, 12);
    for (uint32_t i = 0; m->vertices && i < m->vertex_count; ++i) {
        uint32_t kind = lb_read_u32(r), side = lb_read_u32(r);
        m->vertices[i].slot = lb_read_u32(r);
        if (kind > PASSAGE_CUT || side > PASSAGE_LEFT) return 1;
        m->vertices[i].kind = (passage_vertex_kind)kind;
        m->vertices[i].side = (passage_side)side;
    }
    m->segments = array(r, m->segment_count, sizeof *m->segments, 13);
    for (uint32_t i = 0; m->segments && i < m->segment_count; ++i) {
        m->segments[i].from = lb_read_u32(r); m->segments[i].to = lb_read_u32(r);
        m->segments[i].wire = lb_read_u32(r); m->segments[i].direction = lb_read_u8(r);
        if (m->segments[i].from >= m->vertex_count || m->segments[i].to >= m->vertex_count ||
            m->segments[i].direction > 3 ||
            (m->segments[i].wire != PASSAGE_NONE && m->segments[i].wire >= wires)) return 1;
    }
    m->path_offsets = ru32s(r, (uint64_t)m->path_count + 1);
    m->face_offsets = ru32s(r, (uint64_t)m->face_count + 1);
    if (r->error || !offsets(m->path_offsets, m->path_count, m->segment_count) ||
        !m->face_offsets || m->face_offsets[0] ||
        m->face_offsets[m->face_count] > m->segment_count * 2) return 1;
    for (uint32_t i = 0; i < m->face_count; ++i)
        if (m->face_offsets[i] > m->face_offsets[i+1]) return 1;
    m->face_vertices = ru32s(r, m->face_offsets[m->face_count]);
    if (r->error) return 1;
    for (uint32_t i = 0; i < m->face_offsets[m->face_count]; ++i)
        if (m->face_vertices[i] >= m->vertex_count) return 1;
    return 0;
}

static void write_rectangles(lb_writer *w, const passage_rectangles *rect) {
    lb_write_u32(w, rect->disk_count); lb_write_u64(w, rect->cuts);
    for (uint32_t i = 0; i < rect->disk_count; ++i) write_mesh(w, &rect->disks[i]);
}
static int read_rectangles(lb_reader *r, uint32_t wires, uint32_t disks,
                           passage_rectangles *rect) {
    uint32_t count = lb_read_u32(r); rect->cuts = lb_read_u64(r);
    if (r->error || count != disks) return 1;
    rect->disks = array(r, disks, sizeof *rect->disks, 20);
    if (r->error) return 1;
    rect->disk_count = disks;
    for (uint32_t i = 0; i < disks; ++i)
        if (read_mesh(r, wires, &rect->disks[i])) return 1;
    return 0;
}

static void write_metric_map(lb_writer *w, const passage_metric_problem *m) {
    lb_write_u32(w, m->linear.variable_count); lb_write_u32(w, m->object_count);
    lb_write_u32(w, m->point_count); lb_write_u32(w, m->disk_count);
    wu32s(w, m->point_offsets, (uint64_t)m->disk_count + 1);
    wu32s(w, m->point_variables, (uint64_t)m->point_count * 2);
}
static int read_metric_map(lb_reader *r, const passage_rectangles *rect,
                           uint32_t objects, passage_metric_problem *m) {
    m->linear.variable_count = lb_read_u32(r); m->object_count = lb_read_u32(r);
    m->point_count = lb_read_u32(r); m->disk_count = lb_read_u32(r);
    if (r->error || m->object_count != objects || m->disk_count != rect->disk_count ||
        !product_fits(m->point_count, 2)) return 1;
    m->point_offsets = ru32s(r, (uint64_t)m->disk_count + 1);
    m->point_variables = ru32s(r, (uint64_t)m->point_count * 2);
    if (r->error || !offsets(m->point_offsets, m->disk_count, m->point_count)) return 1;
    for (uint32_t i = 0; i < m->disk_count; ++i)
        if (m->point_offsets[i+1] - m->point_offsets[i] != rect->disks[i].vertex_count) return 1;
    for (uint32_t i = 0; i < m->point_count * 2; ++i)
        if (m->point_variables[i] >= m->linear.variable_count) return 1;
    return 0;
}

static void write_keys(lb_writer *w, const passage_metric_identities *id) {
    lb_write_u32(w, id->variable_count); lb_write_u32(w, id->region_count);
    lb_write_u32(w, id->wire_count); lb_write_u32(w, id->external_count);
    for (uint32_t i = 0; i < id->variable_count; ++i) lb_write_bytes(w, id->variables[i].bytes, sizeof(metric_key));
    for (uint32_t i = 0; i < id->region_count; ++i) lb_write_bytes(w, id->regions[i].bytes, sizeof(metric_key));
    for (uint32_t i = 0; i < id->wire_count; ++i) lb_write_bytes(w, id->wires[i].bytes, sizeof(metric_key));
}
static int read_keys(lb_reader *r, uint32_t variables, uint32_t regions, uint32_t wires,
                     passage_metric_identities *id) {
    id->variable_count = lb_read_u32(r); id->region_count = lb_read_u32(r);
    id->wire_count = lb_read_u32(r); id->external_count = lb_read_u32(r);
    if (r->error || id->variable_count != variables || id->region_count != regions ||
        id->wire_count != wires || id->external_count > variables) return 1;
    id->variables = array(r, variables, sizeof *id->variables, sizeof(metric_key));
    for (uint32_t i = 0; id->variables && i < variables; ++i)
        lb_read_bytes(r, id->variables[i].bytes, sizeof(metric_key));
    id->regions = array(r, regions, sizeof *id->regions, sizeof(metric_key));
    for (uint32_t i = 0; id->regions && i < regions; ++i)
        lb_read_bytes(r, id->regions[i].bytes, sizeof(metric_key));
    id->wires = array(r, wires, sizeof *id->wires, sizeof(metric_key));
    for (uint32_t i = 0; id->wires && i < wires; ++i)
        lb_read_bytes(r, id->wires[i].bytes, sizeof(metric_key));
    return r->error;
}

int write_layout_checkpoint(lb_writer *w, uint64_t generation, const layout_pipeline_result *p,
                            const passage_metric_identities *id) {
    if (!w || !p || !id || p->options.retain_vertical_start_order != 1 ||
        p->levels.node_count != p->order.node_count ||
        p->subdivision.disk_count != p->shape.disk_count ||
        p->subdivision.disk_count != p->rectangles.disk_count ||
        p->metric.disk_count != p->rectangles.disk_count ||
        id->variable_count != p->metric.linear.variable_count ||
        id->region_count != p->rectangles.disk_count ||
        id->wire_count != p->rank.edge_count) return 1;
    lb_write_bytes(w, CACHE_MAGIC, 8); lb_write_u32(w, CACHE_VERSION);
    lb_write_u32(w, 0); lb_write_u64(w, generation);
    lb_write_u32(w, p->rank.node_count); lb_write_u32(w, p->rank.edge_count);
    lb_write_u32(w, p->order.stage_count); lb_write_u32(w, p->order.goal_count);
    const hierarchical_assignment_result *l = &p->levels;
    lb_write_u32(w, l->node_count); lb_write_u32(w, l->stage_scc_count);
    lb_write_u32(w, l->goal_scc_count); lb_write_i64(w, l->span);
    lb_write_i64(w, l->goal_origin);
    wi64s(w, l->node_levels, l->node_count);
    wi64s(w, l->node_local_levels, l->node_count);
    wi64s(w, l->node_origins, l->stage_scc_count);
    wi64s(w, l->stage_scc_offsets, l->stage_scc_count);
    wi64s(w, l->stage_origins, l->goal_scc_count);
    wi64s(w, l->goal_scc_offsets, l->goal_scc_count);
    write_order(w, &p->order);
    write_subdivision(w, &p->subdivision); write_shape(w, &p->subdivision, &p->shape);
    write_rectangles(w, &p->rectangles); write_metric_map(w, &p->metric); write_keys(w, id);
    return w->error;
}

int read_layout_checkpoint(lb_reader *r, const layout_request *q,
                           layout_pipeline_result **out,
                           passage_metric_identities *identities) {
    if (!r || !q || !out || *out || !identities || identities->variable_count ||
        identities->region_count || identities->wire_count || identities->external_count ||
        identities->variables || identities->regions || identities->wires ||
        q->options.retain_vertical_start_order != 1)
        return 1;
    uint8_t magic[8]; lb_read_bytes(r, magic, 8);
    uint32_t version = lb_read_u32(r), reserved = lb_read_u32(r);
    uint64_t generation = lb_read_u64(r);
    uint32_t nodes = lb_read_u32(r), edges = lb_read_u32(r);
    uint32_t stages = lb_read_u32(r), goals = lb_read_u32(r);
    if (r->error || memcmp(magic, CACHE_MAGIC, 8) || version != CACHE_VERSION ||
        reserved || generation != q->generation || nodes != q->graph.nodeArrLen ||
        edges != q->graph.edgeArrLen || stages != q->graph.stageArrLen ||
        goals != q->graph.goalArrLen) return 1;
    layout_pipeline_result *p = calloc(1, sizeof *p);
    passage_metric_identities id = {0};
    uint32_t *node_stage = NULL, *stage_goal = NULL;
    if (!p) return 1;
    p->options = q->options;
    node_stage = nodes ? malloc((size_t)nodes * sizeof *node_stage) : NULL;
    stage_goal = stages ? malloc((size_t)stages * sizeof *stage_goal) : NULL;
    if ((nodes && !node_stage) || (stages && !stage_goal)) goto fail;
    for (uint32_t i = 0; i < nodes; ++i) node_stage[i] = q->graph.nodeArr[i].parent_stage;
    for (uint32_t i = 0; i < stages; ++i) stage_goal[i] = q->graph.stageArr[i].parent_goal;
    if (build_rank_relation(&q->graph, &p->rank) ||
        build_layout_hierarchy((directed_graph_view){nodes, edges, p->rank.arcs},
                               stages, node_stage, goals, stage_goal, &p->hierarchy)) goto fail;
    free(node_stage); node_stage = NULL; free(stage_goal); stage_goal = NULL;
    hierarchical_assignment_result *l = &p->levels;
    l->node_count = lb_read_u32(r); l->stage_scc_count = lb_read_u32(r);
    l->goal_scc_count = lb_read_u32(r); l->span = lb_read_i64(r);
    l->goal_origin = lb_read_i64(r);
    if (r->error || l->node_count != nodes ||
        l->stage_scc_count != p->hierarchy.stages_by_scc.part_count ||
        l->goal_scc_count != p->hierarchy.goals_by_scc.part_count || l->span < 0) goto fail;
    l->node_levels = ri64s(r, nodes); l->node_local_levels = ri64s(r, nodes);
    l->node_origins = ri64s(r, l->stage_scc_count);
    l->stage_scc_offsets = ri64s(r, l->stage_scc_count);
    l->stage_origins = ri64s(r, l->goal_scc_count);
    l->goal_scc_offsets = ri64s(r, l->goal_scc_count);
    if (r->error) goto fail;
    for (uint32_t i = 0; i < nodes; ++i)
        if (l->node_levels[i] < 0 || l->node_levels[i] >= l->span ||
            l->node_local_levels[i] < 0) goto fail;
    if ((!nodes && l->span) || (nodes && !l->span)) goto fail;
    if (read_order(r, q, l, &p->order) ||
        read_subdivision(r, edges, &p->subdivision) ||
        read_shape(r, &p->subdivision, &p->shape) ||
        read_rectangles(r, edges, p->subdivision.disk_count, &p->rectangles)) goto fail;
    uint64_t object_count = (uint64_t)nodes + stages + goals + 1;
    if (object_count > UINT32_MAX ||
        read_metric_map(r, &p->rectangles, (uint32_t)object_count, &p->metric) ||
        read_keys(r, p->metric.linear.variable_count, p->rectangles.disk_count,
                  edges, &id) || r->position != r->length) goto fail;
    *out = p; *identities = id;
    return 0;
fail:
    free(node_stage); free(stage_goal);
    free_passage_metric_identities(&id);
    free_layout_pipeline(p);
    return 1;
}
