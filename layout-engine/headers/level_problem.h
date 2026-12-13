#pragma once
#include <stdint.h>

/* x[target] - x[source] >= minimum. minimum may be negative. */
typedef struct {
    uint32_t source;
    uint32_t target;
    int64_t minimum;
} level_constraint;

/* x[target] - x[source] == offset. offset may be negative. */
typedef struct {
    uint32_t source;
    uint32_t target;
    int64_t offset;
} level_equality;

/* Numeric input for level optimization, with no graph-hierarchy vocabulary.
 * Minimize constant + sum(cost[v] * x[v]) over integer variables satisfying
 * every constraint. Variable IDs are in [0, variable_count). All arrays are
 * owned, and empty arrays may be NULL. This type does not assert feasibility,
 * boundedness, or a normalization convention for arbitrary numeric problems.
 * Evaluating or solving it requires checked signed arithmetic.
 */
typedef struct {
    uint32_t variable_count;
    uint32_t constraint_count;
    level_constraint *constraints; /* constraint_count entries */
    int64_t *cost; /* variable_count coefficients; may be negative */
    int64_t constant; /* does not affect the minimizing assignment */
    uint32_t equality_count;
    level_equality *equalities; /* equality_count entries */
} level_problem;

void free_level_problem(level_problem *problem);
