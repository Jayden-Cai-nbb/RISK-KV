#ifndef RKV_SW_MANAGER_H
#define RKV_SW_MANAGER_H
#include <stdint.h>
/* Event-level software management, not a clock-by-clock RTL interpreter.
 * Executor/cleaner retirement and durable reset/error supervision are external.
 * The caller must deliver accepted events once, with coherent snapshots.
 */
enum { EV_SUBMIT, EV_WORK_ACCEPT, EV_WORK_DONE, EV_CLEAN_ACCEPT, EV_CLEAN_DONE,
       EV_ACK, EV_CANCEL, EV_RESET, EV_DRAIN, EV_FAULT, EV_COLD };
enum { IDLE, WORK_REQUEST, WORK_WAIT, CLEAN_REQUEST, CLEAN_WAIT, COMPLETION,
       RESET_DRAIN, RESET_CLEAN_REQUEST, RESET_CLEAN_WAIT, QUARANTINE };
typedef struct { uint32_t session_lo,session_hi,epoch,sequence_lo,sequence_hi,context,generation; } identity;
typedef struct { uint32_t kind,op; identity id; uint32_t token0,token1,status,idle,cancel; } event;
typedef struct {
    uint32_t phase,isolated,reset_pending,session_valid,session_lo,session_hi,epoch;
    uint32_t next_lo,next_hi,generation,object_id,object_state,bound,built,decoded;
    uint32_t accepted_lo,accepted_hi,rejected_lo,rejected_hi,committed_lo,committed_hi,error;
    uint32_t cq_op,cq_status; identity cq;
    uint32_t cq_token0,cq_token1,work_decode,args[8],cancelled;
} manager;
void manager_event(manager *s,const event *e);
void manager_observe(const manager *s,uint32_t *out);
#define EVENT_WORDS 14
#define OBS_WORDS 46
#endif
