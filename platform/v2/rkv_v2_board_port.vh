    wire [1279:0] v2_observation;
    rkv_v2_board_service #(.FIRMWARE(FIRMWARE)) native (
        .clk(core_clk),.clk_f(fast_clk),.cold_reset(core_cold_reset),.platform_error(platform_error),
        .boot_hold(boot_hold),.host_reset_request(reset_request),.host_idle(memory_idle && shared_idle),
        .host_accept_now(memory_accept_now),.host_valid(host_valid),.host_addr(host_addr),
        .host_wdata(host_wdata),.host_wstrb(host_wstrb),.host_ready(host_ready),.host_error(host_error),
        .host_rdata(host_rdata),.host_read_grant(native_host_read_grant),.host_write_grant(native_host_write_grant),
        .cpu_reset_pulse(cpu_reset_pulse),.cq_valid(cq_valid),.isolated(isolated),.reset_pending(reset_pending),
        .boot_waiting(boot_waiting),.trap(trap),.test_done(test_done),.epoch(epoch),.generation(generation),
        .built_tokens(built_tokens),.last_error(last_error),.test_code(test_code),.committed_tasks(committed_tasks),
        .observation(v2_observation),.n_cvalid(n_cvalid),.n_cready(n_cready),.n_cwe(n_cwe),.n_caddr(n_caddr),
        .n_wvalid(n_wvalid),.n_wready(n_wready),.n_wdata(n_wdata),.n_wmask(n_wmask),
        .n_rvalid(n_rvalid),.n_rdata(n_rdata),.n_wdone(n_wdone)
    );

    assign observation_data={v2_observation[1279:1088],combined_error_code,v2_observation[1055:800],
        native_verified_writes,host_verified_beats,v2_observation[671:0]};
