// Translate each new firmware incarnation to monotonically increasing physical
// tags and slot generations. A CPU reset transfers responsibility to this bus
// master; only the whole memory chain's cold reset clears the native executor.
module rkv_dag_guard(
    input logic clk,clk_f,cold_reset,platform_error,run_cpu,recover_request,host_barrier,hold_ack,
    input logic [31:0] program_base,program_limit,logits_base,input_table,output_table,first_kv,layer_stride,
    input logic cpu_valid,input logic [4:0] cpu_word,input logic [3:0] cpu_strb,input logic [31:0] cpu_wdata,
    output logic cpu_ready,cpu_error,output logic [31:0] cpu_rdata,
    output logic recovering,recovery_done,isolated,cq_valid,port_idle,computing,owned,active_scrub,command_accept,ack_take,
    output logic [1:0] completion,slot_state[4],output logic [3:0] active_mask,active_binding,
    output logic [31:0] epoch,last_tag,generation[4],output logic [63:0] consumed,
    output logic [1:0] n_cvalid,n_cwe,n_wvalid,output logic [1:0][24:0] n_caddr,
    output logic [1:0][511:0] n_wdata,output logic [1:0][63:0] n_wmask,
    input logic [1:0] n_cready,n_wready,n_rvalid,input logic [1:0][511:0] n_rdata,input logic [1:0][15:0] n_wdone
);
    typedef enum logic [2:0] {PROGRAM,DRAIN,SET_TAG,SET_MASK,SET_GEN,ISSUE_SCRUB} state_t;
    state_t state;
    localparam logic [1:0] FREE=0,LIVE=1,DIRTY=2;
    logic [31:0] tag_base,gen_base[4],staged_gen[4],p_write,p_read;
    logic [3:0] staged_mask,staged_binding;
    logic [1:0] scrub_slot,next_slot;
    logic has_slot,sent_cancel,internal_fault,port_fault,p_valid,p_ready,p_error;
    logic [4:0] p_word;logic [3:0] p_strb;
    wire cpu_store=cpu_strb==15;
    wire issue=cpu_store && (cpu_word==9 || cpu_word==24);
    wire tag_word=cpu_word==0 || cpu_word==9 || cpu_word==17 || cpu_word==18 || cpu_word==24;
    wire generation_word=cpu_word>=20 && cpu_word<24;
    wire [32:0] translated={1'b0,cpu_wdata}+{1'b0,(generation_word ? gen_base[cpu_word[1:0]] : tag_base)};
    logic allowed_owner;
    always_comb begin
        allowed_owner=staged_mask!=0 && (cpu_word!=24 || $onehot(staged_mask));
        for(int s=0;s<4;s++)if(staged_mask[s])begin
            if(cpu_word==24)allowed_owner&=slot_state[s]!=FREE && staged_gen[s]==generation[s];
            else if(slot_state[s]==FREE)allowed_owner&=generation[s]!=32'hffffffff && staged_gen[s]==generation[s]+1;
            else allowed_owner&=slot_state[s]==LIVE && staged_gen[s]==generation[s];
        end
        has_slot=0;next_slot=0;
        for(int s=3;s>=0;s--)if(slot_state[s]!=FREE)begin has_slot=1;next_slot=2'(s);end
    end
    wire invalid_cpu=(cpu_store && (tag_word || generation_word) && translated[32]) || (issue && !allowed_owner);
    wire stall_cpu=(issue && !host_barrier) || (cpu_store && cpu_word==17 && (hold_ack || !host_barrier));
    assign recovering=state!=PROGRAM;
    assign isolated=internal_fault || port_fault;
    always_comb begin
        p_valid=0;p_word=cpu_word;p_write=cpu_wdata;p_strb=cpu_strb;
        if(state==PROGRAM)begin
            p_valid=cpu_valid && run_cpu && !recover_request && !invalid_cpu && !stall_cpu && !isolated;
            if(cpu_store && (tag_word || generation_word))p_write=translated[31:0];
        end else if(!isolated)begin
            p_strb=4'hf;
            case(state)
                DRAIN:if(owned)begin
                    if(cq_valid && host_barrier)begin p_valid=1;p_word=17;p_write=last_tag;end
                    else if(!cq_valid && !active_scrub && !sent_cancel)begin p_valid=1;p_word=18;p_write=last_tag;end
                end
                SET_TAG:begin p_valid=1;p_word=0;p_write=last_tag+1;end
                SET_MASK:begin p_valid=1;p_word=3;p_write=32'd1<<scrub_slot;end
                SET_GEN:begin p_valid=1;p_word=5'd20+5'(scrub_slot);p_write=generation[scrub_slot];end
                ISSUE_SCRUB:begin p_valid=host_barrier;p_word=24;p_write=last_tag+1;end
                default:;
            endcase
        end
    end
    assign cpu_error=invalid_cpu || p_error || isolated;
    assign cpu_ready=state==PROGRAM && run_cpu && !recover_request && !stall_cpu && (invalid_cpu || p_ready || isolated);
    always_comb begin
        cpu_rdata=p_read;
        if(cpu_word==0 || cpu_word==11)cpu_rdata=p_read-tag_base;
        if(generation_word)cpu_rdata=p_read-gen_base[cpu_word[1:0]];
    end
    rkv_batch_port service(.clk,.clk_f,.cold_reset,.platform_error,.program_base,.program_limit,.logits_base,.input_table,.output_table,.first_kv,.layer_stride,
        .valid(p_valid),.word_id(p_word),.strb(p_strb),.wdata(p_write),.ready(p_ready),.error(p_error),.rdata(p_read),
        .port_cq(cq_valid),.port_idle,.port_fault,.port_computing(computing),.port_completion(completion),
        .n_cvalid,.n_cwe,.n_wvalid,.n_caddr,.n_wdata,.n_wmask,.n_cready,.n_wready,.n_rvalid,.n_rdata,.n_wdone);
    wire accepted_store=p_valid && p_ready && !p_error && p_strb==15;
    assign command_accept=accepted_store && (p_word==9 || p_word==24);
    assign ack_take=accepted_store && p_word==17;
    always_ff @(posedge clk)begin
        if(cold_reset)begin
            state<=PROGRAM;epoch<=1;tag_base<=0;last_tag<=0;staged_mask<=0;staged_binding<=0;active_mask<=0;active_binding<=0;
            owned<=0;active_scrub<=0;consumed<=0;sent_cancel<=0;recovery_done<=0;internal_fault<=0;scrub_slot<=0;
            for(int s=0;s<4;s++)begin slot_state[s]<=FREE;generation[s]<=0;gen_base[s]<=0;staged_gen[s]<=0;end
        end else begin
            recovery_done<=0;
            if(accepted_store)begin
                if(p_word==3)staged_mask<=p_write[3:0];
                if(p_word==25)staged_binding<=p_write[3:0];
                if(p_word>=20 && p_word<24)staged_gen[p_word[1:0]]<=p_write;
            end
            if(command_accept)begin
                last_tag<=p_write;active_mask<=staged_mask;active_scrub<=p_word==24;active_binding<=staged_binding;
                owned<=1;sent_cancel<=0;
                for(int s=0;s<4;s++)if(staged_mask[s] && p_word==9 && slot_state[s]==FREE)begin
                    slot_state[s]<=LIVE;generation[s]<=staged_gen[s];
                end
            end
            if(ack_take)begin
                owned<=0;consumed<=consumed+1;
                for(int s=0;s<4;s++)if(active_mask[s])begin
                    if(completion!=0)slot_state[s]<=DIRTY;
                    else if(active_scrub)slot_state[s]<=FREE;
                end
            end
            if(cq_valid && !owned)internal_fault<=1;
            if(state!=PROGRAM && p_valid && p_ready && p_error)internal_fault<=1;
            if(state!=PROGRAM && ack_take && active_scrub && completion!=0)internal_fault<=1;
            if(!isolated)case(state)
                PROGRAM:if(recover_request)begin state<=DRAIN;sent_cancel<=0;end
                DRAIN:begin
                    if(accepted_store && p_word==18)sent_cancel<=1;
                    if(!owned && port_idle && host_barrier)begin
                        if(has_slot)begin
                            if(last_tag==32'hffffffff)internal_fault<=1;
                            else begin scrub_slot<=next_slot;state<=SET_TAG;end
                        end else if(epoch==32'hffffffff)internal_fault<=1;
                        else begin
                            epoch<=epoch+1;tag_base<=last_tag;recovery_done<=1;state<=PROGRAM;
                            for(int s=0;s<4;s++)gen_base[s]<=generation[s];
                        end
                    end
                end
                SET_TAG:if(accepted_store)state<=SET_MASK;
                SET_MASK:if(accepted_store)state<=SET_GEN;
                SET_GEN:if(accepted_store)state<=ISSUE_SCRUB;
                ISSUE_SCRUB:if(command_accept)state<=DRAIN;
                default:internal_fault<=1;
            endcase
        end
    end
endmodule
