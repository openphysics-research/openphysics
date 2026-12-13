#pragma once
#include "passage_routes.h"

/* Operations consume matching, intact outputs of their preceding producers.
 * Arrays are readable at the stated lengths; IDs and CSR slices are valid.
 * out is non-NULL and zero-initialized. Failure leaves it untouched; free
 * functions release owned arrays and reset the record. */

typedef enum { PASSAGE_CORNER, PASSAGE_ATTACHMENT, PASSAGE_CROSSING,
               PASSAGE_BEND, PASSAGE_CUT } passage_vertex_kind;
typedef struct {
    passage_vertex_kind kind;
    passage_side side; /* corners and attachments */
    uint32_t slot; /* attachment: global index in passage_wire_order.wires */
} passage_vertex;
typedef struct { uint32_t from, to, wire; } passage_edge; /* NONE for boundary */
typedef struct { uint32_t wire, edge_begin, edge_end; } passage_strand;
typedef struct {
    uint32_t boundary_count, vertex_count, edge_count, strand_count, face_count;
    passage_vertex *vertices;
    passage_edge *edges; /* boundary cycle first, then consecutive strand pieces */
    passage_strand *strands;
    uint32_t *rotation_offsets, *rotation_darts; /* CCW, twins xor 1 */
    uint32_t *face_offsets, *face_darts, *dart_face; /* outer face contains dart 1 */
    uint32_t outer_face;
} passage_disk;
typedef struct {
    uint32_t disk_count; /* indexed by graph region ID */
    passage_disk *disks;
    uint64_t crossing_count, vertex_count, edge_count, face_count;
} passage_subdivision;

passage_status subdivide_passage_wires(const passage_graph *graph,
    const passage_wire_order *order, passage_subdivision *out);
void free_passage_subdivision(passage_subdivision *subdivision);

typedef struct {
    uint32_t *turn_offsets; /* edge_count+1: ordered quarter-turn words */
    int8_t *turns; /* each entry is +1 or -1; opposite bends do not cancel */
    unsigned char *directions; /* outgoing direction per dart, E=0,N=1,W=2,S=3 */
} passage_disk_shape;
typedef struct {
    uint32_t disk_count;
    passage_disk_shape *disks;
    uint64_t bends, pivots;
    uint32_t reused_disks; /* exact local matches; pivots counts only new work */
} passage_shape;

/* Fixed angles, straight-through crossing vertices, min-cost face flow.
 * Reuses the network simplex through the dual difference-constraint problem.
 * Checks its primal/dual certificate before decoding any shape. */
passage_status solve_passage_shape(const passage_subdivision *subdivision,
                                 passage_shape *out);
/* Optional preceding subdivision and intact solve_passage_shape[_after]
 * output (not a subsequently refined/mutated shape). Match the local
 * rotation system, faces, edge endpoints and vertex kinds/sides exactly.
 * Wire IDs, slots and strands do not enter bend selection. Thus an identical
 * local problem may reuse a shape even in a different region. Copied output
 * owns its arrays; neither generation borrows the other. NULL previous inputs
 * select the ordinary solve. Hashes only index candidates; full comparison
 * decides reuse. Cost: linear input scans plus O(D log D) indexing for D old
 * disks, full comparisons within matching hash buckets, output copies for
 * hits, ordinary shape solves for misses. The temporary index is O(D) memory.
 */
passage_status solve_passage_shape_after(const passage_subdivision *subdivision,
    const passage_subdivision *previous, const passage_shape *previous_shape,
    passage_shape *out);
void free_passage_shape(passage_shape *shape);

typedef struct {
    uint32_t from, to, wire; /* NONE for boundary and auxiliary cuts */
    unsigned char direction;
} passage_segment;
typedef struct {
    uint32_t vertex_count, segment_count, path_count, face_count;
    passage_vertex *vertices;
    passage_segment *segments;
    /* Path slices contain directed consecutive segments. First disk.edge_count
     * paths correspond to its edges, additional paths are invisible cuts. */
    uint32_t *path_offsets;
    uint32_t *face_offsets, *face_vertices; /* combinatorial rectangular tiles, including collinear points */
    uint32_t boundary_segment_count; /* initial segment prefix; includes boundary splits */
} passage_mesh;
typedef struct { uint32_t disk_count; passage_mesh *disks; uint64_t cuts; } passage_rectangles;

/* Expand selected bends and apply the reflex/convex/convex ear dissection.
 * Does not add wire bends or change crossings/port order. No geometry enters. */
passage_status dissect_passage_faces(const passage_subdivision *subdivision,
    const passage_shape *shape, passage_rectangles *out);
void free_passage_rectangles(passage_rectangles *rectangles);
