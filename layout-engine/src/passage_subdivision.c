#include "../headers/passage_shape.h"
#include <stdlib.h>
#include <string.h>

/* Each local chord opens once and closes through its active successors.
 * Work is proportional to attachments plus actual crossings, before faces. */
typedef struct { uint32_t *v, n, cap; } indices;
typedef struct { void *v; uint32_t n, cap; size_t size; } records;
static int reserve(void **p, uint32_t *capacity, uint32_t need, size_t size){
    if (need <= *capacity) return 1;
    uint64_t n = *capacity ? (uint64_t)*capacity * 2 : 16;
    if (n < need) n = need;
    if (n > UINT32_MAX) n = UINT32_MAX;
    if (n > SIZE_MAX / size) return 0;
    void *q = realloc(*p, (size_t)n * size);
    if (!q) return 0;
    *p = q; *capacity = (uint32_t)n; return 1;
}
static int push(indices *a, uint32_t v){
    if (a->n == UINT32_MAX || !reserve((void **)&a->v, &a->cap, a->n + 1, sizeof *a->v)) return 0;
    a->v[a->n++] = v; return 1;
}
static int append(records *a, const void *v){
    if (a->n == UINT32_MAX || !reserve(&a->v, &a->cap, a->n + 1, a->size)) return 0;
    memcpy((char *)a->v + (size_t)a->n++ * a->size, v, a->size); return 1;
}
static void free_disk(passage_disk *d){
    free(d->vertices); free(d->edges); free(d->strands);
    free(d->rotation_offsets); free(d->rotation_darts);
    free(d->face_offsets); free(d->face_darts); free(d->dart_face);
    *d = (passage_disk){0};
}
void free_passage_subdivision(passage_subdivision *s){
    for (uint32_t i = 0; i < s->disk_count; ++i) free_disk(s->disks + i);
    free(s->disks); *s = (passage_subdivision){0};
}
typedef struct { uint32_t d[4], n; } rotation;
typedef struct { uint32_t vertex, a, b; } crossing;

