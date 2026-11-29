// Trusted kernel table in the immutable image. CPU writes row tokens and the
// runtime step through the same retired native service port as the NPU.
module rkv_batch_port(
    input logic clk,clk_f,cold_reset,platform_error,
    input logic [31:0] program_base,program_limit,logits_base,input_table,output_table,first_kv,layer_stride,
    input logic valid,input logic [4:0] word_id,input logic [3:0] strb,input logic [31:0] wdata,
    output logic ready,error,output logic [31:0] rdata,
    output logic [1:0] n_cvalid,n_cwe,n_wvalid,
    output logic [1:0][24:0] n_caddr,output logic [1:0][511:0] n_wdata,output logic [1:0][63:0] n_wmask,
    input logic [1:0] n_cready,n_wready,n_rvalid,input logic [1:0][511:0] n_rdata,input logic [1:0][15:0] n_wdone,
    output logic port_cq,port_idle,port_fault,port_computing,output logic [1:0] port_completion
);
    typedef enum logic [3:0] {IDLE,BIND,BIND_RETURN,FENCE,ISSUE,WAIT_NPU,READ_RESULT,READ_RETURN,DRAIN,CQ,
                              SCRUB_WRITE,SCRUB_RETURN,SCRUB_FENCE} state_t;
    state_t phase;
    logic [31:0] stage[9],gen[4],tokens[4],last_tag;
    logic [3:0] binding;
    logic [1:0] status;
    logic [4:0] layer;
    logic [31:0] layer_base,offset;
    localparam int SLOT_BYTES=1081344;
    logic cancelled,isolated,drained,quiet_q,core_ready,core_cq,core_slot;
    logic [31:0] core_tag;
    logic [1:0] core_status;
    logic service_ready,service_rsp_valid,service_rsp_error,flush_ack;
    logic [1023:0] service_data,service_rsp_data;
    logic [127:0] service_mask;
    wire [31:0] args[8];
    for(genvar k=0;k<8;k++) assign args[k]=0;
    wire rd=strb==0,wr=strb==4'hf;
    wire barrier=drained && quiet_q && !isolated && !platform_error;
    assign port_cq=phase==CQ;
    assign port_idle=phase==IDLE && barrier;
    assign port_fault=isolated || platform_error;
    assign port_computing=phase==WAIT_NPU;
    assign port_completion=status;
    wire submitting=valid && wr && (word_id==9 || word_id==24) && ready && !error;
    wire accepting_cancel=valid && wr && word_id==18 && ready && !error && phase!=CQ;
    wire consuming=valid && wr && word_id==17 && ready && !error;
    wire layout_ok=input_table[6:0]==0 && output_table==input_table+128 && input_table>=logits_base &&
        output_table+128<=program_base && output_table+128>output_table;
    wire identity_ok=stage[0]>last_tag && stage[3]!=0 && stage[3]<16 &&
        (gen[0]!=0 || !stage[3][0]) && (gen[1]!=0 || !stage[3][1]) &&
        (gen[2]!=0 || !stage[3][2]) && (gen[3]!=0 || !stage[3][3]);
    always_comb begin
        rdata=0;error=!(rd || wr);ready=valid;
        if(word_id<9) begin
            rdata=stage[word_id];error|=wr && phase!=IDLE;
        end else if(word_id>=20 && word_id<24) begin
            rdata=gen[word_id[1:0]];error|=wr && phase!=IDLE;
        end else case(word_id)
            9,24: begin error|=!wr || wdata!=stage[0] || !layout_ok || !identity_ok ||
                        (word_id==24 && !$onehot(stage[3]));
                ready=valid && (error || (phase==IDLE && barrier));end
            10: begin error|=!rd;rdata={30'd0,status};ready=valid && (error || phase==CQ);end
            11: begin rdata=stage[0];error|=!rd || phase!=CQ;end
            12: begin rdata=stage[3];error|=!rd || phase!=CQ;end
            13,14,15,16: begin rdata=tokens[word_id-13];error|=!rd || phase!=CQ || status!=0;end
            17: error|=!wr || phase!=CQ || wdata!=stage[0] || !barrier;
            // A completion may arrive between the firmware's status read and
            // its cancel store. A matching late store leaves that CQ intact.
            18: error|=!wr || phase==IDLE || phase>=SCRUB_WRITE || wdata!=stage[0];
            19: begin rdata={25'd0,barrier,isolated,cancelled,phase};error|=!rd;end
            25: begin rdata={28'd0,binding};error|=wr && (phase!=IDLE || wdata>12 || wdata[2:0]>4);end
            default: error=1;
        endcase
    end
    always_comb begin
        service_data='0;service_mask='0;
        for(int i=0;i<4;i++) if(i<(binding[2:0]!=0 ? 32'(binding[2:0]) : $countones(stage[3]))) begin
            service_data[32*i+:32]=stage[5+i];service_mask[4*i+:4]='1;
        end
        service_data[8*32+:64]={stage[4],stage[4]};service_mask[8*4+:8]='1;
        if(phase==SCRUB_WRITE) begin service_data='0;service_mask='1;end
    end
    rkv_n0_backend #(.SERVICE_PORT(1)) engine(.clk,.clk_f,.cold_reset,.platform_error,.program_base,.program_limit,.logits_base,
        .cmd_valid(phase==ISSUE && !cancelled),.cmd_slot(1'b0),.cmd_logits_valid(1'b0),.cmd_ready(core_ready),
        .cmd_tag(stage[0]),.cmd_addr(stage[1]),.cmd_insns(stage[2]),.cmd_logits_addr(0),.cmd_args(args),
        .cq_valid(core_cq),.cq_ready(phase==WAIT_NPU && barrier),.cq_tag(core_tag),.cq_slot(core_slot),
        .cq_logits_valid(),.cq_logits_addr(),.cq_status(core_status),.isolated,
        .service_valid(phase==BIND || phase==READ_RESULT || phase==SCRUB_WRITE),.service_write(phase!=READ_RESULT),
        .service_rsp_ready(phase==BIND_RETURN || phase==READ_RETURN || phase==SCRUB_RETURN),.service_ready,.service_rsp_valid,.service_rsp_error,
        .service_addr(phase==SCRUB_WRITE ? layer_base+offset : phase==BIND ? input_table : output_table),
        .service_data,.service_mask,.service_rsp_data,.flush_req(phase==FENCE || phase==SCRUB_FENCE),
        .flush_ack,.drained,.feedback_addr(0),.feedback_store(),.feedback_word(),
        .n_cvalid,.n_cwe,.n_wvalid,.n_caddr,.n_wdata,.n_wmask,.n_cready,.n_wready,.n_rvalid,.n_rdata,.n_wdone);
    always_ff @(posedge clk) begin
        if(cold_reset) begin
            phase<=IDLE;last_tag<=0;status<=0;cancelled<=0;quiet_q<=0;offset<=0;layer<=0;layer_base<=0;binding<=0;
            for(int i=0;i<9;i++) stage[i]<=0;
            for(int i=0;i<4;i++) begin gen[i]<=0;tokens[i]<=0;end
        end else begin
            quiet_q<=drained && !isolated && !platform_error;
            if(valid && ready && wr && !error && word_id<9) stage[word_id]<=wdata;
            if(valid && ready && wr && !error && word_id>=20 && word_id<24) gen[word_id[1:0]]<=wdata;
            if(valid && ready && wr && !error && word_id==25) binding<=wdata[3:0];
            if(accepting_cancel) cancelled<=1;
            case(phase)
                IDLE: if(submitting) begin
                    last_tag<=stage[0];cancelled<=0;status<=0;offset<=0;layer<=0;
                    layer_base<=first_kv+(stage[3][3] ? 3*SLOT_BYTES : stage[3][2] ? 2*SLOT_BYTES :
                                         stage[3][1] ? SLOT_BYTES : 0);
                    phase<=word_id==24 ? SCRUB_WRITE : BIND;
                end
                BIND: if(service_ready) phase<=BIND_RETURN;
                BIND_RETURN: if(service_rsp_valid) begin
                    if(service_rsp_error) begin status<=2;phase<=DRAIN;end else phase<=FENCE;
                end
                FENCE: if(flush_ack) phase<=cancelled ? DRAIN : ISSUE;
                ISSUE: if(cancelled) phase<=DRAIN;else if(core_ready) phase<=WAIT_NPU;
                WAIT_NPU: if(core_cq && barrier) begin
                    if(core_tag!=stage[0] || core_slot || core_status!=0) begin status<=2;phase<=DRAIN;end
                    else phase<=cancelled || binding[3] ? DRAIN : READ_RESULT;
                end
                READ_RESULT: if(service_ready) phase<=READ_RETURN;
                READ_RETURN: if(service_rsp_valid) begin
                    if(service_rsp_error) status<=2;
                    for(int i=0;i<4;i++) tokens[i]<=service_rsp_data[i*32+:32];
                    phase<=DRAIN;
                end
                DRAIN: if(barrier) begin if((cancelled || accepting_cancel) && status==0) status<=3;phase<=CQ;end
                CQ: if(consuming) phase<=IDLE;
                SCRUB_WRITE: if(service_ready) phase<=SCRUB_RETURN;
                SCRUB_RETURN: if(service_rsp_valid) begin
                    if(service_rsp_error) begin status<=2;phase<=DRAIN;end
                    else if(offset+128==SLOT_BYTES) begin
                        offset<=0;layer<=layer+1;layer_base<=layer_base+layer_stride;
                        phase<=layer==27 ? SCRUB_FENCE : SCRUB_WRITE;
                    end else begin offset<=offset+128;phase<=SCRUB_WRITE;end
                end
                SCRUB_FENCE: if(flush_ack) phase<=DRAIN;
                default: phase<=DRAIN;
            endcase
        end
    end
endmodule
