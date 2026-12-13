#include <stdlib.h>

#include "../headers/data_structures.h"

void free_index_remap(index_remap *value){
    if (value == NULL) {
        return;
    }

    free(value->old_to_working);
    *value = (index_remap){0};
}

void free_graph_data(graph_data *value){
    if (value == NULL) {
        return;
    }

    free(value->nodeArr);
    free(value->stageArr);
    free(value->edgeArr);

    *value = (graph_data){0};
}
