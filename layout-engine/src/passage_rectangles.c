#include "../headers/passage_shape.h"
#include <stdlib.h>
#include <string.h>

/* Mutable halfedges make an ear cut local: split one edge, splice two face
 * walks, and update one path chain. Only the extracted ear needs relabeling. */
typedef struct {
    uint32_t from, to, next, previous, face, path_next, path, wire;
    unsigned char direction;
} halfedge;
typedef struct { uint32_t first, last; } path;
typedef struct {
    passage_vertex *vertices; uint32_t nv, cv;
    halfedge *darts; uint32_t nd, cd;
    path *paths; uint32_t np, cp;
    uint32_t *faces; uint32_t nf, cf;
} mesh_work;
static int room(void **p, uint32_t *cap, uint32_t need, size_t size){
    if (need <= *cap) return 1;
    uint64_t n = *cap ? (uint64_t)*cap*2 : 16;
    if (n < need) n = need;
    if (n > UINT32_MAX) n = UINT32_MAX;
    if (n > SIZE_MAX/size) return 0;
    void *q = realloc(*p, (size_t)n*size);
    if (!q) return 0;
    *p = q; *cap = (uint32_t)n; return 1;
}
static uint32_t vertex(mesh_work *w, passage_vertex v){
    if (w->nv == UINT32_MAX || !room((void **)&w->vertices, &w->cv, w->nv+1, sizeof v)) return PASSAGE_NONE;
    w->vertices[w->nv] = v; return w->nv++;
}
static uint32_t edge(mesh_work *w, uint32_t a, uint32_t b, unsigned char heading,
                     uint32_t p, uint32_t wire){
    if (w->nd > UINT32_MAX-2 || !room((void **)&w->darts, &w->cd, w->nd+2, sizeof *w->darts)) return PASSAGE_NONE;
    uint32_t d = w->nd;
    w->darts[d] = (halfedge){a,b,PASSAGE_NONE,PASSAGE_NONE,PASSAGE_NONE,PASSAGE_NONE,p,wire,heading};
    w->darts[d+1] = (halfedge){b,a,PASSAGE_NONE,PASSAGE_NONE,PASSAGE_NONE,PASSAGE_NONE,p,wire,(unsigned char)((heading+2)%4)};
    w->nd += 2; return d;
}
static int new_path(mesh_work *w, uint32_t first, uint32_t last){
    if (w->np == UINT32_MAX || !room((void **)&w->paths, &w->cp, w->np+1, sizeof *w->paths)) return 0;
    w->paths[w->np++] = (path){first,last}; return 1;
}
static int new_face(mesh_work *w, uint32_t first){
    if (w->nf == UINT32_MAX || !room((void **)&w->faces, &w->cf, w->nf+1, sizeof *w->faces)) return 0;
    w->faces[w->nf++] = first; return 1;
}
static void link(mesh_work *w, uint32_t a, uint32_t b){ w->darts[a].next = b; w->darts[b].previous = a; }
static unsigned turn(const mesh_work *w, uint32_t d){
    return (unsigned)(w->darts[d].direction+4-w->darts[w->darts[d].previous].direction)%4;
}
static void release(mesh_work *w){ free(w->vertices); free(w->darts); free(w->paths); free(w->faces); }
static void free_mesh(passage_mesh *m){
    free(m->vertices); free(m->segments); free(m->path_offsets); free(m->face_offsets); free(m->face_vertices);
    *m = (passage_mesh){0};
}
void free_passage_rectangles(passage_rectangles *r){
    for (uint32_t i = 0; i < r->disk_count; ++i) free_mesh(r->disks+i);
    free(r->disks); *r = (passage_rectangles){0};
}

