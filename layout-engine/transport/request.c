#include "request.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

enum { REQUEST_VERSION = 3, GRAPH_FORMAT_VERSION = 2, MAX_ID_BYTES = 4096 };
static const uint8_t REQUEST_MAGIC[8] = {'O','P','I','N','P','U','T','2'};

static int valid_utf8(const uint8_t *bytes, size_t length) {
    for (size_t i = 0; i < length;) {
        uint8_t first = bytes[i++];
        if (first == 0) return 0;
        if (first < 0x80) continue;
        unsigned following = first >= 0xc2 && first <= 0xdf ? 1 :
                             first >= 0xe0 && first <= 0xef ? 2 :
                             first >= 0xf0 && first <= 0xf4 ? 3 : 0;
        if (!following || following > length - i) return 0;
        uint8_t second = bytes[i];
        if ((first == 0xe0 && second < 0xa0) ||
            (first == 0xed && second >= 0xa0) ||
            (first == 0xf0 && second < 0x90) ||
            (first == 0xf4 && second >= 0x90)) return 0;
        for (unsigned j = 0; j < following; ++j)
            if ((bytes[i++] & 0xc0) != 0x80) return 0;
    }
    return 1;
}

static int id_length(const char *id, size_t *length) {
    if (!id) return 1;
    size_t i = 0;
    while (i <= MAX_ID_BYTES && id[i]) ++i;
    if (i == 0 || i > MAX_ID_BYTES || !valid_utf8((const uint8_t *)id, i)) return 1;
    *length = i;
    return 0;
}

static int compare_ids(const void *left, const void *right) {
    const char *const a = *(const char *const *)left;
    const char *const b = *(const char *const *)right;
    return strcmp(a, b);
}

static int valid_ids(char *const *ids, uint32_t count) {
    if (count && !ids) return 0;
    for (uint32_t i = 0; i < count; ++i) {
        size_t length;
        if (id_length(ids[i], &length)) return 0;
    }
    if (count < 2) return 1;
    if (sizeof(size_t) < sizeof(uint64_t) &&
        (uint64_t)count * sizeof(char *) > SIZE_MAX) return 0;
    char **sorted = malloc((size_t)count * sizeof(char *));
    if (!sorted) return 0;
    memcpy(sorted, ids, (size_t)count * sizeof(char *));
    qsort(sorted, count, sizeof(char *), compare_ids);
    int unique = 1;
    for (uint32_t i = 1; i < count; ++i)
        if (strcmp(sorted[i - 1], sorted[i]) == 0) { unique = 0; break; }
    free(sorted);
    if (!unique) return 0;
    return 1;
}

static int valid_options(const layout_pipeline_options *options) {
    const layout_parameters *a = &options->assignment;
    const coordinate_parameters *c = &a->coordinates;
    const passage_metric_parameters *m = &options->metric;
    const int64_t coordinate_values[] = {
        c->node_width,c->node_height,c->node_gap,c->row_gap,c->stage_padding,
        c->stage_header,c->goal_padding,c->goal_header,c->container_gap
    };
    const int64_t metric_values[] = {
        m->passage_width,m->passage_height,m->event_gap,m->opening,m->wire_gap,
        m->wire_wall_gap,
        m->outer_width_weight,m->outer_height_weight,m->container_width_weight,
        m->alignment_weight,m->wire_length_weight,m->node_center_weight,
        m->wire_straightness_weight,m->cut_straightness_weight,
        m->stage_padding,m->stage_header,m->goal_padding,m->goal_header
    };
    if (options->retain_vertical_start_order != 1 ||
        options->routing.top_bottom_only > 1 ||
        (a->search_policy != ORDERING_POLICY_FORSTER &&
         a->search_policy != ORDERING_POLICY_EXACT)) return 0;
    for (size_t i = 0; i < sizeof(coordinate_values)/sizeof(coordinate_values[0]); ++i)
        if (coordinate_values[i] < 0) return 0;
    for (size_t i = 0; i < sizeof(metric_values)/sizeof(metric_values[0]); ++i)
        if (metric_values[i] < 0) return 0;
    return 1;
}

