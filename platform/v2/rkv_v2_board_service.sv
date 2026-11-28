// Cold reset covers the entire storage chain. A host reset takes over the
// outstanding descriptor, drains it and scrubs both slots before a new boot.
module rkv_v2_board_service #(parameter FIRMWARE="firmware.hex",parameter int unsigned MAX_ROWS=4) (
    input logic clk,clk_f,cold_reset,platform_error,boot_hold,host_reset_request,
    input logic host_idle,host_accept_now,host_valid,
    input logic [15:0] host_addr,
    input logic [31:0] host_wdata,
    input logic [3:0] host_wstrb,
    output logic host_ready,host_error,host_read_grant,host_write_grant,
    output logic [31:0] host_rdata,
    output logic cpu_reset_pulse,cq_valid,isolated,reset_pending,boot_waiting,trap,test_done,
    output logic [31:0] epoch,generation,built_tokens,last_error,test_code,
    output logic [63:0] committed_tasks,
    output logic [1279:0] observation,
    output logic [1:0] n_cvalid,n_cwe,n_wvalid,
    output logic [1:0][24:0] n_caddr,
    output logic [1:0][511:0] n_wdata,
    output logic [1:0][63:0] n_wmask,
    input logic [1:0] n_cready,n_wready,n_rvalid,
    input logic [1:0][511:0] n_rdata,
    input logic [1:0][15:0] n_wdone
);
    typedef enum logic [2:0] {LOAD,ARMED,RUN,FINISHED,RECOVER,REBOOT} phase_t;
    phase_t phase;
    logic [4:0] policy;
    logic [5:0] configured;
    logic [31:0] geometry[6],tool_delay[2],tokens[6];
    logic [1:0] tool_ready;
    logic [31:0] elapsed,token_count,cancel_count,cancel_debt;
    logic workflow_active,host_quiet_q,released,owned,cancel_armed,internal_fault,backend_fault;
    logic [1:0] owner_op;
    logic [31:0] last_tag,tag_base,gen_base[2];
    logic [31:0] target_tag,target_gen,target_epoch;
    logic target_slot;
    logic cpu_valid,cpu_ready,cpu_error,cpu_trap,bus_fault;
    logic [31:0] cpu_addr,cpu_data,cpu_read,fault_addr;
    logic [3:0] cpu_strb;
    wire is_device=(cpu_addr & 32'hffffff80)==32'h41000000;
    wire is_workflow=(cpu_addr & 32'hfffffff0)==32'h42000000;
    wire host_quiet=host_idle && !host_accept_now;
    wire host_barrier=host_quiet && host_quiet_q;
    wire executing=phase==RUN && !host_reset_request && !isolated;
    rkv_v2_rv32 #(.FIRMWARE(FIRMWARE)) processor(.clk,.resetn(executing),.dev_valid(cpu_valid),
        .dev_addr(cpu_addr),.dev_wdata(cpu_data),.dev_strb(cpu_strb),.dev_ready(cpu_ready),
        .dev_error(cpu_error),.dev_rdata(cpu_read),.trap(cpu_trap),.bus_fault,.fault_addr);

    logic cmd_valid,cmd_slot,cmd_emit,cmd_ready,cancel_valid,cancel_slot,cancel_take,cancel_pending;
    logic [1:0] cmd_op,cq_status,slot_state[2];
    logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr;
    logic [31:0] cq_tag,cq_gen,cq_token,ack_tag,ack_gen,cancel_tag,cancel_gen,generations[2],committed[2];
    logic ack_valid,ack_slot,ack_take,cq_slot,cq_has_token;
    logic mm_valid,mm_ready,mm_error,mm_command,mm_slot,mm_emit,mm_ack,mm_ack_slot,mm_cancel,mm_cancel_slot;
    logic [1:0] mm_op;
    logic [31:0] mm_read,mm_tag,mm_gen,mm_peer,mm_pos,mm_count,mm_addr,mm_insns,mm_logits;
    logic [31:0] mm_ack_tag,mm_ack_gen,mm_cancel_tag,mm_cancel_gen;
    logic segment_valid,segment_ready,pmu_valid;
    logic [31:0] segment_offset,segment_shape;
    logic [63:0] pmu_device_cycles,pmu_with_tools_cycles,pmu_to_consume_cycles,pmu_firmware_cycles;
    wire [1:0] restore_mode=policy[1:0];
    wire [31:0] layer_stride=geometry[5];
    wire inspect=phase==RUN && policy[2] && cq_valid && (cq_has_token || owner_op>=2);
    wire waiting_ack=is_device && cpu_addr[6:2]==13 && cpu_strb==4'hf;
    wire wait_host=waiting_ack && inspect && (!released || !host_barrier);
    assign mm_valid=cpu_valid && is_device && !wait_host;
    assign cpu_ready=is_device ? mm_ready && !wait_host : 1'b1;
    wire fw_read=is_workflow && cpu_addr[3:2]==1 && cpu_strb==0;
    wire fw_write=cpu_valid && is_workflow && cpu_strb==4'hf && cpu_addr[3:2]!=1;
    wire workflow_begin=fw_write && cpu_addr[3:2]==0;
    wire workflow_end=fw_write && cpu_addr[3:2]==2;
    wire emit_token=fw_write && cpu_addr[3:2]==3;
    assign cpu_error=is_device ? mm_error : !(fw_read || fw_write);
    assign cpu_read=is_device ? mm_read : {23'd0,policy[4],6'd0,tool_ready};
    rkv_context_mmio registers(.clk,.cold_reset,.bus_valid(mm_valid),.bus_word(cpu_addr[6:2]),
        .bus_strb(cpu_strb),.bus_wdata(cpu_data),.bus_ready(mm_ready),.bus_error(mm_error),.bus_rdata(mm_read),
        .restore_mode,.layer_stride,.segment_valid,.segment_offset,.segment_shape,.segment_ready,
        .cmd_valid(mm_command),.cmd_slot(mm_slot),.cmd_emit(mm_emit),.cmd_op(mm_op),.cmd_tag(mm_tag),
        .cmd_gen(mm_gen),.cmd_peer_gen(mm_peer),.cmd_pos(mm_pos),.cmd_count(mm_count),.cmd_addr(mm_addr),
        .cmd_insns(mm_insns),.cmd_logits_addr(mm_logits),.cmd_ready(cmd_ready && executing && host_barrier),
        .cq_valid,.cq_slot,.cq_has_token,.isolated,.cq_status,.cq_tag(cq_tag-tag_base),
        .cq_gen(cq_gen-gen_base[cq_slot]),.cq_token,.ack_valid(mm_ack),.ack_slot(mm_ack_slot),
        .cancel_valid(mm_cancel),.cancel_slot(mm_cancel_slot),.ack_tag(mm_ack_tag),.ack_gen(mm_ack_gen),
        .cancel_tag(mm_cancel_tag),.cancel_gen(mm_cancel_gen),.ack_take,.cancel_take,.cancel_pending);

    wire recover=phase==RECOVER;
    wire need_scrub=(|slot_state[0]) || (|slot_state[1]);
    wire scrub_slot=slot_state[0]==0;
    wire [32:0] physical_tag={1'b0,tag_base}+{1'b0,mm_tag};
    wire [32:0] physical_gen={1'b0,gen_base[mm_slot]}+{1'b0,mm_gen};
    wire [32:0] physical_peer={1'b0,gen_base[!mm_slot]}+{1'b0,mm_peer};
    wire identity_overflow=physical_tag[32] || physical_gen[32] || (mm_op==2 && physical_peer[32]);
    assign cmd_valid=host_barrier && !isolated && (recover ? !owned && need_scrub && last_tag!=32'hffffffff :
        executing && mm_command && !identity_overflow);
    assign cmd_op=recover ? 2'd3 : mm_op;
    assign cmd_slot=recover ? scrub_slot : mm_slot;
    assign cmd_tag=recover ? last_tag+1 : physical_tag[31:0];
    assign cmd_gen=recover ? generations[scrub_slot] : physical_gen[31:0];
    assign cmd_count=recover ? 0 : mm_count;
    assign cmd_pos=recover ? 0 : mm_pos;
    assign cmd_emit=!recover && mm_emit;
    assign cmd_peer_gen=physical_peer[31:0];
    assign cmd_addr=mm_addr;assign cmd_insns=mm_insns;assign cmd_logits_addr=mm_logits;
    assign ack_valid=host_barrier && (recover ? owned : executing && mm_ack);
    assign ack_slot=recover ? cq_slot : mm_ack_slot;
    assign ack_tag=recover ? cq_tag : tag_base+mm_ack_tag;
    assign ack_gen=recover ? cq_gen : gen_base[mm_ack_slot]+mm_ack_gen;
    logic [63:0] reads,writes,retired;
    logic [1:0][15:0] previous_done;
    wire [15:0] done0=n_wdone[0]-previous_done[0],done1=n_wdone[1]-previous_done[1];
    wire targeted=executing && cancel_armed && owned && owner_op==2 && target_epoch==epoch &&
        target_tag==cq_tag && target_gen==cq_gen && target_slot==cq_slot && writes>retired;
    wire takeover_cancel=recover && owned;
    assign cancel_valid=targeted || takeover_cancel || (executing && mm_cancel);
    assign cancel_tag=(targeted || takeover_cancel) ? cq_tag : tag_base+mm_cancel_tag;
    assign cancel_gen=(targeted || takeover_cancel) ? cq_gen : gen_base[mm_cancel_slot]+mm_cancel_gen;
    assign cancel_slot=(targeted || takeover_cancel) ? cq_slot : mm_cancel_slot;
    rkv_workflow_backend #(.MAX_ROWS(MAX_ROWS)) engine(.program_base(geometry[0]),.program_limit(geometry[1]),.logits_base(geometry[2]),
        .feedback_base(geometry[3]),.first_kv(geometry[4]),.generation(generations),.isolated(backend_fault),.*);

    assign isolated=backend_fault || platform_error || internal_fault;
    assign trap=cpu_trap || bus_fault || internal_fault;
    assign boot_waiting=phase==LOAD || phase==REBOOT;
    assign reset_pending=recover;
    assign host_write_grant=phase==LOAD && !isolated && !cold_reset;
    assign host_read_grant=!isolated && !cold_reset && (phase==LOAD || phase==FINISHED || (inspect && !released));
    assign generation=generations[cq_slot];assign built_tokens=committed[cq_slot];
    wire [5:0] word_id=host_addr[7:2];
    wire cfg_open=boot_waiting && !isolated;
    wire geometry_ok=&configured && geometry[0]<geometry[1] && geometry[1]<=32'h80000000 &&
        geometry[0][6:0]==0 && geometry[1][6:0]==0 && geometry[2]<geometry[0] &&
        geometry[3]<geometry[0] && geometry[4]<geometry[0] && geometry[5]!=0;
    wire [31:0] flags={19'd0,pmu_valid,workflow_active,released,inspect,owned,cancel_pending,
        isolated,host_write_grant,host_read_grant,boot_hold,phase};
    wire rd=host_wstrb==0,wr=host_wstrb==4'hf;
    always_comb begin
        host_ready=host_valid;host_rdata=0;
        host_error=host_addr[15:8]!=8'he0 || host_addr[1:0]!=0 || !(rd || wr);
        case(word_id)
            0: begin host_rdata=32'h52563231;host_error|=!rd;end
            1: begin host_rdata={27'd0,policy};host_error|=wr && (!cfg_open || host_wdata>(MAX_ROWS>=8 ? 31 : 15) || host_wdata[1:0]==3);end
            2: begin host_rdata=epoch;host_error|=wr && (!cfg_open || !geometry_ok || host_wdata!=epoch);end
            3: begin host_rdata={30'd0,tool_ready};host_error|=wr && (!executing || policy[3] || host_wdata[31:2]!=epoch[29:0]);end
            4,5,6,7,8: begin
                case(word_id)
                    4: host_rdata=target_tag;5: host_rdata=target_gen;6: host_rdata={31'd0,target_slot};
                    7: host_rdata=target_epoch;default: host_rdata={31'd0,cancel_armed};
                endcase
                host_error|=wr && (!(cfg_open || executing) || (word_id!=8 && cancel_armed) ||
                    (word_id==6 && host_wdata>1) || (word_id==8 && (host_wdata>1 ||
                    (host_wdata==1 && (target_epoch!=epoch || target_tag==0 || target_gen==0)))));
            end
            9: begin host_rdata=inspect ? cq_tag : 0;host_error|=wr && (!inspect || released || host_wdata!=cq_tag);end
            10,11: begin host_rdata=tool_delay[word_id[0]];host_error|=wr && !cfg_open;end
            12,13,14,15,16,17: begin host_rdata=geometry[word_id-12];host_error|=wr && phase!=LOAD;end
            default: begin
                host_error|=!rd;
                case(word_id)
                    18: host_rdata=flags;19: host_rdata=last_error;20: host_rdata=cq_tag;21: host_rdata=cq_gen;
                    22: host_rdata={21'd0,slot_state[1],slot_state[0],cq_valid,cq_has_token,cq_slot,cq_status,owner_op};
                    23: host_rdata=token_count;
                    24,25,26,27,28,29: host_rdata=tokens[word_id-24];
                    30: host_rdata=pmu_device_cycles[31:0];31: host_rdata=pmu_device_cycles[63:32];
                    32: host_rdata=pmu_with_tools_cycles[31:0];33: host_rdata=pmu_with_tools_cycles[63:32];
                    34: host_rdata=pmu_to_consume_cycles[31:0];35: host_rdata=pmu_to_consume_cycles[63:32];
                    36: host_rdata=pmu_firmware_cycles[31:0];37: host_rdata=pmu_firmware_cycles[63:32];
                    38: host_rdata=reads[31:0];39: host_rdata=reads[63:32];
                    40: host_rdata=writes[31:0];41: host_rdata=writes[63:32];
                    42: host_rdata=retired[31:0];43: host_rdata=retired[63:32];
                    44,45: host_rdata=generations[word_id[0]];46,47: host_rdata=committed[word_id[0]];
                    48: host_rdata=cancel_debt;49: host_rdata=cancel_count;50: host_rdata=test_code;
                    51: host_rdata=cq_token;52: host_rdata=last_tag;
                    default: host_error=1;
                endcase
            end
        endcase
    end
    wire host_store=host_valid && wr && !host_error;
    always_ff @(posedge clk) begin
        if(cold_reset) begin
            phase<=LOAD;epoch<=1;policy<=0;configured<=0;elapsed<=0;tool_ready<=0;
            workflow_active<=0;test_done<=0;test_code<=0;last_error<=0;internal_fault<=0;owned<=0;owner_op<=0;
            host_quiet_q<=0;released<=0;cpu_reset_pulse<=0;committed_tasks<=0;token_count<=0;
            last_tag<=0;tag_base<=0;target_epoch<=0;target_slot<=0;target_tag<=0;target_gen<=0;
            cancel_count<=0;cancel_debt<=0;cancel_armed<=0;reads<=0;writes<=0;retired<=0;previous_done<='0;
            for(int i=0;i<2;i++) begin gen_base[i]<=0;tool_delay[i]<=0;end
            for(int i=0;i<6;i++) begin geometry[i]<=0;tokens[i]<=0;end
        end else begin
            cpu_reset_pulse<=0;host_quiet_q<=host_quiet;previous_done<=n_wdone;
            reads<=reads+64'($countones(n_cvalid & n_cready & ~n_cwe));
            writes<=writes+64'($countones(n_cvalid & n_cready & n_cwe));
            retired<=retired+64'(done0)+64'(done1);
            if(host_store) case(word_id)
                1: policy<=host_wdata[4:0];
                2: begin phase<=ARMED;tool_ready<=0;token_count<=0;test_done<=0;test_code<=0;end
                3: tool_ready<=tool_ready | host_wdata[1:0];
                4: target_tag<=host_wdata;5: target_gen<=host_wdata;6: target_slot<=host_wdata[0];
                7: target_epoch<=host_wdata;8: cancel_armed<=host_wdata[0];9: released<=1;
                10,11: tool_delay[word_id[0]]<=host_wdata;
                12,13,14,15,16,17: begin geometry[word_id-12]<=host_wdata;configured[word_id-12]<=1;end
                default: ;
            endcase
            if(phase==ARMED && !boot_hold && host_barrier && cmd_ready) phase<=RUN;
            if(workflow_begin) begin workflow_active<=1;elapsed<=0;end
            if(workflow_active) begin
                if(elapsed!=32'hffffffff) elapsed<=elapsed+1;
                if(policy[3]) for(int i=0;i<2;i++) if(elapsed+1>=tool_delay[i]) tool_ready[i]<=1;
            end
            if(emit_token && token_count<6) begin tokens[token_count[2:0]]<=cpu_data;token_count<=token_count+1;end
            if(workflow_end) begin test_done<=1;test_code<=cpu_data;workflow_active<=0;phase<=FINISHED;end
            if(cmd_ready && cmd_valid) begin
                owned<=1;owner_op<=cmd_op;released<=0;
                if(cmd_tag>last_tag) last_tag<=cmd_tag;
            end
            if(ack_take) begin owned<=0;released<=0;committed_tasks<=committed_tasks+1;end
            if(cancel_take) begin cancel_count<=cancel_count+1;cancel_debt<=32'(writes-retired);cancel_armed<=0;end
            if(host_reset_request && (phase==RUN || phase==FINISHED || phase==ARMED)) begin
                phase<=RECOVER;released<=0;cancel_armed<=0;workflow_active<=0;
            end
            if(recover && !owned && !need_scrub && cmd_ready && host_barrier && !isolated &&
               epoch<32'h3fffffff && last_tag!=32'hffffffff) begin
                phase<=REBOOT;epoch<=epoch+1;tag_base<=last_tag;cpu_reset_pulse<=1;
                for(int i=0;i<2;i++) gen_base[i]<=generations[i];
            end
            if(!internal_fault && ((executing && (cpu_trap || bus_fault || (mm_command && identity_overflow))) ||
                (recover && (last_tag==32'hffffffff || epoch>=32'h3fffffff || (ack_take && owner_op==3 && cq_status!=0))) ||
                (emit_token && token_count>=6) || (workflow_end && cpu_data!=32'h600d0001))) begin
                internal_fault<=1;last_error<=bus_fault ? fault_addr : workflow_end ? cpu_data : 32'hbad20001;
            end
        end
    end
    always_comb begin
        observation='0;
        observation[31:0]={15'd0,cmd_ready,boot_hold,host_accept_now,1'b0,trap,platform_error,!isolated,executing,
            (slot_state[0]==1 && slot_state[1]==1),host_idle,host_write_grant,host_read_grant,boot_waiting,reset_pending,isolated,cq_valid,owned};
        observation[63:32]=epoch;observation[95:64]=generation;observation[127:96]=built_tokens;
        observation[191:128]=committed_tasks;observation[255:192]=pmu_device_cycles;
        observation[351:320]=last_error;observation[383:352]=flags;observation[415:384]=token_count;
        observation[1215:1152]=retired;observation[1151:1088]=writes;
        observation[1216]=host_quiet && !owned;
    end
endmodule
