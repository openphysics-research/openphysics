#include "../headers/passage_coordinates.h"

#include <assert.h>
#include <stdio.h>

static void rectangle_fixture(passage_graph *graph, passage_wire_order *order,
                              passage_rectangles *rectangles, coordinate_size *size){
    static const directed_edge edges[] = {{0, 0}};
    static const passage_object objects[] = {
        {.kind=PASSAGE_NODE, .id=0, .parent=1, .begin=0, .end=1},
        {.kind=PASSAGE_ROOT, .id=1, .parent=PASSAGE_NONE, .begin=0, .end=1, .child_end=1}
    };
    static const passage_event events[] = {{0, 0}, {0, 5}};
    static passage_vertex vertices[] = {
        {PASSAGE_CORNER, PASSAGE_BOTTOM, PASSAGE_NONE},
        {PASSAGE_CORNER, PASSAGE_RIGHT, PASSAGE_NONE},
        {PASSAGE_CORNER, PASSAGE_TOP, PASSAGE_NONE},
        {PASSAGE_CORNER, PASSAGE_LEFT, PASSAGE_NONE}
    };
    static passage_segment segments[] = {
        {0, 1, PASSAGE_NONE, 0}, {1, 2, PASSAGE_NONE, 1},
        {2, 3, PASSAGE_NONE, 2}, {3, 0, PASSAGE_NONE, 3}
    };
    static uint32_t path_offsets[] = {0, 4};
    static uint32_t face_offsets[] = {0};
    static passage_mesh mesh = {4, 4, 1, 0, vertices, segments, path_offsets, face_offsets, NULL, 4};
    static passage_mesh meshes[] = {{0}};
    static const uint32_t offsets[] = {0};
    static uint32_t children[] = {0};
    meshes[0] = mesh;
    *graph = (passage_graph){
        .source = {.graph = {1, 1, edges}}, .root = 1,
        .object_count = 2, .event_count = 2, .cell_count = 0,
        .interface_count = 0, .region_count = 1, .objects = (passage_object *)objects,
        .events = (passage_event *)events, .children = children, .child_count=1, .region_offsets = NULL, .region_darts = NULL
    };
    *order = (passage_wire_order){.offsets=(uint32_t *)offsets};
    *rectangles = (passage_rectangles){1, meshes, 0};
    size->width = 8; size->height = 8;
}