static void read_options(lb_reader *r, layout_pipeline_options *o) {
    layout_parameters *a = &o->assignment;
    coordinate_parameters *c = &a->coordinates;
    passage_route_parameters *p = &o->routing;
    passage_metric_parameters *m = &o->metric;
#define RU(field) (field) = lb_read_u32(r)
#define RI(field) (field) = lb_read_i64(r)
    RU(a->dependency_weight); RU(a->goal_span_weight); RU(a->stability_weight);
    RU(a->search_sweeps); RU(a->search_candidates);
    RI(c->node_width); RI(c->node_height); RI(c->node_gap); RI(c->row_gap);
    RI(c->stage_padding); RI(c->stage_header); RI(c->goal_padding);
    RI(c->goal_header); RI(c->container_gap);
    RU(c->edge_weight); RU(c->stage_width_weight); RU(c->goal_width_weight);
    RU(c->stability_weight); RU(c->row_span_weight); RU(c->plan_limit);
    RU(a->search_policy); RU(a->search_pair_cells); RU(a->search_incidence_pairs);
    RU(a->search_graph_arcs); RU(a->search_exact_children); RU(a->search_exact_bytes);
    RU(a->search_exact_trials); RU(a->search_forster_visits);
    RU(a->routing_cut_straightness_weight);
    RU(p->vertical_reversal); RU(p->horizontal_reversal); RU(p->quarter_turn);
    uint32_t top_bottom_only = lb_read_u32(r);
    if (top_bottom_only > 1) r->error = 1;
    p->top_bottom_only = (unsigned char)top_bottom_only;
    RI(m->passage_width); RI(m->passage_height); RI(m->event_gap);
    RI(m->opening); RI(m->wire_gap); RI(m->wire_wall_gap); RI(m->outer_width_weight);
    RI(m->outer_height_weight); RI(m->container_width_weight);
    RI(m->alignment_weight); RI(m->wire_length_weight); RI(m->node_center_weight);
    RI(m->wire_straightness_weight); RI(m->cut_straightness_weight);
    RI(m->stage_padding); RI(m->stage_header); RI(m->goal_padding);
    RI(m->goal_header);
    uint32_t retain = lb_read_u32(r);
    if (retain != 1) r->error = 1;
    o->retain_vertical_start_order = (int)retain;
#undef RU
#undef RI
}

static void write_options(lb_writer *w, const layout_pipeline_options *o) {
    const layout_parameters *a = &o->assignment;
    const coordinate_parameters *c = &a->coordinates;
    const passage_route_parameters *p = &o->routing;
    const passage_metric_parameters *m = &o->metric;
#define WU(field) lb_write_u32(w, (field))
#define WI(field) lb_write_i64(w, (field))
    WU(a->dependency_weight); WU(a->goal_span_weight); WU(a->stability_weight);
    WU(a->search_sweeps); WU(a->search_candidates);
    WI(c->node_width); WI(c->node_height); WI(c->node_gap); WI(c->row_gap);
    WI(c->stage_padding); WI(c->stage_header); WI(c->goal_padding);
    WI(c->goal_header); WI(c->container_gap);
    WU(c->edge_weight); WU(c->stage_width_weight); WU(c->goal_width_weight);
    WU(c->stability_weight); WU(c->row_span_weight); WU(c->plan_limit);
    WU(a->search_policy); WU(a->search_pair_cells); WU(a->search_incidence_pairs);
    WU(a->search_graph_arcs); WU(a->search_exact_children); WU(a->search_exact_bytes);
    WU(a->search_exact_trials); WU(a->search_forster_visits);
    WU(a->routing_cut_straightness_weight);
    WU(p->vertical_reversal); WU(p->horizontal_reversal); WU(p->quarter_turn);
    WU(p->top_bottom_only);
    WI(m->passage_width); WI(m->passage_height); WI(m->event_gap);
    WI(m->opening); WI(m->wire_gap); WI(m->wire_wall_gap); WI(m->outer_width_weight);
    WI(m->outer_height_weight); WI(m->container_width_weight);
    WI(m->alignment_weight); WI(m->wire_length_weight); WI(m->node_center_weight);
    WI(m->wire_straightness_weight); WI(m->cut_straightness_weight);
    WI(m->stage_padding); WI(m->stage_header); WI(m->goal_padding);
    WI(m->goal_header); WU((uint32_t)o->retain_vertical_start_order);
#undef WU
#undef WI
}

