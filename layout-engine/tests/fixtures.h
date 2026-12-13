#pragma once

#include <stddef.h>
#include <stdint.h>

#include "../headers/data_structures.h"
#include "../headers/scc.h"

/*
 * Build one of the bounded graph-analysis fixtures.  The edge list uses the
 * usual source -> target convention; fixture_graph stores it in the graph's
 * imported form, OPedge {top = target, bottom = source}, sorted by (top,bottom).
 * Duplicate edges, self-dependencies, and invalid parents/endpoints fail.
 * out starts as {0}; success transfers ownership, released by free_graph_data.
 * Failure leaves out untouched.
 */
int fixture_graph(uint32_t nodes, uint32_t stages, uint32_t goals,
                  const uint32_t *node_parents,
                  const uint32_t *stage_parents,
                  uint32_t edges, const directed_edge *edge_list,
                  graph_data *out);
