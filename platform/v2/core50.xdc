create_clock -name core -period 20.000 [get_ports clk]
set_input_delay -clock core 0.0 [get_ports -filter {DIRECTION == IN && NAME != clk}]
set_output_delay -clock core 0.0 [all_outputs]
