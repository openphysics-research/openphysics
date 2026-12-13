#pragma once
#include "local_assignment.h"

/*
 * Initial local_assignment_policy: encode weighted dependency length plus
 * Goal range, solve by network simplex, and return normalized object offsets.
 * Inputs follow the successful, unchanged local problem / loaded parameter
 * contract. No file I/O or recursive composition is performed here.
 *
 * Recover anchored values in the supplied input frame, then subtract one
 * common minimum over nonempty object starts and retain it as result.origin.
 * With no history constraints, origin is zero (the fresh-layout convention).
 * Set empty starts
 * to zero, and require each offset + span to fit int64_t. The solver's
 * deterministic tie choices are retained; no balancing pass is added.
 *
 * Encoder and solver allocation/range failures retain their status. Solver
 * infeasibility returns INFEASIBLE without releasing clean constraints;
 * unboundedness means INVALID for this policy's bounded objective.
 * Checked intermediate or objective arithmetic can return RANGE even when
 * the final offsets alone would fit.
 *
 * out is non-NULL and zero-initialized. Success owns exactly one offset per
 * local object; free it with free_local_assignment_result. No input pointer
 * is retained. Failure frees all temporary work and leaves out untouched.
 */
local_assignment_status assign_levels_simplex(
    const local_assignment_problem *problem, const layout_parameters *parameters,
    local_assignment_result *out);
