// Four cold contexts, one native NPU and an RV32 DAG interpreter on the M1 board shell.
module rkv_v2_dag_board_service #(parameter FIRMWARE="firmware.hex") (
    input logic clk,clk_f,cold_reset,platform_error,boot_hold,host_reset_request,
    input logic host_idle,host_accept_now,host_valid,input logic [15:0] host_addr,input logic [31:0] host_wdata,input logic [3:0] host_wstrb,
    output logic host_ready,host_error,host_read_grant,host_write_grant,output logic [31:0] host_rdata,
    output logic cpu_reset_pulse,cq_valid,isolated,reset_pending,boot_waiting,trap,test_done,
    output logic [31:0] epoch,generation,built_tokens,last_error,test_code,output logic [63:0] committed_tasks,
    output logic [1279:0] observation,output logic [1:0] n_cvalid,n_cwe,n_wvalid,output logic [1:0][24:0] n_caddr,
    output logic [1:0][511:0] n_wdata,output logic [1:0][63:0] n_wmask,input logic [1:0] n_cready,n_wready,n_rvalid,
    input logic [1:0][511:0] n_rdata,input logic [1:0][15:0] n_wdone
);
    typedef enum logic [2:0] {LOAD,ARMED,RUN,FINISHED,RECOVER,REBOOT} phase_t;
    phase_t phase;
    logic [31:0] geometry[7];logic [6:0] configured;
    logic inspect_mode,released,host_quiet_q,internal_fault,guard_fault,guard_recovered,guard_busy,can_arm,owned,active_scrub,computing,port_idle;
    logic [3:0] active_mask,active_binding,available,shown;logic [1:0] completion,slot_state[4];
    logic [31:0] last_tag,generations[4],inject_tag,inject_gen,inject_tasks,inject_debt;
    logic [31:0] feed_tokens,generated_tokens,scrubs,cancelled_commands;
    logic [2:0] statistic;
    logic [1:0] inject_slot;logic inject_armed,injected;
    logic [15:0] published;
    logic [63:0] ticks,start_tick,finish_tick,reads,writes,retired,device_cycles,with_tools_cycles,through_consume_cycles,firmware_cycles;
    logic [1:0][15:0] previous_done;
    logic command_accept,ack_take,workflow_begin,workflow_finish,started,finished,pmu_valid;
    logic cpu_valid,cpu_ready,cpu_error,cpu_trap,bus_fault,dev_ready,dev_error,app_ready,app_error,event_error;
    logic [31:0] cpu_addr,cpu_wdata,cpu_rdata,fault_addr,dev_rdata,app_rdata,event_rdata;
    logic [3:0] cpu_strb;
    wire quiet=host_idle && !host_accept_now;
    wire barrier=quiet && host_quiet_q;
    wire execute=phase==RUN && !host_reset_request && !isolated;
    wire recover_request=host_reset_request && (phase==RUN || phase==FINISHED || phase==ARMED);
    wire cfg_open=boot_waiting && !isolated;
    wire dev=(cpu_addr&32'hffffff80)==32'h41000000;
    wire app=(cpu_addr&32'hffffffc0)==32'h42000000;
    wire inspect=execute && inspect_mode && cq_valid && owned && (active_scrub || active_binding==0 || completion!=0);
    wire hold_ack=inspect && !released;
    wire wr=host_wstrb==15,rd=host_wstrb==0;
    wire [5:0] word_id=host_addr[7:2];
    wire host_address=host_addr[15:8]==8'he0 && host_addr[1:0]==0 && (rd || wr);
    wire event_address=word_id>=16 && word_id<=37;
    wire host_store=host_valid && wr && !host_error;
    wire arm=host_store && word_id==2;
    wire inject_now=execute && inject_armed && computing && owned && active_mask[inject_slot] && last_tag==inject_tag &&
                    generations[inject_slot]==inject_gen && writes>retired;
    wire [63:0] last_kv=64'(geometry[5])+64'd27*geometry[6]+64'd4325376;
    wire geometry_ok=&configured && geometry[0]<geometry[1] && geometry[1]<=32'h80000000 &&
        geometry[0][6:0]==0 && geometry[1][6:0]==0 && geometry[2][6:0]==0 && geometry[3][6:0]==0 &&
        geometry[4]==geometry[3]+128 && geometry[3]>geometry[2] && geometry[4]+128<=geometry[0] && geometry[4]>geometry[3] &&
        geometry[5][6:0]==0 && geometry[6][6:0]==0 && geometry[6]>=4325376 && last_kv<=64'(geometry[0]);
    assign isolated=guard_fault || internal_fault;
    assign trap=cpu_trap || bus_fault || internal_fault;
    assign boot_waiting=phase==LOAD || phase==REBOOT;
    assign reset_pending=phase==RECOVER || guard_busy;
    assign host_read_grant=!cold_reset && !isolated && (phase==LOAD || phase==FINISHED || (inspect && !released));
    assign host_write_grant=!cold_reset && !isolated && phase==LOAD;
    assign generation=generations[0];
    assign test_done=phase==FINISHED && finished;
    assign cpu_ready=dev ? dev_ready : app ? app_ready : 1'b1;
    assign cpu_error=dev ? dev_error : app ? app_error : 1'b1;
    assign cpu_rdata=dev ? dev_rdata : app_rdata;
    rkv_v2_rv32 #(.FIRMWARE(FIRMWARE)) processor(.clk,.resetn(execute),.dev_valid(cpu_valid),.dev_ready(cpu_ready),.dev_error(cpu_error),
        .dev_addr(cpu_addr),.dev_wdata(cpu_wdata),.dev_strb(cpu_strb),.dev_rdata(cpu_rdata),.trap(cpu_trap),.bus_fault,.fault_addr);
    rkv_dag_guard guard(.clk,.clk_f,.cold_reset,.platform_error,.run_cpu(execute),.recover_request,.host_barrier(barrier),.hold_ack,
        .program_base(geometry[0]),.program_limit(geometry[1]),.logits_base(geometry[2]),.input_table(geometry[3]),.output_table(geometry[4]),
        .first_kv(geometry[5]),.layer_stride(geometry[6]),.cpu_valid(cpu_valid && dev),.cpu_word(cpu_addr[6:2]),.cpu_strb,.cpu_wdata,
        .cpu_ready(dev_ready),.cpu_error(dev_error),.cpu_rdata(dev_rdata),.recovering(guard_busy),.recovery_done(guard_recovered),
        .isolated(guard_fault),.cq_valid,.port_idle,.computing,.owned,.active_scrub,.command_accept,.ack_take,.completion,.slot_state,.active_mask,
        .active_binding,.epoch,.last_tag,.generation(generations),.consumed(committed_tasks),
        .n_cvalid,.n_cwe,.n_wvalid,.n_caddr,.n_wdata,.n_wmask,.n_cready,.n_wready,.n_rvalid,.n_rdata,.n_wdone);
    rkv_dag_events events(.clk,.cold_reset,.arm,.cfg_open,.running(execute),.engine_cq(cq_valid),.epoch,.inject_valid(inject_now),.inject_tasks,
        .host_valid(host_valid && host_address && event_address),.host_write(wr),.host_word(5'(word_id-16)),.host_wdata,.host_rdata(event_rdata),
        .host_error(event_error),.can_arm,.cpu_valid(cpu_valid && app),.cpu_word(cpu_addr[5:2]),.cpu_strb,.cpu_wdata,
        .cpu_ready(app_ready),.cpu_error(app_error),.cpu_rdata(app_rdata),.workflow_begin,.workflow_finish,.started,.finished,.finish_code(test_code),
        .available,.shown,.published,.ticks,.start_tick,.finish_tick);
    rkv_workflow_pmu pmu(.clk,.cold_reset,.workflow_begin,.workflow_end(workflow_finish),.command_accept,.cq_valid,.ack_take,
        .pmu_valid,.pmu_device_cycles(device_cycles),.pmu_with_tools_cycles(with_tools_cycles),.pmu_to_consume_cycles(through_consume_cycles),
        .pmu_firmware_cycles(firmware_cycles));
    wire [31:0] flags={18'd0,pmu_valid,injected,released,inspect,owned,reset_pending,isolated,host_write_grant,host_read_grant,boot_hold,1'b0,phase};
    always_comb begin
        host_ready=host_valid;host_error=!host_address;host_rdata=0;
        if(event_address)begin host_rdata=event_rdata;host_error|=event_error;end
        else case(word_id)
            0:begin host_rdata=32'h52444732;host_error|=wr;end
            1:begin host_rdata={31'd0,inspect_mode};host_error|=wr && (!cfg_open || host_wdata>1);end
            2:begin host_rdata=epoch;host_error|=wr && (!cfg_open || host_wdata!=epoch || !can_arm || !geometry_ok);end
            3:begin host_rdata=flags;host_error|=wr;end
            4,5,6,7,8,9,10:begin host_rdata=geometry[word_id-4];host_error|=wr && phase!=LOAD;end
            11:begin host_rdata=inspect ? last_tag : 0;host_error|=wr && (!inspect || released || host_wdata!=last_tag);end
            12:begin host_rdata=last_tag;host_error|=wr;end
            13:begin host_rdata={20'd0,active_scrub,cq_valid,completion,active_binding,active_mask};host_error|=wr;end
            43:begin
                host_error|=wr && host_wdata>4;
                case(statistic)
                    0:host_rdata=last_error;1:host_rdata=feed_tokens;2:host_rdata=generated_tokens;
                    3:host_rdata=scrubs;default:host_rdata=cancelled_commands;
                endcase
            end
            14,15,60,61,62:begin
                case(word_id)
                    14:host_rdata=inject_tag;15:host_rdata=inject_tasks;60:host_rdata=inject_gen;
                    61:host_rdata={30'd0,inject_slot};default:host_rdata={31'd0,inject_armed};
                endcase
                host_error|=wr && (!(cfg_open || execute) || (word_id!=62 && inject_armed) ||
                    (word_id==61 && host_wdata>=4) || (word_id==62 && host_wdata!=0 && (host_wdata!=epoch || inject_tag==0 ||
                    inject_gen==0 || inject_tasks==0 || (|(inject_tasks[31:16]&inject_tasks[15:0])))));
            end
            default:begin
                host_error|=wr;
                case(word_id)
                    38,39,40,41:host_rdata=generations[word_id-38];
                    42:host_rdata={24'd0,slot_state[3],slot_state[2],slot_state[1],slot_state[0]};
                    44,45:host_rdata=word_id[0] ? reads[63:32] : reads[31:0];
                    46,47:host_rdata=word_id[0] ? writes[63:32] : writes[31:0];
                    48,49:host_rdata=word_id[0] ? retired[63:32] : retired[31:0];
                    50,51:host_rdata=word_id[0] ? device_cycles[63:32] : device_cycles[31:0];
                    52,53:host_rdata=word_id[0] ? with_tools_cycles[63:32] : with_tools_cycles[31:0];
                    54,55:host_rdata=word_id[0] ? through_consume_cycles[63:32] : through_consume_cycles[31:0];
                    56,57:host_rdata=word_id[0] ? firmware_cycles[63:32] : firmware_cycles[31:0];
                    58,59:host_rdata=word_id[0] ? committed_tasks[63:32] : committed_tasks[31:0];
                    63:host_rdata=inject_debt;
                    default:host_error=1;
                endcase
            end
        endcase
    end
    wire [15:0] done0=n_wdone[0]-previous_done[0],done1=n_wdone[1]-previous_done[1];
    always_ff @(posedge clk)begin
        if(cold_reset)begin
            phase<=LOAD;configured<=0;inspect_mode<=0;released<=0;host_quiet_q<=0;internal_fault<=0;last_error<=0;built_tokens<=0;cpu_reset_pulse<=0;
            reads<=0;writes<=0;retired<=0;previous_done<='0;inject_armed<=0;injected<=0;inject_debt<=0;inject_tag<=0;inject_tasks<=0;
            inject_gen<=0;inject_slot<=0;for(int i=0;i<7;i++)geometry[i]<=0;
            statistic<=0;feed_tokens<=0;generated_tokens<=0;scrubs<=0;cancelled_commands<=0;
        end else begin
            cpu_reset_pulse<=0;reads<=reads+64'($countones(n_cvalid & n_cready & ~n_cwe));writes<=writes+64'($countones(n_cvalid & n_cready & n_cwe));
            retired<=retired+64'(done0)+64'(done1);previous_done<=n_wdone;host_quiet_q<=quiet;
            if(host_store)case(word_id)
                1:inspect_mode<=host_wdata[0];
                2:begin phase<=ARMED;released<=0;built_tokens<=0;injected<=0;inject_debt<=0;
                    feed_tokens<=0;generated_tokens<=0;scrubs<=0;cancelled_commands<=0;end
                4,5,6,7,8,9,10:begin geometry[word_id-4]<=host_wdata;configured[word_id-4]<=1;end
                11:released<=1;
                43:statistic<=host_wdata[2:0];
                14:inject_tag<=host_wdata;15:inject_tasks<=host_wdata;60:inject_gen<=host_wdata;61:inject_slot<=host_wdata[1:0];
                62:inject_armed<=host_wdata!=0;
                default:;
            endcase
            if(phase==ARMED && !boot_hold && barrier && port_idle)phase<=RUN;
            if(command_accept)released<=0;
            if(ack_take && phase==RUN)begin
                if(completion==3)cancelled_commands<=cancelled_commands+1;
                else if(completion==0)begin
                    if(active_scrub)scrubs<=scrubs+1;
                    else if(active_binding[3])feed_tokens<=feed_tokens+32'(active_binding[2:0]);
                    else generated_tokens<=generated_tokens+32'($countones(active_mask));
                end
            end
            if(cpu_valid && cpu_ready && !cpu_error && app && cpu_strb==15 && cpu_addr[5:2]==5)built_tokens<=built_tokens+1;
            if(inject_now)begin injected<=1;inject_armed<=0;inject_debt<=32'(writes-retired);end
            if(workflow_finish)phase<=FINISHED;
            if(recover_request)begin phase<=RECOVER;released<=0;inject_armed<=0;end
            if(guard_recovered)begin phase<=REBOOT;cpu_reset_pulse<=1;end
            if(!internal_fault && ((execute && (cpu_trap || bus_fault)) || (workflow_finish && cpu_wdata!=32'h600d0002)))begin
                internal_fault<=1;last_error<=bus_fault ? fault_addr : workflow_finish ? cpu_wdata : 32'hbad40001;
            end
        end
    end
    always_comb begin
        observation='0;
        observation[31:0]={15'd0,port_idle,boot_hold,host_accept_now,1'b0,trap,platform_error,!isolated,execute,|published,host_idle,
            host_write_grant,host_read_grant,boot_waiting,reset_pending,isolated,cq_valid,owned};
        observation[63:32]=epoch;observation[95:64]=generation;observation[127:96]=built_tokens;observation[191:128]=committed_tasks;
        observation[255:192]=device_cycles;observation[351:320]=last_error;observation[383:352]=flags;
        observation[415:384]={16'd0,published};observation[1215:1152]=retired;observation[1151:1088]=writes;
        observation[1216]=quiet && !owned;
    end
endmodule
