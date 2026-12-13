#define _POSIX_C_SOURCE 200809L

#include "../headers/timing.h"

#include <limits.h>
#include <time.h>
#ifdef _WIN32
#include <windows.h>

static int read_wall_clock(int64_t *out){
    LARGE_INTEGER counter, frequency;
    if (!QueryPerformanceCounter(&counter) || !QueryPerformanceFrequency(&frequency) ||
        counter.QuadPart < 0 || frequency.QuadPart <= 0) return 0;
    __extension__ typedef unsigned __int128 Wide;
    Wide nanoseconds = (Wide)counter.QuadPart * 1000000000U / (uint64_t)frequency.QuadPart;
    if (nanoseconds > INT64_MAX) return 0;
    *out = (int64_t)nanoseconds;
    return 1;
}

#else

static int read_wall_clock(int64_t *out){
    struct timespec value;
    if (clock_gettime(CLOCK_MONOTONIC, &value) != 0 || value.tv_sec < 0 || value.tv_nsec < 0 || value.tv_nsec >= 1000000000L)
        return 0;
    if ((uintmax_t)value.tv_sec > (uintmax_t)INT64_MAX / 1000000000U) return 0;
    int64_t seconds = (int64_t)value.tv_sec * 1000000000;
    if ((int64_t)value.tv_nsec > INT64_MAX - seconds) return 0;
    *out = seconds + value.tv_nsec;
    return 1;
}
#endif

void timing_sample_now(timing_sample *out){
    if (!out) return;
    *out = (timing_sample){0};
    out->wall_valid = (unsigned char)read_wall_clock(&out->wall_ns);
}

static int elapsed(int64_t start, int64_t end, double *milliseconds){
    if (end < start) return 0;
    *milliseconds = (double)(end - start) / 1000000.0;
    return 1;
}

timing_measure timing_elapsed(timing_sample start, timing_sample end){
    timing_measure result = {.wall_valid = 1};
    if (!start.wall_valid || !end.wall_valid || !elapsed(start.wall_ns, end.wall_ns, &result.wall_ms))
        result.wall_valid = 0;
    return result;
}
