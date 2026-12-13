#include "../headers/ordering_forster.h"
#include "../headers/ordering_limits.h"

#include <stdlib.h>
#include <string.h>

/* Algorithms 1–2 in Forster, Constrained Two-Level Crossing Reduction (2004).
 * Group records keep aggregate weights, linked-list endpoints and reusable
 * topological traversal fields. A zero count marks an absorbed group.
 */
typedef struct {
    double weighted_positions, barycenter;
    uint64_t weight, seed_sum;
    uint32_t count, first, last, seed;
    uint32_t outgoing, indegree, violator;
} forster_group;

typedef struct {
    forster_group *groups;
    directed_edge *edges;
    uint32_t edge_count, constrained_count;
    uint32_t *edge_next, *child_next, *constrained, *queue;
} forster_workspace;

uint32_t default_ordering_forster_visit_limit(void){ return ORDERING_DEFAULT_FORSTER_VISITS; }

void free_ordering_forster_result(ordering_forster_result *result){
    if (!result) return;
    free(result->order);
    *result = (ordering_forster_result){0};
}

static void set_barycenter(forster_group *group, double seed_scale){
    group->barycenter = group->weight ? group->weighted_positions / (double)group->weight
        : (double)group->seed_sum / group->count * seed_scale;
}

/* Find the earliest target in a topological traversal with a violated incoming
 * arc, then its latest visited violating source. Remembering that source while
 * visiting outgoing arcs is equivalent to Forster's reversed incoming lists.
 * This order is essential: contracting an arbitrary violated arc can introduce
 * a cycle through an alternate source-to-target hard path.
 */
static local_ordering_status find_violation(forster_workspace *work, uint32_t limit,
                                           uint64_t *visits, directed_edge *conflict){
    if (work->edge_count > limit - *visits) return LOCAL_ORDERING_LIMIT;
    for (uint32_t i = 0; i < work->constrained_count; ++i) {
        forster_group *group = &work->groups[work->constrained[i]];
        group->outgoing = group->violator = UINT32_MAX; group->indegree = 0;
    }
    for (uint32_t e = 0; e < work->edge_count; ++e) {
        directed_edge edge = work->edges[e];
        work->edge_next[e] = work->groups[edge.source].outgoing;
        work->groups[edge.source].outgoing = e;
        ++work->groups[edge.target].indegree;
    }
    *visits += work->edge_count;
    uint32_t ready = 0;
    for (uint32_t i = 0; i < work->constrained_count; ++i) {
        uint32_t v = work->constrained[i];
        if (work->groups[v].count && !work->groups[v].indegree) work->queue[ready++] = v;
    }
    for (uint32_t i = 0; i < ready; ++i) {
        uint32_t v = work->queue[i];
        forster_group *source = &work->groups[v];
        if (source->violator != UINT32_MAX) {
            *conflict = (directed_edge){source->violator, v};
            return LOCAL_ORDERING_OK;
        }
        for (uint32_t e = source->outgoing; e != UINT32_MAX; e = work->edge_next[e]) {
            if (*visits == limit) return LOCAL_ORDERING_LIMIT;
            ++*visits;
            uint32_t t = work->edges[e].target;
            forster_group *target = &work->groups[t];
            if (source->barycenter >= target->barycenter) target->violator = v;
            if (!--target->indegree) work->queue[ready++] = t;
        }
    }
    *conflict = (directed_edge){UINT32_MAX, UINT32_MAX};
    return LOCAL_ORDERING_OK;
}

static int compare_groups(const void *left, const void *right){
    const forster_group *a = *(forster_group *const *)left, *b = *(forster_group *const *)right;
    if (a->barycenter != b->barycenter) return a->barycenter < b->barycenter ? -1 : 1;
    return (a->seed > b->seed) - (a->seed < b->seed);
}

