/* SPDX-License-Identifier: GPL-2.0-only */
#include "plugin.h"
#include <assert.h>
#include <pthread.h>
#include <stdio.h>
#include <string.h>

static FlRecorder rec;
static FlReview rev;
static uint32_t pixels, lo, hi;

uint8_t test_pixel(uint32_t addr)
{
    assert(addr >= lo && addr <= hi);
    ++pixels;
    return (pixels & 1) ? 8 : 240;
}

static void geometry(void)
{
    assert(fl_kind(6000,4000,0,1) == FL_MAIN);
    assert(fl_kind(2000,2000,0,1) == FL_MAIN);
    assert(fl_kind(2000,1999,0,1) == FL_SMALL);
    assert(fl_kind(2000,2000,0,0) == FL_INVALID);
    assert(fl_kind(6001,4000,0,1) == FL_INVALID);
    assert(fl_kind(0xffffffffu,0xffffffffu,0,1) == FL_INVALID);
    assert(fl_kind(6000,4000,FL_IS_EST,1) == FL_ESTIMATE);
    assert(fl_kind(6000,4000,FL_DECIMATED,1) == FL_ESTIMATE);
    assert(fl_kind(6000,4000,FL_CH1 | FL_NV16,1) == FL_MAIN);
    S1PhotoPass p = {.w=6000, .h=4000, .bake_h=4000, .phys_h=4000,
        .y_va=0xa1000000, .y_stride=6016, .slice_count=1,
        .slices={{.h=4000, .phys_step=1, .y_va=0xa1000000, .ys=6016}} };
    const S1PhotoPass copy = p;
    lo = p.y_va + (25*p.h/64)*p.y_stride + 25*p.w/64;
    hi = p.y_va + (39*p.h/64)*p.y_stride + 39*p.w/64;
    uint32_t y = fl_luma(&p);
    assert(y == ((FL_Y_OK<<24) | (32u<<16) | (32u<<8) | 124u));
    assert(pixels == 64 && !memcmp(&copy,&p,sizeof p));
    p.y_cached = 1;
    assert((fl_luma(&p)>>24) == FL_Y_CACHE);
    p = copy;
    p.skip_step = 3;
    assert((fl_luma(&p)>>24) == FL_Y_LAYOUT);
    p = copy;
    p.phys_h = 3999;
    assert((fl_luma(&p)>>24) == FL_Y_LAYOUT);
    p = copy;
    p.slices[0].ys = p.y_stride = 0xfffffff0;
    assert((fl_luma(&p)>>24) == FL_Y_LAYOUT);
    p = copy;
    p.y_va = p.slices[0].y_va = 0x16000000;
    assert((fl_luma(&p)>>24) == FL_Y_RANGE);
    p.y_va = p.slices[0].y_va = 0xffff0000;
    assert((fl_luma(&p)>>24) == FL_Y_RANGE);
    p.y_va = p.slices[0].y_va = 0x6fffffff;
    assert((fl_luma(&p)>>24) == FL_Y_RANGE);
    assert(pixels == 64);
}

static void watch(void)
{
    FlWatch w={0};
    assert(fl_watch_suggestion(&w)==0);
    assert(!fl_watch_press(&w,0xfffffff0,0xfffffff0));
    assert(fl_watch_press(&w,0x200,0x18)==1);
    assert(w.samples[0]==528);
    assert(!fl_watch_press(&w,0,0));
    assert(fl_watch_press(&w,500,0)==-1);
    assert(!fl_watch_press(&w,0,0));
    assert(fl_watch_press(&w,100,8)==-1);
    assert(!fl_watch_press(&w,0,0));
    assert(fl_watch_press(&w,900,8)==-1);
    assert(!fl_watch_press(&w,0,0));
    assert(fl_watch_press(&w,610,46)==1);
    assert(!fl_watch_press(&w,0,0));
    assert(fl_watch_press(&w,740,57)==1);
    assert(fl_watch_suggestion(&w)==850);
    assert(fl_watch_press(&w,0,0)==-2);
    w.samples[0]=10000;
    assert(fl_watch_suggestion(&w)==11000);
    for (uint32_t d=150; d<=10000; ++d) {
        w.samples[0]=w.samples[1]=w.samples[2]=d;
        uint32_t next=fl_watch_suggestion(&w);
        assert(next%50==0 && next*10>=d*11 && (next-50)*10<d*11);
    }
}

