`timescale 1ns/1ps
module tb_paged_writeback #(parameter int P=16,REGISTER_MAP=0,LEASE_CHECK=0);
    bit clk;always #1 clk=~clk;
    logic cold_reset=1,cfg_valid=0,cfg_ready,cfg_error,cmd_valid=0,cmd_ready,cfg_private,cmd_write;
    logic mapped=1,cache_enable=1,trim_linear=1;
    logic [1:0] cfg_op,cfg_slot,cmd_slot,rsp_slot,rsp_status,cancel_slot,ack_slot;
    logic [31:0] cfg_gen,cmd_gen,cmd_tag,rsp_gen,rsp_tag,cancel_gen,cancel_tag,ack_gen,ack_tag;
    logic [9:0] cfg_length,cfg_floor,cfg_frame;
    logic [6:0] cfg_page;
    logic [7:0] cmd_group;
    logic [17:0] cmd_offset;
    logic [511:0] cmd_wdata,rsp_data,mem_req_wdata,mem_rsp_data;
    logic [63:0] cmd_wstrb,mem_req_wstrb;
    logic cancel_valid=0,cancel_take,rsp_valid,ack_valid=0,ack_take;
    logic mem_req_valid,mem_req_ready,mem_req_write,mem_rsp_valid=0,mem_rsp_ready,mem_rsp_error=0;
    logic [31:0] mem_req_addr;
    rkv_paged_reader #(.P(P),.WRITE_CAPABLE(1),.REGISTER_MAP(REGISTER_MAP),.LEASE_CHECK(LEASE_CHECK)) dut(.cfg_frame_refs(),.probe_slot('0),.probe_group('0),.probe_offset('0),
        .probe_zero(),.probe_one(),.probe_address(),.*);
    localparam int REC=135168;
    logic [31:0] ram[1<<25];
    int tick=0,num_bytes,first,stride,slot_bytes,warm[4],maps[4][512],tag=0;
    int reads=0,writes=0,wbytes=0,retired=0,due,address,hold_clocks=0;
    logic [31:0] rand_state=7440;
    logic pending=0,was_write,hold_response=0,applied=0;
    logic [511:0] captured;logic [63:0] strobes;
    assign mem_req_ready=!cold_reset && !pending && !mem_rsp_valid && rand_state[2:0]!=0;
    always @(posedge clk)begin
        tick<=tick+1;rand_state<={rand_state[30:0],rand_state[31]^rand_state[21]^rand_state[1]^rand_state[0]};
        if(tick>400000000)$fatal(1,"write trace watchdog");
        if(mem_req_valid && mem_req_ready)begin
            if(mem_req_addr[5:0] || mem_req_addr+64>num_bytes)$fatal(1,"unallocated physical request %h",mem_req_addr);
            address<=mem_req_addr;was_write<=mem_req_write;due<=tick+6+rand_state[4:3];pending<=1;applied<=0;
            captured<=mem_req_wdata;strobes<=mem_req_wstrb;
            if(mem_req_write)begin
                if(!mem_req_wstrb)$fatal(1,"empty physical write");
                writes<=writes+1;wbytes<=wbytes+$countones(mem_req_wstrb);
            end else reads<=reads+1;
        end
        if(pending && !applied && tick>=due)begin
            if(was_write)for(int b=0;b<64;b++)if(strobes[b])ram[(address>>2)+b/4][8*(b%4)+:8]<=captured[8*b+:8];
            for(int w=0;w<16;w++)mem_rsp_data[w*32+:32]<=ram[(address>>2)+w];
            applied<=1;
        end
        if(pending && applied && !(hold_response && was_write))begin pending<=0;mem_rsp_valid<=1;end
        if(mem_rsp_valid && mem_rsp_ready)begin mem_rsp_valid<=0;retired<=retired+1;end
    end
    task automatic configure(input int op,s,g,lo,hi,p,f,input bit priv);
        @(negedge clk);cfg_valid=1;cfg_op=2'(op);cfg_slot=2'(s);cfg_gen=g;cfg_floor=10'(lo);cfg_length=10'(hi);
        cfg_page=7'(p);cfg_frame=10'(f);cfg_private=priv;
        @(posedge clk);if(!cfg_ready || cfg_error)$fatal(1,"rejected configuration");
        @(negedge clk);cfg_valid=0;
    endtask
    task automatic submit(input bit wr,input int s,g,group_id,off,input logic [511:0] d,input logic [63:0] m);
        @(negedge clk);tag++;cmd_valid=1;cmd_tag=tag;cmd_slot=2'(s);cmd_gen=g;cmd_group=8'(group_id);cmd_offset=18'(off);
        cmd_write=wr;cmd_wdata=d;cmd_wstrb=m;
        @(posedge clk);if(!cmd_ready)$fatal(1,"lost sector");
        @(negedge clk);cmd_valid=0;
    endtask
    task automatic complete(input int status);
        while(!rsp_valid)@(negedge clk);
        if(rsp_status!=status || rsp_tag!=tag || rsp_gen!=cmd_gen || rsp_slot!=cmd_slot || reads+writes!=retired)
            $fatal(1,"sector status tag=%d slot=%d off=%h got=%d wanted=%d debt=%d",tag,cmd_slot,cmd_offset,rsp_status,status,reads+writes-retired);
        ack_slot=cmd_slot;ack_gen=cmd_gen;ack_tag=tag;ack_valid=1;
        @(posedge clk);if(!ack_take)$fatal(1,"lost sector consume");@(negedge clk);ack_valid=0;
    endtask
    task automatic dump_frames(input string dir,input int step);
        int f=$fopen($sformatf("%s/frames-after-%0d.bin",dir,step),"wb");
        if(!f)$fatal(1,"frame dump");
        for(int w=0;w<num_bytes/4;w++)$fwrite(f,"%u",ram[w]);
        $fclose(f);
    endtask
    initial begin
        int fd,pool,entries,s,p,f,priv,step,previous,relative_at,group_id,off,a,n,logical=0,t0,wr_reads=0,receipt_reads=0,r0;
        string dir,trace,out;
        logic [511:0] d;logic [63:0] m;
        if(!$value$plusargs("mapdir=%s",dir) || !$value$plusargs("trace=%s",trace) || !$value$plusargs("outdir=%s",out))$fatal(1,"inputs");
        fd=$fopen({dir,"/map.txt"},"r");
        if($fscanf(fd,"%h %h %h %h %h",pool,num_bytes,first,stride,slot_bytes)!=5 || num_bytes>4*(1<<25))$fatal(1,"map header");
        for(int i=0;i<4;i++)if($fscanf(fd,"%d",warm[i])!=1)$fatal(1,"initial position");
        repeat(4)@(negedge clk);cold_reset=0;
        for(int i=0;i<4;i++)configure(0,i,1,warm[i],warm[i]+1,0,0,0);
        if($fscanf(fd,"%d",entries)!=1)$fatal(1,"map count");
        repeat(entries)begin
            if($fscanf(fd,"%d %d %d %d",s,p,f,priv)!=4)$fatal(1,"bad mapping");
            configure(1,s,1,0,1,p,f,priv);maps[s][p]=f;
        end
        $fclose(fd);fd=$fopen({dir,"/frames.bin"},"rb");if($fread(ram,fd,0,num_bytes/4)!=num_bytes)$fatal(1,"truncated frames");$fclose(fd);
        fd=$fopen(trace,"r");if(!fd)$fatal(1,"missing trace");
        t0=tick;previous=1;
        while(!$feof(fd))begin
            n=$fscanf(fd,"%d %h %h %h",step,a,m,d);
            if(n!=4)begin if($feof(fd))break;else $fatal(1,"malformed write trace");end
            if(step!=previous)begin
                if(step!=previous+1)$fatal(1,"bad command order");
                dump_frames(out,previous);previous=step;
                for(int i=0;i<4;i++)configure(0,i,1,warm[i]+step-1,warm[i]+step,0,0,0);
            end
            relative_at=a-first;s=(relative_at%stride)/slot_bytes;
            group_id=8*(relative_at/stride)+((relative_at%stride)%slot_bytes)/REC;off=((relative_at%stride)%slot_bytes)%REC;
            if(s>=4 || group_id>=224 || a<first || a%64)$fatal(1,"invalid virtual sector");
            if($test$plusargs("faults"))begin
                if(s!=0 || group_id!=0 || off!=65536+(warm[0]/16)*64 || m!='1 || warm[0]%16!=11)$fatal(1,"unexpected first real scale write");
                submit(1,s,1,group_id,off,d^512'd1,m);complete(1);
                submit(1,s,1,group_id,off,d^(512'd1<<504),m);complete(1);
                configure(1,s,1,0,1,warm[s]/P,maps[s][warm[s]/P],0);
                submit(1,s,1,group_id,off,d,m);complete(1);
                if(writes!=0)$fatal(1,"failed preflight mutated physical storage");
                configure(1,s,1,0,1,warm[s]/P,maps[s][warm[s]/P],1);
                hold_response=1;submit(1,s,1,group_id,off,d,m);
                wait(pending && applied && was_write);@(negedge clk);
                cancel_slot=cmd_slot;cancel_gen=2;cancel_tag=tag;cancel_valid=1;
                @(posedge clk);if(cancel_take)$fatal(1,"accepted foreign cancel");@(negedge clk);cancel_gen=1;
                @(posedge clk);if(!cancel_take)$fatal(1,"lost matched cancel");@(negedge clk);cancel_valid=0;cfg_valid=1;
                repeat(127)begin @(negedge clk);if(cfg_ready || cmd_ready || rsp_valid || retired==reads+writes)$fatal(1,"reused outstanding physical write");hold_clocks++;end
                cfg_valid=0;hold_response=0;while(!rsp_valid)@(negedge clk);
                ack_valid=1;ack_gen=2;ack_tag=tag;ack_slot=cmd_slot;@(posedge clk);if(ack_take)$fatal(1,"stale ACK");@(negedge clk);ack_valid=0;
                complete(3);$display("PAGED_WRITE_FAULT_PASS %0d %0d %0d",hold_clocks,writes,retired);$finish;break;
            end
            r0=reads;submit(1,s,1,group_id,off,d,m);complete(0);wr_reads+=reads-r0;
            r0=reads;submit(0,s,1,group_id,off,'0,'0);
            while(!rsp_valid)@(negedge clk);
            for(int b=0;b<64;b++)if(m[b] && rsp_data[8*b+:8]!==d[8*b+:8])$fatal(1,"write verification failed at %h",a+b);
            complete(0);receipt_reads+=reads-r0;logical++;
        end
        $fclose(fd);
        if(!$test$plusargs("faults"))begin
            if(previous!=2 || !logical)$fatal(1,"incomplete true NPU trace");
            dump_frames(out,previous);
            $display("PAGED_WRITE_PASS %0d %0d %0d %0d %0d %0d",logical,tick-t0,wr_reads,receipt_reads,writes,wbytes);$finish;
        end
    end
endmodule
