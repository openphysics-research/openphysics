#include "../transport/generation.h"
#include "../transport/checkpoint.h"
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>

static lb_reader reader(const lb_writer *w) {
    return (lb_reader){w->data, w->length, 0, 0};
}
static void scalar_inverse(void) {
    lb_writer w = {0};
    lb_write_i64(&w, INT64_MIN); lb_write_i64(&w, INT64_MAX);
    lb_write_u64(&w, UINT64_MAX); lb_write_u32(&w, UINT32_MAX);
    lb_reader r = reader(&w);
    assert(lb_read_i64(&r) == INT64_MIN && lb_read_i64(&r) == INT64_MAX);
    assert(lb_read_u64(&r) == UINT64_MAX && lb_read_u32(&r) == UINT32_MAX);
    assert(!r.error && r.position == r.length);
    (void)lb_read_u8(&r); assert(r.error);
    lb_free_writer(&w);
}

/* Two parallel wires through one mesh path isolate export from optimization.
 * The second wire also checks that compaction never crosses edge slices. */
static void display_path(coordinate_point *points, uint32_t count,
                         const coordinate_point *expected, uint32_t expected_count) {
    passage_object objects[5] = {{0}};
    coordinate_rect boxes[5] = {0};
    passage_interface interfaces[2] = {{.from=0,.to=2},{.from=2,.to=1}};
    uint32_t route_offsets[] = {0,2,4}, darts[] = {0,2,0,2};
    uint32_t wire_offsets[] = {0,2,4}, point_offsets[] = {0,0,0, count};
    passage_vertex vertices[] = {{.kind=PASSAGE_ATTACHMENT,.slot=0},
                                  {.kind=PASSAGE_ATTACHMENT,.slot=1}};
    passage_edge edges[] = {{.from=0},{.from=1}};
    passage_strand strands[] = {{.wire=0,.edge_begin=0,.edge_end=1},
                                {.wire=1,.edge_begin=1,.edge_end=2}};
    passage_disk disks[3] = {{0}};
    disks[2] = (passage_disk){.vertices=vertices,.edges=edges,.strands=strands,.strand_count=2};
    uint32_t path_offsets[] = {0,count-1,2*(count-1)};
    passage_segment segments[2*(count-1)];
    for (uint32_t i=0;i<count-1;++i)
        segments[i] = segments[count-1+i] = (passage_segment){.from=i,.to=i+1};
    passage_mesh meshes[3] = {{0}};
    meshes[2] = (passage_mesh){.path_offsets=path_offsets,.segments=segments};
    layout_pipeline_result pipeline = {0};
    pipeline.order.node_count=2; pipeline.order.stage_count=1; pipeline.order.goal_count=1;
    pipeline.passages=(passage_graph){.object_count=5,.objects=objects,.interfaces=interfaces};
    pipeline.routes=(passage_routes){.wire_count=2,.offsets=route_offsets,.darts=darts};
    pipeline.wires.offsets=wire_offsets;
    pipeline.subdivision.disks=disks; pipeline.rectangles.disks=meshes;
    pipeline.metric.point_offsets=point_offsets;
    pipeline.geometry.objects=boxes; pipeline.geometry.points=points;
    coordinate_point original[count]; memcpy(original,points,sizeof original);
    layout_display display={0};
    assert(!build_layout_display(1,&pipeline,&display));
    assert(display.point_count==2*expected_count);
    for (uint32_t e=0;e<2;++e) {
        assert(display.edge_offsets[e]==e*expected_count);
        assert(!memcmp(display.points+e*expected_count,expected,expected_count*sizeof(*expected)));
    }
    assert(display.edge_offsets[2]==2*expected_count);
    assert(!memcmp(points,original,sizeof original));
    free_layout_display(&display);
}

static void compact_display_paths(void) {
    coordinate_point bends[]={{0,0},{1,0},{3,0},{3,2},{3,5},{0,8},{-3,11}};
    const coordinate_point corners[]={{0,0},{3,0},{3,5},{-3,11}};
    display_path(bends,7,corners,4);
    coordinate_point reverse[]={{0,0},{3,0},{2,0},{0,0},{0,3}};
    const coordinate_point reversed[]={{0,0},{3,0},{0,0},{0,3}};
    display_path(reverse,5,reversed,4);
    coordinate_point repeated[]={{0,0},{0,0},{1,1},{1,1},{2,2},{2,2}};
    const coordinate_point endpoints[]={{0,0},{2,2}};
    display_path(repeated,6,endpoints,2);
    coordinate_point extremes[]={{INT64_MIN,INT64_MAX},{0,-1},{INT64_MAX,INT64_MIN}};
    const coordinate_point extreme_ends[]={{INT64_MIN,INT64_MAX},{INT64_MAX,INT64_MIN}};
    display_path(extremes,3,extreme_ends,2);
    coordinate_point almost[]={{INT64_MIN,INT64_MIN},{0,0},{INT64_MAX,INT64_MAX-1}};
    display_path(almost,3,almost,3);
    /* The first cross product exceeds signed 128-bit range. */
    coordinate_point wide[]={{INT64_MIN,INT64_MIN},{INT64_MAX-1,INT64_MIN+1},{INT64_MAX,INT64_MAX}};
    display_path(wide,3,wide,3);
}

