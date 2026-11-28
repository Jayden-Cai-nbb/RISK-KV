// Unified compute, resident restoration and reclaim on one physical adapter.
module rkv_workflow_backend #(parameter int unsigned MAX_ROWS=4) (
    input logic clk,clk_f,cold_reset,platform_error,workflow_begin,workflow_end,
    output logic pmu_valid,
    output logic [63:0] pmu_device_cycles,pmu_with_tools_cycles,pmu_to_consume_cycles,pmu_firmware_cycles,
    input logic [31:0] program_base,program_limit,logits_base,feedback_base,first_kv,layer_stride,
    input logic [1:0] restore_mode,
    input logic segment_valid,
    input logic [31:0] segment_offset,segment_shape,
    output logic segment_ready,
    input logic cmd_valid,cmd_slot,cmd_emit,
    input logic [1:0] cmd_op,
    input logic [31:0] cmd_tag,cmd_gen,cmd_peer_gen,cmd_pos,cmd_count,cmd_addr,cmd_insns,cmd_logits_addr,
    output logic cmd_ready,
    input logic cancel_valid,cancel_slot,
    input logic [31:0] cancel_tag,cancel_gen,
    output logic cancel_take,cancel_pending,cq_valid,cq_slot,cq_has_token,ack_take,isolated,
    output logic [1:0] cq_status,
    output logic [31:0] cq_tag,cq_gen,cq_token,
    input logic ack_valid,ack_slot,
    input logic [31:0] ack_tag,ack_gen,
    output logic [1:0] slot_state[2],
    output logic [31:0] generation[2],committed[2],
    output logic [1:0] n_cvalid,n_cwe,n_wvalid,
    output logic [1:0][24:0] n_caddr,
    output logic [1:0][511:0] n_wdata,
    output logic [1:0][63:0] n_wmask,
    input logic [1:0] n_cready,n_wready,n_rvalid,
    input logic [1:0][511:0] n_rdata,
    input logic [1:0][15:0] n_wdone
);
    logic work_slot,work_scrub,work_emit,compute_valid,compute_ready,compute_done,compute_ack,compute_slot;
    logic maint_valid,maint_ready,maint_done,maint_ack,maint_failed,maint_fault,core_fault;
    logic feedback_store,drained,flush_req,flush_ack,req_valid,req_write,req_ready,rsp_ready,rsp_valid,rsp_error;
    logic [1:0] compute_status;
    logic [31:0] work_count,work_addr,work_insns,work_logits,compute_tag,feedback_word,req_addr;
    logic [1023:0] req_data,rsp_data;
    logic [127:0] req_mask;
    wire fabric_fault=core_fault || maint_fault || platform_error;
    rkv_workflow_pmu pmu(.command_accept(cmd_valid && cmd_ready),.*);
    rkv_context_control #(.MAX_ROWS(MAX_ROWS)) control(.*);
    rkv_context_maintenance maintenance(.start_valid(maint_valid),.start_ready(maint_ready),.start_slot(work_slot),
        .start_length(work_count),.start_scrub(work_scrub),.done_valid(maint_done),.done_ready(maint_ack),
        .failed(maint_failed),.isolated(maint_fault),.fabric_error(core_fault || platform_error),.*);
    wire [31:0] args[8];
    for(genvar i=0;i<8;i++) assign args[i]=32'd0;
    rkv_n0_backend #(.SERVICE_PORT(1)) core(.cmd_valid(compute_valid),.cmd_ready(compute_ready),.cmd_slot(work_slot),
        .cmd_logits_valid(work_emit),.cmd_tag(cq_tag),.cmd_addr(work_addr),.cmd_insns(work_insns),
        .cmd_logits_addr(work_logits),.cmd_args(args),.cq_valid(compute_done),.cq_ready(compute_ack),
        .cq_tag(compute_tag),.cq_slot(compute_slot),.cq_status(compute_status),.cq_logits_valid(),.cq_logits_addr(),
        .isolated(core_fault),.service_valid(req_valid),.service_write(req_write),.service_ready(req_ready),
        .service_addr(req_addr),.service_data(req_data),.service_mask(req_mask),.service_rsp_ready(rsp_ready),
        .service_rsp_valid(rsp_valid),.service_rsp_error(rsp_error),.service_rsp_data(rsp_data),
        .feedback_addr(feedback_base+32'(work_slot)*4),.*);
endmodule