static passage_status build_disk(const passage_graph *g, const passage_wire_order *order,
                                uint32_t region, uint32_t *wire_index,
                                passage_disk *out, uint64_t *crossing_count){
    passage_disk d = {0};
    records vertices = {.size = sizeof(passage_vertex)};
    records edges = {.size = sizeof(passage_edge)}, crosses = {.size = sizeof(crossing)};
    indices wires = {0}, face_offsets = {0}, face_darts = {0};
    indices *paths = NULL;
    uint32_t *previous = NULL, *following = NULL, *next = NULL;
    rotation *rot = NULL;
    passage_status status = PASSAGE_NO_MEMORY;
    uint32_t nnode = g->source.order->node_count;
    int terminal = region < nnode;
    /* The cyclic boundary word is assembled from the shared interface order. */
    for (unsigned side = 0; side < 4; ++side) {
        passage_vertex v = {PASSAGE_CORNER, (passage_side)side, PASSAGE_NONE};
        if (!append(&vertices, &v)) goto done;
        for (uint32_t j = g->region_offsets[region]; j < g->region_offsets[region+1]; ++j) {
            uint32_t dart = g->region_darts[j], e = dart / 2, reverse = dart & 1;
            if (g->interfaces[e].side[reverse] != side) continue;
            uint32_t begin = order->offsets[e], end = order->offsets[e+1];
            for (uint32_t k = begin; k < end; ++k) {
                uint32_t slot = reverse ? end - 1 - (k - begin) : k;
                v = (passage_vertex){PASSAGE_ATTACHMENT, (passage_side)side, slot};
                if (!append(&vertices, &v)) goto done;
            }
        }
    }
    d.boundary_count = vertices.n;
    if (!terminal) {
        paths = calloc(d.boundary_count, sizeof *paths);
        previous = malloc((size_t)d.boundary_count * sizeof *previous);
        following = malloc((size_t)d.boundary_count * sizeof *following);
        if (!paths || !previous || !following) goto done;
        uint32_t tail = PASSAGE_NONE;
        for (uint32_t v = 0; v < d.boundary_count; ++v) {
            passage_vertex *vertex = (passage_vertex *)vertices.v + v;
            if (vertex->kind != PASSAGE_ATTACHMENT) continue;
            uint32_t wire = order->wires[vertex->slot], s = wire_index[wire];
            if (s == PASSAGE_NONE) {
                s = wires.n; wire_index[wire] = s;
                if (!push(&wires, wire) || !push(paths + s, v)) goto done;
                previous[s] = tail; following[s] = PASSAGE_NONE;
                if (tail != PASSAGE_NONE) following[tail] = s;
                tail = s;
            } else {
                for (uint32_t t = following[s]; t != PASSAGE_NONE; t = following[t]) {
                    crossing cross = {vertices.n, s, t};
                    passage_vertex cv = {PASSAGE_CROSSING, PASSAGE_BOTTOM, PASSAGE_NONE};
                    if (!append(&vertices, &cv) || !append(&crosses, &cross)
                        || !push(paths+s, cross.vertex) || !push(paths+t, cross.vertex)) goto done;
                }
                if (!push(paths+s, v)) goto done;
                if (previous[s] != PASSAGE_NONE) following[previous[s]] = following[s];
                if (following[s] != PASSAGE_NONE) previous[following[s]] = previous[s];
                else tail = previous[s];
            }
        }
    }
    d.vertex_count = vertices.n;
    rot = calloc(d.vertex_count, sizeof *rot);
    d.strands = wires.n ? calloc(wires.n, sizeof *d.strands) : NULL;
    if (!rot || (wires.n && !d.strands)) goto done;
    d.strand_count = wires.n;
    for (uint32_t v = 0; v < d.boundary_count; ++v) {
        passage_edge edge = {v, (v+1) % d.boundary_count, PASSAGE_NONE};
        if (!append(&edges, &edge)) goto done;
        rot[v].d[0] = 2*v;
        rot[v].d[1] = 2*((v+d.boundary_count-1) % d.boundary_count)+1;
        rot[v].n = 2;
    }
    for (uint32_t s = 0; s < wires.n; ++s) {
        d.strands[s] = (passage_strand){wires.v[s], edges.n, 0};
        for (uint32_t k = 1; k < paths[s].n; ++k) {
            uint32_t a = paths[s].v[k-1], b = paths[s].v[k];
            if (edges.n >= UINT32_MAX/2) { status = PASSAGE_RANGE; goto done; }
            uint32_t dart = 2*edges.n;
            passage_edge edge = {a, b, wires.v[s]};
            if (!append(&edges, &edge)) goto done;
            /* At attachments insert the strand between the two boundary darts.
             * At crossings temporarily keep incoming/outgoing incidences; the
             * crossing's two strand IDs below determine their CCW rotation. */
            if (a < d.boundary_count) { rot[a].d[2] = rot[a].d[1]; rot[a].d[1] = dart; rot[a].n = 3; }
            else rot[a].d[rot[a].n++] = dart;
            if (b < d.boundary_count) { rot[b].d[2] = rot[b].d[1]; rot[b].d[1] = dart+1; rot[b].n = 3; }
            else rot[b].d[rot[b].n++] = dart+1;
        }
        d.strands[s].edge_end = edges.n;
    }
    for (uint32_t i = 0; i < crosses.n; ++i) {
        crossing c = ((crossing *)crosses.v)[i];
        rotation old = rot[c.vertex];
        uint32_t wa = wires.v[c.a];
        for (uint32_t j = 0; j < old.n; ++j) {
            uint32_t dart = old.d[j];
            int a = ((passage_edge *)edges.v)[dart/2].wire == wa;
            uint32_t at = (dart & 1) ? (a ? 0U : 1U) : (a ? 2U : 3U);
            rot[c.vertex].d[at] = dart;
        }
    }
    d.edge_count = edges.n;
    if (d.edge_count > UINT32_MAX/2) { status = PASSAGE_RANGE; goto done; }
    uint32_t nd = d.edge_count*2;
    d.rotation_offsets = calloc((size_t)d.vertex_count+1, sizeof *d.rotation_offsets);
    d.rotation_darts = malloc((size_t)nd * sizeof *d.rotation_darts);
    d.dart_face = malloc((size_t)nd * sizeof *d.dart_face);
    next = malloc((size_t)nd * sizeof *next);
    if (!d.rotation_offsets || !d.rotation_darts || !d.dart_face || !next) goto done;
    uint32_t cursor = 0;
    for (uint32_t v = 0; v < d.vertex_count; ++v) {
        d.rotation_offsets[v] = cursor;
        for (uint32_t j = 0; j < rot[v].n; ++j) {
            uint32_t dart = rot[v].d[j];
            d.rotation_darts[cursor++] = dart;
            next[dart^1] = rot[v].d[(j+rot[v].n-1)%rot[v].n];
        }
    }
    d.rotation_offsets[d.vertex_count] = cursor;
    for (uint32_t i = 0; i < nd; ++i) d.dart_face[i] = PASSAGE_NONE;
    for (uint32_t start = 0; start < nd; ++start) {
        if (d.dart_face[start] != PASSAGE_NONE) continue;
        if (!push(&face_offsets, face_darts.n)) goto done;
        uint32_t dart = start;
        do {
            d.dart_face[dart] = d.face_count;
            if (!push(&face_darts, dart)) goto done;
            dart = next[dart];
        } while (dart != start);
        ++d.face_count;
    }
    if (!push(&face_offsets, face_darts.n)) goto done;
    d.outer_face = d.dart_face[1];
    d.vertices = vertices.v; vertices.v = NULL;
    d.edges = edges.v; edges.v = NULL;
    d.face_offsets = face_offsets.v; face_offsets.v = NULL;
    d.face_darts = face_darts.v; face_darts.v = NULL;
    *crossing_count += crosses.n;
    *out = d; d = (passage_disk){0}; status = PASSAGE_OK;
done:
    for (uint32_t s = 0; s < wires.n; ++s) { wire_index[wires.v[s]] = PASSAGE_NONE; free(paths[s].v); }
    free(paths); free(previous); free(following); free(next); free(rot);
    free(vertices.v); free(edges.v); free(crosses.v); free(wires.v);
    free(face_offsets.v); free(face_darts.v); free_disk(&d);
    return status;
}

