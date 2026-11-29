`timescale 1ns/1ps
module tb_dag_events;
    bit clk;always #1 clk=~clk;
    logic cold_reset=1,arm=0,cfg_open=1,running=0,engine_cq=0,inject_valid=0;
    logic [31:0] epoch=1,inject_tasks=0,host_wdata,host_rdata,cpu_wdata,cpu_rdata,finish_code;
    logic host_valid=0,host_write;logic [4:0] host_word;logic host_error,can_arm;
    logic cpu_valid=0;logic [3:0] cpu_word,cpu_strb,available,shown;logic cpu_ready,cpu_error,workflow_begin,workflow_finish,started,finished;
    logic [15:0] published;logic [63:0] ticks,start_tick,finish_tick;
    rkv_dag_events dut(.*);
    task automatic host(input bit wr,input int w,v,input bit bad,output int got);
        @(negedge clk);host_valid=1;host_write=wr;host_word=5'(w);host_wdata=v;
        @(posedge clk);if(host_error!=bad)$fatal(1,"host rejection %d",w);got=host_rdata;@(negedge clk);host_valid=0;
    endtask
    task automatic cpu(input bit wr,input int w,v,input bit bad,output int got);
        @(negedge clk);cpu_valid=1;cpu_strb=wr ? 15 : 0;cpu_word=4'(w);cpu_wdata=v;
        @(posedge clk);if(!cpu_ready || cpu_error!=bad)$fatal(1,"CPU rejection %d",w);got=cpu_rdata;@(negedge clk);cpu_valid=0;
    endtask
    task automatic put(input int w,v);int x;host(1,w,v,0,x);endtask
    task automatic store_cpu(input int w,v);int x;cpu(1,w,v,0,x);endtask
    task automatic fetch(input int w,v);int x;cpu(0,w,0,0,x);if(x!=v)$fatal(1,"CPU read %d got %h wanted %h",w,x,v);endtask
    task automatic view(input int w,v);int x;host(0,w,0,0,x);if(x!=v)$fatal(1,"host read %d",w);endtask
    task automatic start();@(negedge clk);arm=1;cfg_open=0;@(negedge clk);arm=0;running=1;store_cpu(0,16);endtask
    initial begin
        int x;longint unsigned published_at;
        repeat(3)@(negedge clk);cold_reset=0;put(4,32'h034);put(0,0);put(1,20);
        put(2,123);host(1,2,151936,1,x);host(1,3,2,1,x);put(3,1);
        if(can_arm)$fatal(1,"unsealed enabled tool");
        put(0,1);for(int i=0;i<128;i++)put(2,i+1000);host(1,2,1,1,x);put(3,128);
        if(!can_arm)$fatal(1,"complete events rejected");
        start();host(1,2,0,1,x);host(1,5,1,1,x);put(6,1);put(5,1);fetch(1,1);store_cpu(7,1);
        host(1,5,1,1,x);store_cpu(11,0);store_cpu(14,0);fetch(12,1);fetch(13,123);cpu(1,14,1,1,x);
        put(5,2);fetch(1,2);store_cpu(7,2);store_cpu(11,1);store_cpu(14,127);fetch(13,1127);
        put(7,1<<16);host(1,7,1,1,x);put(7,2);fetch(8,(1<<16)|2);store_cpu(9,2);fetch(8,1<<16);store_cpu(9,1<<16);
        @(negedge clk);cpu_valid=1;cpu_word=10;cpu_strb=0;@(posedge clk);if(cpu_ready)$fatal(1,"unreleased wait");
        @(negedge clk);engine_cq=1;@(posedge clk);if(!cpu_ready || cpu_error)$fatal(1,"CQ did not wake CPU");@(negedge clk);cpu_valid=0;engine_cq=0;
        store_cpu(4,13);store_cpu(5,24);store_cpu(5,19);cpu(1,6,1,1,x);put(8,13);host(0,12,0,1,x);
        store_cpu(6,2);published_at=dut.sink_tick[13];view(10,1<<13);view(11,2);put(9,1);view(12,19);put(9,0);view(12,24);
        put(9,2);host(0,12,0,1,x);view(13,32'(published_at));cpu(1,4,13,1,x);store_cpu(2,32'h600d0002);
        if(!finished || finish_tick<=published_at)$fatal(1,"missing finish timestamp");
        running=0;cfg_open=1;epoch=2;put(4,32'h111);put(0,0);put(1,7);put(3,0);start();
        if(published || shown || available || finished)$fatal(1,"old application leaked after ARM");
        wait(shown==1);if(dut.tool_tick[0]-start_tick!=7)$fatal(1,"timed release window");
        fetch(1,1);store_cpu(11,0);fetch(12,0);cpu(0,13,0,1,x);host(1,7,1,1,x);host(1,5,1,1,x);
        $display("DAG_EVENTS_PASS 128 2 7");$finish;
    end
endmodule
