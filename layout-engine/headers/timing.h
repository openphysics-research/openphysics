#pragma once

#include <stdint.h>

/* A wall-clock sample. A failed clock read leaves it invalid, and a measure
 * taken from an invalid sample is invalid with zero milliseconds. */
typedef struct {
    int64_t wall_ns;
    unsigned char wall_valid;
} timing_sample;

typedef struct {
    double wall_ms;
    unsigned char wall_valid;
} timing_measure;

void timing_sample_now(timing_sample *out);
timing_measure timing_elapsed(timing_sample start, timing_sample end);
