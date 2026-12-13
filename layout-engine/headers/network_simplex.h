#pragma once
#include "level_problem.h"

typedef enum {
    NETWORK_SIMPLEX_OK = 0,
    NETWORK_SIMPLEX_INFEASIBLE,
    NETWORK_SIMPLEX_UNBOUNDED,
    NETWORK_SIMPLEX_NO_MEMORY,
    NETWORK_SIMPLEX_RANGE
} network_simplex_status;

typedef struct {
    uint32_t variable_count;
    uint32_t constraint_count;
    int64_t *levels; /* owned, one per input variable */
    int64_t *dual; /* owned, one nonnegative value per input constraint */
    uint32_t equality_count;
    int64_t *equality_dual; /* owned, one signed value per input equality */
    int64_t objective; /* constant plus inequality and equality dual terms */
    uint64_t pivots;
    uint64_t degenerate_pivots; /* zero level steps here; zero flow steps when
                                * produced by metric_solver.h */
} network_simplex_result;

/*
 * Minimize the supplied numeric problem by network simplex. Input arrays are
 * readable at their stated lengths, endpoints are valid variable IDs, and
 * inputs remain unchanged during the call. Empty arrays may be NULL. No input
 * pointer is retained. out is non-NULL and zero-initialized; failure frees
 * partial work and leaves out untouched.
 *
 * Minimum differences and equality offsets may be signed. Explicit equalities
 * are substituted through a checked spanning forest. In this reduced view,
 * parallel bounds retain only the greatest minimum (earliest input row on
 * ties), in original row order, before the difference-inequality simplex runs.
 * Discarded input rows receive zero dual. Inconsistent equality cycles are
 * INFEASIBLE. Disconnected graphs, parallel constraints, self constraints, and
 * feasible directed cycles are supported. Positive-sum constraint cycles are
 * INFEASIBLE. A feasible problem with no finite minimum is UNBOUNDED, including
 * a nonzero cost sum within a weak constraint component.
 *
 * Success returns integer levels satisfying every minimum difference and exact
 * equality, plus a dual certificate: incoming inequality/equality dual minus
 * outgoing inequality/equality dual equals cost[v]. Inequality duals are
 * nonnegative; equality duals are signed. Every inequality with positive dual
 * is tight. These establish optimality, whose value is constant plus the
 * minimum-difference terms and equality-offset terms times their duals.
 * Normalize each weak component of the FULL constraint graph to minimum level
 * zero; no authored hierarchy or child-span normalization is performed here.
 *
 * Initialization and pivots are deterministic for identical input arrays.
 * Bland's dual-simplex rule chooses the lowest-index negative-flow tree edge,
 * then the minimum-slack eligible edge, breaking ties by constraint index.
 * No iteration cap or occupancy balancing is applied.
 *
 * Signed 64-bit arithmetic is checked, including intermediate levels, slacks,
 * subtree sums, dual values, normalization, and objective accumulation. RANGE
 * can precede infeasibility/unboundedness classification, or arise before later
 * cancellation. Output certificates and normalized levels must fit int64_t.
 */
network_simplex_status solve_network_simplex(const level_problem *problem,
                                           network_simplex_result *out);

void free_network_simplex_result(network_simplex_result *result);
