"""Measure the validated C event kernel on actual PicoRV32 RTL.

Handler interval excludes event transport and observation serialization; full
loop is separately reported. Hardware variants include actual MMIO writes.
No JTAG, integrated-service or NPU-acceleration claim.
"""
import argparse,hashlib,json,os,shutil,subprocess,sys,time
from pathlib import Path
ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'tools/m1'))
from software_compare import run,save,sha

def prepare(args):
    out=args.output.resolve();out.mkdir(parents=True,exist_ok=False);tc=args.toolchain.resolve()
    ext='.exe' if os.name=='nt' else ''
    exe=lambda n:tc/'bin'/('riscv-none-elf-'+n+ext)
    hardware=args.mode!='software'
    sources=[ROOT/'firmware/start.S',ROOT/('firmware/baseline/hardware_driver.c' if hardware else 'firmware/baseline/manager.c'),ROOT/'firmware/baseline/benchmark.c']
    run([exe('gcc'),'--version'],out/'compiler.log')
    run([exe('gcc'),'-march=rv32i','-mabi=ilp32','-'+args.optimization,'-ffreestanding','-fno-builtin','-nostdlib','-msmall-data-limit=0','-mno-relax',
        '-Wall','-Wextra','-Werror',*(['-DHW_BENCH=1','-DCACHE_STAGE='+str(int(args.mode=='hardware-cached'))] if hardware else []),'-T',ROOT/'firmware/m1/link.ld','-Wl,--no-relax',*sources,'-o',out/'firmware.elf'],out/'compile.log')
    run([exe('objcopy'),'-O','binary',out/'firmware.elf',out/'firmware.bin'],out/'objcopy.log')
    run([exe('objdump'),'-d',out/'firmware.elf'],out/'disassembly.txt')
    raw=(out/'firmware.bin').read_bytes();assert len(raw)<0xd000
    raw=raw.ljust(65536,b'\0');(out/'firmware.hex').write_text(''.join(f'{int.from_bytes(raw[i:i+4],"little"):08x}\n' for i in range(0,len(raw),4)))
    inputs=sources+[ROOT/'firmware/baseline/manager.h',ROOT/'firmware/m1/layout.h',ROOT/'firmware/m1/link.ld',Path(__file__)]
    for s in inputs:
        dst=out/'sources'/s.relative_to(ROOT);dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(s,dst)
    save(out/'manifest.json',dict(optimization=args.optimization,mode=args.mode,bytes=(out/'firmware.bin').stat().st_size,
        source_sha256={s.relative_to(ROOT).as_posix():sha(s) for s in inputs},firmware_sha256=sha(out/'firmware.bin')))

