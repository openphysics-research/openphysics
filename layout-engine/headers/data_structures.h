#pragma once
#include <stdint.h>

typedef struct{
    // Index into stageArr
    uint32_t parent_stage;
} OPnode;

typedef struct{
    // Goal index, less than goalArrLen
    uint32_t parent_goal;
} OPstage;

typedef struct{
    //top/bottom designation is relying on the
    //dependency monotonicity to map dependency into verticality.
    uint32_t top;//the dependent node
    uint32_t bottom;//the dependency node
} OPedge;

typedef struct{
    uint32_t format_version;
    uint64_t generation;

    uint32_t nodeArrLen;
    OPnode* nodeArr;

    uint32_t stageArrLen;
    OPstage* stageArr;

    uint32_t goalArrLen;

    uint32_t edgeArrLen;
    OPedge* edgeArr;
} graph_data;

typedef struct {
    uint32_t old_len;
    uint32_t next_len;
    uint32_t delete_count;

    /*
     * Length old_len.
     * Retained objects map into [0, next_len-1].
     * Deleted objects map into the [next_len, next_len + delete_count - 1] tail.
     */
    uint32_t *old_to_working;
} index_remap;



// Frees

void free_index_remap(index_remap*);

void free_graph_data(graph_data *value);
