#include "../headers/passage_shape.h"
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Local-disk input projection: only the from-side incidences are relevant to
 * subdivision. Their opposite regions are omitted from this isolated test. */
static void check(const unsigned *sides, const uint32_t *word, uint32_t count,
                  uint32_t wires, uint64_t crossings, uint64_t bends){
    horizontal_order_result authored = {0};
    uint32_t ro[] = {0,count};
    passage_graph g = {.source = {.order=&authored,.graph={.edge_count=wires}},
                       .region_count=1,.interface_count=count,.region_offsets=ro};
    passage_wire_order order = {.interface_count=count,.incidence_count=count};
    g.region_darts = calloc(count ? count : 1,sizeof *g.region_darts);
    g.interfaces = calloc(count ? count : 1,sizeof *g.interfaces);
    order.offsets = calloc((size_t)count+1,sizeof *order.offsets);
    order.wires = calloc(count ? count : 1,sizeof *order.wires);
    for (uint32_t i=0;i<count;++i) {
        g.region_darts[i]=2*i; g.interfaces[i].side[0]=(passage_side)sides[i];
        order.offsets[i]=i; order.wires[i]=word[i];
    }
    order.offsets[count]=count;
    passage_subdivision sub={0}; passage_shape shape={0}; passage_rectangles rect={0};
    assert(subdivide_passage_wires(&g,&order,&sub)==PASSAGE_OK);
    assert(sub.crossing_count==crossings);
    const passage_disk *d=sub.disks;
    assert((int64_t)d->vertex_count-(int64_t)d->edge_count+(int64_t)d->face_count==2);
    for (uint32_t i=0;i<2*d->edge_count;++i) assert(d->dart_face[i]<d->face_count);
    assert(solve_passage_shape(&sub,&shape)==PASSAGE_OK);
    assert(shape.bends==bends);
    assert(dissect_passage_faces(&sub,&shape,&rect)==PASSAGE_OK);
    const passage_mesh *m=rect.disks;
    assert(m->path_count==d->edge_count+rect.cuts);
    assert(m->face_count==d->face_count-1+rect.cuts);
    assert(m->boundary_segment_count==m->path_offsets[d->boundary_count]);
    for (uint32_t i=0;i<m->boundary_segment_count;++i)
        assert(m->segments[i].wire==PASSAGE_NONE);
    uint64_t actual=0;
    for (uint32_t p=d->boundary_count;p<d->edge_count;++p) {
        unsigned last=99;
        for (uint32_t i=m->path_offsets[p];i<m->path_offsets[p+1];++i) {
            const passage_segment *s=m->segments+i;
            assert(s->from<m->vertex_count && s->to<m->vertex_count);
            if (last!=99 && last!=s->direction) ++actual;
            last=s->direction;
        }
    }
    assert(actual==bends);
    /* Every output tile has four left turns and no reflex corner. Find its
     * directed boundary headings independently from the segment endpoints. */
    for (uint32_t f=0;f<m->face_count;++f) {
        uint32_t b=m->face_offsets[f],n=m->face_offsets[f+1]-b;
        unsigned *directions=calloc(n,sizeof *directions), corners=0;
        for (uint32_t i=0;i<n;++i) {
            uint32_t a=m->face_vertices[b+i],z=m->face_vertices[b+(i+1)%n];
            int found=0;
            for (uint32_t j=0;j<m->segment_count;++j) {
                passage_segment s=m->segments[j];
                if (s.from==a && s.to==z) { directions[i]=s.direction; found=1; }
                if (s.from==z && s.to==a) { directions[i]=(s.direction+2U)%4; found=1; }
            }
            assert(found);
        }
        for (uint32_t i=0;i<n;++i) {
            unsigned t=(directions[i]+4-directions[(i+n-1)%n])%4;
            assert(t==0 || t==1); corners+=t;
        }
        assert(corners==4); free(directions);
    }
    free_passage_rectangles(&rect); free_passage_shape(&shape); free_passage_subdivision(&sub);
    free(g.region_darts); free(g.interfaces); free(order.offsets); free(order.wires);
}

/* Compare a mixed solve with shapes frozen from the original simplex path.
 * The first zero-bend disk has a crossing; the middle disk has no crossing
 * but still needs a bend. */
static passage_disk fixture_disk(const unsigned *sides, const uint32_t *word,
                                 uint32_t count, uint32_t wires){
    horizontal_order_result authored = {0};
    uint32_t ro[] = {0,count};
    passage_graph g = {.source = {.order=&authored,.graph={.edge_count=wires}},
                       .region_count=1,.interface_count=count,.region_offsets=ro};
    passage_wire_order order = {.interface_count=count,.incidence_count=count};
    g.region_darts = calloc(count,sizeof *g.region_darts);
    g.interfaces = calloc(count,sizeof *g.interfaces);
    order.offsets = calloc((size_t)count+1,sizeof *order.offsets);
    order.wires = calloc(count,sizeof *order.wires);
    for (uint32_t i=0;i<count;++i) {
        g.region_darts[i]=2*i; g.interfaces[i].side[0]=(passage_side)sides[i];
        order.offsets[i]=i; order.wires[i]=word[i];
    }
    order.offsets[count]=count;
    passage_subdivision sub={0};
    assert(subdivide_passage_wires(&g,&order,&sub)==PASSAGE_OK);
    assert(sub.disk_count==1);
    passage_disk disk=sub.disks[0];
    free(sub.disks);
    free(g.region_darts); free(g.interfaces); free(order.offsets); free(order.wires);
    return disk;
}

