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

APP, BUDGET, METHOD, BLOCK = sys.argv[1:]
VERSION = {"joint": "v03", "cost": "v04"}.get(METHOD, "v05")
sys.path.insert(0, str(Path(VERSION).resolve()))
import rotkey
from rotkey.joint import JointPlan, Stage, optimize_joint

if METHOD == "cost":
    from rotkey.cost import optimize_cost
    from rotkey.timing import TimeProfile
elif METHOD == "adaptive":
    from rotkey.adaptive import optimize_adaptive
elif METHOD == "fast":
    from rotkey.fast import optimize_fast
elif METHOD == "hoisted":
    from rotkey.hoist import optimize_hoisted

assert Path(rotkey.__file__).resolve().parent == Path(VERSION, "rotkey").resolve()
N, DEPTH, LIMITS = WORKLOAD_LIMITS[APP]
CAP = LIMITS[BUDGET] * 2**20
SETTINGS = dict(depth=DEPTH, threads=4, scale_bits=50, ring_dimension=2*N)


def direct(shape, edges):
    rows, cols = shape
    layout = tuple(range(rows*cols)) if APP == "field" else tuple(
        c*rows + r for r in range(rows) for c in range(cols))
    def signed(k):
        return k if k <= N//2 else k-N

    groups = [tuple(sorted({(layout[s]-layout[d]) % N for d,s in stage})) for stage in edges]
    keys = tuple(sorted({signed(k) for group in groups for k in group if k}))
    estimate = rotkey.estimate_ckks(rotkey.plan(N, keys), **SETTINGS)
    trees = tuple(Stage(g, tuple((k, 0, signed(k)) for k in g if k)) for g in groups)
    return JointPlan(N, layout, keys, estimate, sum(len(t.steps) for t in trees), trees)


def choose(shape, edges, log):
    args = N, shape, edges
    kwargs = dict(**SETTINGS, memory_budget=CAP)
    if METHOD == "direct":
        return direct(shape, edges)
    if METHOD == "joint":
        return optimize_joint(*args, **kwargs)
    if METHOD == "cost":
        data = json.loads(Path(APP+".json").read_text())
        profile = TimeProfile.from_dict(data["profile"])
        result = optimize_cost(*args, profile=profile, queries=8, memory_budget=CAP)
        log["profile_ns"] = data["elapsed_ns"]
        return result.selected.plan
    if METHOD == "fast":
        return optimize_fast(*args, queries=8, **kwargs)
    if METHOD == "adaptive":
        result = optimize_adaptive(*args, queries=8, factor=2, **kwargs)
        log["reason"] = result.reason
        return result.selected
    if METHOD == "hoisted":
        return optimize_hoisted(*args, queries=8, **kwargs).plan
    raise ValueError(METHOD)


