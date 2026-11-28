// The numerical testbench and deployable board service run the same CPU/RAM.
module w1_rv32(
    input logic clk,resetn,
    output logic bus_valid,
    output logic [4:0] bus_word,
    output logic [3:0] bus_strb,
    output logic [31:0] bus_wdata,
    input logic bus_ready,bus_error,
    input logic [31:0] bus_rdata,
    input logic [1:0] tool_ready,
    output logic workflow_start,workflow_finish,token_event,
    output logic [31:0] token_value
);
    logic valid,ready,err,trap,bus_fault;
    logic [31:0] addr,rdata,fault_addr;
    wire is_dev=addr[31:7]==(32'h41000000>>7);
    wire is_host=addr[31:4]==(32'h42000000>>4);
    assign bus_valid=valid && is_dev;
    assign bus_word=addr[6:2];
    assign ready=is_dev ? bus_ready : 1'b1;
    assign err=is_dev ? bus_error : !is_host;
    assign rdata=is_dev ? bus_rdata : {30'd0,tool_ready};
    wire host_write=valid && is_host && bus_strb==4'hf;
    assign workflow_start=host_write && addr[3:2]==0;
    assign workflow_finish=host_write && addr[3:2]==2;
    assign token_event=host_write && addr[3:2]==3;
    assign token_value=bus_wdata;
    rkv_v2_rv32 core(.clk,.resetn,.dev_valid(valid),.dev_addr(addr),.dev_wdata(bus_wdata),.dev_strb(bus_strb),
        .dev_ready(ready),.dev_error(err),.dev_rdata(rdata),.trap,.bus_fault,.fault_addr);
    wire [63:0] instructions=core.cpu.count_instr;
    always @(posedge clk) if(resetn) begin
        if(trap || bus_fault) $fatal(1,"W1 CPU or MMIO fault at %h",fault_addr);
        if(workflow_finish && bus_wdata!=32'h600d0001) $fatal(1,"W1 firmware failure %h",bus_wdata);
    end
endmodule
