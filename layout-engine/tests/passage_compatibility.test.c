#include "../headers/passage_coordinates.h"
#include <assert.h>
#include <stdio.h>

/* Three separated siblings below one dependent. Opposite-side local chords
 * choose zero bends. Hard x equalities would force the upper node to bridge
 * the middle sibling and its surrounding gaps. Soft axis alignment must admit
 * a solution without widening that node or adding bends. */
int main(void){
    uint32_t node_stage[]={0,1,2,3}, stage_goal[]={0,1,2,3};
    uint32_t goals[]={0,1,2,3}, stages[]={0,1,2,3}, stage_offsets[]={0,1,2,3,4};
    uint32_t nodes[]={0,1,2,3}, row_offsets[]={0,3,4};
    int64_t levels[]={0,1};
    directed_edge edges[]={{0,3},{2,3}};
    horizontal_order_result order={4,4,2,4,goals,stage_offsets,stages,levels,row_offsets,nodes};
    passage_source source={&order,node_stage,stage_goal,{4,2,edges}};
    passage_graph graph={0}; passage_routes routes={0}; passage_wire_order wires={0};
    passage_subdivision subdivision={0}; passage_shape shape={0}; passage_rectangles rectangles={0};
    passage_route_parameters route=default_passage_route_parameters();
    assert(build_passage_graph(&source,&graph)==PASSAGE_OK);
    assert(route_passage_wires(&graph,&route,&routes)==PASSAGE_OK);
    assert(order_passage_wires(&graph,&routes,&wires)==PASSAGE_OK);
    assert(subdivide_passage_wires(&graph,&wires,&subdivision)==PASSAGE_OK);
    assert(subdivision.crossing_count==0);
    assert(solve_passage_shape(&subdivision,&shape)==PASSAGE_OK && shape.bends==0);
    assert(dissect_passage_faces(&subdivision,&shape,&rectangles)==PASSAGE_OK && rectangles.cuts==0);
    /* These compact fixtures keep their original metrics and exact geometry. */
    passage_metric_parameters fixture=default_passage_metric_parameters();
    fixture.passage_width=fixture.passage_height=fixture.event_gap=8;
    fixture.wire_wall_gap=2;
    coordinate_size sizes[]={{144,8},{144,8},{144,8},{144,8}};
    for (unsigned trial=0;trial<2;++trial) {
        passage_metric_problem metric={0}; passage_geometry geometry={0};
        if (trial) sizes[3].width=512;
        assert(build_passage_metric_problem(&graph,&wires,&rectangles,sizes,&fixture,&metric)==PASSAGE_OK);
        assert(solve_passage_coordinates(&graph,&metric,&geometry)==PASSAGE_OK);
        unsigned slanted=0;
        for (uint32_t r=0;r<rectangles.disk_count;++r) {
            const passage_mesh *m=rectangles.disks+r;
            for (uint32_t s=0;s<m->segment_count;++s) {
                passage_segment segment=m->segments[s];
                coordinate_point a=geometry.points[metric.point_offsets[r]+segment.from];
                coordinate_point b=geometry.points[metric.point_offsets[r]+segment.to];
                if (segment.wire!=PASSAGE_NONE && a.x!=b.x && a.y!=b.y) ++slanted;
            }
        }
        if (!trial) assert(slanted>0);
        for (unsigned n=0;n<4;++n) assert(geometry.objects[n].size.width==sizes[n].width);
        free_passage_geometry(&geometry); free_passage_metric_problem(&metric);
    }
    free_passage_rectangles(&rectangles); free_passage_shape(&shape);
    free_passage_subdivision(&subdivision); free_passage_wire_order(&wires);
    free_passage_routes(&routes); free_passage_graph(&graph);
    puts("passage compatibility: fixed-width fan-in solves by slanting, without shape retries");
}
