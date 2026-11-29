/* A bounded DAG interpreter. Kernel descriptors bind a row mask and a shared
 * step range. All token values, dependencies and message lengths are resolved
 * by the CPU after receipt of the preceding events. */
#include <stdint.h>

enum { MAX_TASKS=16, SLOTS=4, MAX_MSG=128, MAX_CONTEXT=512, NONE=0xffffffffu };
enum { TOOL, INFER, SINK };
enum { WAIT, READY, RUNNING, DONE, DROPPED };
enum { LITERAL, MESSAGE };
enum { TAG, CODE, INSNS, MASK, STEP, INPUT, SUBMIT=9, STATUS, CQ_TAG, CQ_MASK,
       TOKEN, ACK=17, CANCEL, PORT_STATE, GENERATION, SCRUB=24, BINDING };
enum { START, TOOL_EVENTS, FINISH, ROW_LIMIT, SINK_START, SINK_TOKEN, SINK_END,
       TOOL_ACK, CANCEL_EVENTS, CANCEL_ACK, EVENT_WAIT, EVENT_SELECT, EVENT_LENGTH, EVENT_TOKEN, EVENT_INDEX };
typedef struct {
    uint32_t kind,flow,parents,segments,nsegments,slot,warm,limit,event;
} task_desc;
typedef struct { uint32_t kind,source,count; } segment;
typedef struct { uint32_t mask,addr,insns,span,base[SLOTS]; } kernel;
typedef struct { uint32_t magic,words,ntasks,nkernels,tasks,kernels,eos_a,eos_b; } header;
typedef struct { uint32_t state,input_len,out_len,pos,emitted,msg[MAX_MSG]; } task;
typedef struct { uint32_t owner,generation,dirty; } context;
typedef struct { uint32_t mask,tag,owner[SLOTS],gen[SLOTS],scrub,cancel_sent,feed,rows; } pending;
static const uint32_t *const rom=(const uint32_t *)0x8000;
static const header *const image=(const header *)0x8000;
static volatile uint32_t *const port=(volatile uint32_t *)0x41000000;
static volatile uint32_t *const host=(volatile uint32_t *)0x42000000;
static const task_desc *defs;
static const kernel *kernels;
static task tasks[MAX_TASKS];
static context contexts[SLOTS];
static pending issued;
static uint32_t finished,dropped,tools,cancelled,retries,last_tag,row_limit,turn,has_feed;
#ifdef RKV_DAG_POLICIES
static uint32_t schedule;
#else
enum { schedule=0 };
#endif
enum { EAGER_RECLAIM=1, SHORT_FLOW=2 };

static void fail(uint32_t n) {
    host[FINISH]=0xbad30000u|n;
    for(;;) {}
}
static uint32_t bit(uint32_t i) { return 1u<<i; }
/* Legacy grouped greedy kernels encode just the slot mask. A feed-only kernel
 * encodes its 1..4 consecutive positions in bits 8..10 and has a single owner. */
