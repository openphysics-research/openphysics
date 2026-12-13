#include "../headers/passage_shape.h"
#include "../headers/network_simplex.h"
#include <stdlib.h>
#include <string.h>

void free_passage_shape(passage_shape *s){
    for (uint32_t i = 0; i < s->disk_count; ++i) {
        free(s->disks[i].turn_offsets); free(s->disks[i].turns); free(s->disks[i].directions);
    }
    free(s->disks); *s = (passage_shape){0};
}
static passage_status simplex_status(network_simplex_status s){
    if (s == NETWORK_SIMPLEX_OK) return PASSAGE_OK;
    if (s == NETWORK_SIMPLEX_NO_MEMORY) return PASSAGE_NO_MEMORY;
    if (s == NETWORK_SIMPLEX_RANGE) return PASSAGE_RANGE;
    return s == NETWORK_SIMPLEX_INFEASIBLE ? PASSAGE_INFEASIBLE : PASSAGE_INVALID;
}
static unsigned char mod4(int64_t n){ return (unsigned char)((n%4+4)%4); }

static passage_status shape_disk(const passage_disk *d, passage_disk_shape *out,
                                uint64_t *bends, uint64_t *pivots){
    passage_disk_shape shape = {0};
    level_problem problem = {.variable_count = d->face_count};
    network_simplex_result solved = {0};
    uint32_t *seed = NULL, *queue = NULL;
    int64_t *balance = NULL, *net = NULL;
    unsigned char *angles = NULL;
    passage_status status = PASSAGE_NO_MEMORY;
    uint32_t nd = d->edge_count*2;
    angles = malloc(nd);
    net = calloc(d->edge_count, sizeof *net);
    shape.directions = malloc(nd);
    problem.cost = calloc(d->face_count, sizeof *problem.cost);
    seed = malloc((size_t)d->vertex_count*sizeof *seed);
    queue = malloc((size_t)d->vertex_count*sizeof *queue);
    if (!angles || !net || !shape.directions || !problem.cost || !seed || !queue) goto done;
    for (uint32_t v = 0; v < d->vertex_count; ++v) {
        uint32_t begin = d->rotation_offsets[v], degree = d->rotation_offsets[v+1]-begin;
        for (uint32_t j = 0; j < degree; ++j) {
            unsigned char a = 1;
            if (d->vertices[v].kind == PASSAGE_CORNER) a = j ? 3 : 1;
            else if (d->vertices[v].kind == PASSAGE_ATTACHMENT) a = degree == 2 || j == 2 ? 2 : 1;
            angles[d->rotation_darts[begin+j]] = a;
        }
    }
    int zero_demand = 1;
    for (uint32_t f = 0; f < d->face_count; ++f) {
        int64_t fixed = 0;
        for (uint32_t j = d->face_offsets[f]; j < d->face_offsets[f+1]; ++j)
            fixed += 2 - (int)angles[d->face_darts[j]];
        /* Minimize -demand . potential. An original flow arc R -> L has
         * dual potential[L]-potential[R] <= 1, hence reversed constraint
         * potential[R]-potential[L] >= -1. Returned constraint duals are
         * the nonnegative flows of the original minimum-bend problem. */
        problem.cost[f] = fixed - (f == d->outer_face ? -4 : 4);
        if (problem.cost[f]) zero_demand = 0;
    }
    uint64_t total = 0;
    /* Zero potentials and zero bend flow satisfy zero face demand and all
     * -1 bounds; positive unit bend costs make that flow optimal. */
    if (!zero_demand) {
        problem.constraint_count = 2*(d->edge_count-d->boundary_count);
        balance = calloc(d->face_count, sizeof *balance);
        problem.constraints = problem.constraint_count ? malloc((size_t)problem.constraint_count*sizeof *problem.constraints) : NULL;
        if (!balance || (problem.constraint_count && !problem.constraints)) goto done;
        uint32_t k = 0;
        for (uint32_t e = d->boundary_count; e < d->edge_count; ++e) {
            uint32_t left = d->dart_face[2*e], right = d->dart_face[2*e+1];
            problem.constraints[k++] = (level_constraint){left, right, -1};
            problem.constraints[k++] = (level_constraint){right, left, -1};
        }
        status = simplex_status(solve_network_simplex(&problem, &solved));
        if (status != PASSAGE_OK) goto done;
        for (uint32_t i = 0; i < problem.constraint_count; ++i) {
            level_constraint c = problem.constraints[i];
            int64_t flow = solved.dual[i];
            if (flow < 0 || solved.levels[c.target]-solved.levels[c.source] < -1
                || (flow && solved.levels[c.target]-solved.levels[c.source] != -1)) {
                status = PASSAGE_INVALID; goto done;
            }
            if (UINT64_MAX-total < (uint64_t)flow || balance[c.target] > INT64_MAX-flow || balance[c.source] < INT64_MIN+flow) {
                status = PASSAGE_RANGE; goto done;
            }
            total += (uint64_t)flow;
            balance[c.target] += flow; balance[c.source] -= flow;
        }
        for (uint32_t f = 0; f < d->face_count; ++f)
            if (balance[f] != problem.cost[f]) { status = PASSAGE_INVALID; goto done; }
        if (solved.objective > 0 || total != (uint64_t)(-(solved.objective+1))+1) {
            status = PASSAGE_INVALID; goto done;
        }
        for (uint32_t e = d->boundary_count; e < d->edge_count; ++e) {
            uint32_t a = 2*(e-d->boundary_count);
            net[e] = solved.dual[a]-solved.dual[a+1];
        }
    }
    status = PASSAGE_OK;
    memset(shape.directions, 255, nd);
    for (uint32_t v = 0; v < d->vertex_count; ++v) seed[v] = PASSAGE_NONE;
    seed[0] = 0; shape.directions[0] = 0; queue[0] = 0;
    uint32_t head = 0, tail = 1;
    while (head < tail) {
        uint32_t v = queue[head++], begin = d->rotation_offsets[v];
        uint32_t degree = d->rotation_offsets[v+1]-begin, first = 0;
        while (d->rotation_darts[begin+first] != seed[v]) ++first;
        unsigned char heading = shape.directions[seed[v]];
        for (uint32_t j = 0; j < degree; ++j) {
            uint32_t dart = d->rotation_darts[begin+(first+j)%degree];
            shape.directions[dart] = heading;
            heading = (unsigned char)((heading + angles[dart]) % 4);
        }
        for (uint32_t j = 0; j < degree; ++j) {
            uint32_t dart = d->rotation_darts[begin+j];
            passage_edge edge = d->edges[dart/2];
            uint32_t neighbor = (dart&1) ? edge.from : edge.to;
            if (seed[neighbor] == PASSAGE_NONE) {
                int64_t turns = net[dart/2] % 4;
                if (dart&1) turns = -turns;
                shape.directions[dart^1] = mod4(shape.directions[dart]+turns+2);
                seed[neighbor] = dart^1; queue[tail++] = neighbor;
            }
        }
    }
    for (uint32_t e = 0; e < d->edge_count; ++e)
        if (shape.directions[2*e+1] != mod4(shape.directions[2*e]+net[e]%4+2)) {
            status = PASSAGE_INVALID; goto done;
        }
    for (uint32_t v = 0; v < d->boundary_count; ++v)
        if (shape.directions[2*v] != (unsigned)d->vertices[v].side) {
            status = PASSAGE_INVALID; goto done;
        }
    if (total > UINT32_MAX) { status = PASSAGE_RANGE; goto done; }
    shape.turn_offsets = calloc((size_t)d->edge_count+1, sizeof *shape.turn_offsets);
    shape.turns = total ? malloc((size_t)total*sizeof *shape.turns) : NULL;
    if (!shape.turn_offsets || (total && !shape.turns)) { status = PASSAGE_NO_MEMORY; goto done; }
    uint32_t count = 0;
    for (uint32_t e = 0; e < d->edge_count; ++e) {
        shape.turn_offsets[e] = count;
        uint64_t length = net[e] < 0 ? (uint64_t)(-(net[e]+1))+1 : (uint64_t)net[e];
        for (uint64_t j = 0; j < length; ++j) shape.turns[count++] = net[e] < 0 ? -1 : 1;
    }
    shape.turn_offsets[d->edge_count] = count;
    if (UINT64_MAX-*bends < total || UINT64_MAX-*pivots < solved.pivots) { status = PASSAGE_RANGE; goto done; }
    *bends += total; *pivots += solved.pivots;
    *out = shape; shape = (passage_disk_shape){0};
done:
    free(angles); free(balance); free(net); free(seed); free(queue);
    free(shape.turn_offsets); free(shape.turns); free(shape.directions);
    free_level_problem(&problem); free_network_simplex_result(&solved);
    return status;
}

