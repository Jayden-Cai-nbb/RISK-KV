// K/KS/VT/VS sector access. The page owner supplies pinned mappings and a private
// append interval. One command owns its children through storage retirement and ACK.
module rkv_paged_reader #(parameter int P=16,LINES=8,EXTENTS=0,MAX_EXTENTS=8,WRITE_CAPABLE=0,REGISTER_MAP=0,PROBE_READS=0,LEASE_CHECK=0)(
    input logic clk,cold_reset,
    input logic cfg_valid,output logic cfg_ready,cfg_error,input logic [1:0] cfg_op,cfg_slot,
    input logic [31:0] cfg_gen,input logic [9:0] cfg_length,cfg_frame,input logic [6:0] cfg_page,output logic [9:0] cfg_frame_refs,
    input logic cmd_valid,mapped,cache_enable,trim_linear,output logic cmd_ready,
    input logic [1:0] cmd_slot,input logic [31:0] cmd_gen,cmd_tag,input logic [7:0] cmd_group,
    input logic [17:0] cmd_offset,
    input logic [9:0] cfg_floor,input logic cfg_private,cmd_write,
    input logic [511:0] cmd_wdata,input logic [63:0] cmd_wstrb,
    input logic cancel_valid,input logic [1:0] cancel_slot,input logic [31:0] cancel_gen,cancel_tag,output logic cancel_take,
    output logic rsp_valid,output logic [1:0] rsp_slot,rsp_status,output logic [31:0] rsp_gen,rsp_tag,
    output logic [511:0] rsp_data,input logic ack_valid,input logic [1:0] ack_slot,input logic [31:0] ack_gen,ack_tag,
    output logic ack_take,mem_req_valid,input logic mem_req_ready,output logic [31:0] mem_req_addr,
    input logic mem_rsp_valid,mem_rsp_error,input logic [511:0] mem_rsp_data,output logic mem_rsp_ready,
    output logic mem_req_write,output logic [511:0] mem_req_wdata,output logic [63:0] mem_req_wstrb,
    input logic [1:0][1:0] probe_slot,input logic [1:0][7:0] probe_group,input logic [1:0][17:0] probe_offset,
    output logic [1:0] probe_zero,probe_one,output logic [1:0][31:0] probe_address
);
    localparam int CAP=512,D=128,GROUPS=224,NP=CAP/P,REC=CAP*(2*D+8),PAGE_REC=P*(2*D+8);
    initial if(P<4 || P>256 || 256%P!=0 || (P&(P-1))!=0 || LINES<2 || (LINES&(LINES-1))!=0)
        $fatal(1,"unsupported page/cache geometry");
    typedef enum logic [2:0] {IDLE,LOOK,REQUEST,RETURN_DATA,RESPONSE,MAP} phase_t;
    localparam phase_t NEXT_FRAGMENT=REGISTER_MAP ? MAP : LOOK;
    phase_t phase;
    logic [31:0] generations[4],last_tag;
    logic [9:0] lengths[4],frames[4][NP];
    logic [NP-1:0] present[4];
    logic [9:0] floors[4];logic [NP-1:0] private_page[4];
    logic [MAX_EXTENTS-1:0] private_extent[4];
    logic [7:0] extent_start[4][MAX_EXTENTS],extent_end[4][MAX_EXTENTS],extent_used[4],next_page[4];
    logic [9:0] extent_frame[4][MAX_EXTENTS];
    logic [LINES-1:0] cache_valid;logic [25:0] cache_addr[LINES];
    logic [511:0] cache_data[LINES];
    logic [$clog2(LINES)-1:0] replace_index,hit_index;
    logic [7:0] group_id;logic [17:0] base_offset;
    logic [6:0] cursor,latched_len;
    logic [5:0] latched_lane;
    logic use_map,use_cache,use_length,cancelled,hit;
    logic store,checking;
    logic [511:0] store_value;logic [63:0] store_strobes;
    typedef struct packed {logic [31:0] address;logic [6:0] bytes;logic pad,missing,old_position,exclusive_frame;} fragment_t;
    fragment_t decoded,saved;
    wire [31:0] physical=REGISTER_MAP ? saved.address : decoded.address;
    wire [6:0] part_len=REGISTER_MAP ? saved.bytes : decoded.bytes;
    wire pad=REGISTER_MAP ? saved.pad : decoded.pad;
    wire missing=REGISTER_MAP ? saved.missing : decoded.missing;
    wire below_floor=REGISTER_MAP ? saved.old_position : decoded.old_position;
    wire exclusive_frame=REGISTER_MAP ? saved.exclusive_frame : decoded.exclusive_frame;
    wire running=phase==MAP || phase==LOOK || phase==REQUEST || phase==RETURN_DATA;
    wire lookup_hit=phase==LOOK && !pad && !missing && hit;
    wire padded_tail=phase==LOOK && pad;
    assign cfg_ready=!cold_reset && phase==IDLE;
    wire [31:0] map_pages=cfg_length==0 ? 1 : 32'(cfg_length);
    logic lease_conflict;
    // Count the selected frame in the live translation table. A replacement drops
    // its own old mapping atomically. Other mappings may coexist only as readers.
    if(LEASE_CHECK && EXTENTS)begin: g_extent_leases
        always_comb begin
            cfg_frame_refs=0;lease_conflict=0;
            for(int s=0;s<4;s++)for(int i=0;i<MAX_EXTENTS;i++)begin
                int unsigned first,last;
                first=32'(extent_frame[s][i]);
                last=first+32'(extent_end[s][i])-32'(extent_start[s][i]);
                if(i<extent_used[s])begin
                    if(first<=32'(cfg_frame) && 32'(cfg_frame)<last)cfg_frame_refs+=1'b1;
                    if(first<32'(cfg_frame)+map_pages && 32'(cfg_frame)<last &&
                       (cfg_private || private_extent[s][i]))lease_conflict=1;
                end
            end
        end
    end else if(LEASE_CHECK)begin: g_page_leases
        always_comb begin
            cfg_frame_refs=0;lease_conflict=0;
            for(int s=0;s<4;s++)for(int i=0;i<NP;i++)begin
                if(present[s][i] && frames[s][i]==cfg_frame)begin
                    cfg_frame_refs+=1'b1;
                    if((cfg_slot!=2'(s) || cfg_page!=7'(i)) && (cfg_private || private_page[s][i]))lease_conflict=1;
                end
            end
        end
    end else begin
        assign cfg_frame_refs=0;assign lease_conflict=0;
    end
    assign cfg_error=cfg_op==3 || (cfg_op==0 && (cfg_gen==0 || cfg_gen<generations[cfg_slot] ||
        cfg_length>CAP || (WRITE_CAPABLE && cfg_floor>cfg_length) || (cfg_gen==generations[cfg_slot] &&
        (cfg_length<lengths[cfg_slot] || (WRITE_CAPABLE && cfg_floor<floors[cfg_slot]))))) ||
        (cfg_op==1 && (lease_conflict || cfg_gen==0 || cfg_gen!=generations[cfg_slot] || 32'(cfg_page)+map_pages>NP ||
         32'(cfg_frame)+map_pages>4*NP+1 || (!EXTENTS && map_pages!=1) ||
         (EXTENTS && (extent_used[cfg_slot]>=MAX_EXTENTS || cfg_page<next_page[cfg_slot]))));
    assign cmd_ready=cfg_ready && !cfg_valid;
    assign rsp_valid=phase==RESPONSE;
    assign ack_take=rsp_valid && ack_valid && ack_gen==rsp_gen && ack_tag==rsp_tag && ack_slot==rsp_slot;
    assign cancel_take=running && cancel_valid && !cancelled && cancel_gen==rsp_gen && cancel_tag==rsp_tag && cancel_slot==rsp_slot;
    assign mem_req_valid=phase==REQUEST;assign mem_rsp_ready=phase==RETURN_DATA;
    function automatic int unsigned smaller(input int unsigned a,b);return a<b ? a : b;endfunction
    function automatic fragment_t describe(input logic [1:0] slot,input logic [7:0] grp,input logic [17:0] base,
        input logic [6:0] index_in_beat,input bit mapped_layout,clip,writing);
        fragment_t f;
        int unsigned off,pos,lane,local_at,limit,valid_bytes,local_limit,page,frame,width,byte_in_pos;
        logic found;
        off=32'(base)+32'(index_in_beat);limit=64-32'(index_in_beat);width=4;byte_in_pos=off%4;
        if(off<CAP*D)begin
            pos=off/D;lane=off%D;local_at=(pos%P)*D+lane;
            width=D;byte_in_pos=lane;
            local_limit=(P-pos%P)*D-lane;valid_bytes=(32'(lengths[slot])-pos)*D-lane;
        end else if(off<CAP*(D+4))begin
            off-=CAP*D;pos=off/4;lane=off%4;local_at=P*D+(pos%P)*4+lane;
            local_limit=(P-pos%P)*4-lane;valid_bytes=(32'(lengths[slot])-pos)*4-lane;
        end else if(off<CAP*(2*D+4))begin
            off-=CAP*(D+4);pos=(off/(256*D))*256+off%256;lane=(off/256)%D;
            width=1;byte_in_pos=0;
            local_at=P*(D+4)+lane*P+pos%P;local_limit=P-pos%P;valid_bytes=32'(lengths[slot])-pos;
        end else begin
            off-=CAP*(2*D+4);pos=off/4;lane=off%4;local_at=P*(2*D+4)+(pos%P)*4+lane;
            local_limit=(P-pos%P)*4-lane;valid_bytes=(32'(lengths[slot])-pos)*4-lane;
        end
        page=pos/P;f.exclusive_frame=!mapped_layout;
        if(EXTENTS)begin
            frame=0;found=0;
            for(int i=0;i<MAX_EXTENTS;i++)if(i<extent_used[slot] && page>=extent_start[slot][i] && page<extent_end[slot][i]) begin
                frame=32'(extent_frame[slot][i])+page-32'(extent_start[slot][i]);found=1;
                f.exclusive_frame=!mapped_layout || private_extent[slot][i];
            end
        end else begin frame=32'(frames[slot][page%NP]);found=present[slot][page%NP];
            f.exclusive_frame=!mapped_layout || private_page[slot][page%NP];end
        f.pad=clip && pos>=lengths[slot];f.missing=mapped_layout && !f.pad && !found;
        if(mapped_layout)begin
            f.address=frame*GROUPS*PAGE_REC+32'(grp)*PAGE_REC+local_at;
            limit=smaller(limit,smaller(64-f.address%64,smaller(local_limit,valid_bytes)));
        end else begin
            f.address=32'h40000000+32'(slot)*32'h02000000+32'(grp)*REC+32'(base)+32'(index_in_beat);
            if(clip)limit=smaller(limit,valid_bytes);
        end
        f.old_position=pos<floors[slot];
        if(WRITE_CAPABLE && writing && f.old_position)limit=smaller(limit,(32'(floors[slot])-pos)*width-byte_in_pos);
        if(f.pad)limit=64-32'(index_in_beat);
        f.bytes=7'(limit);
        return f;
    endfunction
    always_comb decoded=describe(rsp_slot,group_id,base_offset,cursor,use_map,use_length,store);
    for(genvar port=0;port<2;port++)begin: g_probe
        if(PROBE_READS)begin
            fragment_t query;
            always_comb begin
                query=describe(probe_slot[port],probe_group[port],probe_offset[port],0,mapped,1,0);
                probe_zero[port]=generations[probe_slot[port]]!=0 && query.pad;
                probe_one[port]=generations[probe_slot[port]]!=0 && !query.pad && !query.missing && query.bytes==64 && query.address[5:0]==0;
                probe_address[port]=query.address;
            end
        end else begin assign probe_zero[port]=0;assign probe_one[port]=0;assign probe_address[port]=0;end
    end
    always_comb begin
        hit=0;hit_index='0;
        for(int i=0;i<LINES;i++)if(use_cache && cache_valid[i] && cache_addr[i]==physical[31:6])
            begin hit=1;hit_index=$clog2(LINES)'(i);end
    end
    // Cache and DDR feed the same alignment network. The validity mask drops
    // wrapped bytes, so one byte rotation covers both source and target offsets.
    wire [511:0] line_in=phase==RETURN_DATA ? mem_rsp_data : cache_data[hit_index];
    wire [5:0] lane_in=phase==RETURN_DATA ? latched_lane : physical[5:0];
    wire [6:0] length_in=phase==RETURN_DATA ? latched_len : part_len;
    wire [6:0] next_cursor=cursor+length_in;
    wire [5:0] rotate_bytes=lane_in-cursor[5:0];
    wire [511:0] aligned_line=512'({line_in,line_in} >> {rotate_bytes,3'b000});
    wire [63:0] fragment_mask=(~64'd0 >> (7'd64-length_in))<<cursor[5:0];
    wire [63:0] enabled=store_strobes & fragment_mask;
    wire compare_old=WRITE_CAPABLE && store && checking && below_floor && !pad && |enabled;
    wire scatter=WRITE_CAPABLE && store && !checking && !below_floor && !pad && |enabled;
    wire request_read=!store || compare_old;
    wire [5:0] write_rotate=cursor[5:0]-physical[5:0];
    wire [511:0] write_line=512'({store_value,store_value} >> {write_rotate,3'b000});
    wire [63:0] physical_strobes=(enabled>>cursor[5:0])<<physical[5:0];
    logic mismatch,padding_nonzero;
    always_comb begin
        mismatch=0;padding_nonzero=0;
        for(int j=0;j<64;j++)if(enabled[j])begin
            mismatch|=store_value[j*8+:8]!=aligned_line[j*8+:8];
            padding_nonzero|=store_value[j*8+:8]!=0;
        end
    end
    wire hit_return=lookup_hit && request_read;
    wire checked_return=phase==RETURN_DATA && mem_rsp_valid && !mem_rsp_error;
    wire local_step=phase==LOOK && store && !missing && !pad && !request_read && !scatter;
    wire step_ok=!cancelled && !cancel_take && (hit_return || checked_return || local_step);
    always_ff @(posedge clk)begin
        if(cold_reset)begin
            phase<=IDLE;last_tag<=0;cancelled<=0;cache_valid<='0;replace_index<='0;cursor<=0;
            rsp_slot<=0;rsp_gen<=0;rsp_tag<=0;rsp_status<=0;rsp_data<='0;
            group_id<=0;base_offset<=0;use_map<=0;use_cache<=0;use_length<=0;mem_req_addr<=0;latched_lane<=0;latched_len<=0;
            store<=0;checking<=0;store_value<='0;store_strobes<='0;mem_req_write<=0;mem_req_wdata<='0;mem_req_wstrb<='0;
            for(int s=0;s<4;s++)begin generations[s]<=0;lengths[s]<=0;floors[s]<=0;present[s]<='0;extent_used[s]<=0;next_page[s]<=0;end
        end else begin
            if(step_ok)begin
                if(!store)for(int j=0;j<64;j++)if(j>=cursor && j<next_cursor)rsp_data[8*j+:8]<=aligned_line[8*j+:8];
                if(compare_old && mismatch)begin rsp_status<=1;phase<=RESPONSE;end
                else if(next_cursor==64 && store && checking)begin cursor<=0;checking<=0;phase<=NEXT_FRAGMENT;end
                else begin cursor<=next_cursor;phase<=next_cursor==64 ? RESPONSE : NEXT_FRAGMENT;end
            end
            if(cfg_valid && cfg_ready && !cfg_error)begin
                cache_valid<='0;replace_index<='0;
                if(cfg_op==0)begin
                    if(cfg_gen!=generations[cfg_slot])begin present[cfg_slot]<='0;extent_used[cfg_slot]<=0;next_page[cfg_slot]<=0;end
                    generations[cfg_slot]<=cfg_gen;lengths[cfg_slot]<=cfg_length;floors[cfg_slot]<=cfg_floor;
                end else if(cfg_op==1)begin
                    if(EXTENTS)begin
                        extent_start[cfg_slot][extent_used[cfg_slot]%MAX_EXTENTS]<=cfg_page;
                        extent_end[cfg_slot][extent_used[cfg_slot]%MAX_EXTENTS]<=8'(32'(cfg_page)+map_pages);
                        extent_frame[cfg_slot][extent_used[cfg_slot]%MAX_EXTENTS]<=cfg_frame;
                        private_extent[cfg_slot][extent_used[cfg_slot]%MAX_EXTENTS]<=cfg_private;
                        next_page[cfg_slot]<=8'(32'(cfg_page)+map_pages);extent_used[cfg_slot]<=extent_used[cfg_slot]+1'b1;
                    end else begin frames[cfg_slot][cfg_page%NP]<=cfg_frame;present[cfg_slot][cfg_page%NP]<=1;
                        private_page[cfg_slot][cfg_page%NP]<=cfg_private;end
                end
            end
            if(cancel_take)cancelled<=1;
            case(phase)
                IDLE:if(cmd_valid && cmd_ready)begin
                    rsp_slot<=cmd_slot;rsp_gen<=cmd_gen;rsp_tag<=cmd_tag;rsp_data<='0;cursor<=0;
                    group_id<=cmd_group;base_offset<=cmd_offset;use_cache<=cache_enable;use_map<=mapped;
                    use_length<=mapped || trim_linear || (WRITE_CAPABLE && cmd_write);cancelled<=0;
                    store<=WRITE_CAPABLE && cmd_write;checking<=WRITE_CAPABLE && cmd_write;
                    store_value<=cmd_wdata;store_strobes<=cmd_wstrb;
                    if(cmd_tag>last_tag)last_tag<=cmd_tag;
                    if(cmd_tag<=last_tag || cmd_gen==0 || cmd_gen!=generations[cmd_slot] ||
                       cmd_group>=GROUPS || cmd_offset>=REC || cmd_offset[5:0]!=0)begin rsp_status<=1;phase<=RESPONSE;end
                    else begin rsp_status<=0;phase<=NEXT_FRAGMENT;end
                end
                MAP:if(cancelled || cancel_take)begin rsp_status<=3;rsp_data<='0;phase<=RESPONSE;end
                    else begin saved<=decoded;phase<=LOOK;end
                LOOK:if(cancelled || cancel_take)begin rsp_status<=3;rsp_data<='0;phase<=RESPONSE;end
                    else if(missing || (store && !below_floor && !pad && |enabled && !exclusive_frame))begin rsp_status<=1;rsp_data<='0;phase<=RESPONSE;end
                    else if(pad)begin
                        if(store && checking && padding_nonzero)begin rsp_status<=1;phase<=RESPONSE;end
                        else if(store && checking)begin cursor<=0;checking<=0;phase<=NEXT_FRAGMENT;end
                        else phase<=RESPONSE;
                    end else if(scatter || (request_read && !hit))begin
                        mem_req_addr<={physical[31:6],6'd0};latched_lane<=physical[5:0];latched_len<=part_len;
                        mem_req_write<=scatter;mem_req_wdata<=write_line;mem_req_wstrb<=physical_strobes;phase<=REQUEST;
                    end
                REQUEST:if(mem_req_ready)phase<=RETURN_DATA;
                RETURN_DATA:if(mem_rsp_valid)begin
                    if(mem_req_write)cache_valid<='0;
                    if(mem_rsp_error || cancelled || cancel_take)begin
                        rsp_status<=mem_rsp_error ? 2 : 3;rsp_data<='0;phase<=RESPONSE;
                    end else begin
                        if(use_cache && !mem_req_write)begin cache_valid[replace_index]<=1;cache_addr[replace_index]<=mem_req_addr[31:6];
                            cache_data[replace_index]<=mem_rsp_data;replace_index<=replace_index+1'b1;end
                    end
                end
                RESPONSE:if(ack_take)phase<=IDLE;
                default:phase<=RESPONSE;
            endcase
        end
    end
endmodule
