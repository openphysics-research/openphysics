#include "../headers/level_problem.h"

#include <stdlib.h>

void free_level_problem(level_problem *problem){
    if (problem == NULL) return;
    free(problem->constraints);
    free(problem->cost);
    free(problem->equalities);
    *problem = (level_problem){0};
}