passage_status subdivide_passage_wires(const passage_graph *g,
    const passage_wire_order *order, passage_subdivision *out){
    passage_subdivision s = {.disk_count = g->region_count};
    uint32_t nw = g->source.graph.edge_count;
    uint32_t *wire_index = nw ? malloc((size_t)nw * sizeof *wire_index) : NULL;
    s.disks = s.disk_count ? calloc(s.disk_count, sizeof *s.disks) : NULL;
    if ((nw && !wire_index) || (s.disk_count && !s.disks)) {
        free(wire_index); free(s.disks); return PASSAGE_NO_MEMORY;
    }
    for (uint32_t i = 0; i < nw; ++i) wire_index[i] = PASSAGE_NONE;
    passage_status status = PASSAGE_OK;
    for (uint32_t r = 0; r < s.disk_count; ++r) {
        status = build_disk(g, order, r, wire_index, s.disks+r, &s.crossing_count);
        if (status != PASSAGE_OK) break;
        s.vertex_count += s.disks[r].vertex_count; s.edge_count += s.disks[r].edge_count;
        s.face_count += s.disks[r].face_count;
    }
    free(wire_index);
    if (status != PASSAGE_OK) { free_passage_subdivision(&s); return status; }
    *out = s; return PASSAGE_OK;
}
