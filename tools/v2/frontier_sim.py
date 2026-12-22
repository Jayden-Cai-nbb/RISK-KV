"""Trace-driven FCFS serving model with measured kernels and bounded, private KV slots."""
from bisect import bisect_right
from collections import Counter, OrderedDict
from dataclasses import dataclass
from statistics import median

from frontier_traces import BLOCK, TOKEN_BYTES, quantiles

LIMIT = 8192


def linear(points, x):
    """Interpolate; stay within the calibrated domain (short tails use the first bucket)."""
    if x <= points[0][0]:
        return points[0][1]
    if x > points[-1][0]:
        raise ValueError(f"Uncalibrated shape {x} > {points[-1][0]}")
    i = bisect_right(points, (x, float("inf")))
    a, b = points[i - 1]
    if x == a:
        return b
    c, d = points[i]
    return b + (d - b) * (x - a) / (c - a)


class Costs:
    def __init__(self, gpu, pair, cut):
        if (gpu["status"] != "passed" or pair["status"] != "passed" or gpu["quick"]
                or gpu["model"] != pair["model"] or gpu["gpu"] != pair["gpu"]
                or gpu["torch"] != pair["torch"] or gpu["trace_sha256"] != pair["trace_sha256"]):
            raise ValueError("Expected compatible completed device sweeps")
        self.pf = {}
        self.decode = {}
        self.copy = {}
        self.fraction = {}
        if cut["status"] != "passed" or any(cut[k] != gpu[k] for k in ("gpu", "model", "torch", "trace_sha256")):
            raise ValueError("Expected a matched operator experiment")
        for row in cut["rows"]:
            ms = {k: median(v) for k, v in row["samples_ms"].items()}
            if ms != row["median_ms"] or row["counts"] != {"linear": 113, "attention": 28}:
                raise ValueError("Invalid operator samples")
            for op in ("attention", "linear"):
                fraction = 1 - ms[op] / ms["full"]
                self.fraction.setdefault((row["batch"], op), []).append((row["prefix"], fraction))
        for row in gpu["rows"]:
            p, n, b, m = (row[k] for k in ("prefix", "suffix", "batch", "mode"))
            t = median(row["samples_ms"])
            if t <= 0 or t != row["median_ms"]:
                raise ValueError("Invalid device samples")
            if row["holdout"]:
                continue
            if m in ("h2d", "d2h"):
                self.copy.setdefault(m, {}).setdefault(p, []).append(t)
            elif m in ("resident", "cudnn") and n == 1:
                self.decode.setdefault((b, m), []).append((p, t))
            elif m == "resident":
                self.pf.setdefault(p, []).append((n, t))
        for row in pair["copies"]:
            if row["tokens"] == row["span"]:
                self.copy.setdefault("d2d", {})[row["tokens"]] = row["samples_ms"]
        for mode, table in self.copy.items():
            self.copy[mode] = [(0, 0)] + sorted((p, median(t)) for p, t in table.items())
        for curve in (*self.pf.values(), *self.decode.values(), *self.fraction.values()):
            curve.sort()

    def prefill(self, prefix, tail):
        if tail < 1 or prefix < 0 or prefix + tail > LIMIT:
            raise ValueError("Out-of-domain prompt")
        # All prefix knots have a calibrated 8192-column up to this domain.
        if not prefix:
            return linear(self.pf[0], tail)
        if tail == 1:
            return self.step(1, prefix)
        return linear(sorted((p, linear(c, tail)) for p, c in self.pf.items() if p <= LIMIT), prefix)

    def step(self, batch, context, backend="best"):
        width = 4 if batch == 3 else batch
        modes = ("resident", "cudnn") if backend == "best" else (backend,)
        return min(linear(self.decode[width, mode], context) for mode in modes)

    def move(self, mode, blocks):
        return linear(self.copy[mode], blocks * BLOCK)

    def check(self, gpu, pair):
        errors = []
        for r in gpu["rows"]:
            p, n, t = r["prefix"], r["suffix"], r["median_ms"]
            if not r["holdout"] or r["mode"] != "resident" or p + n > LIMIT:
                continue
            pred = self.step(1, p, "resident") if n == 1 else self.prefill(p, n)
            errors.append(dict(prefix=p, suffix=n, actual_ms=t, model_ms=pred,
                               abs_pct=abs(pred / t - 1) * 100))
        paths = []
        for name, w in pair["workflows"].items():
            for arm in w["arms"]:
                if arm["mode"] not in ("serial", "alias"):
                    continue  # no paired-prompt prefill kernel in the serving model
                pred = sum(self.prefill(p, n - p) + self.step(1, n, "resident")
                           for p, n in zip(arm["starts"], w["prompts"], strict=True))
                paths.append(dict(workflow=name, mode=arm["mode"], model_ms=pred, actual_ms=arm["median_ms"],
                                  error_pct=100 * (pred / arm["median_ms"] - 1)))
        return dict(points=errors, abs_pct=quantiles(e["abs_pct"] for e in errors), device_paths=paths,
                    path_abs_pct=quantiles(abs(e["error_pct"]) for e in paths))


