#pragma once
#include "request.h"
#include "display.h"
#include "../headers/passage_identity.h"

/* Owns one immutable generation. A loaded pipeline is a prior-only view:
 * analysis, levels/order, shape and identity reuse inputs. It omits
 * diagnostics and the LP/solver certificate, which no next solve consumes.
 * Display geometry is independent and complete. */
typedef struct {
    layout_request request;
    layout_display display;
    layout_pipeline_result *pipeline;
    passage_metric_identities identities;
    metric_basis *basis;
    metric_solver_stats stats; /* current invocation only, not persistent */
} layout_generation;

/* Readers/builders require zero-initialized outputs and publish only on
 * success. read consumes an entire generation; request/display readers are
 * composable section readers whose enclosing caller checks exact length.
 * These codecs accept/emit transient OPWORK02, not the persisted OPGENR02
 * envelope. The host verifies/removes disk checksums before invoking the
 * engine, and adds them when publishing output; payloads are identical. */
int read_layout_generation(lb_reader *reader, layout_generation *out);
int write_layout_generation(lb_writer *writer, const layout_generation *generation);
/* next contains a valid request and no computed outputs. Old remains intact.
 * No coordinate pins, retries or layout-policy changes are introduced. */
int solve_layout_generation(layout_generation *next, const layout_generation *old,
                              layout_pipeline_error *error);
void free_layout_generation(layout_generation *generation);

/* File boundary: bounded whole-file input and plain output to a caller-owned
 * work file. A write error may leave partial output. The caller owns validation,
 * permissions, durable publication, cleanup and protection of any previous
 * generation. */
/* out is initially zeroed; buffers are owned and freed with lb_free_writer. */
int load_layout_bytes(const char *path, lb_writer *out);
int save_layout_bytes(const char *path, const lb_writer *bytes);