static void legacy_display_inverse(void) {
    coordinate_rect boxes[3] = {0};
    unsigned char present[] = {1,1,1};
    uint32_t offsets[] = {0,3};
    coordinate_point points[] = {{0,0},{1,1},{2,2}};
    layout_display legacy = {.generation=1,.nodes=2,.edges=1,.point_count=3,
        .objects=boxes,.present=present,.edge_offsets=offsets,.points=points}, decoded={0};
    lb_writer first={0}, second={0};
    assert(!write_layout_display(&first,&legacy));
    lb_reader r=reader(&first);
    assert(!read_layout_display(&r,&decoded) && decoded.point_count==3);
    assert(!write_layout_display(&second,&decoded));
    assert(first.length==second.length && !memcmp(first.data,second.data,first.length));
    free_layout_display(&decoded); lb_free_writer(&first); lb_free_writer(&second);
}

static void request_parent_domains(void) {
    OPnode node = {.parent_stage=0};
    OPstage stage = {.parent_goal=0};
    char *nodes[] = {"node"}, *stages[] = {"stage"}, *goals[] = {"goal", "empty-goal"};
    layout_request source = {.generation=1,
        .graph={.format_version=2,.generation=1,.nodeArrLen=1,.nodeArr=&node,
                .stageArrLen=1,.stageArr=&stage,.goalArrLen=2},
        .node_ids=nodes,.stage_ids=stages,.goal_ids=goals,
        .options=default_layout_pipeline_options()};
    lb_writer input = {0}, rejected = {0};
    layout_request decoded = {0};
    assert(!write_layout_request(&input, &source));
    lb_reader r = reader(&input);
    assert(!read_layout_request(&r, &decoded) && r.position == r.length);
    assert(decoded.graph.goalArrLen == 2 && !strcmp(decoded.goal_ids[1], "empty-goal"));
    assert(decoded.graph.nodeArr[0].parent_stage == 0 && decoded.graph.stageArr[0].parent_goal == 0);
    free_layout_request(&decoded);

    /* Parent domains are validated on both sides of the binary boundary.
     * With no edges, the payload ends in the node and Stage parent indices. */
    node.parent_stage = 1;
    assert(write_layout_request(&rejected, &source) && !rejected.length);
    node.parent_stage = 0;
    stage.parent_goal = 2;
    assert(write_layout_request(&rejected, &source) && !rejected.length);
    stage.parent_goal = 0;
    const size_t parents[] = {input.length - 8, input.length - 4};
    for (unsigned i = 0; i < 2; ++i) {
        input.data[parents[i]] = (uint8_t)(i + 1);
        r = reader(&input);
        assert(read_layout_request(&r, &decoded));
        assert(!decoded.generation && !decoded.graph.nodeArr && !decoded.graph.stageArr &&
               !decoded.node_ids && !decoded.stage_ids && !decoded.goal_ids);
        input.data[parents[i]] = 0;
    }
    lb_free_writer(&input);

    /* Goals also exist without any nodes or Stages; their IDs remain required. */
    source.graph.nodeArrLen = source.graph.stageArrLen = 0;
    source.graph.nodeArr = NULL; source.graph.stageArr = NULL;
    source.node_ids = source.stage_ids = NULL;
    assert(!write_layout_request(&input, &source));
    r = reader(&input);
    assert(!read_layout_request(&r, &decoded) && r.position == r.length);
    assert(decoded.graph.goalArrLen == 2 && !decoded.graph.nodeArr && !decoded.graph.stageArr &&
           !strcmp(decoded.goal_ids[0], "goal") && !strcmp(decoded.goal_ids[1], "empty-goal"));
    free_layout_request(&decoded);
    source.goal_ids = NULL;
    assert(write_layout_request(&rejected, &source) && !rejected.length);
    lb_free_writer(&input); lb_free_writer(&rejected);
}

