#include "display.h"
#include <stdlib.h>
#include <string.h>

void free_layout_display(layout_display *d) {
    free(d->objects); free(d->present); free(d->edge_offsets); free(d->points);
    *d = (layout_display){0};
}

__extension__ typedef unsigned __int128 display_product;

static uint64_t distance(int64_t a, int64_t b) {
    /* Cast before subtracting: a full-range coordinate difference can exceed
     * INT64_MAX, but its magnitude always fits uint64_t. */
    return a < b ? (uint64_t)b - (uint64_t)a : (uint64_t)a - (uint64_t)b;
}

/* Remove b only when it lies on the segment a--c. Being collinear alone is
 * insufficient: a reversal must remain a reversal in the displayed path. */
static int straight_through(coordinate_point a, coordinate_point b, coordinate_point c) {
    if (!((a.x <= b.x && b.x <= c.x) || (c.x <= b.x && b.x <= a.x)) ||
        !((a.y <= b.y && b.y <= c.y) || (c.y <= b.y && b.y <= a.y))) return 0;
    /* Each product fits unsigned 128 bits, even for opposite i64 extremes.
     * Compare products directly; their signed determinant need not fit. */
    return (display_product)distance(a.x, b.x) * distance(b.y, c.y) ==
           (display_product)distance(a.y, b.y) * distance(b.x, c.x);
}

static int point(layout_display *d, size_t *capacity, uint32_t begin, coordinate_point p) {
    if (d->point_count > begin) {
        coordinate_point last = d->points[d->point_count - 1];
        if (p.x == last.x && p.y == last.y) return 0;
        if (d->point_count - begin >= 2 &&
            straight_through(d->points[d->point_count - 2], last, p)) {
            d->points[d->point_count - 1] = p;
            return 0;
        }
    }
    if (d->point_count == UINT32_MAX) return 1;
    if (d->point_count == *capacity) {
        size_t next = *capacity ? 2 * *capacity : 256;
        if (next < *capacity || next > SIZE_MAX / sizeof(*d->points)) return 1;
        coordinate_point *grown = realloc(d->points, next * sizeof(*grown));
        if (!grown) return 1;
        *capacity = next; d->points = grown;
    }
    d->points[d->point_count++] = p;
    return 0;
}

int build_layout_display(uint64_t generation, const layout_pipeline_result *r,
                          layout_display *out) {
    const passage_graph *g = &r->passages;
    layout_display d = {.generation = generation, .nodes = r->order.node_count,
        .stages = r->order.stage_count, .goals = r->order.goal_count,
        .edges = r->routes.wire_count};
    size_t capacity = 0;
    d.objects = malloc((size_t)g->object_count * sizeof(*d.objects));
    d.present = malloc(g->object_count);
    d.edge_offsets = calloc((size_t)d.edges + 1, sizeof(*d.edge_offsets));
    if (!d.objects || !d.present || !d.edge_offsets) goto fail;
    memcpy(d.objects, r->geometry.objects, (size_t)g->object_count * sizeof(*d.objects));
    for (uint32_t i = 0; i < g->object_count; ++i)
        d.present[i] = g->objects[i].begin != PASSAGE_NONE;
    for (uint32_t wire = 0; wire < d.edges; ++wire) {
        uint32_t begin = r->routes.offsets[wire], end = r->routes.offsets[wire + 1];
        d.edge_offsets[wire] = d.point_count;
        for (uint32_t step = begin + 1; step < end; ++step) {
            uint32_t incoming = r->routes.darts[step - 1], e = incoming / 2;
            const passage_interface *in = g->interfaces + e;
            uint32_t region = (incoming & 1) ? in->from : in->to;
            if (region < d.nodes) continue;
            const passage_disk *disk = r->subdivision.disks + region;
            const passage_mesh *mesh = r->rectangles.disks + region;
            const passage_strand *strand = NULL;
            for (uint32_t s = 0; s < disk->strand_count; ++s)
                if (disk->strands[s].wire == wire) { strand = disk->strands + s; break; }
            if (!strand) goto fail;
            uint32_t first = disk->edges[strand->edge_begin].from;
            uint32_t slot = disk->vertices[first].slot;
            int forward = slot >= r->wires.offsets[e] && slot < r->wires.offsets[e + 1];
            uint32_t base = r->metric.point_offsets[region];
            for (uint32_t i = 0; i < strand->edge_end - strand->edge_begin; ++i) {
                uint32_t path = forward ? strand->edge_begin + i : strand->edge_end - 1 - i;
                uint32_t a = mesh->path_offsets[path], b = mesh->path_offsets[path + 1];
                for (uint32_t j = 0; j < b - a; ++j) {
                    passage_segment seg = mesh->segments[forward ? a + j : b - 1 - j];
                    if (point(&d, &capacity, d.edge_offsets[wire],
                              r->geometry.points[base + (forward ? seg.from : seg.to)]) ||
                        point(&d, &capacity, d.edge_offsets[wire],
                              r->geometry.points[base + (forward ? seg.to : seg.from)])) goto fail;
                }
            }
        }
        if (d.point_count - d.edge_offsets[wire] < 2) goto fail;
    }
    d.edge_offsets[d.edges] = d.point_count;
    *out = d;
    return 0;
fail:
    free_layout_display(&d);
    return 1;
}

