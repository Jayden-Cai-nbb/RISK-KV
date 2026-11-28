// Read-only K/KS/VT/VS sector gather. The page owner supplies immutable frames
// and invalidates the cache after a writer retires. One command owns all of
// its child reads and its response until a matching acknowledgment.
module rkv_paged_reader #(parameter int P=16,LINES=8,EXTENTS=0,MAX_EXTENTS=8)(
    input logic clk,cold_reset,
    input logic cfg_valid,output logic cfg_ready,cfg_error,input logic [1:0] cfg_op,cfg_slot,
    input logic [31:0] cfg_gen,input logic [9:0] cfg_length,cfg_frame,input logic [6:0] cfg_page,
    input logic cmd_valid,mapped,cache_enable,trim_linear,output logic cmd_ready,
    input logic [1:0] cmd_slot,input logic [31:0] cmd_gen,cmd_tag,input logic [7:0] cmd_group,
    input logic [17:0] cmd_offset,
    input logic cancel_valid,input logic [1:0] cancel_slot,input logic [31:0] cancel_gen,cancel_tag,output logic cancel_take,
    output logic rsp_valid,output logic [1:0] rsp_slot,rsp_status,output logic [31:0] rsp_gen,rsp_tag,
    output logic [511:0] rsp_data,input logic ack_valid,input logic [1:0] ack_slot,input logic [31:0] ack_gen,ack_tag,
    output logic ack_take,mem_req_valid,input logic mem_req_ready,output logic [31:0] mem_req_addr,
    input logic mem_rsp_valid,mem_rsp_error,input logic [511:0] mem_rsp_data,output logic mem_rsp_ready
);
    localparam int CAP=512,D=128,GROUPS=224,NP=CAP/P,REC=CAP*(2*D+8),PAGE_REC=P*(2*D+8);
    initial if(P<4 || P>256 || 256%P!=0 || (P&(P-1))!=0 || LINES<2 || (LINES&(LINES-1))!=0)
        $fatal(1,"unsupported page/cache geometry");
    typedef enum logic [2:0] {IDLE,LOOK,REQUEST,RETURN_DATA,RESPONSE} phase_t;
    phase_t phase;
    logic [31:0] generations[4],last_tag;
    logic [9:0] lengths[4],frames[4][NP];
    logic [NP-1:0] present[4];
    logic [7:0] extent_start[4][MAX_EXTENTS],extent_end[4][MAX_EXTENTS],extent_used[4],next_page[4];
    logic [9:0] extent_frame[4][MAX_EXTENTS];
    logic [LINES-1:0] cache_valid;logic [25:0] cache_addr[LINES];
    logic [511:0] cache_data[LINES];
    logic [$clog2(LINES)-1:0] replace_index,hit_index;
    logic [7:0] group_id;logic [17:0] base_offset;
    logic [6:0] cursor,part_len,latched_len;
    logic [5:0] latched_lane;
    logic use_map,use_cache,use_length,cancelled,pad,missing,hit;
    logic [31:0] physical;
    wire running=phase==LOOK || phase==REQUEST || phase==RETURN_DATA;
    wire lookup_hit=phase==LOOK && !pad && !missing && hit;
    wire padded_tail=phase==LOOK && pad;
    assign cfg_ready=!cold_reset && phase==IDLE;
    wire [31:0] map_pages=cfg_length==0 ? 1 : 32'(cfg_length);
    assign cfg_error=cfg_op==3 || (cfg_op==0 && (cfg_gen==0 || cfg_gen<generations[cfg_slot] ||
        cfg_length>CAP || (cfg_gen==generations[cfg_slot] && cfg_length<lengths[cfg_slot]))) ||
        (cfg_op==1 && (cfg_gen==0 || cfg_gen!=generations[cfg_slot] || 32'(cfg_page)+map_pages>NP ||
         32'(cfg_frame)+map_pages>4*NP+1 || (!EXTENTS && map_pages!=1) ||
         (EXTENTS && (extent_used[cfg_slot]>=MAX_EXTENTS || cfg_page<next_page[cfg_slot]))));
    assign cmd_ready=cfg_ready && !cfg_valid;
    assign rsp_valid=phase==RESPONSE;
    assign ack_take=rsp_valid && ack_valid && ack_gen==rsp_gen && ack_tag==rsp_tag && ack_slot==rsp_slot;
    assign cancel_take=running && cancel_valid && !cancelled && cancel_gen==rsp_gen && cancel_tag==rsp_tag && cancel_slot==rsp_slot;
    assign mem_req_valid=phase==REQUEST;assign mem_rsp_ready=phase==RETURN_DATA;
    function automatic int unsigned smaller(input int unsigned a,b);return a<b ? a : b;endfunction
    always_comb begin
        int unsigned off,pos,lane,local_at,limit,valid_bytes,local_limit,page,frame;
        logic found;
        off=32'(base_offset)+32'(cursor);limit=64-32'(cursor);
        if(off<CAP*D)begin
            pos=off/D;lane=off%D;local_at=(pos%P)*D+lane;
            local_limit=(P-pos%P)*D-lane;valid_bytes=(32'(lengths[rsp_slot])-pos)*D-lane;
        end else if(off<CAP*(D+4))begin
            off-=CAP*D;pos=off/4;lane=off%4;local_at=P*D+(pos%P)*4+lane;
            local_limit=(P-pos%P)*4-lane;valid_bytes=(32'(lengths[rsp_slot])-pos)*4-lane;
        end else if(off<CAP*(2*D+4))begin
            off-=CAP*(D+4);pos=(off/(256*D))*256+off%256;lane=(off/256)%D;
            local_at=P*(D+4)+lane*P+pos%P;local_limit=P-pos%P;valid_bytes=32'(lengths[rsp_slot])-pos;
        end else begin
            off-=CAP*(2*D+4);pos=off/4;lane=off%4;local_at=P*(2*D+4)+(pos%P)*4+lane;
            local_limit=(P-pos%P)*4-lane;valid_bytes=(32'(lengths[rsp_slot])-pos)*4-lane;
        end
        page=pos/P;
        if(EXTENTS)begin
            frame=0;found=0;
            for(int i=0;i<MAX_EXTENTS;i++)if(i<extent_used[rsp_slot] && page>=extent_start[rsp_slot][i] && page<extent_end[rsp_slot][i]) begin
                frame=32'(extent_frame[rsp_slot][i])+page-32'(extent_start[rsp_slot][i]);found=1;
            end
        end else begin frame=32'(frames[rsp_slot][page%NP]);found=present[rsp_slot][page%NP];end
        pad=use_length && pos>=lengths[rsp_slot];missing=use_map && !pad && !found;
        if(use_map)begin
            physical=frame*GROUPS*PAGE_REC+32'(group_id)*PAGE_REC+local_at;
            limit=smaller(limit,smaller(64-physical%64,smaller(local_limit,valid_bytes)));
        end else begin
            physical=32'h40000000+32'(rsp_slot)*32'h02000000+32'(group_id)*REC+32'(base_offset)+32'(cursor);
            if(use_length)limit=smaller(limit,valid_bytes);
        end
        part_len=7'(limit);hit=0;hit_index='0;
        for(int i=0;i<LINES;i++)if(use_cache && cache_valid[i] && cache_addr[i]==physical[31:6])
            begin hit=1;hit_index=$clog2(LINES)'(i);end
    end
    // Cache and DDR feed the same alignment network. The validity mask drops
    // wrapped bytes, so one byte rotation covers both source and target offsets.
    wire merging=(lookup_hit && !cancelled && !cancel_take) ||
                 (phase==RETURN_DATA && mem_rsp_valid && !mem_rsp_error && !cancelled && !cancel_take);
    wire [511:0] line_in=phase==RETURN_DATA ? mem_rsp_data : cache_data[hit_index];
    wire [5:0] lane_in=phase==RETURN_DATA ? latched_lane : physical[5:0];
    wire [6:0] length_in=phase==RETURN_DATA ? latched_len : part_len;
    wire [6:0] next_cursor=cursor+length_in;
    wire [5:0] rotate_bytes=lane_in-cursor[5:0];
    wire [511:0] aligned_line=512'({line_in,line_in} >> {rotate_bytes,3'b000});
    always_ff @(posedge clk)begin
        if(cold_reset)begin
            phase<=IDLE;last_tag<=0;cancelled<=0;cache_valid<='0;replace_index<='0;cursor<=0;
            rsp_slot<=0;rsp_gen<=0;rsp_tag<=0;rsp_status<=0;rsp_data<='0;
            group_id<=0;base_offset<=0;use_map<=0;use_cache<=0;use_length<=0;mem_req_addr<=0;latched_lane<=0;latched_len<=0;
            for(int s=0;s<4;s++)begin generations[s]<=0;lengths[s]<=0;present[s]<='0;extent_used[s]<=0;next_page[s]<=0;end
        end else begin
            if(merging)begin
                for(int j=0;j<64;j++)if(j>=cursor && j<next_cursor)rsp_data[8*j+:8]<=aligned_line[8*j+:8];
                cursor<=next_cursor;phase<=next_cursor==64 ? RESPONSE : LOOK;
            end
            if(cfg_valid && cfg_ready && !cfg_error)begin
                cache_valid<='0;replace_index<='0;
                if(cfg_op==0)begin
                    if(cfg_gen!=generations[cfg_slot])begin present[cfg_slot]<='0;extent_used[cfg_slot]<=0;next_page[cfg_slot]<=0;end
                    generations[cfg_slot]<=cfg_gen;lengths[cfg_slot]<=cfg_length;
                end else if(cfg_op==1)begin
                    if(EXTENTS)begin
                        extent_start[cfg_slot][extent_used[cfg_slot]%MAX_EXTENTS]<=cfg_page;
                        extent_end[cfg_slot][extent_used[cfg_slot]%MAX_EXTENTS]<=8'(32'(cfg_page)+map_pages);
                        extent_frame[cfg_slot][extent_used[cfg_slot]%MAX_EXTENTS]<=cfg_frame;
                        next_page[cfg_slot]<=8'(32'(cfg_page)+map_pages);extent_used[cfg_slot]<=extent_used[cfg_slot]+1'b1;
                    end else begin frames[cfg_slot][cfg_page%NP]<=cfg_frame;present[cfg_slot][cfg_page%NP]<=1;end
                end
            end
            if(cancel_take)cancelled<=1;
            case(phase)
                IDLE:if(cmd_valid && cmd_ready)begin
                    rsp_slot<=cmd_slot;rsp_gen<=cmd_gen;rsp_tag<=cmd_tag;rsp_data<='0;cursor<=0;
                    group_id<=cmd_group;base_offset<=cmd_offset;use_cache<=cache_enable;use_map<=mapped;use_length<=mapped || trim_linear;cancelled<=0;
                    if(cmd_tag>last_tag)last_tag<=cmd_tag;
                    if(cmd_tag<=last_tag || cmd_gen==0 || cmd_gen!=generations[cmd_slot] ||
                       cmd_group>=GROUPS || cmd_offset>=REC || cmd_offset[5:0]!=0)begin rsp_status<=1;phase<=RESPONSE;end
                    else begin rsp_status<=0;phase<=LOOK;end
                end
                LOOK:if(cancelled || cancel_take)begin rsp_status<=3;rsp_data<='0;phase<=RESPONSE;end
                    else if(missing)begin rsp_status<=1;rsp_data<='0;phase<=RESPONSE;end
                    else if(pad)phase<=RESPONSE;
                    else if(!hit)begin mem_req_addr<={physical[31:6],6'd0};latched_lane<=physical[5:0];latched_len<=part_len;phase<=REQUEST;end
                REQUEST:if(mem_req_ready)phase<=RETURN_DATA;
                RETURN_DATA:if(mem_rsp_valid)begin
                    if(mem_rsp_error || cancelled || cancel_take)begin
                        rsp_status<=mem_rsp_error ? 2 : 3;rsp_data<='0;phase<=RESPONSE;
                    end else begin
                        if(use_cache)begin cache_valid[replace_index]<=1;cache_addr[replace_index]<=mem_req_addr[31:6];
                            cache_data[replace_index]<=mem_rsp_data;replace_index<=replace_index+1'b1;end
                    end
                end
                RESPONSE:if(ack_take)phase<=IDLE;
                default:phase<=RESPONSE;
            endcase
        end
    end
endmodule
