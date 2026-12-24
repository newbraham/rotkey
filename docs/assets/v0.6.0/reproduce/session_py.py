import hashlib
import json
import os
from pathlib import Path
import resource
import sys
from time import perf_counter_ns as clock

import numpy as np
import openfhe as fhe

from apps import WORKLOAD_LIMITS, peaks, workload
from rotkey.joint import Stage


def load_plan_v1(path, slots, items, terms):
    t0 = clock()
    raw = Path(path).read_text(encoding="utf-8")
    doc = json.loads(raw)
    assert doc["format"] == "rotkey.plan" and doc["version"] == 1
    assert doc["slots"] == slots and len(doc["layout"]) == items
    layout = np.asarray(doc["layout"], dtype=np.int64)
    keys = tuple(doc["keys"])
    hoisting = bool(doc["hoisting"])
    stages = []
    for st, (pairs, _) in zip(doc["stages"], terms, strict=True):
        offsets = tuple(st["offsets"])
        steps = tuple(tuple(step) for step in st["steps"])
        dst, src = np.asarray(pairs).T
        expected = set(((layout[src] - layout[dst]) % slots).tolist())
        assert set(offsets) == expected
        stages.append(Stage(offsets, steps))
    read_ns = clock() - t0
    plan_hash = hashlib.sha256(raw.strip().encode("utf-8")).hexdigest()
    return layout, keys, hoisting, tuple(stages), read_ns, plan_hash