typedef struct { uint64_t hash; uint32_t disk; } shape_key;

/* Only fields consumed by shape_disk. Global identities and storage padding
 * are deliberately absent. The hash is a lookup hint, never an equality test. */
static uint64_t disk_hash(const passage_disk *d){
    uint64_t hash = UINT64_C(14695981039346656037);
#define WORD(value) (hash = (hash ^ (uint64_t)(value)) * UINT64_C(1099511628211))
    WORD(d->boundary_count); WORD(d->vertex_count); WORD(d->edge_count);
    WORD(d->face_count); WORD(d->outer_face);
    for (uint32_t v = 0; v < d->vertex_count; ++v) {
        WORD(d->vertices[v].kind);
        if (v < d->boundary_count) WORD(d->vertices[v].side);
        WORD(d->rotation_offsets[v]);
    }
    WORD(d->rotation_offsets[d->vertex_count]);
    for (uint32_t e = 0; e < d->edge_count; ++e) { WORD(d->edges[e].from); WORD(d->edges[e].to); }
    for (uint32_t k = 0; k <= d->face_count; ++k) WORD(d->face_offsets[k]);
    for (uint32_t k = 0; k < 2*d->edge_count; ++k) {
        WORD(d->rotation_darts[k]); WORD(d->face_darts[k]); WORD(d->dart_face[k]);
    }
#undef WORD
    return hash;
}