class Retention:
    """LRU with root-first survival. 'second' also requires a previous access in a bounded directory."""
    def __init__(self, mib, policy):
        if mib < 0 or policy not in ("lru", "second"):
            raise ValueError("Invalid cache config")
        self.limit = int(mib * 2**20 // (BLOCK * TOKEN_BYTES))
        self.live = OrderedDict()
        self.recent = OrderedDict() if policy == "second" else None
        self.evicted = self.peak = 0

    def publish(self, chain):
        # Touch children before ancestors. A deep page cannot outlive a missing ancestor.
        if not self.limit:
            return 0
        eligible = chain[:self.limit]
        if self.recent is not None:
            count = 0
            for k in eligible:
                if k not in self.live and k not in self.recent:
                    break
                count += 1
            for k in reversed(eligible):
                self.recent[k] = None
                self.recent.move_to_end(k)
                if len(self.recent) > 2 * self.limit:
                    self.recent.popitem(last=False)
            eligible = eligible[:count]
        # Pin hits before adding new children (otherwise insertion can evict its own prefix).
        for k in eligible:
            if k in self.live:
                self.live.move_to_end(k)
        added = 0
        for k in reversed(eligible):
            if k not in self.live:
                added += 1
                if len(self.live) == self.limit:
                    self.live.popitem(last=False)
                    self.evicted += 1
                self.live[k] = None
            self.live.move_to_end(k)
        self.peak = max(self.peak, len(self.live))
        return added


@dataclass(frozen=True)
class Config:
    batch: int = 4
    gpu_mib: int = 4096
    host_mib: int = 0
    policy: str = "lru"
    stretch: int = 1
    backend: str = "best"
    quantum: int = 16
    window: int = 1
    prefill_speed: float = 1
    decode_speed: float = 1
    link_speed: float = 1
    alias: bool = False
    overlap: bool = False
    halve: str = ""


def plan(r, local, host, costs, cfg):
    # Optimize among cold, local, and local + host. No partial final prompts or future keys.
    device = remote = 0
    for key in r.blocks[:(r.prompt - 1) // BLOCK]:
        if key in local.live:
            device += 1
        elif key in host.live:
            remote += 1
        else:
            break
    options = {(0, 0), (device, 0), (device, remote)}
    def price(a, b):
        hit = (a + b) * BLOCK
        compute = costs.prefill(hit, r.prompt - hit) / cfg.prefill_speed
        local_ms = 0 if cfg.alias else costs.move("d2d", a)
        host_ms = costs.move("h2d", b) / cfg.link_speed
        exposed = max(0, host_ms - compute) if cfg.overlap else host_ms
        return compute + local_ms + exposed, compute, local_ms, exposed, a, b
    return min(price(a, b) for a, b in options)


def choose(calls, index, active, now, first, cfg, skipped):
    """Consider only released prompts. Force the oldest after window-1 bypasses."""
    if not active or skipped >= cfg.window - 1:
        return index
    target = sum(s[1] for s in active) / len(active)
    best = index
    for i in range(index + 1, min(index + cfg.window, len(calls))):
        if (calls[i].arrival - first) * cfg.stretch > now:
            break
        if abs(calls[i].prompt - target) < abs(calls[best].prompt - target):
            best = i
    return best


def simulate(calls, costs, cfg):
    """Times are ms. One prefill, DMA or grouped decode service at a time, except explicit overlap."""
    if (not calls or cfg.batch not in (1, 2, 4) or min(cfg.stretch, cfg.quantum, cfg.window, cfg.link_speed,
            cfg.decode_speed, cfg.prefill_speed) <= 0 or cfg.backend not in ("best", "cudnn", "resident")
            or cfg.halve not in ("", "linear", "attention") or (cfg.halve and cfg.backend != "best")):
        raise ValueError("Invalid simulation")
    local, host = Retention(cfg.gpu_mib, cfg.policy), Retention(cfg.host_mib, cfg.policy)
    waits, ttft, jct, active = [], [], [], []
    c = Counter()
    first = calls[0].arrival
    now = 0.
    index = skipped = 0
    if cfg.window > 1:
        calls = list(calls)
    # Active slots are provisioned for the full limit. Actual output length only triggers EOS.
    while active or index < len(calls):
        if index < len(calls) and len(active) < cfg.batch:
            r = calls[index]
            arrival = (r.arrival - first) * cfg.stretch
            if not active:
                now = max(now, arrival)
            if now >= arrival:
                pick = choose(calls, index, active, now, first, cfg, skipped)
                if pick != index:
                    r = calls[pick]
                    calls[index + 1:pick + 1] = calls[index:pick]
                    arrival = (r.arrival - first) * cfg.stretch
                    skipped += 1
                else:
                    skipped = 0
                if r.prompt + r.output > LIMIT:
                    raise ValueError("Cohort exceeds calibrated window")
                waits.append(now - arrival)
                latency, compute, d2d, h2d, a, b = plan(r, local, host, costs, cfg)
                now += latency
                ttft.append(now - arrival)
                c["prefill_ms"] += compute
                c["h2d_ms"] += h2d
                c["d2d_ms"] += d2d
                c["local_tokens"] += a * BLOCK
                c["host_tokens"] += b * BLOCK
                c["read_hit_calls"] += int(a + b > 0)
                c["h2d_blocks"] += b
                c["prompt"] += r.prompt
                c["output"] += r.output
                if r.output == 1:
                    jct.append(now - arrival)
                else:
                    active.append([arrival, r.prompt, r.output - 1])
                # Conservative write-through. No output hashes are present in the public trace.
                put, send = local.publish(r.blocks), host.publish(r.blocks)
                moved = 0 if cfg.alias else put + a
                c["d2d_blocks"] += moved
                c["d2h_blocks"] += send
                store = 0 if cfg.alias else costs.move("d2d", put)
                offload = costs.move("d2h", send) / cfg.link_speed
                c["d2d_ms"] += store
                c["d2h_ms"] += offload
                now += store + offload
                index += 1
                continue
        # Admit between decode quanta. End the slice early at the first EOS.
        steps = min(cfg.quantum, min(s[2] for s in active))
        longest = max(s[1] for s in active)
        b = len(active)
        middle = longest + (steps - 1) / 2
        elapsed = steps * costs.step(b, middle, cfg.backend) / cfg.decode_speed
        if cfg.halve:
            # Sensitivity of one operator group. Separate interventions are not additive.
            elapsed *= 1 - 0.5 * linear(costs.fraction[4 if b == 3 else b, cfg.halve], middle)
        c["decode_ms"] += elapsed
        c["decode_steps"] += steps
        c["decode_tokens"] += steps * b
        c["useful_kv_bytes"] += sum(steps * (s[1] + 1) + steps * (steps - 1) // 2 for s in active) * TOKEN_BYTES
        c["padded_kv_bytes"] += int(steps * (middle + 1)) * (4 if b == 3 else b) * TOKEN_BYTES
        now += elapsed
        for s in active:
            s[1] += steps
            s[2] -= steps
            if not s[2]:
                jct.append(now - s[0])
        active = [s for s in active if s[2]]
    if len(jct) != len(calls) or c["decode_tokens"] + len(calls) != c["output"]:
        raise RuntimeError("Lost request or token")
    times = {k: c[k] for k in ("prefill_ms", "decode_ms", "h2d_ms", "d2h_ms", "d2d_ms")}
    busy = sum(times.values())
    if busy > now + 1e-4:
        raise RuntimeError("Overcharged device time")
    return dict(calls=len(jct), busy_s=busy / 1000, finish_s=now / 1000, utilization=busy / now,
                output_tok_s=c["output"] * 1000 / now, busy_tok_s=c["output"] * 1000 / busy,
                mean_batch=c["decode_tokens"] / max(1, c["decode_steps"]),
                decode_kv_gib=c["useful_kv_bytes"] / 2**30,
                padded_decode_kv_gib=c["padded_kv_bytes"] / 2**30,
                hit_fraction=(c["local_tokens"] + c["host_tokens"]) / c["prompt"],
                host_fraction=c["host_tokens"] / c["prompt"],
                kv_efficiency=c["useful_kv_bytes"] / max(1, c["padded_kv_bytes"]),
                local_peak=local.peak, host_peak=host.peak, evictions=local.evicted + host.evicted,
                active_mib=cfg.batch * LIMIT * TOKEN_BYTES / 2**20,
                **{f"{k}_gib": c[k + "_blocks"] * BLOCK * TOKEN_BYTES / 2**30 for k in ("h2d", "d2h", "d2d")},
                **{k + "_ms": quantiles(v)["p95"] for k, v in (
                    ("wait95", waits), ("ttft95", ttft), ("jct95", jct))},
                jct50_ms=quantiles(jct)["p50"], **times)