static uint32_t owners(const kernel *k) { return k->mask&15u; }
static uint32_t feed_rows(const kernel *k) { return k->mask>>8; }
static uint32_t popcount(uint32_t n) {
    uint32_t count=0;
    while(n) { n&=n-1;count++; }
    return count;
}
static uint32_t fbits(uint32_t v) {
    if(!v)return 0;
    if(v>=151936)fail(1);
    uint32_t top=0,x=v;
    while(x>1) { x>>=1;top++; }
    return ((127+top)<<23)|((v<<(23-top))&0x7fffffu);
}
static uint32_t token_id(uint32_t raw) {
    if(!raw)return 0;
    uint32_t exp=(raw>>23)&255;
    if((raw>>31) || exp<127 || exp>144)fail(2);
    uint32_t t=(0x800000u|(raw&0x7fffffu))>>(150-exp);
    if(fbits(t)!=raw)fail(3);
    return t;
}
static const uint32_t *span(uint32_t at,uint32_t count) {
    if(at>image->words || count>image->words-at)fail(4);
    return rom+at;
}
static const segment *parts(uint32_t id) { return (const segment *)span(defs[id].segments,defs[id].nsegments*3); }
static uint32_t length(const segment *s) { return s->kind==LITERAL ? s->count : tasks[s->source].out_len; }
static uint32_t input_at(uint32_t id,uint32_t pos) {
    const segment *seg=parts(id);
    for(uint32_t j=0;j<defs[id].nsegments;j++) {
        uint32_t len=length(&seg[j]);
        if(pos<len)return seg[j].kind==LITERAL ? rom[seg[j].source+pos] : tasks[seg[j].source].msg[pos];
        pos-=len;
    }
    fail(5);return 0;
}
static void validate(void) {
    uint32_t nt=image->ntasks,nk=image->nkernels;
    if(image->magic!=0x44414732 || image->words>5120 || !nt || nt>MAX_TASKS || !nk || nk>512)fail(6);
    defs=(const task_desc *)span(image->tasks,nt*(sizeof(task_desc)/4));
    kernels=(const kernel *)span(image->kernels,nk*(sizeof(kernel)/4));
    for(uint32_t i=0;i<nt;i++) {
        const task_desc *d=&defs[i];
        if(d->kind>SINK || (d->parents>>nt) || d->nsegments>16 || d->slot>=SLOTS ||
           (d->kind==INFER && (!d->limit || d->limit>MAX_MSG)) || (d->kind==TOOL && d->event>=32))fail(7);
        if(d->kind!=TOOL && d->event){
            uint32_t l=d->event&15,r=(d->event>>4)&15;
            if(!(d->event&0x80000000u) || d->event&0x3fffff00u || l>=nt || r>=nt ||
               !(d->parents&bit(l)) || !(d->parents&bit(r)) || defs[l].flow!=d->flow || defs[r].flow!=d->flow)fail(22);
        }
        const segment *s=parts(i);
        for(uint32_t j=0;j<d->nsegments;j++) {
            if(s[j].kind==LITERAL) { (void)span(s[j].source,s[j].count); }
            else if(s[j].kind!=MESSAGE || s[j].source>=nt || !(d->parents&bit(s[j].source)) ||
                    defs[s[j].source].kind==SINK || defs[s[j].source].flow!=d->flow)fail(8);
        }
    }
    uint32_t reachable=0;
    for(uint32_t pass=0;pass<nt;pass++) for(uint32_t i=0;i<nt;i++)
        if(!(defs[i].parents&~reachable))reachable|=bit(i);
    if(reachable+1!=bit(nt))fail(9);
    for(uint32_t i=0;i<nk;i++){
        const kernel *k=&kernels[i];uint32_t n=feed_rows(k);
        if(!owners(k) || k->mask&0xf0 || n>4 || (n && popcount(owners(k))!=1) || !k->span ||
           !k->insns || (k->addr&127))fail(10);
        if(n)has_feed=1;
    }
}
static void done(uint32_t id,uint32_t state) {
    tasks[id].state=state;finished|=bit(id);
    if(state==DROPPED)dropped|=bit(id);
}
static uint32_t release_tasks(void) {
    uint32_t changed=0;
    for(uint32_t i=0;i<image->ntasks;i++) {
        const task_desc *d=&defs[i];task *t=&tasks[i];
        if(t->state!=WAIT || (d->parents&~finished))continue;
        if((d->parents&dropped) || (cancelled&bit(i))) { done(i,DROPPED);changed=1;continue; }
        if(d->kind!=TOOL && d->event){
            const task *l=&tasks[d->event&15],*r=&tasks[(d->event>>4)&15];
            uint32_t same=l->out_len==r->out_len;
            for(uint32_t j=0;same && j<l->out_len;j++)if(l->msg[j]!=r->msg[j])same=0;
            if(same!=((d->event>>30)&1u)){done(i,DROPPED);changed=1;continue;}
        }
        if(d->kind==TOOL) {
            if(!(tools&bit(d->event)))continue;
            host[EVENT_SELECT]=d->event;t->out_len=host[EVENT_LENGTH];
            if(t->out_len>MAX_MSG)fail(11);
            for(uint32_t j=0;j<t->out_len;j++){
                host[EVENT_INDEX]=j;t->msg[j]=host[EVENT_TOKEN];if(t->msg[j]>=151936)fail(21);
            }
            done(i,DONE);changed=1;continue;
        }
        const segment *s=parts(i);uint32_t len=0;
        for(uint32_t j=0;j<d->nsegments;j++)len+=length(&s[j]);
        if(len>MAX_CONTEXT)fail(12);
        if(d->kind==SINK) {
            host[SINK_START]=i;
            for(uint32_t j=0;j<len;j++)host[SINK_TOKEN]=input_at(i,j);
            host[SINK_END]=len;done(i,DONE);changed=1;continue;
        }
        context *ctx=&contexts[d->slot];
        if(!len || d->warm>=len)fail(13);
        if(ctx->owner!=NONE)continue;
        if(ctx->generation==NONE)fail(14);
        ctx->owner=i;ctx->generation++;t->input_len=len;t->pos=ctx->generation==1 ? d->warm : 0;
        t->state=READY;changed=1;
    }
    return changed;
}