local_ordering_status order_local_forster(const local_ordering_problem *problem,
                                          uint32_t visit_limit,
                                          ordering_forster_result *out){
    uint32_t count = problem->child_count, edges = problem->precedence_count;
    if ((uint64_t)count * sizeof(forster_group) > SIZE_MAX ||
        (uint64_t)count * sizeof(forster_group *) > SIZE_MAX ||
        (uint64_t)edges * sizeof(directed_edge) > SIZE_MAX) return LOCAL_ORDERING_RANGE;
    ordering_forster_result result = {.child_count = count};
    result.order = count ? malloc((size_t)count * sizeof(*result.order)) : NULL;
    if (count && !result.order) return LOCAL_ORDERING_NO_MEMORY;
    if (count) memcpy(result.order, problem->initial_order, (size_t)count * sizeof(*result.order));
    if (!problem->incidence_count) { *out = result; return LOCAL_ORDERING_OK; }
    forster_workspace work = {.edge_count = edges};
    work.groups = malloc((size_t)count * sizeof(*work.groups));
    work.edges = edges ? malloc((size_t)edges * sizeof(*work.edges)) : NULL;
    work.edge_next = edges ? malloc((size_t)edges * sizeof(*work.edge_next)) : NULL;
    work.child_next = edges ? malloc((size_t)count * sizeof(*work.child_next)) : NULL;
    work.constrained = edges ? malloc((size_t)count * sizeof(*work.constrained)) : NULL;
    work.queue = edges ? malloc((size_t)count * sizeof(*work.queue)) : NULL;
    forster_group **sorted = malloc((size_t)count * sizeof(*sorted));
    local_ordering_status status = LOCAL_ORDERING_NO_MEMORY;
    if (!work.groups || !sorted ||
        (edges && (!work.edges || !work.edge_next || !work.child_next || !work.constrained || !work.queue))) goto cleanup;
    double seed_scale = count > 1 ? (double)(problem->position_count - 1) / (count - 1) : 0;
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t v = problem->initial_order[i];
        work.groups[v] = (forster_group){.count = 1, .first = v, .last = v, .seed = i, .seed_sum = i};
        if (edges) work.child_next[v] = UINT32_MAX;
    }
    /* Total mass <= incidence_count*UINT32_MAX; total seed ranks <= n(n-1)/2.
     * Both fit uint64, including after disjoint groups merge. Weighted position
     * sums can exceed uint64 for the general weighted API, but remain finite
     * in double (less than 2^96). The production producer uses weight 1, so its
     * sums fit uint64 too. Barycenters guide proposals, not feasibility. */
    for (uint32_t i = 0; i < problem->incidence_count; ++i) {
        local_ordering_incidence incidence = problem->incidences[i];
        forster_group *group = &work.groups[incidence.child];
        group->weight += incidence.weight;
        group->weighted_positions += (double)incidence.position * incidence.weight;
    }
    for (uint32_t i = 0; i < count; ++i) set_barycenter(&work.groups[i], seed_scale);
    /* Remember only originally constrained vertices, in seed order. Every
     * merged representative is one of them, so repeated scans cost O(h),
     * even if many other-row helpers have no constraints. Parallel arcs stay. */
    for (uint32_t e = 0; e < edges; ++e) {
        work.edges[e] = problem->precedences[e];
        work.groups[work.edges[e].source].indegree = 1;
        work.groups[work.edges[e].target].indegree = 1;
    }
    for (uint32_t i = 0; i < count; ++i)
        if (work.groups[problem->initial_order[i]].indegree) work.constrained[work.constrained_count++] = problem->initial_order[i];
    while (work.edge_count) {
        directed_edge conflict;
        status = find_violation(&work, visit_limit, &result.constraint_visits, &conflict);
        if (status == LOCAL_ORDERING_LIMIT) goto limited;
        if (conflict.source == UINT32_MAX) break;
        /* Charge the rewrite as a complete pass before changing groups. */
        if (work.edge_count > visit_limit - result.constraint_visits) goto limited;
        uint32_t s = conflict.source, t = conflict.target;
        forster_group *source = &work.groups[s], *target = &work.groups[t];
        work.child_next[source->last] = target->first; source->last = target->last;
        source->weight += target->weight; source->weighted_positions += target->weighted_positions;
        source->seed_sum += target->seed_sum; source->count += target->count;
        if (target->seed < source->seed) source->seed = target->seed;
        target->count = 0;
        set_barycenter(source, seed_scale);
        result.constraint_visits += work.edge_count;
        uint32_t remaining = 0;
        for (uint32_t e = 0; e < work.edge_count; ++e) {
            directed_edge edge = work.edges[e];
            if (edge.source == t) edge.source = s;
            if (edge.target == t) edge.target = s;
            if (edge.source != edge.target) work.edges[remaining++] = edge;
        }
        work.edge_count = remaining;
        ++result.merges;
    }
    /* Surviving zero-weight singletons already follow the comparator in seed
     * order: their barycenters are seed * seed_scale, with seed breaking ties.
     * Sort positive-weight and merged groups, then merge both ordered lists. */
    uint32_t groups = 0, next = 0;
    for (uint32_t v = 0; v < count; ++v)
        if (work.groups[v].count && (work.groups[v].weight || work.groups[v].count > 1))
            sorted[groups++] = &work.groups[v];
    qsort(sorted, groups, sizeof(*sorted), compare_groups);
    uint32_t exceptional = 0;
    for (uint32_t i = 0; i < count; ++i) {
        forster_group *singleton = &work.groups[problem->initial_order[i]];
        if (singleton->count != 1 || singleton->weight) continue;
        while (exceptional < groups && compare_groups(&sorted[exceptional], &singleton) < 0) {
            for (uint32_t v = sorted[exceptional]->first; v != UINT32_MAX;
                 v = work.child_next ? work.child_next[v] : UINT32_MAX) result.order[next++] = v;
            ++exceptional;
        }
        result.order[next++] = singleton->first;
    }
    while (exceptional < groups) {
        for (uint32_t v = sorted[exceptional]->first; v != UINT32_MAX;
             v = work.child_next ? work.child_next[v] : UINT32_MAX) result.order[next++] = v;
        ++exceptional;
    }
    goto success;
limited:
    result.stop = ORDERING_FORSTER_WORK_LIMIT;
success:
    *out = result;
    result = (ordering_forster_result){0};
    status = LOCAL_ORDERING_OK;
cleanup:
    free(work.groups); free(work.edges); free(work.edge_next); free(work.child_next);
    free(work.constrained); free(work.queue); free(sorted);
    free_ordering_forster_result(&result);
    return status;
}
