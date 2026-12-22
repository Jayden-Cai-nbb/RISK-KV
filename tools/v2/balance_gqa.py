"""Token-major decode. A CTA shares one K/V stream across the GQA query group."""
import torch
import triton
import triton.language as tl


@triton.jit
def _encode(X, Y, S, D: tl.constexpr, stride: tl.constexpr):
    i = tl.program_id(0)
    d = tl.arange(0, D)
    x = tl.load(X + i * D + d).to(tl.float32)
    scale = tl.maximum(tl.max(tl.abs(x), 0) / 127., 1.e-12)
    tl.store(Y + i * stride * D + d, tl.extra.cuda.libdevice.rint(tl.div_rn(x, scale)).to(tl.int8))
    tl.store(S + i * stride, scale)


@triton.jit
def _gqa(Q, K, V, KS, VS, Partial, LogSum, length, pitch,
         D: tl.constexpr, G: tl.constexpr, N: tl.constexpr, K8: tl.constexpr, V8: tl.constexpr,
         PART: tl.constexpr, TILE: tl.constexpr):
    bh, part = tl.program_id(0), tl.program_id(1)
    h, d = tl.arange(0, 16), tl.arange(0, D)
    q = tl.load(Q + (bh * G + h[:, None]) * D + d[None, :], mask=h[:, None] < G, other=0.)
    acc = tl.full((16, D), 0., tl.float32)
    peak = tl.full((16,), -float("inf"), tl.float32)
    denom = tl.full((16,), 0., tl.float32)
    for j in range(0, PART, TILE):
        t = part * PART + j + tl.arange(0, TILE)
        offset = (bh * pitch + t[:, None]) * D + d[None, :]
        k = tl.load(K + offset, mask=t[:, None] < length, other=0.)
        v = tl.load(V + offset, mask=t[:, None] < length, other=0.)
        score = tl.dot(q, tl.trans(k.to(q.dtype))) * (1.44269504089 / tl.sqrt(float(D)))
        if K8:
            score *= tl.load(KS + bh * pitch + t, mask=t < length, other=0.)[None, :]
        score = tl.where(t[None, :] < length, score, -float("inf"))
        new_peak = tl.maximum(peak, tl.max(score, 1))
        old = tl.exp2(peak - new_peak)
        prob = tl.exp2(score - new_peak[:, None])
        denom = denom * old + tl.sum(prob, 1)
        if V8:
            prob *= tl.load(VS + bh * pitch + t, mask=t < length, other=0.)[None, :]
        acc = tl.dot(prob.to(q.dtype), v.to(q.dtype), acc * old[:, None])
        peak = new_peak
    index = (part * N + bh) * G + h
    tl.store(Partial + index[:, None] * D + d[None, :], acc / denom[:, None], mask=h[:, None] < G)
    tl.store(LogSum + index, peak + tl.log2(denom), mask=h < G)


@triton.jit
def _join(Partial, LogSum, Result, count, total: tl.constexpr, D: tl.constexpr, W: tl.constexpr):
    h = tl.program_id(0)
    p, d = tl.arange(0, W), tl.arange(0, D)
    idx = p * total + h
    a = tl.load(LogSum + idx, mask=p < count, other=-float("inf"))
    prob = tl.exp2(a - tl.max(a, 0))
    v = tl.load(Partial + idx[:, None] * D + d[None, :], mask=p[:, None] < count, other=0.)
    tl.store(Result + h * D + d, tl.sum(prob[:, None] * v, 0) / tl.sum(prob, 0))


def encode(x, y, s, pos):
    b, h, pitch, d = y.shape
    _encode[(b * h,)](x.contiguous(), y[:, :, pos], s[:, :, pos], d, pitch, num_warps=1)


def grouped(q, k, v, sk, sv, length):
    b, h, pitch, d = k.shape
    g = q.size(1) // h
    n = b * h
    size = 128 if length <= 2048 else 256
    parts = triton.cdiv(length, size)
    acc = torch.empty((parts, n * g, d), dtype=torch.float32, device=q.device)
    lse = torch.empty((parts, n * g), dtype=torch.float32, device=q.device)
    out = torch.empty(q.shape, device=q.device, dtype=q.dtype)
    _gqa[(n, parts)](q.contiguous(), k, v, sk, sv, acc, lse, length, pitch, d, g, n,
                     sk is not None, sv is not None, size, 64, num_warps=2, num_stages=2)
    _join[(n * g,)](acc, lse, out, parts, n * g, d, triton.next_power_of_2(parts))
    return out
