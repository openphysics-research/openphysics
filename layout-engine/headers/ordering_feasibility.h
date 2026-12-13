#pragma once

#include "ordering_constraints.h"

/* Topologically order all sibling-relation vertices with the same history/ID
 * preference as initialization. Caller supplies vertex_count output slots.
 * Filtering this order by parent gives each parent's feasible child order.
 * A failed solve may have written a prefix. No row projection is performed. */
ordering_status initial_ordering_vertices(const ordering_constraints *constraints,
                                            uint32_t *order);

/* Order the lifted sibling graphs and project their tree order into each row.
 * Return INFEASIBLE exactly when the supplied relations/history cannot coexist
 * with contiguous descendants and shared sibling orders in this representation.
 * Ready vertices prefer present history, then smaller previous ordinals, then
 * source IDs (helpers use prepared IDs). This is deterministic initialization,
 * not a minimum-displacement or crossing optimization.
 *
 * constraints must be successfully built and remain immutable. out must be
 * non-NULL and zero-initialized; failure leaves it untouched. The returned state
 * borrows constraints->problem, not constraints. Constraints may be released
 * while the state lives; the problem must outlive both. No node levels,
 * helper policy or dirt are changed.
 */
ordering_status initial_ordering_state(const ordering_constraints *constraints,
                                       ordering_state *out);

/* Check a structurally valid state against resolved relations and hierarchy.
 * Permutations/slice membership are already established by state construction
 * or a move. Return INFEASIBLE on a violated relation or hierarchy rule,
 * INVALID if the state belongs to a different problem, or NO_MEMORY.
 */
ordering_status check_ordering_feasibility(const ordering_constraints *constraints,
                                          const ordering_state *state);
