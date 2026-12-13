#pragma once
#include "ordering.h"

/* Ordinal topology only. No pixels, node dimensions, headers or wire paths. */
#define PASSAGE_NONE UINT32_MAX
typedef enum { PASSAGE_OK, PASSAGE_INVALID, PASSAGE_NO_MEMORY,
               PASSAGE_RANGE, PASSAGE_INFEASIBLE } passage_status;
typedef enum { PASSAGE_NODE, PASSAGE_STAGE, PASSAGE_GOAL, PASSAGE_ROOT } passage_kind;
/* Counterclockwise boundary order, starting at the lower-left corner. */
typedef enum { PASSAGE_BOTTOM, PASSAGE_RIGHT, PASSAGE_TOP, PASSAGE_LEFT } passage_side;

typedef struct {
    const horizontal_order_result *order;
    const uint32_t *node_stage, *stage_goal;
    directed_graph_view graph; /* original edge identities; borrowed */
} passage_source;

typedef struct {
    passage_kind kind;
    uint32_t id, parent;
    uint32_t begin, end; /* event IDs; NONE for empty containers */
    uint32_t child_begin, child_end; /* slices of children */
    uint32_t cell_begin, cell_end; /* slices of cells; empty for nodes */
} passage_object;
typedef struct { int64_t row; uint32_t phase; } passage_event;
typedef struct {
    uint32_t scope, left, right; /* object IDs; NONE means that scope's wall */
    uint32_t begin, end; /* shared event IDs */
} passage_cell;

/* An interface joins two regions. Node regions are 0..node_count-1, passage
 * regions are node_count + cell index. A gate's degree-two vertex
 * is contracted: both halves have the same normal and direction cost,
 * and its interface ID retains the complete boundary crossing identity.
 * For ordinary links object=NONE; scope is the enclosing object. For gates,
 * object is the crossed child and scope its parent. Horizontal interfaces
 * have at=event and left/right object faces (NONE=scope wall); vertical gates
 * have lo/hi=event IDs. Endpoint intervals are symbolic sibling-face ordinals
 * on horizontal sides and event IDs on vertical sides, for cyclic ordering.
 */
typedef struct {
    uint32_t from, to, object, scope;
    passage_side side[2];
    uint32_t low[2], high[2];
    uint32_t at, left, right, lo, hi;
} passage_interface;

typedef struct {
    passage_source source; /* borrowed arrays must remain alive and unchanged */
    uint32_t object_count, root, event_count, cell_count, interface_count;
    uint32_t region_count, child_count;
    passage_object *objects; /* nodes, Stages, Goals, root, in authored ID order */
    passage_event *events;
    uint32_t *children, *node_rows;
    passage_cell *cells;
    passage_interface *interfaces;
    /* Each region's CCW walk contains dart IDs: 2*interface at from, +1 at to.
     * Twin is xor 1. No separate graph-edge/dart records are duplicated. */
    uint32_t *region_offsets, *region_darts;
} passage_graph;

/* Accepted authored permutations/membership are supplied by ordering. Build
 * shared sweep cells, links, and common-refinement gates.
 * Empty containers retain identity but no region. IDs/counts
 * must fit uint32_t (including doubled interface IDs). out is zero-initialized;
 * failures leave it untouched. Free resets all owned arrays and the record. */
passage_status build_passage_graph(const passage_source *source, passage_graph *out);
void free_passage_graph(passage_graph *graph);
