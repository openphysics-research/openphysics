#pragma once

#include "binary.h"
#include "request.h"
#include "../headers/passage_identity.h"

/* OPCACHE3 retains exactly the prior-generation data the pipeline's next
 * solve and its numerical identity cache use. A decoded result is a
 * prior-only owner: it may be passed as `previous` to build_layout_pipeline,
 * then freed with free_layout_pipeline. It is not a complete solved result
 * and must not be used for display or dumps.
 * The matching request supplies the graph, generation and options; neither is
 * borrowed by the decoded owner. `identities` is an independent owned result.
 *
 * Both decoders require zero-initialized outputs. Failure leaves them intact.
 * The caller owns the byte reader/writer and retains the request during read.
 * The writer receives the result's generation explicitly because the pipeline
 * result intentionally has no generation field.
 */
int write_layout_checkpoint(lb_writer *writer, uint64_t generation,
                            const layout_pipeline_result *result,
                            const passage_metric_identities *identities);
int read_layout_checkpoint(lb_reader *reader, const layout_request *request,
                           layout_pipeline_result **out,
                           passage_metric_identities *identities);