int main(void) {
    scalar_inverse();
    compact_display_paths();
    legacy_display_inverse();
    request_parent_domains();
    /* Deliberately parallel connections; both edge slots must survive. */
    OPnode nodes[2] = {{.parent_stage=0},{.parent_stage=0}};
    OPstage stage = {.parent_goal=0};
    OPedge edges[2] = {{.bottom=0,.top=1},{.bottom=0,.top=1}};
    char *node_ids[] = {"\xef\xbb\xbfnode-a", "node-a"};
    char *stage_ids[] = {"stage-01"}, *goal_ids[] = {"goal-X"};
    layout_request source = {.generation=1,
        .graph={.format_version=2,.generation=1,.nodeArrLen=2,.nodeArr=nodes,
                .stageArrLen=1,.stageArr=&stage,.goalArrLen=1,
                .edgeArrLen=2,.edgeArr=edges},
        .node_ids=node_ids,.stage_ids=stage_ids,.goal_ids=goal_ids,
        .options=default_layout_pipeline_options()};
    source.options.metric.wire_gap=6;
    source.options.metric.wire_wall_gap=11;
    lb_writer input = {0}, bytes = {0}, inverse = {0};
    assert(!write_layout_request(&input,&source));
    assert(input.data[8]==3);
    input.data[8]=2;
    lb_reader unsupported_reader=reader(&input);
    layout_request unsupported_request={0};
    assert(read_layout_request(&unsupported_reader,&unsupported_request));
    assert(!unsupported_request.generation && !unsupported_request.graph.nodeArr);
    input.data[8]=3;
    for (size_t n=0;n<input.length;++n) {
        lb_reader cut = {input.data,n,0,0};
        layout_request partial = {0};
        assert(read_layout_request(&cut,&partial));
        assert(!partial.generation && !partial.graph.nodeArr && !partial.node_ids);
    }
    layout_generation solved = {0}, decoded = {0};
    lb_reader r = reader(&input);
    assert(!read_layout_request(&r,&solved.request));
    assert(solved.request.graph.format_version==2);
    assert(solved.request.options.metric.wire_gap==6);
    assert(solved.request.options.metric.wire_wall_gap==11);
    layout_pipeline_error error = {0};
    assert(!solve_layout_generation(&solved,NULL,&error));
    assert(solved.display.edges==2 && solved.display.edge_offsets[2]>solved.display.edge_offsets[1]);
    assert(!write_layout_generation(&bytes,&solved));
    r = reader(&bytes);
    assert(!read_layout_generation(&r,&decoded));
    assert(!write_layout_generation(&inverse,&decoded));
    assert(inverse.length==bytes.length && !memcmp(inverse.data,bytes.data,bytes.length));
    lb_free_writer(&inverse);
    decoded.display.generation++;
    assert(write_layout_generation(&inverse,&decoded));
    decoded.display.generation--;
    lb_free_writer(&inverse);
    /* Exercise allocation cleanup at record boundaries inside the private
     * cache directly, bypassing the envelope checksum intentionally. */
    lb_writer cache = {0};
    assert(!write_layout_checkpoint(&cache,1,solved.pipeline,&solved.identities));
    /* A prior SHA-256 cache must not be read as the new 16-byte-key format. */
    cache.data[7]='2'; cache.data[8]=2;
    lb_reader old_cache=reader(&cache);
    layout_pipeline_result *old_prior=NULL; passage_metric_identities old_keys={0};
    assert(read_layout_checkpoint(&old_cache,&solved.request,&old_prior,&old_keys));
    assert(!old_prior && !old_keys.variables);
    cache.data[7]='3'; cache.data[8]=3;
    for (size_t n=0;n<cache.length;n+=31) {
        lb_reader cut = {cache.data,n,0,0};
        layout_pipeline_result *prior=NULL; passage_metric_identities keys={0};
        assert(read_layout_checkpoint(&cut,&solved.request,&prior,&keys));
        assert(!prior && !keys.variables && !keys.regions && !keys.wires);
    }
    /* Truncated basis decoding leaves the caller's owner untouched. */
    unsigned char *forest=NULL; size_t forest_size=0;
    assert(encode_metric_basis(solved.basis,&forest,&forest_size)==METRIC_BASIS_OK);
    forest[7]='2'; forest[8]=2;
    metric_basis *old_basis=NULL;
    assert(decode_metric_basis(forest,forest_size,&old_basis)==METRIC_BASIS_INVALID && !old_basis);
    forest[7]='4'; forest[8]=4;
    for (size_t n=0;n<forest_size;n+=29) {
        metric_basis *prior=NULL;
        assert(decode_metric_basis(forest,n,&prior)!=METRIC_BASIS_OK && !prior);
    }
    free(forest);
    lb_free_writer(&cache); lb_free_writer(&bytes); lb_free_writer(&input);
    free_layout_generation(&solved); free_layout_generation(&decoded);
    puts("C transport: exact generation inverse, parallel edges and partial-owner cleanup passed");
    return 0;
}