static int alloc_array(void **out, uint32_t count, size_t element_size) {
    if (count == 0) return 0;
    if (count > SIZE_MAX / element_size) return 1;
    *out = calloc(count, element_size);
    return *out == NULL;
}

static int read_ids(lb_reader *r, char **ids, uint32_t count) {
    for (uint32_t i = 0; i < count; ++i) {
        uint32_t length = lb_read_u32(r);
        if (r->error || length == 0 || length > MAX_ID_BYTES ||
            length > r->length - r->position) return 1;
        ids[i] = calloc((size_t)length + 1, 1);
        if (!ids[i]) return 1;
        lb_read_bytes(r, ids[i], length);
        if (r->error || !valid_utf8((const uint8_t *)ids[i], length)) return 1;
    }
    return 0;
}

static void free_ids(char **ids, uint32_t count) {
    if (!ids) return;
    for (uint32_t i = 0; i < count; ++i) free(ids[i]);
    free(ids);
}

void free_layout_request(layout_request *request) {
    if (!request) return;
    free_ids(request->node_ids, request->graph.nodeArrLen);
    free_ids(request->stage_ids, request->graph.stageArrLen);
    free_ids(request->goal_ids, request->graph.goalArrLen);
    free_graph_data(&request->graph);
    *request = (layout_request){0};
}

int read_layout_request(lb_reader *r, layout_request *out) {
    if (!r || !out || r->error || out->generation || out->graph.format_version ||
        out->graph.generation || out->graph.nodeArrLen || out->graph.stageArrLen ||
        out->graph.goalArrLen || out->graph.edgeArrLen || out->graph.nodeArr ||
        out->graph.stageArr || out->graph.edgeArr ||
        out->node_ids || out->stage_ids || out->goal_ids) return 1;
    layout_request value = {0};
    uint8_t magic[8];
    lb_read_bytes(r, magic, sizeof(magic));
    uint32_t version = lb_read_u32(r), reserved = lb_read_u32(r);
    value.generation = lb_read_u64(r);
    if (r->error || memcmp(magic, REQUEST_MAGIC, sizeof(magic)) ||
        version != REQUEST_VERSION || reserved != 0 || value.generation == 0) goto failed;
    read_options(r, &value.options);
    if (r->error || !valid_options(&value.options)) goto failed;
    graph_data *g = &value.graph;
    g->format_version = GRAPH_FORMAT_VERSION;
    g->generation = value.generation;
    g->nodeArrLen = lb_read_u32(r);
    g->stageArrLen = lb_read_u32(r);
    g->goalArrLen = lb_read_u32(r);
    g->edgeArrLen = lb_read_u32(r);
    if (r->error) goto failed;
    /* The counts share one payload. Check their combined minimum before any
     * allocation: each ID needs a length and at least one byte; node/Stage
     * records also need a parent. Expanded graph memory is larger than this. */
    uint64_t minimum = 9 * (uint64_t)g->nodeArrLen +
                       9 * (uint64_t)g->stageArrLen +
                       5 * (uint64_t)g->goalArrLen +
                       8 * (uint64_t)g->edgeArrLen;
    if (minimum > r->length - r->position) goto failed;
    value.node_ids = lb_read_alloc(r, g->nodeArrLen, sizeof(char *), 5);
    value.stage_ids = lb_read_alloc(r, g->stageArrLen, sizeof(char *), 5);
    value.goal_ids = lb_read_alloc(r, g->goalArrLen, sizeof(char *), 5);
    if (r->error) goto failed;
    if (read_ids(r, value.node_ids, g->nodeArrLen) ||
        read_ids(r, value.stage_ids, g->stageArrLen) ||
        read_ids(r, value.goal_ids, g->goalArrLen) ||
        !valid_ids(value.node_ids, g->nodeArrLen) ||
        !valid_ids(value.stage_ids, g->stageArrLen) ||
        !valid_ids(value.goal_ids, g->goalArrLen)) goto failed;
    if (alloc_array((void **)&g->nodeArr, g->nodeArrLen, sizeof(OPnode)) ||
        alloc_array((void **)&g->stageArr, g->stageArrLen, sizeof(OPstage)) ||
        alloc_array((void **)&g->edgeArr, g->edgeArrLen, sizeof(OPedge))) goto failed;
    for (uint32_t i = 0; i < g->nodeArrLen; ++i) {
        uint32_t parent = lb_read_u32(r);
        if (r->error || parent >= g->stageArrLen) goto failed;
        g->nodeArr[i].parent_stage = parent;
    }
    for (uint32_t i = 0; i < g->stageArrLen; ++i) {
        uint32_t parent = lb_read_u32(r);
        if (r->error || parent >= g->goalArrLen) goto failed;
        g->stageArr[i].parent_goal = parent;
    }
    for (uint32_t i = 0; i < g->edgeArrLen; ++i) {
        uint32_t bottom = lb_read_u32(r), top = lb_read_u32(r);
        if (r->error || bottom >= g->nodeArrLen || top >= g->nodeArrLen ||
            bottom == top) goto failed;
        g->edgeArr[i] = (OPedge){.bottom=bottom, .top=top};
    }
    *out = value;
    return 0;
failed:
    free_layout_request(&value);
    return 1;
}