def make_tb(n):
    return f'''`timescale 1ns/1ps
module tb_software_cpu;
  logic clk=0,resetn=0;always #5 clk=~clk;
  logic trap,valid,instr,ready=0;logic[31:0]addr,wdata,rdata=0;logic[3:0]strb;
  logic[31:0]ram[0:16383],vectors[0:{n*60-1}];string fw,vec,csv;
  longint unsigned cycles=0,begin_cycle=0,begin_instr=0,loop_cycle=0,stall=0,begin_stall=0;
  int current=0,seen=0,fd;logic measuring=0;
  picorv32 #(.PROGADDR_RESET(0),.STACKADDR(32'h10000),.ENABLE_COUNTERS(1),.ENABLE_COUNTERS64(1),
    .COMPRESSED_ISA(0),.ENABLE_MUL(0),.ENABLE_DIV(0),.ENABLE_IRQ(0)) cpu(
    .clk,.resetn,.trap,.mem_valid(valid),.mem_instr(instr),.mem_ready(ready),.mem_addr(addr),.mem_wdata(wdata),.mem_wstrb(strb),.mem_rdata(rdata),
    .pcpi_wr(1'b0),.pcpi_rd(32'b0),.pcpi_wait(1'b0),.pcpi_ready(1'b0),.irq(32'b0));
  initial begin
    if(!$value$plusargs("firmware=%s",fw)||!$value$plusargs("vectors=%s",vec)||!$value$plusargs("csv=%s",csv))$fatal(1,"missing paths");
    $readmemh(fw,ram);$readmemh(vec,vectors);fd=$fopen(csv,"w");
    $fdisplay(fd,"event,handler_cycles,retired_instructions,memory_wait_cycles,loop_cycles");
    repeat(4)@(negedge clk);resetn=1;
  end
  longint unsigned last_cycles,last_instr,last_stall;
  always @(posedge clk)begin
    cycles<=cycles+1;ready<=0;
    if(resetn)begin
      if(trap)$fatal(1,"RV32I trapped pc=%h",cpu.reg_pc);
      if(valid&&!ready)stall<=stall+1;
      if(valid&&!ready)begin
        ready<=1;rdata<=0;
        if(addr[31:16]==0)begin
          rdata<=ram[addr[15:2]];
          for(int b=0;b<4;b++)if(strb[b])ram[addr[15:2]][8*b+:8]<=wdata[8*b+:8];
        end else if(addr==32'h10000000&&strb==0)rdata<={n};
        else if(addr>32'h10000000&&addr<=32'h10000038&&strb==0)rdata<=vectors[current*60+(addr-32'h10000004)/4];
        else if(addr==32'h20000000&&strb==15)begin
          if(wdata!=current||measuring)$fatal(1,"start sequence");
          begin_cycle<=cycles;begin_instr<=cpu.count_instr;begin_stall<=stall;measuring<=1;
        end else if(addr==32'h20000004&&strb==15)begin
          if(wdata!=current||!measuring)$fatal(1,"end sequence");
          last_cycles<=cycles-begin_cycle;last_instr<=cpu.count_instr-begin_instr;last_stall<=stall-begin_stall;measuring<=0;
        end else if(addr>=32'h20000100&&addr<32'h200001b8&&strb==15)begin
          if(wdata!==vectors[current*60+14+(addr-32'h20000100)/4])$fatal(1,"software CPU mismatch event=%0d field=%0d actual=%h expected=%h",current,(addr-32'h20000100)/4,wdata,vectors[current*60+14+(addr-32'h20000100)/4]);
          seen<=seen+1;
        end else if(addr==32'h20000008&&strb==15)begin
          if(wdata!=current||seen!=46||measuring)$fatal(1,"incomplete observation");
          $fdisplay(fd,"%0d,%0d,%0d,%0d,%0d",current,last_cycles,last_instr,last_stall,cycles-loop_cycle);
          current<=current+1;seen<=0;loop_cycle<=cycles;
        end else if(addr==32'h2000000c&&strb==15)begin
          if(wdata!=32'h600dc001||current!={n})$fatal(1,"early finish");
          $fclose(fd);$display("SOFTWARE_CPU_PASS events=%0d cycles=%0d",current,cycles);$finish;
        end else $fatal(1,"unexpected memory access %h",addr);
      end
      if(cycles>2000000000)$fatal(1,"timeout");
    end
  end
endmodule
'''

def verify_program(firmware, metadata):
    """Check the actual RAM words consumed by readmemh, including the zero-padded region."""
    words = (firmware/'firmware.hex').read_text(encoding='ascii').splitlines()
    if len(words) != 16384 or any(len(w) != 8 or any(c not in '0123456789abcdefABCDEF' for c in w) for w in words):
        raise ValueError('Invalid 64 KiB RV32I firmware image')
    image = b''.join(int(w,16).to_bytes(4,'little') for w in words)
    size = metadata['bytes']
    if not 0 < size <= len(image) or any(image[size:]) or hashlib.sha256(image[:size]).hexdigest() != metadata['firmware_sha256']:
        raise ValueError('Firmware HEX does not match the compiled binary identity')


