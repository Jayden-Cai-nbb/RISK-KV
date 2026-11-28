// Real RV32I command producer. Host tools are external events placed on the core timeline.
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
    logic valid,ready,trap,ram_ready;
    logic [3:0] strb;
    logic [31:0] address,wdata,rdata,ram_data,ram[16384];
    wire is_ram=address[31:16]==0;
    wire is_dev=address[31:7]==(32'h41000000>>7);
    wire is_host=address[31:4]==(32'h42000000>>4);
    assign bus_valid=resetn && valid && is_dev;
    assign bus_word=address[6:2];assign bus_strb=strb;assign bus_wdata=wdata;
    assign ready=is_ram ? ram_ready : (is_dev ? bus_ready : is_host);
    assign rdata=is_ram ? ram_data : (is_dev ? bus_rdata : {30'd0,tool_ready});
    wire host_write=resetn && valid && is_host && strb==4'hf;
    assign workflow_start=host_write && address[3:2]==0;
    assign workflow_finish=host_write && address[3:2]==2;
    assign token_event=host_write && address[3:2]==3;
    assign token_value=wdata;
    picorv32 #(.PROGADDR_RESET(0),.STACKADDR(32'h10000),.ENABLE_COUNTERS(1),.ENABLE_COUNTERS64(1),
               .COMPRESSED_ISA(0),.ENABLE_MUL(0),.ENABLE_DIV(0),.ENABLE_IRQ(0)) cpu (
        .clk,.resetn,.trap,.mem_valid(valid),.mem_instr(),.mem_ready(ready),.mem_addr(address),
        .mem_wdata(wdata),.mem_wstrb(strb),.mem_rdata(rdata),.pcpi_rd(0),.pcpi_wr(1'b0),
        .pcpi_wait(1'b0),.pcpi_ready(1'b0),.irq(0));
    string program_file;
    initial begin
        if(!$value$plusargs("firmware=%s",program_file)) $fatal(1,"missing deployed firmware");
        $readmemh(program_file,ram);
    end
    always_ff @(posedge clk) begin
        ram_ready<=0;
        if(resetn) begin
            if(trap || (valid && !is_ram && !is_dev && !is_host) || (bus_valid && bus_ready && bus_error))
                $fatal(1,"W1 CPU or bus error pc=%h addr=%h value=%h",cpu.reg_pc,address,wdata);
            if(workflow_finish && wdata!=32'h600d0001) $fatal(1,"W1 firmware failure %h",wdata);
            if(valid && is_ram && !ram_ready) begin
                ram_ready<=1;ram_data<=ram[address[15:2]];
                for(int i=0;i<4;i++) if(strb[i]) ram[address[15:2]][8*i+:8]<=wdata[8*i+:8];
            end
        end
    end
endmodule
