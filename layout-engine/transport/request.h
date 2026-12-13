#pragma once

#include <stdint.h>
#include "binary.h"
#include "../headers/layout_pipeline.h"

/* OPINPUT2 is a single generation's authored graph and complete layout policy.
 * IDs are owned UTF-8 strings. Edges retain their supplied order and may be
 * parallel; self loops are rejected by the current pipeline. The caller owns
 * the memory reader/writer. Readers and writers require request version 3. */
typedef struct {
    uint64_t generation;
    graph_data graph;
    char **node_ids;
    char **stage_ids;
    char **goal_ids;
    layout_pipeline_options options;
} layout_request;

/* out must be zero-initialized. Failure leaves it untouched. */
int read_layout_request(lb_reader *reader, layout_request *out);
/* Appends to the writer. A failed write can leave a prefix. */
int write_layout_request(lb_writer *writer, const layout_request *request);
void free_layout_request(layout_request *request);
