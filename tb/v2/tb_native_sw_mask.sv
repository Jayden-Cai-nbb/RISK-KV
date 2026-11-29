`timescale 1ns/1ps
module tb_native_sw_mask;
    bit clk;always #1 clk=~clk;logic rst=1;
    logic sw_req=0,sw_rdy,wr_idle,rd_idle,a_req_x=0,a_rdy_x,a_rvalid;
    logic [31:0] sw_addr,sw_wdata,a_addr_x;logic [3:0] sw_be;logic [255:0] a_rdata;
    logic [1:0] n_cvalid,n_cwe,n_wvalid,n_cready,n_wready,n_rvalid;
    logic [1:0][24:0] n_caddr;logic [1:0][511:0] n_wdata,n_rdata;logic [1:0][63:0] n_wmask;logic [1:0][15:0] n_wdone;
    otpu_native_dram #(.D(128),.CHASH(1),.APF(4)) dut(.clk,.rst,.a_flush(1'b0),.sw_req,.sw_rdy,.sw_addr,.sw_wdata,.sw_be,
        .a_req_x,.a_we_x(1'b0),.a_addr_x,.a_wdata_x('0),.a_be_x('0),.a_rdy_x,.a_rvalid,.a_rdata,
        .b_req(1'b0),.b_we(1'b0),.b_addr('0),.b_wdata('0),.b_wmask('0),.b_tag(1'b0),.b_par(1'b0),
        .b_rdy(),.b_rtag(),.b_rvalid(),.b_rdata(),.wr_idle,.rd_idle,
        .n_cvalid,.n_cwe,.n_caddr,.n_cready,.n_wvalid,.n_wdata,.n_wmask,.n_wready,.n_rvalid,.n_rdata,.n_wdone);
    otpu_native_mem #(.WORDS(4096)) mem(.clk,.rst,.run_rst(rst),.dump(1'b0),
        .n_cvalid,.n_cwe,.n_caddr,.n_cready,.n_wvalid,.n_wdata,.n_wmask,.n_wready,.n_rvalid,.n_rdata,.n_wdone);
    logic [31:0] gold[4096];
    int tick=0,mask_bytes=0,data_beats=0,fill_reads=0;
    always @(posedge clk)begin
        tick++;if(tick>10000)$fatal(1,"native mask watchdog");
        for(int c=0;c<2;c++)begin
            if(n_wvalid[c] && n_wready[c])begin data_beats++;mask_bytes+=$countones(n_wmask[c]);end
            if(dut.src[c]==dut.S_WR && dut.ctk[c])fill_reads++;
        end
    end
    task automatic write_word(input int word,input int value,input logic [3:0] enables);
        @(negedge clk);sw_req=1;sw_addr=word;sw_be=enables;sw_wdata=value;
        do @(posedge clk);while(!sw_rdy);
        for(int b=0;b<4;b++)if(enables[b])gold[word][8*b+:8]=value[8*b+:8];
        @(negedge clk);sw_req=0;
    endtask
    task automatic read_word(input int word);
        @(negedge clk);a_req_x=1;a_addr_x=word;
        do @(posedge clk);while(!a_rdy_x);
        @(negedge clk);a_req_x=0;wait(a_rvalid);
        if(a_rdata[31:0]!=gold[word])$fatal(1,"logical scale read after write differs");
    endtask
    initial begin
        int masked;
        if(!$value$plusargs("masked=%d",masked))$fatal(1,"select mode");
        repeat(4)@(negedge clk);
        for(int i=0;i<4096;i++)begin gold[i]=32'h97531000+i;mem.wrw(i,gold[i]);end
        rst=0;
        for(int i=0;i<48;i++)begin
            int at=((i%7)*32)+(i%4);
            write_word(at,32'h4366e814^i,4'(1<<(i%4)));
            if(i%8==0)write_word(at,32'hb44ccbba^i,4'b0101);
        end
        wait(wr_idle && rd_idle);wait(n_wdone[0]+n_wdone[1]==data_beats);
        for(int i=0;i<4096;i++)if(mem.rdw(i)!==gold[i])$fatal(1,"native byte alias %d",i);
        for(int i=0;i<7;i++)read_word(i*32);
        if(data_beats==0 || (masked ? (fill_reads!=0 || mask_bytes>=64*data_beats) : (fill_reads==0 || mask_bytes!=64*data_beats)))
            $fatal(1,"wrong native fill policy");
        $display("NATIVE_SW_MASK_PASS %0d %0d %0d %0d",masked,fill_reads,data_beats,mask_bytes);$finish;
    end
endmodule
