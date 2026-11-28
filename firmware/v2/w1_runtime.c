/* Two tool/Worker dependencies and a Reducer on the same serialized device runtime.
 * The CPU observes native greedy output; decode kernels load the prior token from DDR. */
#include <stdint.h>

enum { TAG, GEN, PEER, POS, COUNT, CODE, INSNS, LOGITS, SUBMIT, STATUS,
       CQ_TAG, CQ_GEN, TOKEN, ACK, CANCEL, ISOLATED, RESTORE_MODE, LAYER_STRIDE, SHAPE, SEGMENT, STREAM_STOPPED };
enum { START, TOOLS, FINISH, GENERATED };
enum { OPEN, EXEC, RESTORE, SCRUB };
static volatile uint32_t *const device=(volatile uint32_t *)0x41000000u;
static volatile uint32_t *const workflow=(volatile uint32_t *)0x42000000u;
typedef struct {
    uint32_t tag, identity, generation, peer_generation, position, count;
    uint32_t code, insns, logits, call;
} command;
typedef struct {
    uint32_t count, eos_a, eos_b, vocab;
    command commands[];
} deployment;
#ifdef RKV_DUAL_W1_PLAN
static const deployment *plan;
#else
static const deployment *const plan=(const deployment *)0x8000u;
#endif
static const command open_slot[2]={{.identity=OPEN},{.identity=OPEN|4}};
static const command scrub_slot[2]={{.identity=SCRUB},{.identity=SCRUB|4}};
enum { AUTO_2D, FW_FLAT, FW_2D };
enum { LAYERS=28, HEADS=8, CAP=512, DIM=128, TILE=256, HEAD_BYTES=CAP*(2*DIM+8) };
static uint32_t restore_mode, layer_stride;

static void fail(uint32_t code) {
    workflow[FINISH]=0xbad00000u|code;
    for (;;) {}
}

static uint32_t token_integer(uint32_t raw) {
    if (!raw) return 0;
    uint32_t exp=(raw>>23)&255u;
    if ((raw>>31) || exp<127 || exp>144) fail(1);
    uint32_t mantissa=0x800000u|(raw&0x7fffffu);
    uint32_t shift=150-exp;
    uint32_t token=mantissa>>shift;
    if ((token<<shift)!=mantissa || token>=plan->vocab) fail(2);
    return token;
}

static inline void span(uint32_t offset, uint32_t bytes) {
    device[SHAPE]=bytes;
    device[SEGMENT]=offset;
}

static void submit_prefix(uint32_t count) {
    uint32_t layer_base=0;
    for(uint32_t layer=0;layer<LAYERS;layer++,layer_base+=layer_stride) {
        if(device[STREAM_STOPPED]) return;
        uint32_t base=layer_base;
        for(uint32_t head=0;head<HEADS;head++,base+=HEAD_BYTES) {
            span(base,count*DIM);
            span(base+CAP*DIM,count*4);
            uint32_t vt=base+CAP*(DIM+4);
            for(uint32_t pos=0;pos<count;pos+=TILE,vt+=TILE*DIM) {
                uint32_t remaining=count-pos;
                if(remaining>=TILE) {
                    span(vt,TILE*DIM);
                } else if(restore_mode==FW_2D) {
                    span(vt,UINT32_C(0x80000000)|remaining);
                } else {
                    // The shape is invariant across all rows. Each row costs a
                    // single posted store; hardware still retires every transfer.
                    device[SHAPE]=remaining;
                    for(uint32_t row=vt;row<vt+DIM*TILE;row+=TILE)
                        device[SEGMENT]=row;
                }
            }
            span(base+CAP*(2*DIM+4),count*4);
        }
    }
}

static uint32_t submit(const command *c, uint32_t tag, uint32_t gen, uint32_t peer_gen, uint32_t *token) {
    uint32_t slot=(c->identity>>2)&1u;
    device[TAG]=tag; device[GEN]=gen; device[PEER]=peer_gen;
    device[POS]=c->position; device[COUNT]=c->count; device[CODE]=c->code;
    device[INSNS]=c->insns; device[LOGITS]=c->logits; device[SUBMIT]=c->identity;
    if((c->identity&3)==RESTORE && restore_mode!=AUTO_2D && c->count>0 && c->count<=CAP)
        submit_prefix(c->count);
    uint32_t status=device[STATUS];
    if ((status>>3)!=slot || device[CQ_TAG]!=tag || device[CQ_GEN]!=gen) fail(6);
    if (!!(status&4)!=(!(status&3) && !!(c->identity&8))) fail(7);
    if (status&4) *token=token_integer(device[TOKEN]);
    device[ACK]=slot;
    return status&3;
}

int main(void) {
    uint32_t role=0, eos_mask=0, output_count=0;
    uint32_t tag=0, extra_gen[2]={0,0};
#ifdef RKV_DUAL_W1_PLAN
    plan=(const deployment *)((workflow[TOOLS]&256u) ? 0x9000u : 0x8000u);
#endif
    restore_mode=device[RESTORE_MODE];
    layer_stride=device[LAYER_STRIDE];
    if(restore_mode>FW_2D) fail(14);
    workflow[START]=1;
    for(uint32_t i=0;i<plan->count;i++) {
        const command *c=&plan->commands[i];
        if (c->call!=role) {
            if (c->call!=role+1 || !(eos_mask&(1u<<role))) fail(3);
            role=c->call;
            output_count=0;
        }
        if(role<2) {
            while(!(workflow[TOOLS]&(1u<<role))) {}
        } else if(role!=2 || (eos_mask&3)!=3) fail(4);
        if (eos_mask&(1u<<role)) fail(5);
        uint32_t slot=(c->identity>>2)&1u, op=c->identity&3;
        uint32_t gen=c->generation+extra_gen[slot], peer=c->peer_generation+extra_gen[1-slot],token=0;
        uint32_t status=submit(c,++tag,gen,peer,&token);
        if(status==3 && op==RESTORE) {
            // A cancelled restore has no published prefix and owns a dirty destination.
            if(submit(&open_slot[slot],++tag,gen+1,0,&token)!=1) fail(10);
            if(submit(&scrub_slot[slot],++tag,gen,0,&token)) fail(11);
            if(submit(&open_slot[slot],++tag,gen+1,0,&token)) fail(12);
            ++extra_gen[slot];
            status=submit(c,++tag,gen+1,peer,&token);
        }
        if(status) fail(13);
        if(c->identity&8) {
            workflow[GENERATED]=token;
            ++output_count;
            if(token==plan->eos_a || token==plan->eos_b) {
                if(output_count<2) fail(8);
                eos_mask|=1u<<role;
            }
        }
    }
    if (eos_mask!=7) fail(9);
    workflow[FINISH]=0x600d0001u;
    for (;;) {}
}
