#pragma once
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
#include "network_simplex.h"

typedef struct { unsigned char bytes[16]; } metric_key;
typedef struct metric_basis metric_basis;

typedef struct {
    uint64_t matched_nodes, matched_arcs;
    uint64_t flow_nodes, flow_arcs, selected_rows, gadgets;
    uint64_t blocks, components, cost32_blocks, cost64_blocks;
    uint64_t pivots, zero_pivots, nonzero_pivots;
    int resumed;
} metric_solver_stats;

/* Minimize a borrowed numeric problem in process. keys has variable_count
 * entries. Nonzero keys are semantic correspondence hints, compared in full;
 * each retained equality class uses its lexicographically smallest nonzero
 * key. All-zero keys are permitted only for eliminated max-gadget classes.
 * Nonzero class keys must be distinct. No input pointer is retained.
 *
 * Equalities, strongest parallel rows, compact max gadgets, independent weak
 * components and articulation blocks are reduced exactly. Block costs use
 * int32_t where their checked artificial/potential guard permits, otherwise
 * int64_t. The selected candidate-list pivoting and forest repair are retained.
 * prior is an optional read-only hint; it never pins coordinates. Returned
 * levels and both dual arrays certify the FULL original problem and normalize
 * each full weak component to minimum zero, as in network_simplex.h.
 * Result pivots count compact-flow pivots. Result degenerate_pivots and stats
 * zero_pivots count pivots with zero entering-arc flow change in that encoding.
 *
 * out and *next must be zero/NULL on entry. On success out owns malloc arrays
 * (free_network_simplex_result), and *next owns a basis (free_metric_basis).
 * On failure neither is changed. stats may be NULL; otherwise it is filled
 * with counters collected before failure. Invalid endpoints/keys and
 * unsupported dimensions return RANGE. Arithmetic is bounded before entering
 * LEMON, and original levels, duals and the objective are checked. C++
 * exceptions cannot cross this C boundary. No metric-file or text
 * serialization occurs here.
 */
network_simplex_status solve_metric_problem(const level_problem *problem,
                                           const metric_key *keys,
                                           const metric_basis *prior,
                                           network_simplex_result *out,
                                           metric_basis **next,
                                           metric_solver_stats *stats);

typedef enum {
    METRIC_BASIS_OK = 0,
    METRIC_BASIS_NO_MEMORY,
    METRIC_BASIS_INVALID,
    METRIC_BASIS_IO_ERROR
} metric_basis_status;

/* Read/write the bounded little-endian INCSTA03/04 binary forest formats with
 * 16-byte fingerprints. Old 32-byte formats are rejected.
 * Load validates dimensions, keys and tree topology,
 * leaves *out unchanged on failure, and returns one owned basis on success.
 * Save writes/closes the caller's work file; errors can leave partial output.
 * The caller owns permissions, durable publication and cleanup. Pre-create
 * the work file when private permissions are needed. These functions do not
 * solve or publish geometry. The caller chooses when to persist a result.
 */
metric_basis_status load_metric_basis(const char *path, metric_basis **out);
metric_basis_status save_metric_basis(const char *path, const metric_basis *basis);
/* Same codec for an enclosing application generation. encode returns malloc
 * bytes (caller frees); decode copies all retained state. Outputs are unchanged
 * on failure; *bytes and *out must initially be NULL. No filesystem operations. */
metric_basis_status encode_metric_basis(const metric_basis *basis,
                                        unsigned char **bytes, size_t *length);
metric_basis_status decode_metric_basis(const unsigned char *bytes, size_t length,
                                        metric_basis **out);
void free_metric_basis(metric_basis *basis);

#ifdef __cplusplus
}
#endif
