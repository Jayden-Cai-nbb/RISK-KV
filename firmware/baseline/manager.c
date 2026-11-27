#include "manager.h"
#include "../m1/layout.h"
static void inc(uint32_t *lo,uint32_t *hi){if(++*lo==0)++*hi;}
static int same(const identity *a,const identity *b){
    return a->session_lo==b->session_lo&&a->session_hi==b->session_hi&&a->epoch==b->epoch&&
           a->sequence_lo==b->sequence_lo&&a->sequence_hi==b->sequence_hi&&a->context==b->context&&a->generation==b->generation;
}
static void reject(manager *s,uint32_t error){s->error=error;inc(&s->rejected_lo,&s->rejected_hi);}
static int active(const manager *s){return s->phase==WORK_REQUEST||s->phase==WORK_WAIT;}
static uint32_t admit(const manager *s,const event *e){
    const identity *i=&e->id;uint32_t error=0;
    if(i->epoch!=s->epoch||i->sequence_lo!=s->next_lo||i->sequence_hi!=s->next_hi||
       (s->next_lo==UINT32_MAX&&s->next_hi==UINT32_MAX))error=1;
    else if(e->op==RKV_OP_BOOT){if(s->session_valid||!(i->session_lo|i->session_hi)||s->object_state!=0)error=2;}
    else if(!s->session_valid||i->session_lo!=s->session_lo||i->session_hi!=s->session_hi||i->generation!=s->generation)error=1;
    else if(e->op==RKV_OP_REGISTER){if(s->object_state!=0||!i->context||s->generation==UINT32_MAX)error=3;}
    else if(i->context!=s->object_id)error=1;
    else switch(e->op){
    case RKV_OP_BUILD:if(s->object_state!=1||s->built>=RKV_PREFIX_TOKENS)error=3;break;
    case RKV_OP_SEAL:if(s->object_state!=1||s->built!=RKV_PREFIX_TOKENS)error=3;break;
    case RKV_OP_BIND:if(s->object_state!=2||s->bound)error=3;break;
    case RKV_OP_DECODE:
        if(s->object_state!=2||!s->bound||s->decoded>=RKV_DECODE_STEPS)error=3;
        else if(e->token0>=RKV_VOCAB||e->token1>=RKV_VOCAB)error=4;
        break;
    case RKV_OP_RELEASE:if(s->object_state!=2||!s->bound)error=3;break;
    case RKV_OP_RETIRE:if(s->object_state==0||s->object_state==3)error=3;break;
    case RKV_OP_RECOVER:if(s->object_state!=3)error=3;break;
    default:error=5;break;
    }
    /* idle denotes the common supervisor's two-consecutive-idle qualification. */
    return e->idle?error:6;
}
void manager_event(manager *s,const event *e){
    if(e->kind==EV_COLD){
        uint32_t *p=(uint32_t*)s;for(unsigned i=0;i<sizeof(*s)/4;i++)p[i]=0;
        s->epoch=1;s->next_lo=1;return;
    }
    switch(e->kind){
    case EV_SUBMIT:{
        if(s->phase!=IDLE||s->isolated||s->reset_pending)return; /* no ready/accept */
        uint32_t err=admit(s,e);if(err){reject(s,err);return;}
        s->cq_op=e->op;s->cq_status=0;s->cq.session_lo=e->id.session_lo;s->cq.session_hi=e->id.session_hi;s->cq.epoch=e->id.epoch;
        s->cq.sequence_lo=e->id.sequence_lo;s->cq.sequence_hi=e->id.sequence_hi;s->cq.context=e->id.context;s->cq.generation=e->id.generation;s->cq_token0=s->cq_token1=0;
        inc(&s->next_lo,&s->next_hi);inc(&s->accepted_lo,&s->accepted_hi);s->error=0;s->cancelled=0;
        if(e->op==RKV_OP_BUILD||e->op==RKV_OP_DECODE){
            uint32_t n=e->op==RKV_OP_BUILD?s->built:s->decoded,b=RKV_KV_BASE;
            s->work_decode=e->op==RKV_OP_DECODE;
            if(!s->work_decode){s->args[0]=0;s->args[1]=0u-(n<<2);s->args[2]=b;s->args[3]=b+n;
                s->args[4]=b+(n<<2);s->args[5]=b+(n<<7);s->args[6]=n<<2;s->args[7]=n<<8;}
            else {s->args[0]=0u-(n<<2);s->args[1]=b;s->args[2]=b+n;s->args[3]=b+(n<<2);
                s->args[4]=b+(n<<7);s->args[5]=e->token1<<12;s->args[6]=n<<8;s->args[7]=e->token0<<12;}
            s->phase=WORK_REQUEST;
        }else if(e->op==RKV_OP_RELEASE||e->op==RKV_OP_RETIRE||e->op==RKV_OP_RECOVER)s->phase=CLEAN_REQUEST;
        else s->phase=COMPLETION;
        break;}
    case EV_WORK_ACCEPT:if(s->phase==WORK_REQUEST)s->phase=WORK_WAIT;break;
    case EV_WORK_DONE:
        if(s->phase!=WORK_WAIT){s->isolated=1;s->error=18;if(s->phase==IDLE||s->phase==COMPLETION)s->phase=QUARANTINE;
        break;}
        if(e->cancel){if(same(&e->id,&s->cq))s->cancelled=1;else reject(s,7);}
        s->cq_token0=e->token0;s->cq_token1=e->token1;
        s->cq_status=e->status?2:(s->cancelled?1:0);
        s->phase=s->isolated?QUARANTINE:(s->reset_pending?RESET_DRAIN:COMPLETION);break;
    case EV_CLEAN_ACCEPT:
        if(s->phase==CLEAN_REQUEST)s->phase=CLEAN_WAIT;
        else if(s->phase==RESET_CLEAN_REQUEST)s->phase=RESET_CLEAN_WAIT;
        break;
    case EV_CLEAN_DONE:
        if(s->phase!=CLEAN_WAIT&&s->phase!=RESET_CLEAN_WAIT){s->isolated=1;s->error=18;if(s->phase==IDLE||s->phase==COMPLETION)s->phase=QUARANTINE;
        break;}
        if(s->isolated){s->phase=QUARANTINE;
        break;}
        if(s->phase==CLEAN_WAIT)s->phase=s->reset_pending?RESET_DRAIN:COMPLETION;
        else {
            if(s->epoch==UINT32_MAX){s->phase=QUARANTINE;s->isolated=1;break;}
            s->epoch++;s->next_lo=1;s->next_hi=0;s->session_valid=0;s->session_lo=s->session_hi=0;
            s->object_state=0;s->bound=0;s->built=s->decoded=0;s->reset_pending=0;s->error=0;s->phase=IDLE;
        }break;
    case EV_ACK:
        if(s->phase!=COMPLETION||s->isolated||s->reset_pending||!same(&e->id,&s->cq)){reject(s,8);break;}
        s->phase=IDLE;s->error=0;
        if(s->cq_status){s->object_state=3;break;}
        switch(s->cq_op){
        case RKV_OP_BOOT:s->session_lo=s->cq.session_lo;s->session_hi=s->cq.session_hi;s->session_valid=1;break;
        case RKV_OP_REGISTER:s->object_id=s->cq.context;s->generation++;s->object_state=1;s->built=s->decoded=0;s->bound=0;break;
        case RKV_OP_BUILD:s->built+=RKV_ROWS_PER_BUILD;inc(&s->committed_lo,&s->committed_hi);break;
        case RKV_OP_SEAL:s->object_state=2;break;
        case RKV_OP_BIND:s->bound=1;s->decoded=0;break;
        case RKV_OP_DECODE:s->decoded++;inc(&s->committed_lo,&s->committed_hi);break;
        case RKV_OP_RELEASE:s->bound=0;s->decoded=0;break;
        case RKV_OP_RETIRE:case RKV_OP_RECOVER:s->object_state=0;s->bound=0;s->built=s->decoded=0;break;
        default:s->isolated=1;s->error=19;s->phase=QUARANTINE;
        break;
        }break;
    case EV_CANCEL:if(active(s)&&same(&e->id,&s->cq))s->cancelled=1;else reject(s,7);break;
    case EV_RESET:
        s->reset_pending=1;
        if(s->phase==IDLE||s->phase==COMPLETION)s->phase=RESET_DRAIN;
        break;
    case EV_DRAIN:
        if(s->phase==RESET_DRAIN&&e->idle&&!s->isolated&&s->epoch!=UINT32_MAX)s->phase=RESET_CLEAN_REQUEST;
        break;
    case EV_FAULT:
        if(!s->isolated)s->error=17;
        s->isolated=1;
        if(s->phase==IDLE||s->phase==COMPLETION||s->phase==RESET_DRAIN)s->phase=QUARANTINE;
        break;
    default:break;
    }
}
void manager_observe(const manager *s,uint32_t *o){
    o[0]=s->phase==IDLE&&!s->isolated&&!s->reset_pending;
    o[1]=s->phase==COMPLETION&&!s->isolated&&!s->reset_pending;
    o[2]=s->cq_op;o[3]=s->cq_status;
    o[4]=s->cq.session_lo;o[5]=s->cq.session_hi;o[6]=s->cq.epoch;o[7]=s->cq.sequence_lo;o[8]=s->cq.sequence_hi;
    o[9]=s->cq.context;o[10]=s->cq.generation;o[11]=s->cq_token0;o[12]=s->cq_token1;
    o[13]=s->phase==WORK_REQUEST;o[14]=s->phase==WORK_WAIT;o[15]=s->work_decode;
    for(unsigned i=0;i<8;i++)o[16+i]=s->args[i];
    o[24]=s->phase==CLEAN_REQUEST||s->phase==RESET_CLEAN_REQUEST;
    o[25]=s->phase==CLEAN_WAIT||s->phase==RESET_CLEAN_WAIT;
    o[26]=s->phase==RESET_CLEAN_REQUEST||s->cq_op!=RKV_OP_RELEASE;
    o[27]=s->isolated;o[28]=s->reset_pending;o[29]=s->session_valid;o[30]=s->session_lo;o[31]=s->session_hi;o[32]=s->epoch;
    o[33]=s->next_lo;o[34]=s->next_hi;o[35]=s->generation;o[36]=s->object_id;o[37]=s->object_state;o[38]=s->bound;
    o[39]=s->built;o[40]=s->decoded;o[41]=s->accepted_lo;o[42]=s->rejected_lo;o[43]=s->committed_lo;o[44]=s->error;
    o[45]=s->accepted_hi|s->rejected_hi|s->committed_hi; /* traces keep counters below 2^32 */
}
