#pragma once
#include "directed_graph.h"
#include "layout_parameters.h"

/* One descendant node, aligned with dependencies.vertex_ids in the problem.
 * object is a LOCAL position in order/object_ids/span, not a source SCC ID.
 * level is fixed within that object; stage and goal are authored source IDs.
 */
typedef struct {
    uint32_t object;
    uint32_t stage;
    uint32_t goal;
    int64_t level;
} local_assignment_node;

/* Previous placement and retained-start permission.
 * Numeric history uses this call's local reference frame, contributes only
 * optional stability cost, and ignores dirty. Start-order history uses the
 * persistent comparison frame below; new objects must be dirty there.
 * A NULL history array means all objects are new.
 */
typedef struct {
    int64_t previous;
    unsigned char present;
    unsigned char dirty;
} assignment_history;

typedef struct {
    directed_graph_view order; /* borrowed DAG, endpoints are local object positions */
    const uint32_t *object_ids; /* order.vertex_count stable source IDs */
    subgraph_view dependencies; /* induced original node DAG, retaining edge IDs */
    const local_assignment_node *nodes; /* dependencies.vertex_count records */
    const assignment_history *history; /* borrowed, one per local object; optional */
    int64_t *span; /* owned: order.vertex_count entries; 0 for an empty object */
    /* Optional borrowed start-order history, independent of numeric history.
     * previous is the old canonical start in a persistent comparison frame.
     * A present, clean nonempty object retains its order/ties in that frame,
     * comparing current start - start_origins[object]. NULL origins means 0.
     * Dirty/new and empty objects add no retained-start constraint. A clean
     * absent nonempty record is invalid. Both histories may coexist.
     * The caller sets these fields after building and keeps them unchanged
     * until freeing; free_local_assignment_problem does not free them.
     */
    const assignment_history *start_history;
    const int64_t *start_origins;
} local_assignment_problem;

typedef enum {
    LOCAL_ASSIGNMENT_OK = 0,
    LOCAL_ASSIGNMENT_INVALID,
    LOCAL_ASSIGNMENT_NO_MEMORY,
    LOCAL_ASSIGNMENT_RANGE,
    LOCAL_ASSIGNMENT_INFEASIBLE
} local_assignment_status;

/*
 * Borrow the supplied local inputs and derive object spans. The order DAG and
 * dependency subgraph must already be valid. Dependency vertex IDs are sorted
 * ascending; nodes[i] describes dependencies.vertex_ids[i]. Every descendant
 * appears once, with its correct authored IDs and a valid fixed internal level
 * assignment. object_ids are unique within this call. The caller constructs
 * the complete required object order; this operation does not infer it from
 * dependency edges, repeat DAG/SCC analysis, or check child order validity.
 *
 * Check object positions and nonnegative levels, and require a level-0 member
 * in every nonempty object. span = max(level) + 1; empty objects have span 0
 * and must be isolated in order. Reject an unrepresentable span/allocation size
 * with RANGE. All arrays must be readable at their stated lengths; empty arrays
 * may be NULL. Borrowed arrays must remain alive and unchanged until freeing.
 * out must be non-NULL and zero-initialized. Failure leaves it untouched.
 * history is optional, borrowed in local object order. The chosen policy
 * consumes present previous values as optional stability targets.
 */
local_assignment_status build_local_assignment_problem(
    directed_graph_view order, const uint32_t *object_ids,
    subgraph_view dependencies, const local_assignment_node *nodes,
    const assignment_history *history,
    local_assignment_problem *out);

/* Release only the derived spans and reset; all supplied arrays stay alive. */
void free_local_assignment_problem(local_assignment_problem *problem);

typedef struct {
    uint32_t object_count;
    int64_t *offsets; /* owned: one start per local object, including empty ones */
    int64_t origin; /* add to normalized offsets to recover the input frame */
} local_assignment_result;

/*
 * Drop-in local policy boundary; no policy/solver is implemented by this module.
 * The caller supplies a successful problem and already-loaded parameters.
 * Return offsets without changing the problem or any fixed internal level.
 *
 * On success object_count == problem->order.vertex_count, offsets >= 0, and
 * every order arc a->b satisfies offsets[b] >= offsets[a] + span[a]. Empty
 * objects have offset 0; the minimum nonempty-object offset is 0. With no
 * descendants, all offsets are 0. Each offset + span must fit int64_t, so the
 * enclosing inclusive span is representable. A descendant's composed level is
 * offsets[nodes[i].object] + nodes[i].level.
 *
 * Results must be deterministic for identical inputs/parameters. Scoring and
 * tie policy belong to the chosen method, never to recursive composition.
 * The initial policy is dependency length plus Goal span, with an optional
 * absolute-displacement penalty on objects with history. Zero weights
 * do not relax ordering. Signed solver arithmetic must
 * be checked, returning RANGE rather than wrapping. The selected initial
 * objective is bounded. A conflicting retained-start selection may return
 * INFEASIBLE without relaxing it. Retained start-order history
 * preserves comparisons of offsets[i] - start_origins[i], allowing starts
 * and gaps to change as object spans change. Old ties remain equal; distinct
 * old starts stay at least one unit apart. Actual order arcs still use spans.
 * Rebase the enclosing object's prior start by this origin before its solve.
 *
 * out must be zero-initialized. Success transfers the offset allocation to
 * the caller; any failure frees partial work and leaves out untouched.
 * The recursion computes parent summaries and final per-level node arrays.
 */
typedef local_assignment_status (*local_assignment_policy)(
    const local_assignment_problem *problem, const layout_parameters *parameters,
    local_assignment_result *out);

void free_local_assignment_result(local_assignment_result *result);
