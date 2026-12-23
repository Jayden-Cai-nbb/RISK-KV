#!/usr/bin/env bash
# Run a single command at the repo root, without changing the login shell.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.."
prefix="$PWD/.local/tools/linux/usr"
if [[ -d "$prefix/bin" ]]; then
    export PATH="$prefix/bin:$PATH"
    export LD_LIBRARY_PATH="$prefix/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
    if [[ -d "$prefix/share/verilator/include" ]]; then
        export VERILATOR_ROOT="$prefix/share/verilator"
    fi
    if [[ -x "$prefix/lib/x86_64-linux-gnu/ivl/ivlpp" ]]; then
        export IVL_ROOT="$prefix/lib/x86_64-linux-gnu/ivl"
    fi
fi
if [[ ${1:-} == --check ]]; then
    python3 --version
    g++ --version | sed -n '1p'
    make --version | sed -n '1p'
    verilator --version
    yosys -V
    yosys-abc -c version | sed -n '/UC Berkeley/p'
    ivl=()
    if [[ -n ${IVL_ROOT:-} ]]; then ivl=(-B "$IVL_ROOT"); fi
    iverilog "${ivl[@]}" -V 2>&1 | sed -n '1p'
    command -v vvp
    exit
fi
if [[ $# == 0 ]]; then
    echo "Usage: bash tools/v3/rtl.sh --check | COMMAND [ARGS...]" >&2
    exit 2
fi
exec "$@"