static void submit(uint32_t mask,const kernel *k,uint32_t step) {
    if(last_tag==NONE)fail(15);
    issued.tag=++last_tag;issued.mask=mask;issued.scrub=(k==0);issued.cancel_sent=0;
    issued.feed=k ? feed_rows(k) : 0;issued.rows=issued.feed ? issued.feed : 1;
    port[TAG]=issued.tag;port[MASK]=mask;
    uint32_t n=0;
    for(uint32_t s=0;s<SLOTS;s++) if(mask&bit(s)) {
        context *ctx=&contexts[s];task *t=&tasks[ctx->owner];
        issued.owner[s]=ctx->owner;issued.gen[s]=ctx->generation;port[GENERATION+s]=ctx->generation;
        if(k) {
            for(uint32_t j=0;j<issued.rows;j++){
                uint32_t v=t->pos+j<t->input_len ? input_at(ctx->owner,t->pos+j) : t->msg[t->out_len-1];
                port[INPUT+n++]=fbits(v);
            }
            t->state=RUNNING;
        }
    }
    if(k) { port[CODE]=k->addr;port[INSNS]=k->insns;port[STEP]=fbits(step);
        port[BINDING]=issued.feed ? 8+issued.feed : 0;port[SUBMIT]=issued.tag; }
    else port[SCRUB]=issued.tag;
}
/* Identify the actual successor waiting for this physical slot. */
static uint32_t reclaim_for(uint32_t s) {
    const context *ctx=&contexts[s];
    if(ctx->owner==NONE)return NONE;
    if(ctx->dirty)return ctx->owner;
    if(!(finished&bit(ctx->owner)))return NONE;
    for(uint32_t i=0;i<image->ntasks;i++)
        if(tasks[i].state==WAIT && defs[i].kind==INFER && defs[i].slot==s && !(defs[i].parents&~finished))return i;
    return NONE;
}

/* Upper bound from task descriptors and published messages. The four-row feed
 * and one-row output were about 5.12M and 5.65M prior native service cycles. */
