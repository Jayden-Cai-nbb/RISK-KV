"""Same-event RTL/C semantics and real RV32I software-management kernel costs.

Not an integrated software-only board service. Shared executor/cleaner are
represented by explicit qualified completion events; no model-speed claim.
"""
import argparse,ctypes,hashlib,json,os,random,shutil,subprocess,sys,time
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
EW,OW=14,46
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def run(cmd,out,timeout=600):
    out.parent.mkdir(parents=True,exist_ok=True)
    p=subprocess.run(list(map(str,cmd)),stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=timeout)
    out.write_text(p.stdout)
    if p.returncode:raise RuntimeError(f'{out}: exit {p.returncode}\n'+p.stdout[-3000:])
    return p.stdout
def save(p,data):p.write_text(json.dumps(data,indent=2)+'\n')

class State(ctypes.Structure):
    _fields_=[('word',ctypes.c_uint32*43)]

def generate(out,contexts,seed):
    so=out/'manager.so'
    run(['gcc','-shared','-fPIC','-O2','-Wall','-Wextra',ROOT/'firmware/baseline/manager.c','-o',so],out/'native-compile.log')
    lib=ctypes.CDLL(str(so));lib.manager_event.argtypes=[ctypes.c_void_p,ctypes.c_void_p];lib.manager_observe.argtypes=[ctypes.c_void_p,ctypes.c_void_p]
    # Use ample storage; C static assertions verify actual sizes during RV32 compilation.
    state=(ctypes.c_uint32*128)();events=[];snapshots=[];labels=[];rng=random.Random(seed)
    def observe():
        v=(ctypes.c_uint32*OW)();lib.manager_observe(state,v);return list(v)
    def identity(receipt=False):
        o=observe()
        return o[4:11] if receipt else [o[30],o[31],o[32],o[33],o[34],7,o[35]]
    def emit(kind,op=0,ident=None,t0=3555,t1=8429,status=0,idle=1,cancel=0,label=None):
        e=[kind,op]+(identity(kind in (2,5,6)) if ident is None else ident)+[t0,t1,status,idle,cancel]
        v=(ctypes.c_uint32*EW)(*e);lib.manager_event(state,v)
        events.append(e);snapshots.append(observe());labels.append(label or f'event-{kind}/op-{op}')
    def coldboot():
        emit(10,label='cold');i=identity();i[0:2]=[0x12345678,0x9abcdef0]
        emit(0,1,i,label='submit-BOOT');emit(5,label='ack-BOOT')
    def op(n,label=None):
        emit(0,n,label=label or f'submit-{n}')
        if n in (3,6):emit(1,label=f'accept-{n}');emit(2,label=f'done-{n}')
        if n in (7,8,9):emit(3,label=f'clean-accept-{n}');emit(4,label=f'clean-done-{n}')
        emit(5,label=f'ack-{n}')
    coldboot()
    emit(0,2,idle=0,label='not-drained-submit')
    # All identity components independently corrupted, with same valid request state.
    op(2)
    for j in range(7):
        i=identity();i[j]^=1;emit(0,3,i,label=f'bad-submit-identity-{j}')
    emit(0,4,label='premature-seal');emit(0,3,label='submit-build-for-ack-tests');emit(1);emit(2)
    for _ in range(8):emit(12,label='delayed-ack-holds-progress')
    for j in range(7):
        i=identity(True);i[j]^=1;emit(5,ident=i,label=f'bad-ack-identity-{j}')
    emit(6,label='cancel-after-cq');emit(5);emit(5,label='duplicate-ack')
    # Cancel/complete simultaneous, error priority, reset while work active, CQ discard.
    for failure in (0,1):
        emit(0,3);emit(1);emit(2,status=failure,cancel=1,label=f'cancel-complete-error-{failure}');emit(5);op(9);op(2)
    emit(0,3);emit(6,label='cancel-pending-request');emit(1);emit(2);emit(5);op(9);op(2)
    emit(0,3);emit(1);emit(7,label='reset-during-work');emit(2);emit(8);emit(3);emit(4)
    coldboot();op(2);emit(0,3);emit(1);emit(2);emit(7,label='reset-discards-cq');emit(8);emit(3);emit(4)
    coldboot();emit(9,label='fabric-error-idle');emit(0,2,label='isolated-reject');emit(5,label='isolated-ack')
    coldboot();op(2);emit(0,3);emit(1);emit(9,label='fabric-error-inflight');emit(2);emit(5)
    coldboot();emit(2,label='orphan-work');coldboot();emit(4,label='orphan-clean')
    # Performance stream: repeated service of real 256-token geometry, no NPU computation.
    coldboot();performance_start=len(events)
    for c in range(contexts):
        op(2)
        for _ in range(64):op(3)
        op(4)
        for pair in range(2):
            op(5)
            if c==0 and pair==0:
                emit(0,6,t0=151936,label='invalid-vocab')
                emit(0,5,label='duplicate-bind')
            for _ in range(3):
                emit(0,6,t0=rng.randrange(151936),t1=rng.randrange(151936),label='submit-6')
                emit(1,label='accept-6');emit(2,t0=rng.randrange(151936),t1=rng.randrange(151936),label='done-6');emit(5,label='ack-6')
            op(7 if pair==0 else 8)
    with (out/'vectors.hex').open('w') as f:
        for e,o in zip(events,snapshots):f.write(''.join(f'{v:08x}\n' for v in e+o))
    save(out/'trace.json',dict(seed=seed,contexts=contexts,events=len(events),performance_start=performance_start,
        event_words=EW,observation_words=OW,labels=labels,scope='Explicit synthetic control events; no real request arrival trace'))
    return len(events)

