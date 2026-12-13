#pragma once

#include "local_ordering.h"
#include "scc.h"

/* Construction budgets, not solver cutoffs. Counts are evaluated in uint64_t
 * before allocation. A zero limit permits only zero work/storage of its kind.
 */
typedef struct {
    uint32_t pair_cells, incidence_pairs, graph_arcs;
} ordering_preference_limits;

/* Own a dense row-major child_count squared table. cost[a*k+b] is the
 * weighted crossing contribution when child a precedes b; diagonal is zero.
 * These costs omit constant crossings within individual child blocks.
 * lower_bound is the sum of each unordered pair's cheaper direction;
 * initial_cost scores the input's feasible seed against this same objective.
 */
typedef struct {
    uint32_t child_count;
    uint64_t *cost;
    uint64_t lower_bound, initial_cost;
} local_ordering_costs;

/* Own the combined graph, its SCC partition, topological component order,
 * and a feasible candidate. The first hard_count edges copy input precedences
 * (including duplicates). Remaining edges point in the strictly cheaper
 * direction. Their penalty is the difference of the two pair costs; tied
 * pairs add no soft edge. Hard edges have no numeric penalty.
 *
 * The candidate concatenates SCCs topologically, retaining seed order inside
 * each SCC. This minimizes all cross-SCC costs; internal optimization is still
 * pending. optimal is true exactly when every SCC is a singleton (also for
 * the empty graph), proving cost == the pairwise lower bound. In that case an
 * already optimal seed is retained, with matching component_order.
 * These are ordering-preference SCCs, not semantic graph SCCs or containers.
 */
typedef struct {
    uint32_t child_count, edge_count, hard_count;
    directed_edge *edges;
    scc_result components;
    uint32_t *component_order, *order;
    uint32_t nontrivial_count, largest_component;
    uint64_t cost;
    int optimal;
} ordering_preferences;

ordering_preference_limits default_ordering_preference_limits(void);

/* Score a supplied full permutation using an already built pair table.
 * No candidate search or feasibility check. RANGE leaves *out untouched. */
local_ordering_status score_local_ordering_costs(const local_ordering_costs *costs,
                                                const uint32_t *order, uint64_t *out);

/* Input follows local_ordering.h, including a feasible seed. Read each
 * unordered incidence pair once; coincident positions/same child contribute
 * nothing. Check additions and size arithmetic; reject overflow with RANGE.
 * LIMIT is a deliberate skipped construction, not infeasibility.
 * out is non-NULL/zero-initialized; failure leaves inputs and out untouched.
 */
local_ordering_status build_local_ordering_costs(const local_ordering_problem *problem,
                                                ordering_preference_limits limits,
                                                local_ordering_costs *out);

/* Costs must be successfully built for this same unchanged local problem.
 * Only limits.graph_arcs is used here. Tarjan acts on hard AND soft arcs.
 * The feasible seed establishes that hard arcs alone are acyclic; cyclic
 * combined SCCs are unresolved optimization problems, not infeasible inputs.
 * Output arrays are independent of problem/costs and survive their release.
 * The failure/ownership conventions above apply here too.
 */
local_ordering_status build_ordering_preferences(const local_ordering_problem *problem,
                                                 const local_ordering_costs *costs,
                                                 ordering_preference_limits limits,
                                                 ordering_preferences *out);
void free_local_ordering_costs(local_ordering_costs *costs);
void free_ordering_preferences(ordering_preferences *preferences);
