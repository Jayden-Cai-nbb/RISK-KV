"""Bind the V2 service at the frozen platform's native instance in a fresh staging copy."""
from pathlib import Path

from common import ROOT, read, sha

PLATFORM="platform/m1/rkv_m1_platform.v"
PORT="platform/v2/rkv_v2_board_port.vh"


def service_filelist(personality):
    return {"w1":"platform/v2/board.f","dag4":"platform/v2/dag-board.f"}[personality]


def stage_platform(target,max_rows=4,personality="w1"):
    template=ROOT/PLATFORM
    if sha(template)!=read(ROOT/"docs/figures/sources.json")["sources"][PLATFORM]:
        raise ValueError("Unrecognized M1 platform shell")
    source=template.read_text(encoding="utf-8")
    first=source.index("    rkv_m1_native_system #(")
    # Preserve the entire existing ingress, shared fabric and IP connections.
    shared=source.index("    rkv_m1_shared_axi #(",first)
    observation=source.index("    assign observation_data[31:0]",shared)
    final=source.index("endmodule",observation)
    binding=(ROOT/PORT).read_text(encoding="utf-8")
    if personality=="dag4":
        if max_rows!=4 or binding.count("rkv_v2_board_service #")!=1:raise ValueError("Cannot bind the four-slot DAG service")
        binding=binding.replace("rkv_v2_board_service #","rkv_v2_dag_board_service #")
    elif personality!="w1":raise ValueError("Unknown board service")
    elif max_rows==8:
        if binding.count("#(.FIRMWARE(FIRMWARE))")!=1:raise ValueError("Cannot bind the selected kernel limit")
        binding=binding.replace("#(.FIRMWARE(FIRMWARE))","#(.FIRMWARE(FIRMWARE),.MAX_ROWS(8))")
    elif max_rows!=4:raise ValueError("Unsupported W1 row limit")
    bound=source[:first]+binding+source[shared:observation]+source[final:]
    Path(target).write_text(bound,encoding="utf-8",newline="\n")
