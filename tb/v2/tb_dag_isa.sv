`timescale 1ns/1ps
// Functional accelerator transactor. Program words execute in openTPU's
// bit-exact ISA process. Its service delay has no physical timing meaning.
module tb_dag_isa;
    bit clk;always #5 clk=~clk;
    logic resetn=0,valid,ready,error,trap,bus_fault;
    logic [31:0] addr,read_data,data,fault_addr;logic [3:0] strb;
    rkv_v2_rv32 #(.FIRMWARE("")) processor(.clk,.resetn,.dev_valid(valid),.dev_ready(ready),
        .dev_error(error),.dev_addr(addr),.dev_rdata(read_data),.dev_wdata(data),.dev_strb(strb),.trap,.bus_fault,.fault_addr);
    import "DPI-C" function int unsigned dag_isa_word();
    logic [31:0] stage[26],last_tag=0,results[4];logic busy=0,cq=0,started=0;
    longint unsigned cycle=0,start_at,complete_at;
    int calls=0,acks=0,tools[4][128],n[4],delay_at[4],selected,index,limit,schedule=0,tool_mask=15;
    bit forecast_mode,skip_idle;
    logic [3:0] available=0,shown=0;
    int sink,words;
    wire dev=(addr&32'hffffff80)==32'h41000000;
    wire app=(addr&32'hffffffc0)==32'h42000000;
    wire [4:0] id=addr[6:2];wire wr=strb==15;
    always_comb begin
        ready=valid;error=!(dev || app) || !(strb==0 || wr);read_data=0;
        if(dev)begin
            if(id<9 || (id>=20 && id<=23) || id==25)begin read_data=stage[id];error|=wr && (cq || busy);end
            else case(id)
                9,24:error|=!wr || cq || busy || data!=stage[0] || data<=last_tag;
                10:begin ready=valid && cq;error|=wr;end
                11,12:begin read_data=id==11 ? stage[0] : stage[3];error|=wr || !cq;end
                13,14,15,16:begin read_data=results[id-13];error|=wr || !cq;end
                17:error|=!wr || !cq || data!=last_tag;
                19:begin read_data=cq ? 9 : busy ? 5 : 32;error|=wr;end
                default:error=1;
            endcase
        end else if(app)case(id)
            1:read_data={28'd0,available};3:read_data=limit|(schedule<<8);8:read_data=0;
            10:ready=valid && (|available || cq);
            12:read_data=n[selected];13:read_data=tools[selected][index];default:;
        endcase
    end
    always @(posedge clk)begin
        longint unsigned next_event;
        next_event='1;
        if(skip_idle && valid && app && id==10 && !ready)begin
            if(busy)next_event=complete_at;
            for(int t=0;t<4;t++)if(tool_mask[t] && started && !shown[t] && start_at+delay_at[t]<next_event)
                next_event=start_at+delay_at[t];
        end
        if(next_event!='1 && next_event>cycle+1)cycle=next_event;else cycle++;
        if(resetn)begin
            if(trap || bus_fault || cycle>(forecast_mode ? 64'd10000000000 : 64'd100000000))$fatal(1,"functional CPU fault %h tag=%0d",fault_addr,last_tag);
            for(int t=0;t<4;t++)if(tool_mask[t] && started && !shown[t] && cycle-start_at>=delay_at[t])begin
                available[t]<=1;shown[t]<=1;$display("ISA_TOOL %0d %0d",t,n[t]);
                if(forecast_mode)$display("PRED_TOOL %0d %0d",t,cycle);
            end
            if(busy && cycle>=complete_at)begin
                busy<=0;cq<=1;if(forecast_mode)$display("PRED_CQ %0d %0d",last_tag,cycle+1);
            end
            if(valid && ready && wr && !error && dev)begin
                if(id<9 || (id>=20 && id<=23) || id==25)stage[id]<=data;
                if(id==9 || id==24)begin
                    $display("ISA_ISSUE %0d %0d %0d %0h %0d %0h %0d %0h %0h %0h %0h %0d %0d %0d %0d",
                        stage[0],id,stage[3],stage[1],stage[2],stage[4],stage[25],stage[5],stage[6],stage[7],stage[8],
                        stage[20],stage[21],stage[22],stage[23]);$fflush();
                    for(int j=0;j<4;j++)results[j]<=dag_isa_word();
                    last_tag<=stage[0];busy<=1;calls++;
                    if(forecast_mode)begin
                        int unsigned service;
                        service=dag_isa_word();if(service<2)$fatal(1,"invalid timing forecast");
                        complete_at<=cycle+service-1;
                        $display("PRED_ACCEPT %0d %0d %0d",stage[0],cycle,processor.cpu.count_instr);
                    end else complete_at<=cycle+8192;
                end
                if(id==17)begin cq<=0;acks++;if(forecast_mode)$display("PRED_CONSUME %0d %0d",last_tag,cycle);end
            end
            if(valid && ready && wr && app)case(id)
                0:begin started<=1;start_at<=cycle;if(forecast_mode)$display("PRED_START %0d %0d",cycle,processor.cpu.count_instr);end
                4:begin sink=data;words=0;end
                5:begin $display("ISA_SINK_TOKEN %0d %0d %0d",sink,words,data);words++;end
                6:begin if(words!=data)$fatal(1,"wrong sink length");$display("ISA_SINK %0d %0d",sink,words);
                    if(forecast_mode)$display("PRED_SINK %0d %0d",sink,cycle);
                end
                7:for(int i=0;i<4;i++)if(data[i])available[i]<=0;
                11:selected=data;14:index=data;
                2:begin
                    if(data!=32'h600d0002 || calls!=acks || busy || cq)$fatal(1,"ISA graph failure %h",data);
                    if(forecast_mode)$display("PRED_FINISH %0d %0d",cycle,processor.cpu.count_instr);
                    $display("ISA_GRAPH_PASS %0d %0d",calls,acks);$finish;
                end
                default:;
            endcase
        end
    end
    initial begin
        string dir;int fd,junk;
        forecast_mode=$test$plusargs("forecast");skip_idle=$test$plusargs("skip_idle");
        void'($value$plusargs("schedule=%d",schedule));
        void'($value$plusargs("tool_mask=%d",tool_mask));
        if(skip_idle && !forecast_mode)$fatal(1,"idle skipping belongs to the timing transactor");
        if(!$value$plusargs("dir=%s",dir) || !$value$plusargs("row_limit=%d",limit))$fatal(1,"graph input");
        fd=$fopen({dir,"/events.txt"},"r");
        for(int j=0;j<7;j++)if($fscanf(fd,"%h",junk)!=1)$fatal(1,"geometry");
        for(int s=0;s<4;s++)begin
            if($fscanf(fd,"%d %d",delay_at[s],n[s])!=2 || n[s]>128)$fatal(1,"event");
            for(int j=0;j<n[s];j++)if($fscanf(fd,"%d",tools[s][j])!=1)$fatal(1,"event data");
            for(int j=0;j<56;j++)if($fscanf(fd,"%h",junk)!=1)$fatal(1,"slot layout");
        end
        $fclose(fd);repeat(5)@(negedge clk);resetn=1;
    end
endmodule