static passage_status dissect_disk(const passage_disk *disk, const passage_disk_shape *shape,
                                  passage_mesh *out, uint64_t *cut_count){
    mesh_work w = {0}; passage_mesh m = {0};
    passage_status status = PASSAGE_NO_MEMORY;
    for (uint32_t v = 0; v < disk->vertex_count; ++v)
        if (vertex(&w, disk->vertices[v]) == PASSAGE_NONE) goto done;
    for (uint32_t e = 0; e < disk->edge_count; ++e) {
        passage_edge old = disk->edges[e];
        uint32_t begin = shape->turn_offsets[e];
        uint32_t n = shape->turn_offsets[e+1]-begin;
        if (n > UINT32_MAX-w.nv || n >= UINT32_MAX/2-w.nd/2) { status = PASSAGE_RANGE; goto done; }
        uint32_t from = old.from, first = w.nd, previous = PASSAGE_NONE;
        unsigned char heading = shape->directions[2*e];
        for (uint64_t k = 0; k <= n; ++k) {
            uint32_t to = old.to;
            if (k < n) {
                to = vertex(&w, (passage_vertex){PASSAGE_BEND,PASSAGE_BOTTOM,PASSAGE_NONE});
                if (to == PASSAGE_NONE) goto done;
            }
            uint32_t d = edge(&w, from, to, heading, e, old.wire);
            if (d == PASSAGE_NONE) goto done;
            w.darts[d].face = disk->dart_face[2*e]; w.darts[d+1].face = disk->dart_face[2*e+1];
            if (previous != PASSAGE_NONE) w.darts[previous].path_next = d;
            previous = d; from = to;
            if (k < n) heading = (unsigned char)((heading+(shape->turns[begin+k] < 0 ? 3 : 1))%4);
        }
        if (!new_path(&w, first, previous)) goto done;
    }
    /* Each initial expanded edge occupies a consecutive run of halfedges. */
    for (uint32_t f = 0; f < disk->face_count; ++f) {
        uint32_t first = PASSAGE_NONE, previous = PASSAGE_NONE;
        for (uint32_t j = disk->face_offsets[f]; j < disk->face_offsets[f+1]; ++j) {
            uint32_t od = disk->face_darts[j]; path p = w.paths[od/2];
            uint32_t a = (od&1) ? p.last+1 : p.first, b = (od&1) ? p.first+1 : p.last;
            uint32_t d = a;
            for (;;) {
                if (first == PASSAGE_NONE) first = d;
                if (previous != PASSAGE_NONE) link(&w, previous, d);
                previous = d;
                if (d == b) break;
                d = (od&1) ? d-2 : d+2;
            }
        }
        link(&w, previous, first);
        if (!new_face(&w, first)) goto done;
    }
    for (uint32_t f = 0; f < w.nf; ) {
        if (f == disk->outer_face) { ++f; continue; }
        /* Find the first cyclic 3,1,1 corner sequence, ignoring collinear
         * incidences. Retain the same boundary-start convention as the toy. */
        uint32_t start = w.faces[f], d = start, corners = 0, reflex = 0;
        uint32_t ear = PASSAGE_NONE, second = PASSAGE_NONE;
        do {
            unsigned t = turn(&w,d);
            if (t) ++corners;
            if (t == 3) {
                ++reflex;
                uint32_t a = w.darts[d].next;
                while (!turn(&w,a)) a = w.darts[a].next;
                uint32_t b = w.darts[a].next;
                while (!turn(&w,b)) b = w.darts[b].next;
                if (ear == PASSAGE_NONE && turn(&w,a) == 1 && turn(&w,b) == 1) { ear = d; second = b; }
            }
            if (t == 2) { status = PASSAGE_INVALID; goto done; }
            d = w.darts[d].next;
        } while (d != start);
        if (corners == 4 && reflex == 0) { ++f; continue; }
        if (ear == PASSAGE_NONE) { status = PASSAGE_INFEASIBLE; goto done; }
        uint32_t r = w.darts[ear].from, before_r = w.darts[ear].previous;
        unsigned char heading = w.darts[before_r].direction;
        uint32_t t = vertex(&w, (passage_vertex){PASSAGE_CUT,PASSAGE_BOTTOM,PASSAGE_NONE});
        if (t == PASSAGE_NONE) goto done;
        /* Split the original forward segment; repair both incident face walks
         * and its ordered path. The cut may meet either orientation. */
        uint32_t old = second & ~1U;
        halfedge forward = w.darts[old], reverse = w.darts[old+1];
        uint32_t extra = edge(&w, t, forward.to, forward.direction, forward.path, forward.wire);
        if (extra == PASSAGE_NONE) goto done;
        w.darts[old].to = t; w.darts[old+1].from = t;
        w.darts[extra].face = forward.face; w.darts[extra+1].face = reverse.face;
        w.darts[extra].path_next = forward.path_next; w.darts[old].path_next = extra;
        if (w.paths[forward.path].last == old) w.paths[forward.path].last = extra;
        link(&w, old, extra); link(&w, extra, forward.next);
        link(&w, reverse.previous, extra+1); link(&w, extra+1, old+1);
        uint32_t before_t = (second&1) ? extra+1 : old;
        uint32_t after_t = (second&1) ? old+1 : extra;
        uint32_t cut = edge(&w, r, t, heading, w.np, PASSAGE_NONE);
        if (cut == PASSAGE_NONE || !new_path(&w, cut, cut)) goto done;
        uint32_t ear_face = w.nf;
        if (!new_face(&w, ear)) goto done;
        w.darts[cut].face = f;
        link(&w, before_r, cut); link(&w, cut, after_t);
        link(&w, before_t, cut+1); link(&w, cut+1, ear);
        w.faces[f] = cut;
        d = ear;
        do { w.darts[d].face = ear_face; d = w.darts[d].next; } while (d != ear);
        ++*cut_count;
    }
    m.vertex_count = w.nv; m.segment_count = w.nd/2; m.path_count = w.np; m.face_count = w.nf-1;
    m.path_offsets = calloc((size_t)m.path_count+1, sizeof *m.path_offsets);
    m.segments = malloc((size_t)m.segment_count*sizeof *m.segments);
    m.face_offsets = calloc((size_t)m.face_count+1, sizeof *m.face_offsets);
    /* Every dart belongs to one face; exterior darts are omitted below. */
    m.face_vertices = malloc((size_t)w.nd*sizeof *m.face_vertices);
    if (!m.path_offsets || !m.segments || !m.face_offsets || !m.face_vertices) goto done;
    uint32_t count = 0;
    for (uint32_t p = 0; p < w.np; ++p) {
        m.path_offsets[p] = count;
        for (uint32_t d = w.paths[p].first; d != PASSAGE_NONE; d = w.darts[d].path_next) {
            halfedge h = w.darts[d];
            m.segments[count++] = (passage_segment){h.from,h.to,h.wire,h.direction};
        }
    }
    m.path_offsets[w.np] = count;
    m.boundary_segment_count = m.path_offsets[disk->boundary_count];
    uint32_t fcount = 0; count = 0;
    for (uint32_t f = 0; f < w.nf; ++f) {
        if (f == disk->outer_face) continue;
        m.face_offsets[fcount++] = count;
        uint32_t d = w.faces[f];
        do { m.face_vertices[count++] = w.darts[d].from; d = w.darts[d].next; } while (d != w.faces[f]);
    }
    m.face_offsets[fcount] = count;
    m.vertices = w.vertices; w.vertices = NULL;
    *out = m; m = (passage_mesh){0}; status = PASSAGE_OK;
done:
    free_mesh(&m); release(&w); return status;
}

passage_status dissect_passage_faces(const passage_subdivision *s,
    const passage_shape *shape, passage_rectangles *out){
    passage_rectangles result = {.disk_count = s->disk_count};
    result.disks = result.disk_count ? calloc(result.disk_count,sizeof *result.disks) : NULL;
    if (result.disk_count && !result.disks) return PASSAGE_NO_MEMORY;
    for (uint32_t r = 0; r < result.disk_count; ++r) {
        passage_status status = dissect_disk(s->disks+r, shape->disks+r, result.disks+r, &result.cuts);
        if (status != PASSAGE_OK) { free_passage_rectangles(&result); return status; }
    }
    *out = result; return PASSAGE_OK;
}