int write_layout_request(lb_writer *w, const layout_request *request) {
    if (!w || !request || w->error || request->generation == 0 ||
        request->graph.generation != request->generation ||
        !valid_options(&request->options)) return 1;
    const graph_data *g = &request->graph;
    if (!valid_ids(request->node_ids, g->nodeArrLen) ||
        !valid_ids(request->stage_ids, g->stageArrLen) ||
        !valid_ids(request->goal_ids, g->goalArrLen) ||
        (g->nodeArrLen && !g->nodeArr) || (g->stageArrLen && !g->stageArr) ||
        (g->edgeArrLen && !g->edgeArr)) return 1;
    for (uint32_t i = 0; i < g->nodeArrLen; ++i)
        if (g->nodeArr[i].parent_stage >= g->stageArrLen) return 1;
    for (uint32_t i = 0; i < g->stageArrLen; ++i)
        if (g->stageArr[i].parent_goal >= g->goalArrLen) return 1;
    for (uint32_t i = 0; i < g->edgeArrLen; ++i)
        if (g->edgeArr[i].bottom >= g->nodeArrLen ||
            g->edgeArr[i].top >= g->nodeArrLen ||
            g->edgeArr[i].bottom == g->edgeArr[i].top) return 1;
    lb_write_bytes(w, REQUEST_MAGIC, sizeof(REQUEST_MAGIC));
    lb_write_u32(w, REQUEST_VERSION); lb_write_u32(w, 0);
    lb_write_u64(w, request->generation);
    write_options(w, &request->options);
    lb_write_u32(w, g->nodeArrLen); lb_write_u32(w, g->stageArrLen);
    lb_write_u32(w, g->goalArrLen); lb_write_u32(w, g->edgeArrLen);
    char *const *sections[] = {request->node_ids,request->stage_ids,request->goal_ids};
    uint32_t counts[] = {g->nodeArrLen,g->stageArrLen,g->goalArrLen};
    for (unsigned kind = 0; kind < 3; ++kind)
        for (uint32_t i = 0; i < counts[kind]; ++i) {
            size_t length = strlen(sections[kind][i]);
            lb_write_u32(w, (uint32_t)length);
            lb_write_bytes(w, sections[kind][i], length);
        }
    for (uint32_t i = 0; i < g->nodeArrLen; ++i)
        lb_write_u32(w, g->nodeArr[i].parent_stage);
    for (uint32_t i = 0; i < g->stageArrLen; ++i)
        lb_write_u32(w, g->stageArr[i].parent_goal);
    for (uint32_t i = 0; i < g->edgeArrLen; ++i) {
        lb_write_u32(w, g->edgeArr[i].bottom);
        lb_write_u32(w, g->edgeArr[i].top);
    }
    return w->error != 0;
}