int main(void){
    passage_graph graph; passage_wire_order order; passage_rectangles rectangles;
    coordinate_size size; rectangle_fixture(&graph, &order, &rectangles, &size);
    /* These compact fixtures keep their original metrics and exact geometry. */
    passage_metric_parameters fixture=default_passage_metric_parameters();
    fixture.passage_width=fixture.passage_height=fixture.event_gap=8;
    fixture.wire_wall_gap=2;
    passage_metric_problem problem = {0};
    assert(build_passage_metric_problem(&graph, &order, &rectangles, &size, &fixture, &problem) == PASSAGE_OK);
    passage_geometry geometry = {0};
    assert(solve_passage_coordinates(&graph, &problem, &geometry) == PASSAGE_OK);
    assert(geometry.objects[0].size.width == 8 && geometry.objects[0].size.height == 8);
    assert(geometry.objects[0].position.x == 0 && geometry.objects[0].position.y == 0);
    assert(geometry.solver.objective >= 0);
    /* Alternate numerical backends share this certificate/ownership seam. */
    network_simplex_result solved=geometry.solver;
    geometry.solver=(network_simplex_result){0};
    free_passage_geometry(&geometry);
    int64_t *original_levels=solved.levels;
    ++solved.objective;
    assert(build_passage_geometry(&graph,&problem,&solved,&geometry)==PASSAGE_INVALID);
    assert(solved.levels==original_levels && geometry.objects==NULL);
    --solved.objective;
    assert(build_passage_geometry(&graph,&problem,&solved,&geometry)==PASSAGE_OK);
    assert(solved.levels==NULL && geometry.solver.levels==original_levels);
    free_passage_geometry(&geometry);
    free_passage_metric_problem(&problem);
    /* Isolated metric-encoder fixture: a wire between fixed corners must slant.
     * This tests the objective, not the upstream disk/face construction.
     * Its displacement is
     * eight ticks on each axis, regardless of the preferred heading. */
    passage_segment segments[5];
    for (unsigned i=0;i<4;++i) segments[i]=rectangles.disks[0].segments[i];
    rectangles.disks[0].segments=segments;
    rectangles.disks[0].segment_count=5;
    uint32_t path_offsets[]={0,4,5};
    rectangles.disks[0].path_count=2;
    rectangles.disks[0].path_offsets=path_offsets;
    const unsigned from[]={0,0,2,2},to[]={2,2,0,0};
    for (unsigned direction=0;direction<4;++direction) {
        segments[4]=(passage_segment){from[direction],to[direction],0,(uint8_t)direction};
        for (unsigned weight=0;weight<=4;weight+=4) {
            passage_metric_parameters parameters=fixture;
            parameters.wire_straightness_weight=weight;
            assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&parameters,&problem)==PASSAGE_OK);
            assert(solve_passage_coordinates(&graph,&problem,&geometry)==PASSAGE_OK);
            /* Root width+height = 64; longitudinal wire length = 8;
             * perpendicular displacement contributes exactly 8*weight. */
            assert(geometry.solver.objective==72+8*(int64_t)weight);
            assert(geometry.points[2].x-geometry.points[0].x==8);
            assert(geometry.points[2].y-geometry.points[0].y==8);
            free_passage_geometry(&geometry);free_passage_metric_problem(&problem);
        }
    }
    /* A diagonal cut between pinned corners must remain feasible for every
     * preference weight, paying exactly eight ticks of drift. A split boundary still
     * constrains its fresh intermediate point to the bottom wall. */
    passage_vertex cut_vertices[5];
    for (unsigned i=0;i<4;++i) cut_vertices[i]=rectangles.disks[0].vertices[i];
    cut_vertices[4]=(passage_vertex){PASSAGE_CUT,PASSAGE_BOTTOM,PASSAGE_NONE};
    passage_segment cut_segments[]={
        {0,4,PASSAGE_NONE,0}, {4,1,PASSAGE_NONE,0},
        {1,2,PASSAGE_NONE,1}, {2,3,PASSAGE_NONE,2}, {3,0,PASSAGE_NONE,3},
        {0,2,PASSAGE_NONE,0}
    };
    uint32_t cut_offsets[]={0,5,6};
    rectangles.disks[0].vertices=cut_vertices;
    rectangles.disks[0].vertex_count=5;
    rectangles.disks[0].segments=cut_segments;
    rectangles.disks[0].segment_count=6;
    rectangles.disks[0].boundary_segment_count=5;
    rectangles.disks[0].path_offsets=cut_offsets;
    for (unsigned direction=0;direction<4;++direction) {
        cut_segments[5]=(passage_segment){from[direction],to[direction],PASSAGE_NONE,(uint8_t)direction};
        uint32_t base_variables=0,base_constraints=0;
        const unsigned weights[]={0,4,16};
        for (unsigned w=0;w<3;++w) {
            passage_metric_parameters parameters=fixture;
            parameters.cut_straightness_weight=weights[w];
            assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&parameters,&problem)==PASSAGE_OK);
            assert(solve_passage_coordinates(&graph,&problem,&geometry)==PASSAGE_OK);
            assert(geometry.solver.objective==64+8*(int64_t)weights[w]);
            assert(geometry.points[4].y==geometry.points[0].y);
            assert(geometry.points[4].x-geometry.points[0].x>=2);
            assert(geometry.points[1].x-geometry.points[4].x>=2);
            if (!w) {
                base_variables=problem.linear.variable_count;
                base_constraints=problem.linear.constraint_count;
            }
            assert(problem.linear.variable_count==base_variables+(w?1U:0U));
            assert(problem.linear.constraint_count==base_constraints+(w?2U:0U));
            assert(problem.segment_equalities[1]-problem.segment_equalities[0]==2);
            for (uint32_t eq=problem.segment_equalities[0];eq<problem.segment_equalities[1];++eq) {
                uint32_t region,segment,part;
                assert(passage_metric_segment(&problem,&rectangles,problem.linear.constraint_count+2*eq,
                                              &region,&segment,&part));
                assert(region==0 && segment<2 && part==0);
            }
            uint32_t rows=w?3:1,first=problem.segment_constraints[1]-rows;
            for (uint32_t i=0;i<rows;++i) {
                uint32_t region,segment,part;
                assert(passage_metric_segment(&problem,&rectangles,first+i,&region,&segment,&part));
                assert(region==0 && segment==5 && part==(w?i:2));
            }
            free_passage_geometry(&geometry);free_passage_metric_problem(&problem);
        }
    }
    /* A cut whose perpendicular endpoints already alias adds no cost gadget. */
    cut_segments[5]=(passage_segment){0,1,PASSAGE_NONE,0};
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&fixture,&problem)==PASSAGE_OK);
    assert(solve_passage_coordinates(&graph,&problem,&geometry)==PASSAGE_OK);
    assert(geometry.solver.objective==64);
    uint32_t region,segment,part;
    assert(passage_metric_segment(&problem,&rectangles,problem.segment_constraints[1]-1,
                                  &region,&segment,&part));
    assert(region==0 && segment==5 && part==2);
    free_passage_geometry(&geometry);free_passage_metric_problem(&problem);

    /* A cut vertex on the real boundary may also carry a wire. Its boundary
     * incidence, rather than its CUT enum or wire incidence, exempts it. */
    cut_segments[5]=(passage_segment){4,2,0,0};
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&fixture,&problem)==PASSAGE_OK);
    assert(solve_passage_coordinates(&graph,&problem,&geometry)==PASSAGE_OK);
    assert(geometry.points[4].y==geometry.points[0].y);
    free_passage_geometry(&geometry);free_passage_metric_problem(&problem);

    /* An interior wire bend needs all four wall clearances even though its
     * incident wires have only soft perpendicular alignment. The two bounds
     * supplied by signed progress are pruned from the new clearance rows. */
    passage_vertex interior_vertices[5];
    for (unsigned i=0;i<4;++i) interior_vertices[i]=cut_vertices[i];
    interior_vertices[4]=(passage_vertex){PASSAGE_CUT,PASSAGE_BOTTOM,PASSAGE_NONE};
    passage_segment interior_segments[] = {
        {0,1,PASSAGE_NONE,0}, {1,2,PASSAGE_NONE,1},
        {2,3,PASSAGE_NONE,2}, {3,0,PASSAGE_NONE,3},
        {0,4,0,0}, {4,2,0,1}
    };
    uint32_t interior_offsets[]={0,4,6};
    rectangles.disks[0].vertices=interior_vertices;
    rectangles.disks[0].segments=interior_segments;
    rectangles.disks[0].boundary_segment_count=4;
    rectangles.disks[0].path_offsets=interior_offsets;
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&fixture,&problem)==PASSAGE_OK);
    assert(solve_passage_coordinates(&graph,&problem,&geometry)==PASSAGE_OK);
    assert(geometry.points[4].x-geometry.points[0].x>=2);
    assert(geometry.points[2].x-geometry.points[4].x>=2);
    assert(geometry.points[4].y-geometry.points[0].y>=2);
    assert(geometry.points[2].y-geometry.points[4].y>=2);
    uint32_t left=problem.point_variables[0],right=problem.point_variables[2];
    uint32_t bottom=problem.point_variables[1],top=problem.point_variables[5];
    uint32_t bend_x=problem.point_variables[8],bend_y=problem.point_variables[9];
    unsigned left_rows=0,right_rows=0,bottom_rows=0,top_rows=0;
    for (uint32_t row=0;row<problem.linear.constraint_count;++row) {
        level_constraint c=problem.linear.constraints[row];
        if (c.minimum!=2) continue;
        if (c.source==left && c.target==bend_x) ++left_rows;
        if (c.source==bend_x && c.target==right) {
            ++right_rows;
            assert(!passage_metric_segment(&problem,&rectangles,row,&region,&segment,&part));
        }
        if (c.source==bottom && c.target==bend_y) {
            ++bottom_rows;
            assert(!passage_metric_segment(&problem,&rectangles,row,&region,&segment,&part));
        }
        if (c.source==bend_y && c.target==top) ++top_rows;
    }
    assert(left_rows==1 && right_rows==1 && bottom_rows==1 && top_rows==1);
    assert(problem.segment_constraints[0]<problem.segment_constraints[1]);
    free_passage_geometry(&geometry);free_passage_metric_problem(&problem);

    /* A two-tick progress edge cannot prove three ticks of wall clearance.
     * This fixed 8x8 box leaves room for a larger margin without changing the
     * wire pitch. Check solved geometry as well as the unpruned wall rows. */
    passage_metric_parameters separated=fixture;
    separated.wire_wall_gap=3;
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&separated,&problem)==PASSAGE_OK);
    assert(solve_passage_coordinates(&graph,&problem,&geometry)==PASSAGE_OK);
    assert(geometry.points[4].x-geometry.points[0].x>=3);
    assert(geometry.points[2].x-geometry.points[4].x>=3);
    assert(geometry.points[4].y-geometry.points[0].y>=3);
    assert(geometry.points[2].y-geometry.points[4].y>=3);
    unsigned wall_rows=0,progress_rows=0;
    for (uint32_t row=0;row<problem.linear.constraint_count;++row) {
        level_constraint c=problem.linear.constraints[row];
        if (c.minimum==3) ++wall_rows;
        if (passage_metric_segment(&problem,&rectangles,row,&region,&segment,&part) && part==2) {
            assert(c.minimum==2);
            ++progress_rows;
        }
    }
    assert(wall_rows==4 && progress_rows==6);
    free_passage_geometry(&geometry);free_passage_metric_problem(&problem);

    /* Smaller wall clearance is also independent; the progress constraints
     * may still give stronger bounds on particular sides. */
    separated.wire_wall_gap=1;
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&separated,&problem)==PASSAGE_OK);
    assert(solve_passage_coordinates(&graph,&problem,&geometry)==PASSAGE_OK);
    assert(geometry.points[4].x-geometry.points[0].x>=1);
    assert(geometry.points[2].x-geometry.points[4].x>=1);
    assert(geometry.points[4].y-geometry.points[0].y>=1);
    assert(geometry.points[2].y-geometry.points[4].y>=1);
    free_passage_geometry(&geometry);free_passage_metric_problem(&problem);

    separated.wire_wall_gap=0;
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&separated,&problem)==PASSAGE_INVALID);

    passage_metric_parameters invalid=fixture;
    invalid.wire_straightness_weight=-1;
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&invalid,&problem)==PASSAGE_INVALID);
    invalid=fixture;
    invalid.cut_straightness_weight=-1;
    assert(build_passage_metric_problem(&graph,&order,&rectangles,&size,&invalid,&problem)==PASSAGE_INVALID);
    puts("passage coordinates tests passed");
    return 0;
}
