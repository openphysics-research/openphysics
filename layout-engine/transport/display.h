#pragma once
#include "binary.h"
#include "../headers/layout_pipeline.h"

/* Renderer payload, independent of private resume data. Coordinates are exact
 * signed ticks, x right and y up. Object indices: nodes, Stages, Goals, root.
 * Edge slices follow original dependency -> dependent orientation. The builder
 * retains endpoints, bends and reversals, omitting duplicate/straight-through
 * subdivision vertices. It does not change private checkpoint geometry. */
typedef struct {
    uint64_t generation;
    uint32_t nodes, stages, goals, edges, point_count;
    coordinate_rect *objects;
    unsigned char *present;
    uint32_t *edge_offsets;
    coordinate_point *points;
} layout_display;
/* out is zero-initialized; failure leaves it intact. The writer consumes an
 * intact successful builder/reader result, not arbitrary pointer arrays. */
int build_layout_display(uint64_t generation, const layout_pipeline_result *result,
                          layout_display *out);
int read_layout_display(lb_reader *reader, layout_display *out);
int write_layout_display(lb_writer *writer, const layout_display *display);
void free_layout_display(layout_display *display);