static void fit_trials(void)
{
    FlWatch trials[8]={{0}};
    assert(fl_fit_power(trials,4,1,25)==-1);
    trials[5]=(FlWatch){.count=3,.samples={330,310,290}};
    assert(fl_fit_power(trials,4,1,25)==5);
    assert(fl_fit_power(trials,4,1,26)==-2);
    trials[4]=(FlWatch){.count=3,.samples={330,300,295}};
    assert(fl_fit_power(trials,4,1,25)==4);
    trials[4].active=1;
    assert(fl_fit_power(trials,4,1,25)==5);
    assert(fl_fit_power(trials,0,7,25)==-3);
    assert(fl_fit_power(trials,6,1,25)==-1);
    for (uint32_t i=0;i<8;i++)
        trials[i]=(FlWatch){.count=3,.samples={1850-i*200,1850-i*200,1850-i*200}};
    for (uint32_t p=0;p<8;p++)
        for (uint32_t iso=0;iso<8;iso++)
            for (uint32_t goal=5;goal<=100;++goal) {
                int got=fl_fit_power(trials,p,iso,goal);
                for (uint32_t i=p;i<8;i++) {
                    uint32_t delay=fl_watch_suggestion(&trials[i]);
                    if (delay*goal<=10000 && iso+i-p<=10) {
                        assert(got==(int)i);
                        break;
                    }
                    assert(got!=(int)i);
                }
            }
}

static void learner(void)
{
    FlLearn l;
    fl_learn_start(&l,0xffff0000);
    assert(!fl_learn_event(&l,0x800,1));
    assert(!fl_learn_event(&l,0,2));
    assert(!fl_learn_event(&l,0x100,5));
    assert(!fl_learn_event(&l,0x300,7));
    assert(!fl_learn_event(&l,0,17));
    assert(!fl_learn_event(&l,0x100,24));
    assert(!fl_learn_event(&l,0,30));
    assert(l.cycles==0);
    assert(!fl_learn_event(&l,0x100,31));
    assert(!fl_learn_event(&l,0x300,60));
    assert(!fl_learn_event(&l,0,61));
    assert(l.cycles==1);
    assert(!fl_learn_event(&l,0x200,100));
    assert(fl_learn_event(&l,0xa00,130)==-1 && !l.active);
    fl_learn_start(&l,0xfffffff0);
    assert(!fl_learn_timeout(&l,0));
    assert(fl_learn_timeout(&l,30000));
    fl_learn_start(&l,123);
    for (int i=0;i<2;++i) {
        assert(!fl_learn_event(&l,0x300,100));
        assert(!fl_learn_event(&l,0xb00,150));
        assert(!fl_learn_event(&l,0x300,151));
        assert(fl_learn_event(&l,0,152)==(i==0?0:FL_MAP_200_800));
    }
}

static void put(uint32_t ticket,uint32_t tk,uint32_t kind,uint32_t a,uint32_t b)
{
    FlEvent e={.tick=rec.log.h.begin+tk,.ui=rec.log.h.begin_ui+tk/13,.kind=kind,.a=a,.b=b};
    fl_put(&rec,ticket,&e);
}

static uint32_t start(uint32_t tag)
{
    assert(fl_begin(&rec,tag,1,0,0xfffffff0u,0xfffffff0u,0x20004u,0));
    assert(!fl_begin(&rec,tag,1,0,0,0,0,0));
    return rec.active;
}

static void stop(uint32_t d)
{
    assert(!fl_finish(&rec,1,1,&rev));
    fl_close(&rec);
    assert(fl_finish(&rec,rec.log.h.begin+d,rec.log.h.begin_ui+d/13,&rev));
}

