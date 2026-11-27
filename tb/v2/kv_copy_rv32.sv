// Measurement fixture: real PicoRV32, registered local RAM, zero-wait staging MMIO.
// SUBMIT stalls until accepted, CONSUME stalls until CQ and returns {tag[29:0],status}.
module kv_copy_rv32 (
    input logic clk, resetn, cmd_ready, cq_valid,
    input logic [1:0] cq_status,
    input logic [31:0] cq_tag, src_base, dst_base, mode, matched, saved, head_count,
    output logic cmd_valid, cmd_vertical, cq_ready, done,
    output logic [31:0] cmd_tag, cmd_src, cmd_dst, cmd_bytes, finished_count,
    output logic [63:0] instructions
);
    localparam logic [31:0] BASE=32'h41000000;
    logic valid, ready, trap, ram_ready;
    logic [3:0] strb;
    logic [31:0] address,wdata,rdata,ram_rdata,offset,issued,ram[16384];
    wire local_ram = address[31:16]==0;
    wire io = resetn && valid && address[31:5]==BASE[31:5] && address[1:0]==0;
    wire [2:0] word_addr = address[4:2];
    wire write_word = strb==4'hf;
    wire read_word = strb==0;
    wire submit = io && word_addr==1 && write_word;
    wire consume = io && word_addr==2 && read_word;
    assign cmd_valid=submit;
    assign cmd_tag=issued+1;
    assign cmd_src=src_base+offset;
    assign cmd_dst=dst_base+offset;
    assign cmd_bytes={1'b0,wdata[30:0]};
    assign cmd_vertical=wdata[31];
    assign cq_ready=consume;
    assign ready=local_ram ? ram_ready : (submit ? cmd_ready : (consume ? cq_valid : io));
    always_comb begin
        rdata=ram_rdata;
        if (!local_ram) case (word_addr)
            2: rdata={cq_tag[29:0],cq_status};
            3: rdata=mode;
            4: rdata=matched;
            5: rdata=saved;
            6: rdata=head_count;
            default: rdata=0;
        endcase
    end
    picorv32 #(.PROGADDR_RESET(0),.STACKADDR(32'h10000),.ENABLE_COUNTERS(1),.ENABLE_COUNTERS64(1),
               .COMPRESSED_ISA(0),.ENABLE_MUL(0),.ENABLE_DIV(0),.ENABLE_IRQ(0)) cpu (
        .clk,.resetn,.trap,.mem_valid(valid),.mem_instr(),.mem_ready(ready),.mem_addr(address),
        .mem_wdata(wdata),.mem_wstrb(strb),.mem_rdata(rdata),.pcpi_rd(0),.pcpi_wr(1'b0),
        .pcpi_wait(1'b0),.pcpi_ready(1'b0),.irq(0)
    );
    assign instructions=cpu.count_instr;
    string firmware;
    initial if ($test$plusargs("cpu_feeder")) begin
        if (!$value$plusargs("firmware=%s",firmware)) $fatal(1,"RV32 copy benchmark requires firmware");
        $readmemh(firmware,ram);
    end
    always_ff @(posedge clk) begin
        ram_ready<=0;
        if (!resetn) begin
            issued<=0;offset<=0;done<=0;finished_count<=0;
        end else begin
            if (trap) $fatal(1,"copy firmware trap pc=%h",cpu.reg_pc);
            if (valid && !local_ram && !io) $fatal(1,"copy firmware illegal address %h",address);
            if (valid && local_ram && !ram_ready) begin
                ram_ready<=1;ram_rdata<=ram[address[15:2]];
                for (int b=0;b<4;b++) if (strb[b]) ram[address[15:2]][8*b+:8]<=wdata[8*b+:8];
            end
            if (io && ready) case (word_addr)
                0: if (write_word) offset<=wdata; else $fatal(1,"bad OFFSET");
                1: if (submit) issued<=issued+1; else $fatal(1,"bad SUBMIT");
                2: if (!consume) $fatal(1,"bad CONSUME");
                3,4,5,6: if (!read_word) $fatal(1,"write to copy test configuration");
                7: if (write_word && wdata==issued && wdata!=0) begin done<=1;finished_count<=wdata; end
                   else $fatal(1,"copy firmware failed: %h after %0d",wdata,issued);
                default: $fatal(1,"bad copy MMIO");
            endcase
        end
    end
endmodule
