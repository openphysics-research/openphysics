#include "../headers/start_order_dirt.h"
#include "../headers/scc.h"
#include <stdlib.h>
#include <string.h>

typedef struct {
    int64_t previous;
    uint32_t object;
} start_member;

static int compare_starts(const void *a, const void *b) {
    const start_member *x = a, *y = b;
    if (x->previous != y->previous) return x->previous < y->previous ? -1 : 1;
    return (x->object > y->object) - (x->object < y->object);
}

local_assignment_status select_start_order_dirt(
    const local_assignment_problem *p, const assignment_history *history,
    assignment_history *out, uint32_t *released) {
    uint32_t n = p->order.vertex_count, m = p->order.edge_count, count = 0;
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)n > SIZE_MAX / sizeof(assignment_history))
        return LOCAL_ASSIGNMENT_RANGE;
#endif
    for (uint32_t i = 0; history && i < n; ++i) {
        if (!p->span[i] || history[i].dirty) continue;
        if (!history[i].present) return LOCAL_ASSIGNMENT_INVALID;
        ++count;
    }
    /* A single historical member adds no comparison to the mandatory DAG. */
    if (count < 2) {
        if (history) {
            if (n && out != history) memcpy(out, history, (size_t)n * sizeof *out);
        } else for (uint32_t i = 0; i < n; ++i) out[i] = (assignment_history){.dirty = 1};
        if (released) *released = 0;
        return LOCAL_ASSIGNMENT_OK;
    }
#if SIZE_MAX <= UINT32_MAX
    if ((uint64_t)n + 1 > SIZE_MAX / sizeof(size_t) ||
        (uint64_t)count > SIZE_MAX / sizeof(start_member))
        return LOCAL_ASSIGNMENT_RANGE;
#endif
    local_assignment_status status = LOCAL_ASSIGNMENT_NO_MEMORY;
    start_member *starts = malloc((size_t)count * sizeof *starts);
    uint32_t *mapped = malloc((size_t)n * sizeof *mapped);
    directed_edge *edges = NULL;
    unsigned char *conflict = NULL;
    scc_result components = {0};
    if (!starts || !mapped) goto cleanup;
    uint32_t at = 0;
    for (uint32_t i = 0; i < n; ++i) {
        mapped[i] = UINT32_MAX;
        if (p->span[i] && history[i].present && !history[i].dirty)
            starts[at++] = (start_member){history[i].previous, i};
    }
    qsort(starts, count, sizeof *starts, compare_starts);
    uint32_t groups = 0;
    for (uint32_t i = 0; i < count; ++i) {
        if (!i || starts[i].previous != starts[i - 1].previous) ++groups;
        mapped[starts[i].object] = groups - 1;
    }
    uint32_t vertices = groups;
    for (uint32_t i = 0; i < n; ++i)
        if (mapped[i] == UINT32_MAX) mapped[i] = vertices++;
    uint64_t edge_count = (uint64_t)m + groups - 1;
    if (edge_count > UINT32_MAX || edge_count > SIZE_MAX / sizeof *edges) {
        status = LOCAL_ASSIGNMENT_RANGE;
        goto cleanup;
    }
    edges = edge_count ? malloc((size_t)edge_count * sizeof *edges) : NULL;
    if (edge_count && !edges) goto cleanup;
    for (uint32_t e = 0; e < m; ++e) {
        directed_edge arc = p->order.edges[e];
        edges[e] = (directed_edge){mapped[arc.source], mapped[arc.target]};
    }
    for (uint32_t i = 1; i < groups; ++i)
        edges[m + i - 1] = (directed_edge){i - 1, i};
    if (scc_compute(vertices, (uint32_t)edge_count, edges, &components)) goto cleanup;
    conflict = calloc(components.component_count, 1);
    if (!conflict) goto cleanup;
    for (uint32_t i = 0; i < components.component_count; ++i)
        if (components.offsets[i + 1] - components.offsets[i] > 1) conflict[i] = 1;
    /* Equality collapse can turn a mandatory arc into a singleton self-loop. */
    for (uint32_t e = 0; e < m; ++e)
        if (edges[e].source == edges[e].target)
            conflict[components.component_of[edges[e].source]] = 1;
    /* All fallible work is complete; now publish the permissions together. */
    if (out != history) memcpy(out, history, (size_t)n * sizeof *out);
    uint32_t changed = 0;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t object = starts[i].object;
        if (conflict[components.component_of[mapped[object]]]) {
            out[object].dirty = 1;
            ++changed;
        }
    }
    if (released) *released = changed;
    status = LOCAL_ASSIGNMENT_OK;
cleanup:
    free(starts);
    free(mapped);
    free(edges);
    free(conflict);
    free_scc_result(&components);
    return status;
}