static uint32_t remaining(uint32_t flow) {
    uint32_t cost=0;
    for(uint32_t i=0;i<image->ntasks;i++){
        const task_desc *d=&defs[i];const task *t=&tasks[i];
        if(d->kind!=INFER || d->flow!=flow || (finished&bit(i)))continue;
        uint32_t input=t->input_len,pos=t->pos;
        if(t->state==WAIT){
            input=0;pos=contexts[d->slot].generation==0 ? d->warm : 0;
            const segment *piece=parts(i);
            for(uint32_t j=0;j<d->nsegments;j++){
                const segment *v=&piece[j];
                if(v->kind==LITERAL || (finished&bit(v->source)))input+=length(v);
                else input+=defs[v->source].kind==TOOL ? MAX_MSG : defs[v->source].limit;
            }
        }
        uint32_t feed=input>pos+1 ? input-pos-1 : 0;
        cost+=10*(has_feed ? (feed+3)/4 : feed)+11*(d->limit-t->emitted);
    }
    return cost;
}

static uint32_t choose(void) {
    uint32_t ready=0;
    for(uint32_t s=0;s<SLOTS;s++) if(contexts[s].owner!=NONE && tasks[contexts[s].owner].state==READY)ready|=bit(s);
    uint32_t reclaim[SLOTS],fav=NONE;
    if(schedule) {
        uint32_t best_cost=NONE;
        for(uint32_t j=0;j<SLOTS;j++){
            uint32_t s=(turn+j)&3;reclaim[s]=(schedule&EAGER_RECLAIM) ? reclaim_for(s) : NONE;
            uint32_t id=ready&bit(s) ? contexts[s].owner : reclaim[s];
            if(id==NONE || !(schedule&SHORT_FLOW))continue;
            uint32_t cost=remaining(defs[id].flow);
            if(cost<best_cost){fav=id;best_cost=cost;}
        }
        if(schedule&EAGER_RECLAIM)for(uint32_t s=0;s<SLOTS;s++)
            if(reclaim[s]!=NONE && (fav==NONE || defs[reclaim[s]].flow==defs[fav].flow)){
                submit(bit(s),0,0);return 1;
            }
    }
    const kernel *best=0;uint32_t best_rank=0,best_step=0;
    for(uint32_t i=0;i<image->nkernels;i++) {
        const kernel *k=&kernels[i];
        uint32_t mask=owners(k),feed=feed_rows(k);
        if(mask&~ready)continue;
        uint32_t size=popcount(mask),step=NONE,first=SLOTS,preferred=0;
        if(size>row_limit)continue;
        for(uint32_t j=0;j<SLOTS;j++) {
            uint32_t s=(turn+j)&3;
            if(!(mask&bit(s)))continue;
            task *t=&tasks[contexts[s].owner];uint32_t pos=t->pos;
            if(fav!=NONE && defs[contexts[s].owner].flow==defs[fav].flow)preferred=1;
            if(feed && pos+feed>=t->input_len){step=NONE;break;}
            if(!feed && has_feed && pos+1<t->input_len){step=NONE;break;}
            if(pos<k->base[s] || pos-k->base[s]>=k->span || (step!=NONE && step!=pos-k->base[s])){step=NONE;break;}
            if(first==SLOTS)first=j;
            step=pos-k->base[s];
        }
        uint32_t rank=preferred*128+(feed ? feed : size)*16+(feed ? 8u : 0u)+(SLOTS-first);
        if(step!=NONE && rank>best_rank){best=k;best_rank=rank;best_step=step;}
    }
    if(best){
        submit(owners(best),best,best_step);
        for(uint32_t j=0;j<SLOTS;j++)if(owners(best)&bit((turn+j)&3)){turn=(turn+j+1)&3;break;}
        return 1;
    }
    if(ready)fail(16);
    for(uint32_t s=0;s<SLOTS;s++) {
#ifdef RKV_DAG_POLICIES
        if(reclaim_for(s)!=NONE){submit(bit(s),0,0);return 1;}
#else
        context *ctx=&contexts[s];
        if(ctx->owner==NONE)continue;
        uint32_t wanted=ctx->dirty;
        if(finished&bit(ctx->owner))for(uint32_t i=0;i<image->ntasks;i++)
            if(tasks[i].state==WAIT && defs[i].kind==INFER && defs[i].slot==s && !(defs[i].parents&~finished))wanted=1;
        if(wanted){submit(bit(s),0,0);return 1;}
#endif
    }
    return 0;
}