static void edge_cases(void)
{
    assert(!fl_begin(&rec,5,0,0,0,0,0,0));
    assert(!fl_begin(&rec,0,3,0,0,0,0,0));
    assert(!fl_begin(&rec,0,1,19,0,0,0,0));
    assert(!fl_begin(&rec,0,0,500,0,0,0,FL_FROM_KEY));
    assert(!fl_begin(&rec,0,0,0,0,0,0,4));
    assert(!fl_finish(&rec,50,10,&rev));
    rec.serial=0xffffffffu;
    uint32_t t=start(1);
    assert(t==1);
    stop(100);
    assert(!rev.flags && !rec.log.h.count);
    uint32_t draining=start(2);
    FlEvent *slot=fl_claim(&rec,draining);
    assert(slot && rec.writers==1);
    fl_close(&rec);
    assert(!fl_finish(&rec,60,60,&rev));
    assert(!fl_claim(&rec,draining));
    FlEvent last={.tick=rec.log.h.begin+5,.ui=rec.log.h.begin_ui+1,
                  .kind=FL_MAIN,.a=6000,.b=4000};
    fl_commit(&rec,slot,&last);
    assert(fl_finish(&rec,60,60,&rev));
    assert(rev.frames==1 && !rev.flags && rec.log.h.count==1);
    uint32_t next=start(1);
    put(t,15,FL_MAIN,6000,4000);
    assert(!rec.reserved);
    put(next,500,FL_MAIN,6000,4000);
    put(next,5,FL_DOWN,0x200,0x300);
    put(next,140,FL_MAIN,6000,4000);
    put(next,400,FL_ESTIMATE,6000,1336);
    put(next,330,FL_MAIN,6000,4000);
    put(next,640,FL_UP,0x200,0x100);
    assert(rec.reserved==6);
    fl_close(&rec);
    assert(!fl_claim(&rec,next));
    assert(fl_finish(&rec,700,60,&rev));
    assert(!rev.flags && rev.frames==3 && rev.estimates==1 && rev.downs==1);
    assert(rev.delta[0]==135 && rev.delta[1]==190 && rev.delta[2]==170);
    FlReview b=rev;
    assert(!fl_comparable(&rev,&b));
    b.tag=2;
    assert(fl_comparable(&rev,&b));
    b.options=FL_SAMPLE;
    assert(!fl_comparable(&rev,&b));
    b.options=0;
    b.delta[2]=FL_UNKNOWN;
    assert(!fl_comparable(&rev,&b));
    t=start(1);
    put(t,13,FL_MAIN,6000,4000);
    put(t,20,FL_DOWN,0x200,0x300);
    put(t,40,FL_UP,0x200,0);
    put(t,49,FL_MAIN,6000,4000);
    put(t,49,FL_MAIN,6000,4000);
    stop(100);
    assert(rev.delta[0]==FL_UNKNOWN && rev.delta[1]==36 && rev.delta[2]==FL_UNKNOWN);
    t=start(1);
    put(t,40,FL_MAIN,6000,4000);
    put(t,90,FL_MAIN,5000,4000);
    put(t,100,FL_INVALID,0,0);
    put(t,120,FL_DOWN,0x200,0x200);
    put(t,121,FL_DOWN,0x200,0x200);
    stop(200);
    assert(rev.flags==(FL_MIXED|FL_BAD_PHOTO|FL_KEY_SEQUENCE|FL_OPEN_KEY));
    assert(rev.delta[1]==FL_UNKNOWN);
    t=start(1);
    put(t,400,FL_MAIN,6000,4000);
    stop(310);
    assert(rev.flags==FL_CLOCK);
    t=start(1);
    put(t,20,FL_MAIN,6000,4000);
    rec.log.events[0].ui+=390;
    stop(60);
    assert(rev.flags==FL_CLOCK);
    t=start(1);
    for (unsigned i=0;i<=FL_CAP;i++) put(t,i*2,FL_SMALL,1600,768);
    assert(!rec.active && fl_finish(&rec,1100,90,&rev));
    assert(rev.small==FL_CAP && rec.log.h.dropped==1 && rev.flags==FL_OVERFLOW);
}

/* Two producers racing the same table, with a known permutation of events. */
static uint32_t barrier;
static void *worker(void *arg)
{
    uint32_t ticket = FL_LOAD(&rec.active);
    FL_ADD(&barrier,1);
    while (FL_LOAD(&barrier)!=2) {}
    const uint32_t parity=*(uint32_t *)arg;
    for (uint32_t j=0; j<FL_CAP/2; ++j) {
        uint32_t i=FL_CAP-2u-2u*j+parity;
        put(ticket,i,FL_MAIN,6000,4000);
    }
    return NULL;
}
static void concurrent(void)
{
    for (int n=0; n<64; ++n) {
        start(0);
        pthread_t t[2];
        uint32_t p[]={0,1};
        FL_STORE(&barrier,0);
        for (int i=0;i<2;i++) assert(!pthread_create(&t[i],0,worker,p+i));
        for (int i=0;i<2;i++) assert(!pthread_join(t[i],0));
        stop(600);
        assert(rev.frames==FL_CAP && !rev.flags && !rec.writers);
        for (unsigned i=0;i<FL_CAP;i++)
            assert(rec.log.events[i].tick-rec.log.h.begin==i);
    }
}

int main(void)
{
    geometry();
    watch();
    fit_trials();
    learner();
    edge_cases();
    concurrent();
    puts("PASS engine, bounds, wrap, invalid keys, lost events, 6144 power selections, 9851 rounding cases, 64 x 512 concurrent rows");
    return 0;
}
