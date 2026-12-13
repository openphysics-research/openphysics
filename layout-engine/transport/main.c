#include "generation.h"
#include "../headers/timing.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#ifdef _WIN32
#include <windows.h>
#include <stdlib.h>
#endif

static int load_generation(const char *path, layout_generation *out) {
    lb_writer bytes = {0};
    if (load_layout_bytes(path, &bytes)) return 1;
    lb_reader reader = {bytes.data, bytes.length, 0, 0};
    int failed = read_layout_generation(&reader, out);
    lb_free_writer(&bytes);
    return failed;
}

static int layout_main(int argc, char **argv) {
    layout_generation next = {0}, previous = {0};
    lb_writer input = {0}, output = {0};
    int failed = 1;
    const char *destination = NULL;
    timing_sample begin, end;
    timing_sample_now(&begin);
    if (argc == 3 && !strcmp(argv[1], "defaults")) {
        next.request.generation = next.request.graph.generation = 1;
        next.request.graph.format_version = 2;
        next.request.options = default_layout_pipeline_options();
        if (write_layout_request(&output, &next.request)) goto done;
        destination = argv[2];
    } else if (argc == 4 && !strcmp(argv[1], "roundtrip")) {
        if (load_generation(argv[2], &next) || write_layout_generation(&output, &next)) goto done;
        destination = argv[3];
    } else if ((argc == 4 || argc == 5) && !strcmp(argv[1], "run")) {
        if (load_layout_bytes(argv[2], &input)) goto done;
        lb_reader reader = {input.data, input.length, 0, 0};
        if (read_layout_request(&reader, &next.request) || reader.position != reader.length) goto done;
        lb_free_writer(&input);
        if (argc == 5 && load_generation(argv[4], &previous)) goto done;
        layout_pipeline_error error = {0};
        if (solve_layout_generation(&next, argc == 5 ? &previous : NULL, &error)) {
            fprintf(stderr, "layout failed in %s (status %d)\n",
                    layout_pipeline_phase_name(error.phase), error.status);
            goto done;
        }
        if (write_layout_generation(&output, &next)) goto done;
        destination = argv[3];
    } else {
        fprintf(stderr, "usage: %s defaults REQUEST\n"
                        "       %s run REQUEST OUTPUT_WORK [PREVIOUS_WORK]\n"
                        "       %s roundtrip WORK OUTPUT_WORK\n", argv[0], argv[0], argv[0]);
        goto done;
    }
    if (save_layout_bytes(destination, &output)) goto done;
    timing_sample_now(&end);
    timing_measure elapsed = timing_elapsed(begin, end);
    printf("{\"generation\":\"%" PRIu64 "\",\"bytes\":%zu,\"total_ms\":%.3f,"
           "\"resumed\":%d,\"pivots\":%" PRIu64 ",\"zero_pivots\":%" PRIu64 ","
           "\"nonzero_pivots\":%" PRIu64 ",\"matched_nodes\":%" PRIu64 ","
           "\"matched_arcs\":%" PRIu64 ",\"reused_regions\":%u,\"reused_local_coordinates\":%u,"
           "\"shape_reused_disks\":%u,\"shape_pivots\":%" PRIu64 "}\n",
           next.request.generation, output.length, elapsed.wall_ms,
           next.stats.resumed, next.stats.pivots, next.stats.zero_pivots, next.stats.nonzero_pivots,
           next.stats.matched_nodes, next.stats.matched_arcs, next.identities.reused_regions,
           next.identities.reused_local_coordinates, next.pipeline ? next.pipeline->shape.reused_disks : 0,
           next.pipeline ? next.pipeline->shape.pivots : 0);
    failed = 0;
done:
    if (failed) fputs("layout transport failed; no fallback layout was attempted\n", stderr);
    lb_free_writer(&input); lb_free_writer(&output);
    free_layout_generation(&next); free_layout_generation(&previous);
    return failed;
}

#ifdef _WIN32
/* The CLI and its file boundary both use UTF-8 internally. Windows supplies
   Unicode arguments directly; the active ANSI code page must not alter paths. */
int wmain(int argc, wchar_t **wide_argv) {
    char **argv = calloc((size_t)argc + 1, sizeof(*argv));
    if (!argv) return 1;
    int failed = 1;
    for (int i = 0; i < argc; ++i) {
        int count = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide_argv[i], -1,
                                        NULL, 0, NULL, NULL);
        if (!count || !(argv[i] = malloc((size_t)count)) ||
            !WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, wide_argv[i], -1,
                                 argv[i], count, NULL, NULL)) goto done;
    }
    failed = layout_main(argc, argv);
done:
    for (int i = 0; i < argc; ++i) free(argv[i]);
    free(argv);
    return failed;
}
#else
int main(int argc, char **argv) { return layout_main(argc, argv); }
#endif