static void consume(void) {
    uint32_t status=port[STATUS];
    if(port[CQ_TAG]!=issued.tag || port[CQ_MASK]!=issued.mask || (status && status!=3))fail(17);
    uint32_t values[SLOTS],n=0;
    for(uint32_t s=0;s<SLOTS;s++)if(issued.mask&bit(s)) {
        if(contexts[s].owner!=issued.owner[s] || contexts[s].generation!=issued.gen[s] ||
           port[GENERATION+s]!=issued.gen[s])fail(18);
        if(!status && !issued.scrub && !issued.feed)values[s]=token_id(port[TOKEN+n++]);
    }
    port[ACK]=issued.tag;
    for(uint32_t s=0;s<SLOTS;s++)if(issued.mask&bit(s)) {
        context *ctx=&contexts[s];uint32_t id=ctx->owner;task *t=&tasks[id];
        if(issued.scrub) {
            if(status)fail(19);
            ctx->owner=NONE;ctx->dirty=0;
        } else if(status || ((cancelled|retries)&bit(id))) {
            ctx->dirty=1;t->out_len=t->emitted=0;
            if(cancelled&bit(id))done(id,DROPPED);else t->state=WAIT;
            retries&=~bit(id);
        } else {
            t->pos+=issued.rows;t->state=READY;
            if(!issued.feed && t->pos>=t->input_len) {
                uint32_t v=values[s];t->emitted++;
                if(v!=image->eos_a && v!=image->eos_b)t->msg[t->out_len++]=v;
                if(v==image->eos_a || v==image->eos_b || t->emitted==defs[id].limit)done(id,DONE);
            }
        }
    }
    issued.mask=0;
}

int main(void) {
    validate();
    for(uint32_t s=0;s<SLOTS;s++)contexts[s].owner=NONE;
#ifdef RKV_DAG_POLICIES
    uint32_t policy=host[ROW_LIMIT];row_limit=policy&7;schedule=policy>>8;
    if((policy&~0x307u) || !row_limit || row_limit>SLOTS)fail(20);
#else
    row_limit=host[ROW_LIMIT];if(!row_limit || row_limit>SLOTS)fail(20);
#endif
    host[START]=image->ntasks;
    while(1) {
        uint32_t events=host[TOOL_EVENTS],signal=host[CANCEL_EVENTS],changed=0;
        if(events){tools|=events;host[TOOL_ACK]=events;}
        if(signal){
            uint32_t cancel=signal&0xffffu,retry=signal>>16;
            if(cancel&retry)fail(23);
            cancelled|=cancel;retries|=retry&~finished;host[CANCEL_ACK]=signal;
            for(uint32_t s=0;s<SLOTS;s++) if(contexts[s].owner!=NONE && ((cancel|retry)&bit(contexts[s].owner))) {
                if((issued.mask&bit(s)) && !issued.scrub && !issued.cancel_sent && (port[PORT_STATE]&15)!=9) {
                    port[CANCEL]=issued.tag;issued.cancel_sent=1;
                } else if(!(issued.mask&bit(s)) && tasks[contexts[s].owner].state==READY) {
                    uint32_t id=contexts[s].owner;contexts[s].dirty=1;
                    tasks[id].out_len=tasks[id].emitted=0;
                    if(cancel&bit(id))done(id,DROPPED);else tasks[id].state=WAIT;
                    retries&=~bit(id);
                }
            }
        }
        if(issued.mask && (port[PORT_STATE]&15)==9){consume();changed=1;}
        while(release_tasks())changed=1;
        if(!issued.mask){
            if(choose())changed=1;
            else if(finished+1==bit(image->ntasks)){host[FINISH]=0x600d0002u;break;}
        }
        if(!changed)(void)host[EVENT_WAIT];
    }
    for(;;){}
}
