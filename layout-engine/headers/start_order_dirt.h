#pragma once
#include "local_assignment.h"

/* Select compatible retained starts for a successful local problem, after its
 * child spans and origins are final. history is separate from numeric stability
 * targets;
 * NULL means all new/dirty. Copy it to out (exact aliasing is allowed), keeping
 * supplied dirt. Clean, present, nonempty objects with equal previous starts
 * collapse into one vertex; other objects retain separate vertices. Include
 * every current mandatory arc and the chain of distinct historical groups.
 * Release every historical member in a nontrivial SCC or one with a mandatory
 * self-loop. Equal-start membership alone does not create a conflict.
 *
 * This is sufficient, conservative permission selection, including signed
 * start_origins; it does not seek minimum dirt or inspect constraint weights.
 * Rebuilding the surviving group chain shortcuts paths in the original chain.
 * Any cycle touching a surviving group would therefore have put that group
 * in a released SCC. Expanding released groups leaves only the original DAG
 * there. The resulting retained comparisons are feasible over unbounded
 * integers; the encoder/solver still report arithmetic range failures.
 *
 * No levels are assigned and no retry is needed. O(V+E+K log K) time and
 * O(V+E+K) scratch for K selected members. out has V entries; released is
 * optional and counts newly released members. Failure leaves both untouched.
 * A clean absent nonempty history entry is INVALID. */
local_assignment_status select_start_order_dirt(
    const local_assignment_problem *problem, const assignment_history *history,
    assignment_history *out, uint32_t *released);