def run():
    if not __debug__ or len(os.sched_getaffinity(0)) != 4:
        raise RuntimeError("use four CPUs and enable assertions")
    app, budget, mode, block_str, plan_path = sys.argv[1:]
    slots, depth, limits = WORKLOAD_LIMITS[app]
    cap = limits[budget] * 2**20
    shape, terms, inputs, ref, physical = workload(app)
    items = shape[0] * shape[1]

    layout, keys, hoisting, stages, read_ns, plan_hash = load_plan_v1(plan_path, slots, items, terms)
    rotations_total = sum(len(st.steps) for st in stages)

    t_ctx0 = clock()
    params = fhe.CCParamsCKKSRNS()
    params.SetSecurityLevel(fhe.HEStd_128_classic)
    params.SetKeySwitchTechnique(fhe.HYBRID)
    params.SetScalingTechnique(fhe.FLEXIBLEAUTOEXT)
    params.SetScalingModSize(50)
    params.SetFirstModSize(60)
    params.SetBatchSize(slots)
    params.SetMultiplicativeDepth(depth)
    params.SetRingDim(2 * slots)
    cc = fhe.GenCryptoContext(params)
    for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
        cc.Enable(feature)
    kp = cc.KeyGen()
    if len(terms) > 1:
        cc.EvalMultKeyGen(kp.secretKey)
    t_ctx1 = clock()

    if keys:
        cc.EvalRotateKeyGen(kp.secretKey, list(keys))
    t_kg1 = clock()

    tables = []
    for pairs, coeff in terms:
        dst, src = np.asarray(pairs).T
        shifts, inverse = np.unique((layout[src] - layout[dst]) % slots, return_inverse=True)
        masks = np.zeros((len(shifts), slots), dtype=np.float64)
        np.add.at(masks, (inverse, layout[dst]), coeff)
        tables.append({
            int(k): cc.MakeCKKSPackedPlaintext(v.tolist())
            for k, v in zip(shifts, masks, strict=True)
        })
    t_masks1 = clock()

    assert cc.GetRingDimension() == 2 * slots and cc.GetBatchSize() == slots
    assert cc.GetMultiplicativeDepth() == depth
    tag = kp.secretKey.GetKeyTag()
    assert set(cc.GetExistingEvalAutomorphismKeyIndices(tag)) == {cc.FindAutomorphismIndex(k) for k in keys}
    assert all(set(t) == set(st.offsets) for t, st in zip(tables, stages, strict=True))

    rows = []
    answers = []
    for i, data in enumerate(inputs):
        t0 = clock()
        buf = np.zeros(slots, dtype=np.float64)
        buf[layout] = data
        ct = cc.Encrypt(kp.publicKey, cc.MakeCKKSPackedPlaintext(buf.tolist()))
        t1 = clock()

        ordinary = shared = branches = 0

        def rotate(value, shift):
            nonlocal ordinary
            ordinary += 1
            return cc.EvalRotate(value, shift)

        def precompute(value):
            nonlocal branches
            branches += 1
            return cc.EvalFastRotationPrecompute(value)

        def reuse(value, shift, digits):
            nonlocal shared
            shared += 1
            return cc.EvalFastRotation(value, shift % slots, cc.GetCyclotomicOrder(), digits)

        options = dict(precompute=precompute, fast_rotate=reuse) if hoisting else {}
        for j, (stage, table) in enumerate(zip(stages, tables, strict=True)):
            if j:
                ct = cc.EvalSquare(ct)
            acc = None
            for shift, value in stage.rotations(ct, rotate, **options):
                product = cc.EvalMult(value, table[shift])
                acc = product if acc is None else cc.EvalAdd(acc, product)
            ct = acc
        t2 = clock()

        plain = cc.Decrypt(kp.secretKey, ct)
        plain.SetLength(slots)
        values = np.asarray(plain.GetRealPackedValue(), dtype=np.float64)
        answers.append(values[layout])
        t3 = clock()

        truth = np.zeros(slots, dtype=np.float64)
        truth[layout] = ref[i]
        error = float(np.max(np.abs(values - truth)))
        assert values.size == slots and error < 1e-5 and ordinary + shared == rotations_total
        rows.append(dict(
            enc_ns=t1 - t0, eval_ns=t2 - t1, dec_ns=t3 - t2,
            ordinary=ordinary, shared=shared, branches=branches, error=error,
        ))

    t_post0 = clock()
    extra = {}
    if app == "moon":
        found = peaks(np.stack(answers))
        post_ns = clock() - t_post0
        assert np.array_equal(found, peaks(ref))
        extra["peaks"] = int(found.sum())
    else:
        y_wh, y_mean, y_std = physical
        pred_log = np.stack(answers).reshape(-1, 32)[:len(y_wh), 0] * y_std + y_mean
        mae_log = float(np.abs(pred_log - np.log1p(y_wh)).mean())
        mae_wh = float(np.abs(np.expm1(np.clip(pred_log, 0.0, 10.0)) - y_wh).mean())
        post_ns = clock() - t_post0
        ref_log = ref.reshape(-1, 32)[:len(y_wh), 0] * y_std + y_mean
        ref_mae_log = float(np.abs(ref_log - np.log1p(y_wh)).mean())
        assert abs(mae_log - ref_mae_log) < 1e-8
        extra["mae_log"] = mae_log
        extra["mae_wh"] = mae_wh

    peak_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    key_bytes = len(fhe.SerializeEvalAutomorphismKeyString(fhe.BINARY, tag)) if keys else 0
    assert key_bytes > 0

    return {
        "app": app,
        "budget": budget,
        "variant": f"rotkey-py-{mode}",
        "engine": "python",
        "plan_mode": mode,
        "block": int(block_str),
        "cap": cap,
        "slots": slots,
        "depth": depth,
        "load": os.getloadavg()[0],
        "keys": len(keys),
        "rotations": rotations_total,
        "hoisting": hoisting,
        "plan_hash": plan_hash,
        "input_hash": hashlib.sha256(np.ascontiguousarray(inputs, dtype="<f8").tobytes()).hexdigest(),
        "ref_hash": hashlib.sha256(np.ascontiguousarray(ref, dtype="<f8").tobytes()).hexdigest(),
        "read_ns": read_ns,
        "context_ns": t_ctx1 - t_ctx0,
        "keygen_ns": t_kg1 - t_ctx1,
        "masks_ns": t_masks1 - t_kg1,
        "post_ns": post_ns,
        "queries": rows,
        "peak_kib": peak_kib,
        "key_bytes": key_bytes,
        **extra,
    }


if __name__ == "__main__":
    print(json.dumps(run(), allow_nan=False))
