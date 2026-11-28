"""Check separation of training and held-out traces, frozen predictions, raw RTL and design-space results."""
import argparse
import csv
import json
import shutil
from pathlib import Path
from zipfile import ZipFile

from common import ROOT,read,save,sha
from agent_batch_evidence import verify as measured
from resource_model import TRAIN,fit,forecast
from system_dse import n0_holdout
from w1_rtl import check


def audit(out):
    cal=read(out/"calibration.json");pred=read(out/"prediction.json");system=read(out/"system.json")
    grid=out/"configurations.csv";run=measured(out/"heldout")
    pinned=fit(ROOT/"evidence/v2/qkv-native/cases.csv")
    check(all(cal[k]==v for k,v in pinned.items()) and sha(out/"calibration.json")==pred["calibration_sha256"]==
          system["calibration_sha256"] and sha(grid)==system["csv_sha256"],"Calibration or design-space lineage differs")
    with ZipFile(TRAIN) as train,ZipFile(out/"heldout/raw.zip") as held:
        known={r["trace_sha256"] for r in json.loads(train.read("isa/requests.json"))}
        requests=json.loads(held.read("isa/requests.json"))
        independent={r["trace_sha256"] for r in requests}
        check(known.isdisjoint(independent) and len(independent)==2 and all(r["member"].startswith("gsm128/") for r in requests),
              "Train/holdout trace overlap")
        isa=json.loads(held.read("isa/summary.json"))
        check(isa["original_summary_sha256"]==pred["isa_summary_sha256"] and isa["members"]==pred["traces"],"Wrong held-out programs")
        results={}
        naive=read(ROOT/"evidence/v2/four-worker-batch/summary.json")["results"]
        for arm in ("serial","batch"):
            numeric=json.loads(held.read(arm+"/summary.json"))
            ops=json.loads(held.read("isa/"+arm+"-ops.json"))
            estimate=forecast(cal,ops,isa["arms"][arm]["launches"]);actual=run[arm]["device_service_cycles"]
            err=read(out/("error-"+arm+".json"))
            check(estimate==pred["arms"][arm] and err["predicted"]==estimate["cycles"] and err["observed"]==actual and
                  numeric["original_summary_sha256"]==err["rtl_sha256"] and err["prediction_sha256"]==sha(out/"prediction.json"),
                  "Reported error uses a different model or RTL run")
            results[arm]=dict(predicted=err["predicted"],observed=actual,error_percent=err["error_percent"],
                    unchanged_training_baseline_error_percent=100*(naive[arm]["device_service_cycles"]-actual)/actual)
    with grid.open(encoding="utf8",newline="") as f:rows=list(csv.DictReader(f))
    check(len(rows)==system["points"]==32 and sum(r["feasible"]=="True" for r in rows)==system["feasible"] and
          system["independent_n0"]==n0_holdout(cal),"Changed complete DAG projection or independent N0 validation")
    return dict(heldout=results,n0_error_percent=system["independent_n0"]["error_percent"],grid_points=len(rows),
                feasible=system["feasible"],n0_commands=len(system["independent_n0"]["rows"]))


def verify(out):
    record=read(out/"summary.json")
    check(all(sha(out/f)==h for f,h in record["files"].items()) and audit(out)==record["result"],"Changed resource evidence")
    return record["result"]


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="action",required=True)
    c=s.add_parser("collect");v=s.add_parser("verify")
    for k in ("calibration","prediction","system","serial","batch","output"):c.add_argument("--"+k,type=Path,required=True)
    v.add_argument("--evidence",type=Path,required=True);a=p.parse_args()
    if a.action=="collect":
        out=a.output.resolve()
        sources={"calibration.json":a.calibration/"summary.json","prediction.json":a.prediction/"summary.json",
            "system.json":a.system/"summary.json","configurations.csv":a.system/"configurations.csv",
            "error-serial.json":a.serial/"summary.json","error-batch.json":a.batch/"summary.json"}
        check((out/"heldout/summary.json").is_file() and not any((out/n).exists() for n in sources),"Require fresh output with heldout archive")
        for n,src in sources.items():shutil.copyfile(src,out/n)
        result=audit(out)
        save(out/"summary.json",dict(status="passed",scope="independent old N0 and two new GSM Worker tails; complete cold DAG sweep is projected",
             files={n:sha(out/n) for n in (*sources,"heldout/summary.json","heldout/raw.zip")},result=result));print(result)
    else:print(verify(a.evidence))
