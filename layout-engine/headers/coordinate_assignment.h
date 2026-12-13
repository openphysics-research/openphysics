#pragma once

#include "layout_parameters.h"
#include "ordering.h"

/* Signed layout ticks: x rightwards, y upwards. Negative positions are valid. */
typedef struct { int64_t x, y; } coordinate_point;
typedef struct { int64_t width, height; } coordinate_size;
typedef struct {
    coordinate_point position; /* lower-left, in the root frame */
    coordinate_size size;
} coordinate_rect;