int write_layout_display(lb_writer *w, const layout_display *d) {
    uint64_t objects = (uint64_t)d->nodes + d->stages + d->goals + 1;
    if (!d->generation || objects > UINT32_MAX || !d->objects || !d->present ||
        !d->edge_offsets || (d->point_count && !d->points)) { w->error = 1; return 1; }
    lb_write_bytes(w, "OPLAYT02", 8); lb_write_u32(w, 2); lb_write_u32(w, 0);
    lb_write_u64(w, d->generation);
    lb_write_u32(w, d->nodes); lb_write_u32(w, d->stages); lb_write_u32(w, d->goals);
    lb_write_u32(w, d->edges); lb_write_u32(w, d->point_count); lb_write_u32(w, 0);
    for (size_t i = 0; i < objects; ++i) {
        coordinate_rect b = d->objects[i];
        lb_write_u32(w, d->present[i]);
        lb_write_i64(w, b.position.x); lb_write_i64(w, b.position.y);
        lb_write_i64(w, b.size.width); lb_write_i64(w, b.size.height);
    }
    for (size_t i = 0; i <= d->edges; ++i) lb_write_u32(w, d->edge_offsets[i]);
    for (size_t i = 0; i < d->point_count; ++i) {
        lb_write_i64(w, d->points[i].x); lb_write_i64(w, d->points[i].y);
    }
    return w->error;
}

int read_layout_display(lb_reader *r, layout_display *out) {
    layout_display d = {0};
    char magic[8]; lb_read_bytes(r, magic, 8);
    uint32_t version = lb_read_u32(r), reserved = lb_read_u32(r);
    d.generation = lb_read_u64(r);
    if (r->error || memcmp(magic, "OPLAYT02", 8) || version != 2 || reserved || !d.generation)
        goto fail;
    d.nodes = lb_read_u32(r); d.stages = lb_read_u32(r); d.goals = lb_read_u32(r);
    d.edges = lb_read_u32(r); d.point_count = lb_read_u32(r);
    uint64_t objects = (uint64_t)d.nodes + d.stages + d.goals + 1;
    if (lb_read_u32(r) || objects > UINT32_MAX) goto fail;
    d.objects = lb_read_alloc(r, (size_t)objects, sizeof(*d.objects), 36);
    d.present = lb_read_alloc(r, (size_t)objects, sizeof(*d.present), 36);
    if (r->error) goto fail;
    for (uint32_t i = 0; i < objects; ++i) {
        uint32_t present = lb_read_u32(r);
        coordinate_rect *b = d.objects + i;
        b->position.x = lb_read_i64(r); b->position.y = lb_read_i64(r);
        b->size.width = lb_read_i64(r); b->size.height = lb_read_i64(r);
        if (present > 1 || b->size.width < 0 || b->size.height < 0 ||
            (i < d.nodes && !present) ||
            (!present && (b->position.x || b->position.y || b->size.width || b->size.height)))
            goto fail;
        d.present[i] = (unsigned char)present;
    }
    d.edge_offsets = lb_read_alloc(r, (size_t)d.edges + 1, sizeof(*d.edge_offsets), 4);
    if (r->error) goto fail;
    for (size_t i = 0; i <= d.edges; ++i) {
        d.edge_offsets[i] = lb_read_u32(r);
        if (d.edge_offsets[i] > d.point_count || (!i && d.edge_offsets[i]) ||
            (i && ((uint64_t)d.edge_offsets[i - 1] + 2 > d.edge_offsets[i]))) goto fail;
    }
    if (d.edge_offsets[d.edges] != d.point_count) goto fail;
    d.points = lb_read_alloc(r, d.point_count, sizeof(*d.points), 16);
    if (r->error) goto fail;
    for (uint32_t i = 0; i < d.point_count; ++i) {
        d.points[i].x = lb_read_i64(r); d.points[i].y = lb_read_i64(r);
    }
    if (r->error) goto fail;
    for (uint32_t e = 0; e < d.edges; ++e)
        for (uint32_t i = d.edge_offsets[e] + 1; i < d.edge_offsets[e + 1]; ++i)
            if (d.points[i].x == d.points[i - 1].x && d.points[i].y == d.points[i - 1].y)
                goto fail;
    *out = d;
    return 0;
fail:
    r->error = 1;
    free_layout_display(&d);
    return 1;
}
