"""Contiguous per-sequence KV storage in the pinned openTPU Qwen3 ISA engine."""
import hashlib
import os
import sys

from common import PROFILE, ROOT, read

sys.path.insert(0, str(ROOT / "vendor/openTPU"))


def load_engine_inputs(model):
    os.environ.update(OTPU_IMG_CACHE="0", OTPU_PROG_CACHE="0", OPENBLAS_NUM_THREADS="2", OMP_NUM_THREADS="2")
    import torch
    from opentpu.llm.qwen3 import Spec, load_weights
    torch.set_num_threads(2)
    return Spec.from_hf(model), load_weights(model)


def make_engine(spec, weights, capacity, slots):
    from opentpu.isasim import Config
    from opentpu.llm.qwen3 import Engine
    return Engine(spec, weights, cap=capacity, cfg=Config(**read(PROFILE)["architecture"]),
                  batch=slots, rows=4, backend="isa", resident=True, embed_host=False,
                  wformat="int8", head_format="int8", pipeline=False, prog_cache=False, tile_runs=False)


def kv_planes(engine, slot):
    from opentpu.compiler import Affine, k_scale_bytes
    spec = engine.spec
    widths = dict(k=spec.head_dim, ks=k_scale_bytes(spec.head_dim, engine.cfg.D), vt=spec.head_dim, vs=4)
    desc = engine.image.descriptors(0)
    for layer in range(spec.layers):
        heads = desc.layer(layer).kvs[slot].heads
        for head in range(spec.n_kv):
            for field, width in widths.items():
                yield Affine.of(heads[head][field]).static(), engine.cap * width


def kv_hash(engine, slot):
    digest = hashlib.sha256()
    for address, length in kv_planes(engine, slot):
        digest.update(engine.backend.read(0, address, length))
    return digest.hexdigest()


def clear_slot(engine, slot):
    """Synchronous ISA writes retire on return. Reset the cursor only after all planes clear."""
    import numpy as np
    for address, length in kv_planes(engine, slot):
        engine.backend.write(0, address, np.zeros(length, dtype=np.uint8))
    engine.reset(seq=slot)
