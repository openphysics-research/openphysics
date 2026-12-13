#pragma once
#include "level_problem.h"
#include "local_assignment.h"

/* Own the first policy's numeric encoding and its auxiliary-variable labels.
 * Object variable i is local object position i, including empty objects.
 * Goal g has lower variable object_count + 2*g and upper variable lower + 1;
 * goal_ids[g] is its authored ID. Only Goals with selected nodes are included,
 * in ascending ID order. Original object IDs remain in the local input.
 */
typedef struct {
    level_problem numeric;
    uint32_t object_count;
    uint32_t goal_count;
    uint32_t *goal_ids; /* goal_count entries, owned */
    uint32_t reference; /* numeric origin variable, UINT32_MAX when unnecessary */
    int64_t reference_level; /* value subtracted from supplied history before encoding */
} linear_assignment_problem;

/*
 * Encode a successful, unchanged local_assignment_problem with loaded weights.
 * Input pointers are readable and remain caller-owned; no input arrays are
 * retained after return. out must be non-NULL and zero-initialized.
 *
 * Constraints start with order arcs in their original order, minimum span[a].
 * Each nonempty (Goal,object) intersection then contributes L->object with
 * minimum -min(local level), and object->U with minimum max(local level),
 * sorted by authored Goal ID then local object position. These constraints
 * remain even when weights are zero. No original dependency edge adds a new
 * hard constraint; the supplied object order already includes its precedence.
 *
 * Each selected original edge u->v contributes w*(s[obj(v)]-s[obj(u)]) to
 * coefficients and w*(local(v)-local(u)) to the constant, including internal
 * child edges and parallel edges. Unselected source edges are ignored. Each
 * Goal contributes alpha*(U-L); the inclusive span's +1 is omitted, as in the
 * working objective. Tight Goal bounds make the numeric score equal to that
 * objective on composed node levels. With zero alpha, auxiliary bounds need
 * not be tight; diagnostics must use actual node levels.
 *
 * Previously placed nonempty objects add lower/upper bounds around both the
 * object and its previous value, with costs -stability_weight/+stability_weight.
 * Numeric history's dirty flag is ignored. Omit these variables and constraints
 * at weight zero. Subtract the minimum participating previous
 * value before encoding, so a common shift produces identical numeric input.
 * reference_level restores that input frame after solving.
 *
 * Independent start_history selects present, clean nonempty objects. Sort
 * them by previous then local object position. Equal previous starts add a
 * native equality s[member]-s[representative] = origin[member]-origin[rep].
 * Each successive distinct group adds one representative lower bound with
 * minimum 1 + origin[next]-origin[previous]. Origins are start_origins, or 0
 * when NULL. These constraints preserve order/ties of corrected starts, not
 * old numeric gaps or predecessor spans. New/dirty/empty objects are omitted;
 * clean absent nonempty records return INVALID. With K selected objects,
 * preparation takes O(object_count + K log K) time and O(K) storage. For K>0,
 * exactly K-1 rows are added. Retained starts add no objective coefficients.
 * Omitting start_history preserves the existing numeric encoding exactly.
 *
 * This operation neither solves nor normalizes. Empty object variables are
 * isolated and have zero cost. A later policy normalizes nonempty starts,
 * gives empty objects offset 0, and checks representable composed spans.
 * Counts, allocations, coefficients and the constant use checked arithmetic;
 * RANGE includes unsupported intermediate sums/products even if later terms
 * could cancel. Failure frees partial work and leaves out untouched.
 */
local_assignment_status build_linear_assignment_problem(
    const local_assignment_problem *local, const layout_parameters *parameters,
    linear_assignment_problem *out);

void free_linear_assignment_problem(linear_assignment_problem *problem);