static int same_disk(const passage_disk *a, const passage_disk *b){
    if (a->boundary_count != b->boundary_count || a->vertex_count != b->vertex_count ||
        a->edge_count != b->edge_count || a->face_count != b->face_count || a->outer_face != b->outer_face) return 0;
    for (uint32_t v = 0; v < a->vertex_count; ++v)
        if (a->vertices[v].kind != b->vertices[v].kind ||
            (v < a->boundary_count && a->vertices[v].side != b->vertices[v].side)) return 0;
    for (uint32_t e = 0; e < a->edge_count; ++e)
        if (a->edges[e].from != b->edges[e].from || a->edges[e].to != b->edges[e].to) return 0;
    size_t darts = (size_t)a->edge_count*2*sizeof(uint32_t);
    return !memcmp(a->rotation_offsets, b->rotation_offsets, ((size_t)a->vertex_count+1)*sizeof(uint32_t)) &&
           !memcmp(a->face_offsets, b->face_offsets, ((size_t)a->face_count+1)*sizeof(uint32_t)) &&
           !memcmp(a->rotation_darts, b->rotation_darts, darts) &&
           !memcmp(a->face_darts, b->face_darts, darts) && !memcmp(a->dart_face, b->dart_face, darts);
}

static int compare_shape_keys(const void *a, const void *b){
    const shape_key *x = a, *y = b;
    if (x->hash != y->hash) return (x->hash > y->hash) - (x->hash < y->hash);
    return (x->disk > y->disk) - (x->disk < y->disk);
}

static passage_status copy_disk_shape(const passage_disk *disk, const passage_disk_shape *source,
                                     passage_disk_shape *out, uint64_t *bends){
    uint32_t turns = source->turn_offsets[disk->edge_count];
    passage_disk_shape shape = {0};
    shape.turn_offsets = malloc(((size_t)disk->edge_count+1)*sizeof *shape.turn_offsets);
    shape.turns = turns ? malloc((size_t)turns*sizeof *shape.turns) : NULL;
    shape.directions = malloc((size_t)disk->edge_count*2*sizeof *shape.directions);
    if (!shape.turn_offsets || (turns && !shape.turns) || !shape.directions) {
        free(shape.turn_offsets); free(shape.turns); free(shape.directions); return PASSAGE_NO_MEMORY;
    }
    memcpy(shape.turn_offsets, source->turn_offsets, ((size_t)disk->edge_count+1)*sizeof *shape.turn_offsets);
    if (turns) memcpy(shape.turns, source->turns, (size_t)turns*sizeof *shape.turns);
    memcpy(shape.directions, source->directions, (size_t)disk->edge_count*2*sizeof *shape.directions);
    *bends += turns; *out = shape;
    return PASSAGE_OK;
}

passage_status solve_passage_shape_after(const passage_subdivision *s,
    const passage_subdivision *previous, const passage_shape *previous_shape, passage_shape *out){
    passage_shape shape = {.disk_count = s->disk_count};
    shape.disks = shape.disk_count ? calloc(shape.disk_count, sizeof *shape.disks) : NULL;
    if (shape.disk_count && !shape.disks) return PASSAGE_NO_MEMORY;
    uint32_t count = previous && previous_shape ? previous->disk_count : 0;
    shape_key *keys = count ? calloc(count, sizeof *keys) : NULL;
    if (count && !keys) { free_passage_shape(&shape); return PASSAGE_NO_MEMORY; }
    for (uint32_t i = 0; i < count; ++i) keys[i] = (shape_key){disk_hash(previous->disks+i), i};
    if (count) qsort(keys, count, sizeof *keys, compare_shape_keys);
    for (uint32_t r = 0; r < s->disk_count; ++r) {
        uint32_t match = PASSAGE_NONE;
        if (count) {
            uint64_t hash = disk_hash(s->disks+r);
            uint32_t lo = 0, hi = count;
            while (lo < hi) {
                uint32_t mid = lo+(hi-lo)/2;
                if (keys[mid].hash < hash) lo = mid+1; else hi = mid;
            }
            for (uint32_t k = lo; k < count && keys[k].hash == hash; ++k)
                if (same_disk(s->disks+r, previous->disks+keys[k].disk)) { match = keys[k].disk; break; }
        }
        passage_status status;
        if (match == PASSAGE_NONE) status = shape_disk(s->disks+r, shape.disks+r, &shape.bends, &shape.pivots);
        else {
            status = copy_disk_shape(s->disks+r, previous_shape->disks+match, shape.disks+r, &shape.bends);
            ++shape.reused_disks;
        }
        if (status != PASSAGE_OK) { free(keys); free_passage_shape(&shape); return status; }
    }
    free(keys);
    *out = shape; return PASSAGE_OK;
}

passage_status solve_passage_shape(const passage_subdivision *s, passage_shape *out){
    return solve_passage_shape_after(s, NULL, NULL, out);
}
