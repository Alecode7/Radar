#include "product_protocol.h"
#include <string.h>
static uint16_t get16(const uint8_t *b) {return (uint16_t)(b[0]|((uint16_t)b[1]<<8));}
static uint32_t get32(const uint8_t *b) {return b[0]|((uint32_t)b[1]<<8)|((uint32_t)b[2]<<16)|((uint32_t)b[3]<<24);}
static void put16(uint8_t *b,uint16_t v) {b[0]=(uint8_t)v;b[1]=(uint8_t)(v>>8);}
static void put32(uint8_t *b,uint32_t v) {unsigned i;for(i=0;i<4u;i++)b[i]=(uint8_t)(v>>(i*8u));}
static void put64(uint8_t *b,uint64_t v) {put32(b,(uint32_t)v);put32(b+4,(uint32_t)(v>>32));}
static void changed(ProductStartup *b) {if(b->sequence!=UINT32_MAX)b->sequence++;}
void boot_policy_default(BootPolicy *p) {memset(p,0,sizeof(*p));p->revision=1;p->automatic=1;p->source_timeout_ms=30000;p->frame_timeout_ms=5000;}
void boot_policy_encode(const BootPolicy *p,uint8_t *out) {
    memset(out,0,16);put16(out,1);put16(out+2,16);put32(out+4,p->revision);
    out[8]=p->automatic;put16(out+10,p->source_timeout_ms);put16(out+12,p->frame_timeout_ms);
}
int boot_policy_decode(const uint8_t *in,size_t n,BootPolicy *p) {
    if(n!=16u || get16(in)!=1u || get16(in+2)!=16u || !get32(in+4) || in[8]>1u || in[9] || get16(in+14))return 0;
    p->revision=get32(in+4);p->automatic=in[8];p->source_timeout_ms=get16(in+10);p->frame_timeout_ms=get16(in+12);
    return p->source_timeout_ms>=5000u && p->source_timeout_ms<=60000u && p->frame_timeout_ms>=1000u && p->frame_timeout_ms<=30000u;
}
void startup_init(ProductStartup *b,uint32_t now) {
    memset(b,0,sizeof(*b));b->began=b->stage_at=now;b->sequence=1;boot_policy_default(&b->policy);b->active_policy=b->policy;
}
void startup_stage(ProductStartup *b,unsigned stage,unsigned reason,uint32_t now) {
    if(b->stage!=stage || b->reason!=reason) {b->stage=(uint8_t)stage;b->reason=(uint16_t)reason;b->stage_at=now;changed(b);}
    if(stage==BOOT_FAULT)b->auto_inhibited=1;
}
void startup_check(ProductStartup *b,uint32_t bit,int pass,unsigned reason,uint32_t now) {
    uint32_t tested=b->tested,passed=b->passed,failed=b->failed;
    b->tested|=bit;
    if(pass) {b->passed|=bit;b->failed&=~bit;}else {b->failed|=bit;b->passed&=~bit;}
    if(tested!=b->tested || passed!=b->passed || failed!=b->failed)changed(b);
    if(!pass)startup_stage(b,BOOT_FAULT,reason,now);
    b->ready=(uint8_t)((b->passed&BOOT_REQUIRED)==BOOT_REQUIRED && !(b->failed&BOOT_REQUIRED));
}
void startup_remote(ProductStartup *b,uint32_t tested,uint32_t passed,uint32_t failed,uint32_t frames,uint32_t now) {
    uint32_t delta=frames-b->frames;
    b->radar_tested=tested;b->radar_passed=passed;b->radar_failed=failed;
    if(!b->have_remote || (delta && delta<UINT32_C(0x80000000)))b->frame_at=now;
    if(b->have_remote && delta>=UINT32_C(0x80000000) && b->had_monitoring)
        startup_check(b,BOOT_SAMPLING,0,BOOT_ERR_SAMPLE_STALE,now);
    b->frames=frames;b->have_remote=1;b->last_remote=now;
    startup_check(b,BOOT_LINK,1,0,now);
    if(failed || ((tested|passed|failed)&~15u) || ((passed|failed)&~tested) || (passed&failed)) {
        startup_check(b,BOOT_RADAR_INIT,0,BOOT_ERR_RADAR_INIT,now);
    } else if((tested&15u)==15u && (passed&15u)==15u)startup_check(b,BOOT_RADAR_INIT,1,0,now);
    else {
        if(b->passed&BOOT_RADAR_INIT) {b->passed&=~BOOT_RADAR_INIT;b->ready=0;changed(b);}
        if(b->had_monitoring)startup_check(b,BOOT_RADAR_INIT,0,BOOT_ERR_RADAR_INIT,now);
    }
}
void startup_stop(ProductStartup *b,uint32_t now) {
    b->auto_inhibited=1;
    if(b->stage!=BOOT_FAULT) {
        b->tested&=~BOOT_SAMPLING;b->passed&=~BOOT_SAMPLING;b->failed&=~BOOT_SAMPLING;
        startup_stage(b,BOOT_STOPPED,0,now);
    }
}
void startup_step(P1State *s,uint32_t now) {
    ProductStartup *b=&s->startup;
    if(!b->enforced)return;
    b->ready=(uint8_t)((b->passed&BOOT_REQUIRED)==BOOT_REQUIRED && !(b->failed&BOOT_REQUIRED));
    if(s->monitoring && !b->had_monitoring) {
        b->had_monitoring=1;b->start_at=now;b->frame_base=b->frames;b->frame_at=now;
        startup_check(b,BOOT_INSTALL,1,0,now);
        b->tested&=~BOOT_SAMPLING;b->passed&=~BOOT_SAMPLING;b->failed&=~BOOT_SAMPLING;
        startup_stage(b,BOOT_VERIFY_DATA,0,now);
    }
    if(!s->monitoring)b->had_monitoring=0;
    if(b->failed) {
        startup_stage(b,BOOT_FAULT,b->reason?b->reason:BOOT_ERR_CONTROL,now);
        if(s->monitoring)(void)p1_begin_control(s,0,now);
        return;
    }
    if(!b->ready) {
        if(now-b->began>=b->active_policy.source_timeout_ms)startup_check(b,BOOT_LINK,0,BOOT_ERR_SOURCE_TIMEOUT,now);
        else if(b->stage!=BOOT_STOPPED)startup_stage(b,BOOT_WAIT_SOURCE,0,now);
        return;
    }
    if(s->ctrl==P1_CONTROL_FAULT) {
        startup_stage(b,BOOT_FAULT,(s->pending_action==3u)?BOOT_ERR_INSTALL:BOOT_ERR_CONTROL,now);return;
    }
    if(s->monitoring) {
        uint32_t delta=b->frames-b->frame_base;
        if(!(b->passed&BOOT_SAMPLING)) {
            if(delta && delta<UINT32_C(0x80000000)) {
                startup_check(b,BOOT_SAMPLING,1,0,now);startup_stage(b,BOOT_RUNNING,0,now);
            } else if(now-b->start_at>=b->active_policy.frame_timeout_ms)startup_check(b,BOOT_SAMPLING,0,BOOT_ERR_SAMPLE_TIMEOUT,now);
        } else if(now-b->frame_at>=b->active_policy.frame_timeout_ms)startup_check(b,BOOT_SAMPLING,0,BOOT_ERR_SAMPLE_STALE,now);
        if(b->failed && s->monitoring)(void)p1_begin_control(s,0,now);
        return;
    }
    if(s->ctrl==P1_PENDING) {
        if(s->pending_action==1u || s->pending_action==3u)startup_stage(b,BOOT_STARTING,0,now);
        return;
    }
    if(b->auto_inhibited) {startup_stage(b,BOOT_STOPPED,0,now);return;}
    startup_stage(b,BOOT_READY,0,now);
    if(b->active_policy.automatic && !b->auto_attempted) {
        int ret;b->auto_attempted=1;changed(b);ret=p1_begin_control(s,1,now);
        if(ret==P1_OK)startup_stage(b,BOOT_STARTING,0,now);
        else startup_stage(b,BOOT_FAULT,BOOT_ERR_CONTROL,now);
    }
}
void startup_body(const P1State *s,uint8_t *out,uint32_t now) {
    const ProductStartup *b=&s->startup;
    memset(out,0,96);put64(out,s->boot_id);put64(out+8,s->uptime_ms);put32(out+16,b->sequence);
    out[20]=b->stage;out[21]=b->ready;out[22]=b->active_policy.automatic;
    out[23]=(uint8_t)(!b->active_policy.automatic?0u:b->auto_inhibited?3u:b->auto_attempted?2u:1u);
    out[24]=s->ctrl;out[25]=s->monitoring;put16(out+26,b->reason);
    put32(out+28,now-b->began);put32(out+32,now-b->stage_at);put32(out+36,BOOT_REQUIRED);
    put32(out+40,b->tested);put32(out+44,b->passed);put32(out+48,b->failed);put32(out+52,BOOT_UNSUPPORTED);
    put32(out+56,b->warnings);put32(out+60,b->radar_tested);put32(out+64,b->radar_passed);put32(out+68,b->radar_failed);
    put32(out+72,b->frame_base);put32(out+76,b->frames);put32(out+80,s->monitor_id);put32(out+84,s->control_error);
    put32(out+88,b->have_remote?now-b->last_remote:UINT32_MAX);put32(out+92,b->policy.revision);
}
