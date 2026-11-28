// Native-channel integration; the platform owns qualified program installation and cold reset.
module rkv_n0_backend #(parameter bit SERVICE_PORT=0) (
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
    input logic [1:0][15:0] n_wdone,
    input logic service_valid,service_write,service_rsp_ready,flush_req,
    input logic [31:0] service_addr,
    input logic [1023:0] service_data,
    input logic [127:0] service_mask,
    output logic service_ready,service_rsp_valid,service_rsp_error,flush_ack,drained,
    output logic [1023:0] service_rsp_data,
    input logic [31:0] feedback_addr,
    output logic feedback_store,
    output logic [31:0] feedback_word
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
    logic fabric_idle,fabric_error,cache_flush,cache_flush_ack;
    assign drained=fabric_idle && !loader_busy;
    // Capture the native Greedy kernel's store. Only the retired compute CQ authorizes publication.
    wire [31:0] feedback_offset=(feedback_addr>>2)-b_addr;
    assign feedback_store=SERVICE_PORT && b_req && b_we && b_rdy && feedback_offset<32 &&
                          b_wmask[feedback_offset[4:0]];
    assign feedback_word=b_wdata[32*feedback_offset[4:0] +: 32];

    rkv_n0_dispatch #(.IMEM_WORDS(CFG_IMEM_WORDS), .VOCAB(VOCAB)) dispatch (
        .clk, .cold_reset, .program_base, .program_limit, .logits_base,
        .cmd_valid, .cmd_ready, .cmd_tag, .cmd_slot, .cmd_addr, .cmd_insns, .cmd_args,
        .cmd_logits_valid, .cmd_logits_addr, .cq_valid, .cq_ready, .cq_tag, .cq_slot,
        .cq_status, .cq_logits_valid, .cq_logits_addr, .loader_start, .loader_busy, .loader_addr,
        .loader_count, .npu_args, .npu_reset, .launch, .isolated, .npu_halted(halted),
        .npu_error(error), .fabric_idle, .fabric_error
    );
    rkv_m1_compute npu (
        .clk, .clk_f, .cold_reset, .npu_reset, .npu_args, .loader_start, .loader_addr, .loader_count,
        .loader_busy, .wr_idle, .rd_idle, .halted, .error, .a_inval, .icount, .dump(1'b0),
        .a_req, .a_we, .a_addr, .a_wdata, .a_be, .a_rdy, .a_rvalid, .a_rdata,
        .sw_req, .sw_addr, .sw_wdata, .sw_be, .sw_rdy,
        .b_req, .b_we, .b_tag, .b_par, .b_addr, .b_wdata, .b_wmask, .b_rdy, .b_rvalid, .b_rtag, .b_rdata
    );
    logic ma_req,ma_we,ma_rdy,ma_rvalid,ms_req,ms_rdy,mb_req,mb_we,mb_tag,mb_par,mb_rdy,mb_rvalid,mb_rtag;
    logic [31:0] ma_addr,ma_wdata,ms_addr,ms_wdata,mb_addr,mb_wmask;
    logic [3:0] ma_be,ms_be;
    logic [255:0] ma_rdata;
    logic [1023:0] mb_wdata,mb_rdata;
    if (SERVICE_PORT) begin : g_shared
        rkv_m1_memory_arbiter owner (
            .clk,.cold_reset,.npu_reset,.loader_busy,.a_req,.a_we,.a_addr,.a_wdata,.a_be,.a_rdy,.a_rvalid,.a_rdata,
            .sw_req,.sw_addr,.sw_wdata,.sw_be,.sw_rdy,.b_req,.b_we,.b_tag,.b_par,.b_addr,.b_wdata,.b_wmask,
            .b_rdy,.b_rvalid,.b_rtag,.b_rdata,.clean_req_valid(service_valid),.clean_req_ready(service_ready),
            .clean_req_write(service_write),.clean_req_addr(service_addr),.clean_req_data(service_data),
            .clean_req_mask(service_mask),.clean_rsp_valid(service_rsp_valid),.clean_rsp_ready(service_rsp_ready),
            .clean_rsp_error(service_rsp_error),.clean_rsp_data(service_rsp_data),.flush_req,.flush_ack,
            .cache_flush,.cache_flush_ack,.transport_idle,.transport_error,.mem_wr_idle(wr_idle),.mem_rd_idle(rd_idle),
            .fabric_idle,.fabric_error,.mem_a_req(ma_req),.mem_a_we(ma_we),.mem_a_addr(ma_addr),.mem_a_wdata(ma_wdata),
            .mem_a_be(ma_be),.mem_a_rdy(ma_rdy),.mem_a_rvalid(ma_rvalid),.mem_a_rdata(ma_rdata),
            .mem_sw_req(ms_req),.mem_sw_addr(ms_addr),.mem_sw_wdata(ms_wdata),.mem_sw_be(ms_be),.mem_sw_rdy(ms_rdy),
            .mem_b_req(mb_req),.mem_b_we(mb_we),.mem_b_tag(mb_tag),.mem_b_par(mb_par),.mem_b_addr(mb_addr),
            .mem_b_wdata(mb_wdata),.mem_b_wmask(mb_wmask),.mem_b_rdy(mb_rdy),.mem_b_rvalid(mb_rvalid),
            .mem_b_rtag(mb_rtag),.mem_b_rdata(mb_rdata));
    end else begin : g_direct
        assign fabric_idle=wr_idle && rd_idle && transport_idle && !a_req && !sw_req && !b_req && !a_rvalid && !b_rvalid;
        assign fabric_error=transport_error;
        assign {cache_flush,flush_ack,service_ready,service_rsp_valid,service_rsp_error,service_rsp_data}='0;
        assign {ma_req,ma_we,ma_addr,ma_wdata,ma_be,ms_req,ms_addr,ms_wdata,ms_be,mb_req,mb_we,mb_tag,mb_par,mb_addr,mb_wdata,mb_wmask}=
               {a_req,a_we,a_addr,a_wdata,a_be,sw_req,sw_addr,sw_wdata,sw_be,b_req,b_we,b_tag,b_par,b_addr,b_wdata,b_wmask};
        assign {a_rdy,a_rvalid,a_rdata,sw_rdy,b_rdy,b_rvalid,b_rtag,b_rdata}=
               {ma_rdy,ma_rvalid,ma_rdata,ms_rdy,mb_rdy,mb_rvalid,mb_rtag,mb_rdata};
    end
    rkv_m1_native_memory memory (
        .clk, .cold_reset, .platform_error, .run_flush(npu_reset || loader_start || a_inval),
        .cache_flush, .cache_flush_ack, .transport_idle, .transport_error,
        .n_cvalid, .n_cready, .n_cwe, .n_caddr, .n_wvalid, .n_wready, .n_wdata, .n_wmask,
        .n_rvalid, .n_rdata, .n_wdone, .mem_wr_idle(wr_idle), .mem_rd_idle(rd_idle),
        .mem_a_req(ma_req), .mem_a_we(ma_we), .mem_a_addr(ma_addr), .mem_a_wdata(ma_wdata),
        .mem_a_be(ma_be), .mem_a_rdy(ma_rdy), .mem_a_rvalid(ma_rvalid), .mem_a_rdata(ma_rdata),
        .mem_sw_req(ms_req), .mem_sw_addr(ms_addr), .mem_sw_wdata(ms_wdata), .mem_sw_be(ms_be), .mem_sw_rdy(ms_rdy),
        .mem_b_req(mb_req), .mem_b_we(mb_we), .mem_b_tag(mb_tag), .mem_b_par(mb_par), .mem_b_addr(mb_addr),
        .mem_b_wdata(mb_wdata), .mem_b_wmask(mb_wmask), .mem_b_rdy(mb_rdy), .mem_b_rvalid(mb_rvalid),
        .mem_b_rtag(mb_rtag), .mem_b_rdata(mb_rdata)
    );
endmodule