def rtl_tb(out,n):
    original=(ROOT/'tb/m1/tb_rkv_m1_control.sv').read_text()
    pre=original[:original.index('    integer checks')].replace('tb_rkv_m1_control','tb_software_compare').replace("32'd128","32'd1000000000")
    expressions=['cmd_ready','cq_valid','cq_op','cq_status','cq_session[31:0]','cq_session[63:32]','cq_epoch','cq_sequence[31:0]','cq_sequence[63:32]',
        'cq_context','cq_generation','cq_token0','cq_token1','work_valid','work_done_ready','work_decode']+[f'work_args[{i}]' for i in range(8)]+[
        'clean_valid','clean_done_ready','clean_full','isolated','reset_pending','session_valid','session[31:0]','session[63:32]','epoch','next_sequence[31:0]',
        'next_sequence[63:32]','generation','object_id','object_state','bound_pair','built_tokens','decode_steps','accepted_count[31:0]','rejected_count[31:0]',
        'committed_tasks[31:0]','last_error','(accepted_count[63:32]|rejected_count[63:32]|committed_tasks[63:32])']
    checks='\n'.join(f'        if(32\'({x})!==v[base+14+{i}])$fatal(1,"event=%0d field={i} actual=%h expected=%h",k,32\'({x}),v[base+14+{i}]);' for i,x in enumerate(expressions))
    body=f'''
    logic[31:0]v[0:{n*60-1}];integer base,k,kind;string path;
    initial begin
      if(!$value$plusargs("vectors=%s",path))$fatal(1,"vectors required");$readmemh(path,v);
      for(k=0;k<{n};k++)begin
        @(negedge clk);base=k*60;kind=v[base];fabric_idle=v[base+12];
        cmd_op=v[base+1];cmd_session={{v[base+3],v[base+2]}};cmd_epoch=v[base+4];
        cmd_sequence={{v[base+6],v[base+5]}};cmd_context=v[base+7];cmd_generation=v[base+8];cmd_token0=v[base+9];cmd_token1=v[base+10];
        receipt_session=cmd_session;receipt_epoch=cmd_epoch;receipt_sequence=cmd_sequence;receipt_context=cmd_context;receipt_generation=cmd_generation;
        work_token0=v[base+9];work_token1=v[base+10];work_status=v[base+11];
        // Idle qualification is common hardware input; allow it to settle before command admission.
        @(posedge clk);#2;@(negedge clk);
        case(kind)
          0:cmd_valid=1;1:work_ready=1;2:begin work_done_valid=1;cancel_valid=v[base+13];end
          3:clean_ready=1;4:clean_done_valid=1;5:ack_valid=1;6:cancel_valid=1;7:reset_request=1;
          8:begin work_ready=1;clean_ready=1;end 9:fabric_error=1;10:cold_reset=1;
        endcase
        @(posedge clk);#2;
        @(negedge clk);cmd_valid=0;work_ready=0;work_done_valid=0;clean_ready=0;clean_done_valid=0;
        ack_valid=0;cancel_valid=0;reset_request=0;fabric_error=0;cold_reset=0;
        #1;
{checks}
      end
      $display("SOFTWARE_RTL_EQUIVALENCE_PASS events={n} fields=46");$finish;
    end
endmodule
'''
    p=out/'tb_software_compare.sv';p.write_text(pre+body);return p

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--output',type=Path,required=True);p.add_argument('--contexts',type=int,default=160);p.add_argument('--seed',type=int,default=7440)
    a=p.parse_args();out=a.output.resolve();out.mkdir(parents=True,exist_ok=False)
    paths=['firmware/baseline/manager.c','firmware/baseline/manager.h','firmware/baseline/benchmark.c','firmware/m1/layout.h','rtl/m1/rkv_m1_control.sv','rtl/m1/rkv_m1_layout_pkg.sv','tools/m1/software_compare.py']
    save(out/'inputs.json',{x:sha(ROOT/x) for x in paths})
    for rel in paths:
        dst=out/'sources'/rel;dst.parent.mkdir(parents=True,exist_ok=True);shutil.copy2(ROOT/rel,dst)
    n=generate(out,a.contexts,a.seed);tb=rtl_tb(out,n)
    run(['verilator','--binary','--timing','-j','2','-Wno-fatal','--top-module','tb_software_compare','--Mdir',out/'obj',
        ROOT/'rtl/m1/rkv_m1_layout_pkg.sv',ROOT/'rtl/m1/rkv_m1_control.sv',tb],out/'rtl-compile.log')
    verified = {name: sha(out/name) for name in ('vectors.hex','trace.json')}
    result=run([out/'obj/Vtb_software_compare',f'+vectors={out/"vectors.hex"}'],out/'rtl-run.log')
    assert 'SOFTWARE_RTL_EQUIVALENCE_PASS' in result
    if any(sha(out/name) != digest for name,digest in verified.items()):
        raise ValueError('Event vectors or labels changed during RTL verification')
    save(out/'summary.json',dict(status='passed_event_semantics',events=n,observations_per_event=OW,
        verified_files=verified,
        scope='C event manager versus current RTL; qualified external retirement/cleaner events; not integrated SW-only NPU service',
        commit=subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()))
    print(result)

if __name__=='__main__':main()
