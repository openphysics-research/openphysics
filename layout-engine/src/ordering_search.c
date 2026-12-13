#include "../headers/ordering_search.h"

ordering_search_options default_ordering_search_options(void){
    return (ordering_search_options){.sweep_limit = 8, .candidate_limit = 4096};
}

void free_ordering_search_result(ordering_search_result *result){
    if (!result) return;
    free_ordering_state(&result->state);
    *result = (ordering_search_result){0};
}
