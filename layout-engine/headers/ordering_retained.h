#pragma once
#include "ordering.h"

/* Materialize the unique authored order when every supplied history entry is
 * present and clean. Row levels may have changed; node comparison frames were
 * already established by build_layout_start_order_horizontal_history. No extra
 * ordering relations are supported here. Distinct ordinals within each comparison frame are a
 * producer precondition. Multiple independent clean node-history chains in one
 * current Stage/row do not determine a unique order and return *fixed=0.
 * Helpers have no downstream placement meaning and are omitted.
 *
 * If any entry is new/dirty, return OK with *fixed=0 and leave out untouched.
 * Otherwise return an owned projection with *fixed=1. Inputs have the same valid
 * DAG/membership/level contract as ordering_source. O((N+S+G) log(N+S+G)) time,
 * linear storage. out is zero-initialized; failure leaves it untouched. */
ordering_status retain_horizontal_order(const ordering_source *source, horizontal_order_result *out,
                                        int *fixed);
