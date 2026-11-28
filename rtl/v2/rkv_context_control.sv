// A single shared executor pins its source and destination until the operation is consumed.
// Ordinary CPU reset does not reset this owner or the native retirement counters.
module rkv_context_control #(parameter int unsigned CAP=512,MAX_ROWS=4) (
    input logic clk,cold_reset,drained,fabric_fault,
    input logic cmd_valid,cmd_slot,cmd_emit,
    input logic [1:0] cmd_op,
    input logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr,
    output logic cmd_ready,
    input logic cancel_valid,cancel_slot,
    input logic [31:0] cancel_tag,cancel_gen,
    output logic cancel_take,cancel_pending,
    output logic cq_valid,cq_slot,cq_has_token,ack_take,isolated,
    output logic [1:0] cq_status,
    output logic [31:0] cq_tag,cq_gen,cq_token,
    input logic ack_valid,ack_slot,
    input logic [31:0] ack_tag,ack_gen,
    output logic [1:0] slot_state[2],
    output logic [31:0] generation[2],committed[2],
    output logic work_slot,work_emit,compute_valid,compute_ack,maint_valid,maint_ack,work_scrub,
    output logic [31:0] work_count,work_addr,work_insns,work_logits,
    input logic compute_ready,compute_done,compute_slot,feedback_store,maint_ready,maint_done,maint_failed,
    input logic [31:0] compute_tag,feedback_word,
    input logic [1:0] compute_status
);
    localparam logic [1:0] OPEN=0,EXEC=1,RESTORE=2,SCRUB=3;
    localparam logic [1:0] FREE=0,LIVE=1,DIRTY=2;
    typedef enum logic [2:0] {IDLE,ISSUE,WAIT_WORK,RESPONSE} phase_t;
    phase_t phase;
    logic [1:0] op;
    logic [31:0] last_tag,observed_token;
    logic cancelled,seen,duplicate_token,quiet_q;
    wire correct_compute=compute_tag==cq_tag && compute_slot==cq_slot;
    wire orphan=(compute_done && !(phase==WAIT_WORK && op==EXEC && correct_compute)) ||
                (maint_done && !(phase==WAIT_WORK && op!=EXEC));
    wire quiet=drained && !fabric_fault && !isolated && !orphan;
    wire barrier=quiet && quiet_q;
    wire active=phase==ISSUE || phase==WAIT_WORK;
    logic legal;
    always_comb begin
        legal=cmd_tag>last_tag;
        case(cmd_op)
            OPEN: legal &= slot_state[cmd_slot]==FREE && generation[cmd_slot]!=32'hffffffff &&
                           cmd_gen==generation[cmd_slot]+1 && cmd_pos==0 && cmd_count==0;
            EXEC: legal &= slot_state[cmd_slot]==LIVE && cmd_gen==generation[cmd_slot] &&
                           cmd_pos==committed[cmd_slot] && cmd_count>0 && cmd_count<=MAX_ROWS &&
                           {1'b0,cmd_pos}+{1'b0,cmd_count}<=CAP;
            RESTORE: legal &= slot_state[cmd_slot]==LIVE && cmd_gen==generation[cmd_slot] &&
                              cmd_pos==0 && committed[cmd_slot]==0 && cmd_count>0 &&
                              slot_state[!cmd_slot]==LIVE && cmd_peer_gen==generation[!cmd_slot] &&
                              cmd_count<=committed[!cmd_slot] && cmd_count<=CAP;
            SCRUB: legal &= slot_state[cmd_slot]!=FREE && cmd_gen==generation[cmd_slot] && cmd_count==0;
        endcase
    end
    assign cmd_ready=phase==IDLE && !cold_reset && barrier;
    assign cancel_take=cancel_valid && active && (op==EXEC || op==RESTORE) && !cancelled &&
                       cancel_slot==cq_slot && cancel_gen==cq_gen && cancel_tag==cq_tag && !fabric_fault && !isolated && !orphan;
    assign cancel_pending=cancelled || cancel_take;
    assign cq_valid=phase==RESPONSE;
    assign ack_take=cq_valid && ack_valid && ack_slot==cq_slot && ack_tag==cq_tag && ack_gen==cq_gen && barrier;
    assign work_slot=cq_slot;
    assign work_scrub=op==SCRUB;
    assign compute_valid=phase==ISSUE && op==EXEC;
    assign maint_valid=phase==ISSUE && op!=EXEC;
    assign compute_ack=phase==WAIT_WORK && op==EXEC && correct_compute && barrier;
    assign maint_ack=phase==WAIT_WORK && op!=EXEC && barrier;
    wire returned=(compute_ack && compute_done) || (maint_ack && maint_done);
    always_ff @(posedge clk) begin
        if(cold_reset) begin
            phase<=IDLE;op<=OPEN;last_tag<=0;quiet_q<=0;cancelled<=0;isolated<=0;
            cq_tag<=0;cq_gen<=0;cq_slot<=0;cq_status<=0;cq_has_token<=0;cq_token<=0;
            work_count<=0;work_addr<=0;work_insns<=0;work_logits<=0;work_emit<=0;
            seen<=0;duplicate_token<=0;observed_token<=0;
            for(int s=0;s<2;s++) begin slot_state[s]<=FREE;generation[s]<=0;committed[s]<=0; end
        end else begin
            quiet_q<=quiet;
            if(fabric_fault || orphan) isolated<=1;
            if(cancel_take) cancelled<=1;
            if(feedback_store && phase==WAIT_WORK && op==EXEC) begin
                if(seen || !work_emit) duplicate_token<=1;
                observed_token<=feedback_word;seen<=1;
            end
            case(phase)
                IDLE: if(cmd_ready && cmd_valid) begin
                    cq_tag<=cmd_tag;cq_gen<=cmd_gen;cq_slot<=cmd_slot;op<=cmd_op;
                    cq_has_token<=0;cq_token<=0;cq_status<=0;
                    cancelled<=0;seen<=0;duplicate_token<=0;
                    if(cmd_tag>last_tag) last_tag<=cmd_tag;
                    work_addr<=cmd_addr;work_insns<=cmd_insns;work_logits<=cmd_logits_addr;
                    work_emit<=cmd_emit;work_count<=cmd_count;
                    if(!legal) begin cq_status<=1;phase<=RESPONSE;end
                    else phase<=cmd_op==OPEN ? RESPONSE : ISSUE;
                end
                ISSUE: if ((op==EXEC && compute_ready) || (op!=EXEC && maint_ready)) phase<=WAIT_WORK;
                WAIT_WORK: if(returned) begin
                    if((op==EXEC && (compute_status!=0 || duplicate_token || (work_emit && !seen))) ||
                       (op!=EXEC && maint_failed)) cq_status<=2;
                    else if(cancel_pending) cq_status<=3;
                    else if(op==EXEC && work_emit) begin cq_has_token<=1;cq_token<=observed_token;end
                    phase<=RESPONSE;
                end
                RESPONSE: if(ack_take) begin
                    if(cq_status==0) case(op)
                        OPEN: begin generation[cq_slot]<=cq_gen;slot_state[cq_slot]<=LIVE;committed[cq_slot]<=0;end
                        EXEC: committed[cq_slot]<=committed[cq_slot]+work_count;
                        RESTORE: committed[cq_slot]<=work_count;
                        SCRUB: begin slot_state[cq_slot]<=FREE;committed[cq_slot]<=0;end
                    endcase
                    else if(cq_status==2 || cq_status==3) slot_state[cq_slot]<=DIRTY;
                    phase<=IDLE;
                end
                default: isolated<=1;
            endcase
        end
    end
endmodule
