`timescale 1ns/1ps
module tb_paged_reader #(parameter int P=16,EXTENTS=0);
    bit clk;always #1 clk=~clk;
    logic cold_reset=1,cfg_valid=0,cfg_ready,cfg_error,cmd_valid=0,cmd_ready,mapped,cache_enable,trim_linear;
    logic [1:0] cfg_op,cfg_slot,cmd_slot,cancel_slot,rsp_slot,rsp_status,ack_slot;
    logic [9:0] cfg_length,cfg_frame;logic [6:0] cfg_page;
    logic [31:0] cfg_gen,cmd_gen,cmd_tag,cancel_gen,cancel_tag,rsp_gen,rsp_tag,ack_gen,ack_tag,mem_req_addr;
    logic [7:0] cmd_group;logic [17:0] cmd_offset;
    logic cancel_valid=0,cancel_take,rsp_valid,ack_valid=0,ack_take,mem_req_valid,mem_req_ready;
    logic mem_rsp_valid=0,mem_rsp_ready,mem_rsp_error=0;
    logic [511:0] rsp_data,mem_rsp_data;
    rkv_paged_reader #(.P(P),.EXTENTS(EXTENTS)) dut(.cfg_frame_refs(),.cfg_floor('0),.cfg_private(1'b0),.cmd_write(1'b0),.cmd_wdata('0),.cmd_wstrb('0),
        .mem_req_write(),.mem_req_wdata(),.mem_req_wstrb(),.probe_slot('0),.probe_group('0),.probe_offset('0),
        .probe_zero(),.probe_one(),.probe_address(),.*);
    logic [511:0] memory[int unsigned];logic [31:0] lfsr=7440,address;
    int tick=0,due,issued=0,retired=0,hits=0,pads=0;
    bit pending=0,hold_response=0,reseed=0;
    assign mem_req_ready=!cold_reset && !pending && !mem_rsp_valid && lfsr[2:0]!=0;
    always @(posedge clk)begin
        tick<=tick+1;lfsr<=reseed ? 32'd7440 : {lfsr[30:0],lfsr[31]^lfsr[21]^lfsr[1]^lfsr[0]};
        if(!cold_reset)begin
            if(tick>1000000)$fatal(1,"reader watchdog");
            if(mem_req_valid && mem_req_ready)begin
                if(!memory.exists(mem_req_addr) || mem_req_addr[5:0]!=0)$fatal(1,"unqualified physical read %h",mem_req_addr);
                pending<=1;address<=mem_req_addr;due<=tick+8+int'(lfsr[6:5]);issued<=issued+1;
            end
            if(pending && !hold_response && tick>=due)begin pending<=0;mem_rsp_valid<=1;mem_rsp_data<=memory[address];end
            if(mem_rsp_valid && mem_rsp_ready)begin mem_rsp_valid<=0;retired<=retired+1;end
            if(dut.lookup_hit)hits<=hits+1;
            if(dut.padded_tail)pads<=pads+1;
        end
    end
    task automatic config_word(input int op,s,g,len,page,frame);
        @(negedge clk);cfg_valid=1;cfg_op=op;cfg_slot=s;cfg_gen=g;cfg_length=len;cfg_page=page;cfg_frame=frame;
        @(posedge clk);if(!cfg_ready || cfg_error)$fatal(1,"map configuration");
        @(negedge clk);cfg_valid=0;
    endtask
    task automatic submit(input int tag,s,g,group_id,off);
        @(negedge clk);cmd_valid=1;cmd_slot=s;cmd_gen=g;cmd_tag=tag;cmd_group=group_id;cmd_offset=off;
        @(posedge clk);if(!cmd_ready)$fatal(1,"dropped descriptor");
        @(negedge clk);cmd_valid=0;
    endtask
    task automatic consume(input int tag,s,g);
        ack_valid=1;ack_slot=s;ack_gen=g;ack_tag=tag;
        @(posedge clk);if(!ack_take)$fatal(1,"dropped matched ACK");@(negedge clk);ack_valid=0;
    endtask
    initial begin
        string dir,traffic_file;int fd,num,address_word,slots[4],s,p,f,group_id,off,kind,mode,cached,trim;
        int cyc[4],transfers[4],requests[4],t0,p0,start_tick,end_tick,first_s,first_g,first_off,saved_reads;
        int run_s,run_p,run_f,run_len,entries;
        logic [511:0] data;
        if(!$value$plusargs("dir=%s",dir) || !$value$plusargs("mapped=%d",mode) || !$value$plusargs("cache=%d",cached))$fatal(1,"inputs");
        trim=0;void'($value$plusargs("trim=%d",trim));
        mapped=mode;cache_enable=cached;trim_linear=trim;repeat(4)@(negedge clk);cold_reset=0;
        fd=$fopen({dir,"/memory.txt"},"r");if($fscanf(fd,"%d",num)!=1)$fatal(1,"memory");
        repeat(num)begin if($fscanf(fd,"%h %h",address_word,data)!=2)$fatal(1,"memory line");memory[address_word]=data;end
        $fclose(fd);fd=$fopen({dir,"/maps.txt"},"r");
        for(int i=0;i<4;i++)if($fscanf(fd,"%d",slots[i])!=1)$fatal(1,"slot length");
        for(int i=0;i<4;i++)config_word(0,i,1,slots[i],0,0);
        if($fscanf(fd,"%d",num)!=1)$fatal(1,"map count");
        run_len=0;entries=0;
        repeat(num)begin
            if($fscanf(fd,"%d %d %d",s,p,f)!=3)$fatal(1,"page");
            if(EXTENTS && run_len!=0 && s==run_s && p==run_p+run_len && f==run_f+run_len)run_len++;
            else begin
                if(run_len!=0)begin config_word(1,run_s,1,run_len,run_p,run_f);entries++;end
                run_s=s;run_p=p;run_f=f;run_len=1;
            end
        end
        if(run_len!=0)begin config_word(1,run_s,1,run_len,run_p,run_f);entries++;end
        $display("PAGE_MAPPINGS %0d %0d",num,entries);
        reseed=1;@(negedge clk);reseed=0;
        $fclose(fd);if(!$value$plusargs("traffic=%s",traffic_file))traffic_file={dir,"/traffic.txt"};
        fd=$fopen(traffic_file,"r");if($fscanf(fd,"%d",num)!=1)$fatal(1,"traffic");
        start_tick=tick;
        for(int tag=1;tag<=num;tag++)begin
            if($fscanf(fd,"%d %d %h %d %h",s,group_id,off,kind,data)!=5)$fatal(1,"request");
            if(tag==1)begin first_s=s;first_g=group_id;first_off=off;end
            submit(tag,s,1,group_id,off);t0=tick;p0=issued;
            while(!rsp_valid)@(negedge clk);
            if(rsp_tag!=tag || rsp_gen!=1 || rsp_slot!=s || rsp_status || rsp_data!==data || issued!=retired)
                $fatal(1,"wrong real operand tag=%0d slot=%0d off=%h got=%h want=%h",tag,s,off,rsp_data,data);
            requests[kind]++;transfers[kind]+=issued-p0;cyc[kind]+=tick-t0;
            consume(tag,s,1);
        end
        $fclose(fd);end_tick=tick;saved_reads=issued;
        $display("PAGE_TOTAL %0d %0d %0d %0d %0d",num,end_tick-start_tick,saved_reads,hits,pads);
        for(int k=0;k<4;k++)$display("PAGE_FIELD %0d %0d %0d %0d",k,requests[k],transfers[k],cyc[k]);
        cache_enable=0;hold_response=1;submit(num+1,first_s,1,first_g,first_off);
        wait(pending);@(negedge clk);cancel_slot=first_s;cancel_gen=2;cancel_tag=num+1;cancel_valid=1;
        @(posedge clk);if(cancel_take)$fatal(1,"stale cancel");@(negedge clk);cancel_gen=1;
        @(posedge clk);if(!cancel_take)$fatal(1,"lost cancellation");@(negedge clk);cancel_valid=0;
        cfg_valid=1;cfg_op=0;cfg_slot=first_s;cfg_gen=2;cfg_length=0;
        repeat(127)begin @(negedge clk);if(rsp_valid || cfg_ready || cmd_ready || issued!=retired+1)$fatal(1,"old read lost");end
        cfg_valid=0;hold_response=0;wait(rsp_valid);@(negedge clk);
        if(rsp_status!=3 || rsp_data!=0 || issued!=retired)$fatal(1,"early cancelled response");
        ack_valid=1;ack_slot=first_s;ack_gen=2;ack_tag=num+1;@(posedge clk);if(ack_take)$fatal(1,"stale ACK");
        @(negedge clk);ack_valid=0;consume(num+1,first_s,1);config_word(0,first_s,2,0,0,0);
        submit(num+2,first_s,1,first_g,first_off);
        if(!rsp_valid || rsp_status!=1 || issued!=saved_reads+1)$fatal(1,"reclaimed mapping accepted stale owner");
        consume(num+2,first_s,1);$display("PAGE_RETIRED %0d %0d",issued,retired);$finish;
    end
endmodule
