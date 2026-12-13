#pragma once

#include "../headers/network_simplex.h"

network_simplex_status solve_network_simplex_inequalities(const level_problem *problem,
                                                          network_simplex_result *out);
network_simplex_status solve_network_simplex_equalities(const level_problem *problem,
                                                        network_simplex_result *out);
