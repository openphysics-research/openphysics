#include "generation.h"
#include "checkpoint.h"
#include <stdlib.h>
#include <string.h>

void free_layout_generation(layout_generation *g) {
    free_layout_pipeline(g->pipeline);
    free_metric_basis(g->basis);
    free_passage_metric_identities(&g->identities);
    free_layout_display(&g->display);
    free_layout_request(&g->request);
    *g = (layout_generation){0};
}

int write_layout_generation(lb_writer *w, const layout_generation *g) {
    lb_writer part[4] = {{0}};
    size_t basis_size = 0;
    int failed = 1;
    const graph_data *graph = &g->request.graph;
    if (!g->pipeline || !g->basis || g->request.generation != g->display.generation ||
        graph->nodeArrLen != g->display.nodes || graph->stageArrLen != g->display.stages ||
        graph->goalArrLen != g->display.goals || graph->edgeArrLen != g->display.edges) goto done;
    if (write_layout_request(part, &g->request) ||
        write_layout_display(part + 1, &g->display) ||
        write_layout_checkpoint(part + 2, g->request.generation, g->pipeline, &g->identities) ||
        encode_metric_basis(g->basis, &part[3].data, &basis_size) != METRIC_BASIS_OK) goto done;
    part[3].length = part[3].capacity = basis_size;
    /* The host's 1 GiB durable envelope needs 216 header bytes. Do not emit
     * a work bundle that could not be published within that same bound. */
    size_t durable_size = 216;
    for (unsigned i = 0; i < 4; ++i) {
        if (part[i].length > UINT64_C(1073741824) - durable_size) goto done;
        durable_size += part[i].length;
    }
    lb_write_bytes(w, "OPWORK02", 8); lb_write_u32(w, 2); lb_write_u32(w, 4);
    lb_write_u64(w, g->request.generation);
    for (unsigned i = 0; i < 4; ++i) {
        lb_write_u32(w, i + 1); lb_write_u32(w, 0); lb_write_u64(w, part[i].length);
    }
    for (unsigned i = 0; i < 4; ++i) lb_write_bytes(w, part[i].data, part[i].length);
    failed = w->error;
done:
    for (unsigned i = 0; i < 4; ++i) lb_free_writer(part + i);
    if (failed) w->error = 1;
    return failed;
}

int read_layout_generation(lb_reader *r, layout_generation *out) {
    layout_generation g = {0};
    char magic[8]; lb_read_bytes(r, magic, 8);
    uint32_t version = lb_read_u32(r), count = lb_read_u32(r);
    uint64_t generation = lb_read_u64(r), lengths[4];
    if (r->error || memcmp(magic, "OPWORK02", 8) || version != 2 || count != 4 || !generation)
        goto fail;
    for (unsigned i = 0; i < 4; ++i) {
        uint32_t kind = lb_read_u32(r), reserved = lb_read_u32(r);
        lengths[i] = lb_read_u64(r);
        if (r->error || kind != i + 1 || reserved) goto fail;
    }
    lb_reader parts[4];
    /* The caller checks stored digests before producing OPWORK02. Check bounds
     * of every slice before constructing any owner; validate contents below. */
    for (unsigned i = 0; i < 4; ++i) {
        if (lengths[i] > r->length - r->position) goto fail;
        size_t size = (size_t)lengths[i];
        parts[i] = (lb_reader){r->data + r->position, size, 0, 0};
        r->position += size;
    }
    if (r->position != r->length || read_layout_request(parts, &g.request) ||
        parts[0].position != parts[0].length || g.request.generation != generation ||
        read_layout_display(parts + 1, &g.display) || parts[1].position != parts[1].length ||
        g.display.generation != generation || g.display.nodes != g.request.graph.nodeArrLen ||
        g.display.stages != g.request.graph.stageArrLen || g.display.goals != g.request.graph.goalArrLen ||
        g.display.edges != g.request.graph.edgeArrLen ||
        read_layout_checkpoint(parts + 2, &g.request, &g.pipeline, &g.identities) ||
        parts[2].position != parts[2].length ||
        decode_metric_basis(parts[3].data, parts[3].length, &g.basis) != METRIC_BASIS_OK) goto fail;
    *out = g;
    return 0;
fail:
    r->error = 1;
    free_layout_generation(&g);
    return 1;
}

typedef struct { const char *id; uint32_t index; } named_index;
static int compare_names(const void *a, const void *b) {
    return strcmp(((const named_index *)a)->id, ((const named_index *)b)->id);
}
/* Matching is independent of transport order. The producer already established
 * uniqueness; deletions use layout_changes' explicit tail convention. */