def evaluate(p, terms, inputs, ref, physical, log):
    start = clock()
    params = fhe.CCParamsCKKSRNS()
    params.SetSecurityLevel(fhe.HEStd_128_classic)
    params.SetKeySwitchTechnique(fhe.HYBRID)
    params.SetScalingTechnique(fhe.FLEXIBLEAUTOEXT)
    params.SetScalingModSize(50)
    params.SetFirstModSize(60)
    params.SetBatchSize(N)
    params.SetMultiplicativeDepth(DEPTH)
    params.SetRingDim(2*N)
    cc = fhe.GenCryptoContext(params)
    for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
        cc.Enable(feature)
    kp = cc.KeyGen()
    if len(terms) > 1:
        cc.EvalMultKeyGen(kp.secretKey)
    context = clock()
    cc.EvalRotateKeyGen(kp.secretKey, list(p.keys))
    keygen = clock()
    layout = np.asarray(p.layout)
    tables = []
    for pairs, coeff in terms:
        dst, src = np.asarray(pairs).T
        shifts, inverse = np.unique((layout[src]-layout[dst]) % N, return_inverse=True)
        masks = np.zeros((len(shifts), N))
        np.add.at(masks, (inverse, layout[dst]), coeff)
        tables.append({int(k): cc.MakeCKKSPackedPlaintext(v.tolist())
                       for k, v in zip(shifts, masks, strict=True)})
    ready = clock()
    log.update(context_ns=context-start, keygen_ns=keygen-context, masks_ns=ready-keygen)
    assert cc.GetRingDimension() == 2*N == p.estimate.ring_dimension
    assert cc.GetBatchSize() == N and cc.GetMultiplicativeDepth() == DEPTH
    assert cc.GetScalingTechnique() == fhe.FLEXIBLEAUTOEXT and cc.GetKeySwitchTechnique() == fhe.HYBRID
    tag = kp.secretKey.GetKeyTag()
    assert set(cc.GetExistingEvalAutomorphismKeyIndices(tag)) == {cc.FindAutomorphismIndex(k) for k in p.keys}
    assert set(p.keys) == {k for s in p.stages for _,_,k in s.steps}
    assert all(set(t) == set(s.offsets) for t,s in zip(tables, p.stages, strict=True))
    rows = []
    answers = []
    for i, data in enumerate(inputs):
        tick = clock()
        buf = np.zeros(N)
        buf[layout] = data
        ct = cc.Encrypt(kp.publicKey, cc.MakeCKKSPackedPlaintext(buf.tolist()))
        encrypted = clock()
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
            return cc.EvalFastRotation(value, shift % N, cc.GetCyclotomicOrder(), digits)

        for j, (stage, table) in enumerate(zip(p.stages, tables, strict=True)):
            if j:
                ct = cc.EvalSquare(ct)
            acc = None
            options = dict(precompute=precompute, fast_rotate=reuse) if METHOD in ("direct","hoisted") else {}
            for shift, value in stage.rotations(ct, rotate, **options):
                product = cc.EvalMult(value, table[shift])
                acc = product if acc is None else cc.EvalAdd(acc, product)
            ct = acc
        evaluated = clock()
        plain = cc.Decrypt(kp.secretKey, ct)
        plain.SetLength(N)
        values = np.asarray(plain.GetRealPackedValue())
        answers.append(values[layout])
        end = clock()
        truth = np.zeros(N)
        truth[layout] = ref[i]
        error = float(np.max(np.abs(values-truth)))
        assert values.size == N and error < 1e-5 and ordinary+shared == p.operations
        rows.append(dict(enc_ns=encrypted-tick, eval_ns=evaluated-encrypted, dec_ns=end-evaluated,
                         ordinary=ordinary, shared=shared, branches=branches, error=error))
    post = clock()
    if APP == "field":
        found = peaks(np.stack(answers))
        log["post_ns"] = clock()-post
        assert np.array_equal(found, peaks(ref))
        log["peaks"] = int(found.sum())
    else:
        y, mean, scale = physical
        output = np.stack(answers).reshape(-1, 16)[:len(y), :2]*scale+mean
        log["post_ns"] = clock()-post
        log["mae"] = np.abs(output-y).mean(axis=0).tolist()
    log["queries"] = rows
    log["peak_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    log["key_bytes"] = len(fhe.SerializeEvalAutomorphismKeyString(fhe.BINARY, tag))
    assert log["key_bytes"] > 0


def run():
    if not __debug__ or len(os.sched_getaffinity(0)) != 4:
        raise RuntimeError("use four CPUs and enable assertions")
    shape, terms, inputs, ref, physical = workload(APP)
    support = [pairs for pairs, _ in terms]
    log = dict(app=APP, budget=BUDGET, planner=METHOD, block=int(BLOCK), cap=CAP,
               slots=N, depth=DEPTH, load=os.getloadavg()[0], reason="", profile_ns=0,
               input_hash=hashlib.sha256(inputs.tobytes()).hexdigest(),
               ref_hash=hashlib.sha256(ref.tobytes()).hexdigest())
    before = clock()
    p = choose(shape, support, log)
    log.update(plan_ns=clock()-before, keys=len(p.keys), rss_estimate=p.estimate.rss_bytes,
               rotations=p.operations, plan_hash=hashlib.sha256(repr((p.layout, p.stages, p.keys)).encode()).hexdigest())
    assert p.estimate.threads == 4 and p.slots == N
    if p.estimate.rss_bytes > CAP:
        assert METHOD == "direct"
        log["reason"] = "over_budget"
    else:
        evaluate(p, terms, inputs, ref, physical, log)
    return log


if __name__ == "__main__":
    print(json.dumps(run(), allow_nan=False))
