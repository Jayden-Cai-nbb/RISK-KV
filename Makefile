.DEFAULT_GOAL := help
V2_PYTHON ?= python3
V2_RTL_OUT ?= build/v2-rtl-quick
.PHONY: help verify quick v2-check v2-rtl-quick
help:
	@printf '%s\n' 'make v2-check      # current source, contracts and fast regressions' 'make v2-rtl-quick  # Verilator descriptor, byte-tail and retirement tests' 'make verify        # strict integrity on the frozen M1 tag' 'make quick         # M1 layout and host transport checks' 'See docs/status.md for active experiments.'
v2-check:
	@$(V2_PYTHON) -X utf8 -m unittest discover -s tb/v2 -v
	@$(V2_PYTHON) -X utf8 tools/m1/generate_layout.py --check
	@$(V2_PYTHON) -X utf8 tools/m1/generate_host_control.py --check
	@$(V2_PYTHON) -X utf8 tools/release/verify_snapshot.py --source-check
v2-rtl-quick:
	@$(V2_PYTHON) -B tools/v2/n0_rtl.py protocol --output "$(V2_RTL_OUT)/dispatch"
	@$(V2_PYTHON) -B tools/v2/kv_copy_rtl.py faults --output "$(V2_RTL_OUT)/copy"
	@$(V2_PYTHON) -B tools/v2/w1_rtl.py protocol --output "$(V2_RTL_OUT)/context"
verify:
	@python3 tools/release/verify_snapshot.py
quick:
	@M1_PYTHON=python3 ./scripts/m1 generate_layout --check
	@M1_PYTHON=python3 ./scripts/m1 generate_host_control --check
	@M1_PYTHON=python3 ./scripts/m1 board_transport_test --output build/transport-test