def simulate(args):
    out=args.output.resolve();out.mkdir(parents=True,exist_ok=False);trace=args.trace.resolve();fw=args.firmware.resolve()
    metadata=json.loads((trace/'trace.json').read_text());n=metadata['events'];tb=out/'tb_software_cpu.sv'
    fwmeta=json.loads((fw/'manifest.json').read_text());hardware=fwmeta.get('mode','software')!='software'
    verify_program(fw, fwmeta)
    receipt = json.loads((trace/'summary.json').read_text())
    if receipt['status'] != 'passed_event_semantics' or receipt['events'] != n:
        raise ValueError('Event trace lacks a matching RTL equivalence result')
    verified = receipt.get('verified_files')
    if verified is not None and verified != {name:sha(trace/name) for name in ('vectors.hex','trace.json')}:
        raise ValueError('Event vectors or labels differ from the verified trace')
    text=make_tb(n)
    if hardware:
        from software_hardware_fixture import extend
        text=extend(text,trace)
    tb.write_text(text)
    additional=[ROOT/'rtl/m1'/f for f in ('rkv_m1_layout_pkg.sv','rkv_m1_control.sv','rkv_m1_mmio.sv')] if hardware else []
    save(out/'inputs.json',{str(p.relative_to(ROOT)):sha(p) for p in [*additional,ROOT/'vendor/picorv32/picorv32.v',tb,fw/'firmware.hex',trace/'vectors.hex',Path(__file__),ROOT/'tools/m1/software_hardware_fixture.py']})
    run(['verilator','--binary','--timing','-j','2','-Wno-fatal','--top-module','tb_software_cpu','--Mdir',out/'obj',*additional,ROOT/'vendor/picorv32/picorv32.v',tb],out/'compile.log')
    start=time.monotonic();log=run([out/'obj/Vtb_software_cpu',f'+firmware={fw/"firmware.hex"}',f'+vectors={trace/"vectors.hex"}',f'+csv={out/"cycles.csv"}'],out/'run.log',1800)
    assert 'SOFTWARE_CPU_PASS' in log
    if verified is not None and verified != {name:sha(trace/name) for name in ('vectors.hex','trace.json')}:
        raise ValueError('Verified trace changed during CPU measurement')
    verify_program(fw, fwmeta)
    import csv,statistics
    rows=list(csv.DictReader((out/'cycles.csv').open()));assert len(rows)==n
    grouped={}
    for row in rows:
        i=int(row['event'])
        if i<metadata['performance_start']:continue
        label=metadata['labels'][i];grouped.setdefault(label,[]).append(row)
    stats={}
    for label,rs in grouped.items():
        stats[label]={'samples':len(rs)}
        for key in ('handler_cycles','retired_instructions','memory_wait_cycles','loop_cycles'):
            values=sorted(int(r[key]) for r in rs);q=lambda p:values[min(len(values)-1,int((len(values)-1)*p))]
            stats[label][key]=dict(min=values[0],median=statistics.median(values),p95=q(.95),p99=q(.99) if len(values)>=10000 else None,max=values[-1])
    result=dict(status='passed_rv32i_kernel',events=n,wall_seconds=time.monotonic()-start,firmware=json.loads((fw/'manifest.json').read_text()),statistics=stats,
        trace_receipt='bound_to_verified_bytes' if verified is not None else 'legacy_count_only',
        board_execution=False,integrated_software_service=False,
        scope='Real PicoRV32, same core configuration, single-cycle registered RAM response. Handler includes fences/markers, excludes event transport and observation serialization. Loop reports this synthetic harness overhead separately. Memory wait is a subset of core cycles, not additive.',
        trace_sha256=sha(trace/'vectors.hex'),cpu_sha256=sha(ROOT/'vendor/picorv32/picorv32.v'))
    save(out/'summary.json',result);print(json.dumps({k:v for k,v in result.items() if k not in ('statistics','firmware')}))

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='action',required=True)
    a=sub.add_parser('prepare');a.add_argument('--toolchain',type=Path,required=True);a.add_argument('--optimization',choices=['O2','O3','Os'],required=True);a.add_argument('--mode',choices=['software','hardware-full','hardware-cached'],default='software');a.add_argument('--output',type=Path,required=True)
    a=sub.add_parser('run');a.add_argument('--trace',type=Path,required=True);a.add_argument('--firmware',type=Path,required=True);a.add_argument('--output',type=Path,required=True)
    args=p.parse_args();(prepare if args.action=='prepare' else simulate)(args)
if __name__=='__main__':main()
