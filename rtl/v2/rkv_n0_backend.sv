// Native-channel integration; the platform owns qualified program installation and cold reset.
module rkv_n0_backend (
    input logic clk, clk_f, cold_reset, platform_error,
    input logic [31:0] program_base, program_limit, logits_base,
    input logic cmd_valid, cmd_slot, cmd_logits_valid,
    input logic [31:0] cmd_tag, cmd_addr, cmd_insns, cmd_logits_addr, cmd_args [8],
    output logic cmd_ready, cq_valid, cq_slot, cq_logits_valid, isolated,
    input logic cq_ready,
    output logic [31:0] cq_tag, cq_logits_addr,
    output logic [1:0] cq_status,
    output logic [1:0] n_cvalid, n_cwe, n_wvalid,
    output logic [1:0][24:0] n_caddr,
    output logic [1:0][511:0] n_wdata,
    output logic [1:0][63:0] n_wmask,
    input logic [1:0] n_cready, n_wready, n_rvalid,
    input logic [1:0][511:0] n_rdata,
    input logic [1:0][15:0] n_wdone
);
    import rkv_m1_layout_pkg::*;
    logic npu_reset, loader_start, loader_busy, launch, halted, error, a_inval;
    logic [31:0] npu_args [8], loader_addr, loader_count, icount;
    logic wr_idle, rd_idle, transport_idle, transport_error;
    logic a_req, a_we, a_rdy, a_rvalid, sw_req, sw_rdy, b_req, b_we, b_tag, b_par, b_rdy, b_rvalid, b_rtag;
    logic [31:0] a_addr, a_wdata, sw_addr, sw_wdata, b_addr, b_wmask;
    logic [3:0] a_be, sw_be;
    logic [255:0] a_rdata;
    logic [1023:0] b_wdata, b_rdata;
    wire fabric_idle = wr_idle && rd_idle && transport_idle &&
                       !a_req && !sw_req && !b_req && !a_rvalid && !b_rvalid;

    rkv_n0_dispatch #(.IMEM_WORDS(CFG_IMEM_WORDS), .VOCAB(VOCAB)) dispatch (
        .clk, .cold_reset, .program_base, .program_limit, .logits_base,
        .cmd_valid, .cmd_ready, .cmd_tag, .cmd_slot, .cmd_addr, .cmd_insns, .cmd_args,
        .cmd_logits_valid, .cmd_logits_addr, .cq_valid, .cq_ready, .cq_tag, .cq_slot,
        .cq_status, .cq_logits_valid, .cq_logits_addr, .loader_start, .loader_busy, .loader_addr,
        .loader_count, .npu_args, .npu_reset, .launch, .isolated, .npu_halted(halted),
        .npu_error(error), .fabric_idle, .fabric_error(transport_error)
    );
    rkv_m1_compute npu (
        .clk, .clk_f, .cold_reset, .npu_reset, .npu_args, .loader_start, .loader_addr, .loader_count,
        .loader_busy, .wr_idle, .rd_idle, .halted, .error, .a_inval, .icount, .dump(1'b0),
        .a_req, .a_we, .a_addr, .a_wdata, .a_be, .a_rdy, .a_rvalid, .a_rdata,
        .sw_req, .sw_addr, .sw_wdata, .sw_be, .sw_rdy,
        .b_req, .b_we, .b_tag, .b_par, .b_addr, .b_wdata, .b_wmask, .b_rdy, .b_rvalid, .b_rtag, .b_rdata
    );
    rkv_m1_native_memory memory (
        .clk, .cold_reset, .platform_error, .run_flush(npu_reset || loader_start || a_inval),
        .cache_flush(1'b0), .cache_flush_ack(), .transport_idle, .transport_error,
        .n_cvalid, .n_cready, .n_cwe, .n_caddr, .n_wvalid, .n_wready, .n_wdata, .n_wmask,
        .n_rvalid, .n_rdata, .n_wdone, .mem_wr_idle(wr_idle), .mem_rd_idle(rd_idle),
        .mem_a_req(a_req), .mem_a_we(a_we), .mem_a_addr(a_addr), .mem_a_wdata(a_wdata),
        .mem_a_be(a_be), .mem_a_rdy(a_rdy), .mem_a_rvalid(a_rvalid), .mem_a_rdata(a_rdata),
        .mem_sw_req(sw_req), .mem_sw_addr(sw_addr), .mem_sw_wdata(sw_wdata), .mem_sw_be(sw_be), .mem_sw_rdy(sw_rdy),
        .mem_b_req(b_req), .mem_b_we(b_we), .mem_b_tag(b_tag), .mem_b_par(b_par), .mem_b_addr(b_addr),
        .mem_b_wdata(b_wdata), .mem_b_wmask(b_wmask), .mem_b_rdy(b_rdy), .mem_b_rvalid(b_rvalid),
        .mem_b_rtag(b_rtag), .mem_b_rdata(b_rdata)
    );
endmodule
