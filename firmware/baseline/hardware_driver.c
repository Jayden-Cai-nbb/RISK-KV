#include "manager.h"
#include "../m1/layout.h"
#ifndef CACHE_STAGE
#define CACHE_STAGE 0
#endif
static volatile uint32_t *const reg=(volatile uint32_t*)0x40000000u;
static uint32_t known;
#if CACHE_STAGE
static uint32_t staged[9];
#endif
static void set(unsigned i,uint32_t value){
#if CACHE_STAGE
    if((known&(1u<<i))&&staged[i]==value)return;
    staged[i]=value;known|=1u<<i;
#endif
    reg[(RKV_REG_SESSION_LO>>2)+i]=value;
}
void manager_event(manager *s,const event *e){
    (void)s;
    if(e->kind==EV_COLD){known=0;return;}
    if(e->kind==EV_RESET){reg[RKV_REG_RESET>>2]=1;return;}
    if(e->kind!=EV_SUBMIT&&e->kind!=EV_ACK&&e->kind!=EV_CANCEL)return;
    set(0,e->id.session_lo);set(1,e->id.session_hi);set(2,e->id.epoch);
    set(3,e->id.sequence_lo);set(4,e->id.sequence_hi);set(5,e->id.context);set(6,e->id.generation);
    if(e->kind==EV_SUBMIT){
        /* Both candidates know tokens are unused outside DECODE. */
        if(e->op==RKV_OP_DECODE){set(7,e->token0);set(8,e->token1);}
        reg[RKV_REG_COMMAND>>2]=e->op;
    }else reg[(e->kind==EV_ACK?RKV_REG_ACK:RKV_REG_CANCEL)>>2]=1;
}
