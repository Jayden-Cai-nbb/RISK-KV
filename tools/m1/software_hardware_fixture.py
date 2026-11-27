"""Connect the same CPU timing harness to unmodified production MMIO/control."""
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]

def extend(text,trace):
    original=(ROOT/'tb/m1/tb_rkv_m1_control.sv').read_text()
    core=original[original.index('    import '):original.index('    integer checks')]
    core=core.replace("    logic clk = '0;\n",'').replace('    always #5 clk = !clk;\n','').replace(" = '0;",';')
    core=core.replace("32'd128","32'd1000000000")
    # MMIO owns cancel; fixture can present cancel alongside a work response.
    core=core.replace('    logic cancel_valid;','    logic cancel_valid,mm_cancel,ext_cancel=0;\n    assign cancel_valid=mm_cancel|ext_cancel;')
    mm='''
  logic mm_ready;logic[31:0]mm_data;
  wire ctrl_select=addr[31:12]==20'h40000;
  rkv_m1_mmio mmio(.clk,.cpu_reset(!resetn||cold_reset),.bus_valid(valid&&ctrl_select),.bus_addr(addr[11:0]),
    .bus_wdata(wdata),.bus_wstrb(strb),.bus_ready(mm_ready),.bus_rdata(mm_data),
    .cancel_valid(mm_cancel),.clear_cleaned_bytes(64'b0),.*);
'''
    text=text.replace('logic trap,valid,instr,ready=0;logic[31:0]addr,wdata,rdata=0;',
        "logic trap,valid,instr,ram_ready=0;logic[31:0]addr,wdata,ram_data=0;\n  wire ready=ctrl_select?mm_ready:ram_ready;wire[31:0]rdata=ctrl_select?mm_data:ram_data;")
    text=text.replace('ready<=','ram_ready<=').replace('rdata<=','ram_data<=')
    text=text.replace('      if(valid&&!ready)begin','      if(valid&&!ready&&!ctrl_select)begin')
    text=text.replace('  initial begin\n    if(!$value',core+mm+'\n  initial begin\n    if(!$value')
    text=text.replace('    if(resetn)begin','''    cold_reset<=0;work_ready<=0;work_done_valid<=0;clean_ready<=0;clean_done_valid<=0;fabric_error<=0;ext_cancel<=0;
    if(resetn)begin''')
    inject='''
          fabric_idle<=vectors[current*60+12];
          work_token0<=vectors[current*60+9];work_token1<=vectors[current*60+10];work_status<=vectors[current*60+11];
          case(vectors[current*60])
            1:work_ready<=1;
            2:begin work_done_valid<=1;ext_cancel<=vectors[current*60+13];end
            3:clean_ready<=1;4:clean_done_valid<=1;
            8:begin work_ready<=1;clean_ready<=1;end
            9:fabric_error<=1;10:cold_reset<=1;
          endcase
'''
    text=text.replace('          begin_cycle<=cycles;',inject+'          begin_cycle<=cycles;')
    # The hardware endpoint is read by a passive checker; software observation
    # serialization is excluded from the common measured handler interval too.
    lines=(trace/'tb_software_compare.sv').read_text().splitlines()
    checks='\n'.join(line.replace('v[','vectors[').replace('base+','current*60+').replace(',k,',',current,')
        for line in lines if 'field=' in line and '$fatal' in line)
    text=text.replace('          last_cycles<=cycles-begin_cycle;',checks+'\n          seen<=46;\n          last_cycles<=cycles-begin_cycle;')
    # fabric state is held between events; initial cold event establishes idle.
    text=text.replace('  logic mm_ready;',"  initial begin fabric_idle=1;clean_isolated=0;end\n  logic mm_ready;")
    return text