static int remap_ids(char *const *before, uint32_t n, char *const *after, uint32_t m,
                     index_remap *out) {
    named_index *sorted = m ? malloc((size_t)m * sizeof(*sorted)) : NULL;
    out->old_len = n; out->next_len = m;
    out->old_to_working = n ? malloc((size_t)n * sizeof(*out->old_to_working)) : NULL;
    if ((m && !sorted) || (n && !out->old_to_working)) { free(sorted); return 1; }
    for (uint32_t i = 0; i < m; ++i) sorted[i] = (named_index){after[i], i};
    if (m) qsort(sorted, m, sizeof(*sorted), compare_names);
    for (uint32_t i = 0; i < n; ++i) {
        named_index key = {before[i], 0};
        named_index *found = m ? bsearch(&key, sorted, m, sizeof(*sorted), compare_names) : NULL;
        if (found) out->old_to_working[i] = found->index;
        else {
            if (out->delete_count == UINT32_MAX - m) { free(sorted); return 1; }
            out->old_to_working[i] = m + out->delete_count++;
        }
    }
    free(sorted);
    return 0;
}

typedef struct { layout_generation *next; const layout_generation *old; } solve_context;
static passage_status solve_metric(void *pointer, const passage_graph *graph,
    const passage_wire_order *wires, const passage_rectangles *rectangles,
    const passage_metric_problem *problem, passage_geometry *out) {
    solve_context *c = pointer;
    layout_generation *n = c->next;
    const layout_generation *o = c->old;
    passage_authored_identities authored = {(const char *const *)n->request.node_ids,
        (const char *const *)n->request.stage_ids, (const char *const *)n->request.goal_ids, NULL};
    passage_status status = build_passage_metric_identities_after(graph, wires, rectangles, problem,
        &authored, o ? &o->pipeline->rectangles : NULL, o ? &o->pipeline->metric : NULL,
        o ? &o->identities : NULL, &n->identities);
    if (status != PASSAGE_OK) return status;
    network_simplex_result result = {0};
    network_simplex_status solved = solve_metric_problem(&problem->linear, n->identities.variables,
        o ? o->basis : NULL, &result, &n->basis, &n->stats);
    if (solved != NETWORK_SIMPLEX_OK)
        return solved == NETWORK_SIMPLEX_INFEASIBLE ? PASSAGE_INFEASIBLE :
            solved == NETWORK_SIMPLEX_NO_MEMORY ? PASSAGE_NO_MEMORY :
            solved == NETWORK_SIMPLEX_RANGE ? PASSAGE_RANGE : PASSAGE_INVALID;
    status = build_passage_geometry(graph, problem, &result, out);
    free_network_simplex_result(&result);
    return status;
}

int solve_layout_generation(layout_generation *n, const layout_generation *old,
                              layout_pipeline_error *error) {
    layout_changes changes = {0};
    index_remap maps[3] = {{0}};
    int failed = 1;
    *error = (layout_pipeline_error){LAYOUT_ANALYSIS, PASSAGE_INVALID};
    if (n->request.options.retain_vertical_start_order != 1 ||
        (old && n->request.generation <= old->request.generation)) goto done;
    if (old) {
        const graph_data *a = &old->request.graph, *b = &n->request.graph;
        if (remap_ids(old->request.node_ids, a->nodeArrLen, n->request.node_ids, b->nodeArrLen, maps) ||
            remap_ids(old->request.stage_ids, a->stageArrLen, n->request.stage_ids, b->stageArrLen, maps + 1) ||
            remap_ids(old->request.goal_ids, a->goalArrLen, n->request.goal_ids, b->goalArrLen, maps + 2) ||
            build_layout_changes(a, b, maps, maps + 1, maps + 2, &changes)) goto done;
    }
    solve_context context = {n, old};
    failed = build_layout_pipeline(&n->request.graph, old ? old->pipeline : NULL,
        old ? &changes : NULL, &n->request.options, solve_metric, &context, &n->pipeline, error);
    if (!failed) failed = build_layout_display(n->request.generation, n->pipeline, &n->display);
done:
    for (unsigned i = 0; i < 3; ++i) free_index_remap(maps + i);
    free_layout_changes(&changes);
    if (failed) {
        free_layout_pipeline(n->pipeline); n->pipeline = NULL;
        free_metric_basis(n->basis); n->basis = NULL;
        free_passage_metric_identities(&n->identities);
        free_layout_display(&n->display);
    }
    return failed;
}
