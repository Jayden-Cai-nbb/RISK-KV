// Synthesizable RV32I control CPU and 64 KiB local firmware RAM. Device
// registers live outside the RAM window. CPU reset never resets a bus target.
module rkv_v2_rv32 #(parameter FIRMWARE="") (
    input logic clk,resetn,
    output logic dev_valid,
    output logic [31:0] dev_addr,dev_wdata,
    output logic [3:0] dev_strb,
    input logic dev_ready,dev_error,
    input logic [31:0] dev_rdata,
    output logic trap,bus_fault,
    output logic [31:0] fault_addr
);
    logic valid,ready,ram_ready;
    logic [31:0] ram_data,rdata,ram[16384];
    wire is_ram=dev_addr[31:16]==0;
    assign dev_valid=resetn && valid && !is_ram && !bus_fault && !trap;
    assign ready=is_ram ? ram_ready : dev_ready && dev_valid;
    assign rdata=is_ram ? ram_data : dev_rdata;
    initial begin
`ifdef SYNTHESIS
        if(FIRMWARE!="") $readmemh(FIRMWARE,ram);
`else
        string file_name;
        file_name=FIRMWARE;
        if(file_name=="") void'($value$plusargs("firmware=%s",file_name));
        if(file_name=="") $fatal(1,"missing deployed RV32 firmware");
        $readmemh(file_name,ram);
`endif
    end
    always_ff @(posedge clk) begin
        ram_ready<=0;
        if(!resetn) begin bus_fault<=0;fault_addr<=0;end
        else begin
            if(dev_valid && dev_ready && dev_error) begin bus_fault<=1;fault_addr<=dev_addr;end
            if(valid && is_ram && !ram_ready && !bus_fault && !trap) begin
                ram_ready<=1;ram_data<=ram[dev_addr[15:2]];
                for(int i=0;i<4;i++) if(dev_strb[i]) ram[dev_addr[15:2]][8*i+:8]<=dev_wdata[8*i+:8];
            end
        end
    end
    picorv32 #(.PROGADDR_RESET(0),.STACKADDR(32'h10000),.ENABLE_COUNTERS(1),.ENABLE_COUNTERS64(1),
               .COMPRESSED_ISA(0),.ENABLE_MUL(0),.ENABLE_DIV(0),.ENABLE_IRQ(0)) cpu(
        .clk,.resetn,.trap,.mem_valid(valid),.mem_instr(),.mem_ready(ready),.mem_addr(dev_addr),
        .mem_wdata(dev_wdata),.mem_wstrb(dev_strb),.mem_rdata(rdata),.mem_la_read(),.mem_la_write(),
        .mem_la_addr(),.mem_la_wdata(),.mem_la_wstrb(),.pcpi_valid(),.pcpi_insn(),.pcpi_rs1(),.pcpi_rs2(),
        .pcpi_rd(0),.pcpi_wr(1'b0),.pcpi_wait(1'b0),.pcpi_ready(1'b0),.irq(0),.eoi(),.trace_valid(),.trace_data());
endmodule