static void check_mixed_shapes(void){
    passage_subdivision sub={.disk_count=3};
    sub.disks=calloc(sub.disk_count,sizeof *sub.disks);
    sub.disks[0]=fixture_disk((unsigned[]){0,1,2,3},(uint32_t[]){0,1,0,1},4,2);
    sub.disks[1]=fixture_disk((unsigned[]){0,1},(uint32_t[]){0,0},2,1);
    sub.disks[2]=fixture_disk((unsigned[]){0,2},(uint32_t[]){0,0},2,1);
    passage_shape shape={0};
    assert(solve_passage_shape(&sub,&shape)==PASSAGE_OK);
    assert(shape.disk_count==3 && shape.bends==1 && shape.pivots==1);
    static const unsigned char crossing_dirs[]={
        0,2,0,2,1,3,1,3,2,0,2,0,3,1,3,1,1,3,1,3,2,0,2,0};
    static const unsigned char adjacent_dirs[]={0,2,0,2,1,3,1,3,2,0,3,1,1,2};
    static const unsigned char straight_dirs[]={0,2,0,2,1,3,2,0,2,0,3,1,1,3};
    const unsigned char *expected[]={crossing_dirs,adjacent_dirs,straight_dirs};
    const uint32_t sizes[]={sizeof crossing_dirs,sizeof adjacent_dirs,sizeof straight_dirs};
    for (uint32_t r=0;r<sub.disk_count;++r) {
        const passage_disk_shape *s=shape.disks+r;
        assert(2*sub.disks[r].edge_count==sizes[r]);
        assert(memcmp(s->directions,expected[r],sizes[r])==0);
        for (uint32_t e=0;e<=sub.disks[r].edge_count;++e)
            assert(s->turn_offsets[e]==(r==1 && e==sub.disks[r].edge_count ? 1U : 0U));
    }
    assert(shape.disks[0].turns==NULL && shape.disks[2].turns==NULL);
    assert(shape.disks[1].turns[0]==-1);
    free_passage_shape(&shape); free_passage_subdivision(&sub);
}

/* Reorder regions, renumber labels and add a genuinely different local problem.
 * Reuse must be identical to independent fresh solves, with independent owners. */
static void check_shape_reuse(void){
    passage_subdivision old={.disk_count=2}, current={.disk_count=3};
    old.disks=calloc(old.disk_count,sizeof *old.disks);
    current.disks=calloc(current.disk_count,sizeof *current.disks);
    old.disks[0]=fixture_disk((unsigned[]){0,1},(uint32_t[]){0,0},2,1);
    old.disks[1]=fixture_disk((unsigned[]){0,1,2,3},(uint32_t[]){0,1,0,1},4,2);
    current.disks[0]=fixture_disk((unsigned[]){0,1,2,3},(uint32_t[]){0,1,0,1},4,2);
    current.disks[1]=fixture_disk((unsigned[]){0,0},(uint32_t[]){0,0},2,1);
    current.disks[2]=fixture_disk((unsigned[]){0,1},(uint32_t[]){0,0},2,1);
    for (uint32_t r=0;r<current.disk_count;++r) {
        passage_disk *d=current.disks+r;
        for (uint32_t e=d->boundary_count;e<d->edge_count;++e) d->edges[e].wire+=10;
        for (uint32_t v=0;v<d->boundary_count;++v)
            if (d->vertices[v].kind==PASSAGE_ATTACHMENT) d->vertices[v].slot+=100;
        for (uint32_t w=0;w<d->strand_count;++w) d->strands[w].wire+=10;
    }
    passage_shape prior={0},fresh={0},reused={0},again={0};
    assert(solve_passage_shape(&old,&prior)==PASSAGE_OK);
    assert(solve_passage_shape(&current,&fresh)==PASSAGE_OK);
    assert(solve_passage_shape_after(&current,&old,&prior,&reused)==PASSAGE_OK);
    assert(reused.reused_disks==2 && reused.bends==fresh.bends && reused.bends==3);
    assert(reused.pivots<fresh.pivots);
    free_passage_shape(&prior); free_passage_subdivision(&old);
    assert(solve_passage_shape_after(&current,&current,&reused,&again)==PASSAGE_OK);
    assert(again.reused_disks==3 && again.pivots==0 && again.bends==fresh.bends);
    free_passage_shape(&reused);
    for (uint32_t r=0;r<current.disk_count;++r) {
        uint32_t edges=current.disks[r].edge_count;
        const passage_disk_shape *a=again.disks+r,*b=fresh.disks+r;
        assert(!memcmp(a->turn_offsets,b->turn_offsets,((size_t)edges+1)*sizeof *a->turn_offsets));
        assert(!memcmp(a->directions,b->directions,(size_t)edges*2));
        uint32_t turns=a->turn_offsets[edges];
        if (turns) assert(!memcmp(a->turns,b->turns,turns));
    }
    free_passage_shape(&again); free_passage_shape(&fresh); free_passage_subdivision(&current);
}
int main(void){
    check(NULL,NULL,0,0,0,0);
    check((unsigned[]){0,2},(uint32_t[]){0,0},2,1,0,0);
    check((unsigned[]){0,1},(uint32_t[]){0,0},2,1,0,1);
    check((unsigned[]){0,0},(uint32_t[]){0,0},2,1,0,2);
    check((unsigned[]){0,1,2,3},(uint32_t[]){0,1,0,1},4,2,1,0);
    check((unsigned[]){0,0,0,0},(uint32_t[]){0,1,0,1},4,2,1,4);
    check((unsigned[]){0,0,2,2},(uint32_t[]){0,1,0,1},4,2,1,2);
    check_mixed_shapes();
    check_shape_reuse();
    puts("passage shape: local embeddings, minimum bends, rectangular faces and exact retained shapes passed");
}
