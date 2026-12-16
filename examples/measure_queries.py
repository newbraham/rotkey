"""Measure one CKKS plan and successive encrypted queries in a fresh process."""

import argparse
import hashlib
import json
import os
from importlib.metadata import PackageNotFoundError, version
from time import perf_counter_ns

from rotkey import estimate_ckks, optimize, plan
from rotkey.joint import JointPlan, Stage, optimize_joint


SLOTS = 4096
THREADS = 4
CASES = {
    "ring": ((32, 119), 6, 2),
    "fir": ((16, 241), 7, 3),
}


def workload(case, shape, seed):
    """Return weighted stages and a source of fresh inputs with independent references."""
    import numpy as np

    rows, cols = shape
    if seed < 0:
        seed = np.random.SeedSequence(-seed, spawn_key=(1,))
    rng = np.random.default_rng(seed)
    if case == "ring":
        distance = np.minimum(np.arange(rows), rows - np.arange(rows))
        spread = np.exp(-distance**2 / (2 * 1.75**2))
        response = np.fft.fft(spread / spread.sum())
        inverse = response.conj() / (abs(response)**2 + 0.018)
        impulse = np.fft.ifft(inverse).real
        edges = [(d, (d + i * cols) % (rows * cols))
                 for i in range(rows) for d in range(rows * cols)]
        weights = np.repeat([impulse[-i] for i in range(rows)], rows * cols)

        def sample():
            truth = rng.uniform(0, 1, shape)
            blurred = np.fft.ifft(response[:, None] * np.fft.fft(truth, axis=0), axis=0).real
            x = blurred + rng.normal(0, 0.03, shape)
            return x, np.fft.ifft(inverse[:, None] * np.fft.fft(x, axis=0), axis=0).real

        return [(edges, weights)], sample

    lowpass = np.sinc(0.117 * (np.arange(49) - 24)) * np.hamming(49)
    lowpass /= lowpass.sum()
    average = np.ones(11) / 11
    stages = []
    for kernel in (lowpass, average):
        edges = [(d, d - lag) for lag in range(len(kernel))
                 for d in range(rows * cols) if d % cols >= lag]
        stages.append((edges, [kernel[d - s] for d, s in edges]))

    def sample():
        signal = np.sin(rng.uniform(0.04, 0.42, (rows, 1)) * np.arange(cols))
        x = signal + rng.normal(0, 0.22, shape)
        y = [np.convolve(np.convolve(row, lowpass)[:cols]**2, average)[:cols] for row in x]
        return x, np.asarray(y)

    return stages, sample


def prefix_plan(shape, support, *, work=None, **settings):
    """Optimize compact rows, then share intermediate rotations within each stage."""
    groups = [tuple(sorted({(s - d) % SLOTS for d, s in edges})) for edges in support]
    offsets = [offset for group in groups for offset in group]
    result = optimize(SLOTS, offsets, work=work, **settings)
    base = result.plan
    if base is None:
        raise RuntimeError("Budget does not fit the prefix plan")
    paths = dict(zip(base.offsets, base.paths, strict=True))
    stages = []
    for group in groups:
        seen = {0}
        steps = []
        for offset in group:
            parent = 0
            for key in paths[offset]:
                child = (parent + key) % SLOTS
                if child not in seen:
                    steps.append((child, parent, key))
                    seen.add(child)
                parent = child
        stages.append(Stage(group, tuple(steps)))
    layout = tuple(range(shape[0] * shape[1]))
    operations = sum(len(stage.steps) for stage in stages)
    return JointPlan(SLOTS, layout, base.keys, result.estimate, operations, tuple(stages))


def setup(fhe, selected, terms):
    config = selected.estimate
    params = fhe.CCParamsCKKSRNS()
    params.SetBatchSize(SLOTS)
    params.SetMultiplicativeDepth(config.depth)
    params.SetScalingModSize(config.scale_bits)
    params.SetRingDim(config.ring_dimension)
    cc = fhe.GenCryptoContext(params)
    for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
        cc.Enable(feature)
    pair = cc.KeyGen()
    if len(terms) > 1:
        cc.EvalMultKeyGen(pair.secretKey)
    cc.EvalRotateKeyGen(pair.secretKey, list(selected.keys))

    tables = []
    for edges, weights in terms:
        masks = {}
        for (d, s), weight in zip(edges, weights, strict=True):
            dst = selected.layout[d]
            offset = (selected.layout[s] - dst) % SLOTS
            if offset not in masks:
                masks[offset] = [0.0] * SLOTS
            masks[offset][dst] += float(weight)
        tables.append({k: cc.MakeCKKSPackedPlaintext(v) for k, v in masks.items()})
    return cc, pair, tables


def evaluate(cc, pair, stages, tables, data):
    rotations = 0

    def rotate(value, key):
        nonlocal rotations
        rotations += 1
        return cc.EvalRotate(value, key)

    value = cc.Encrypt(pair.publicKey, cc.MakeCKKSPackedPlaintext(data.tolist()))
    for index, (stage, table) in enumerate(zip(stages, tables, strict=True)):
        if index:
            value = cc.EvalMult(value, value)
        total = None
        for offset, rotated in stage.rotations(value, rotate):
            term = cc.EvalMult(rotated, table[offset])
            total = term if total is None else cc.EvalAdd(total, term)
        value = total
    plaintext = cc.Decrypt(pair.secretKey, value)
    plaintext.SetLength(SLOTS)
    return plaintext.GetRealPackedValue(), rotations


def check_output(decoded, logical, layout, expected):
    import numpy as np

    if decoded.shape != (SLOTS,):
        raise RuntimeError("Unexpected slot count")
    clear = np.zeros(SLOTS)
    clear[layout] = expected.ravel()
    error = float(np.max(np.abs(decoded - clear)))
    if not error < 1e-5 or not np.allclose(logical, expected, rtol=0, atol=1e-5):
        raise RuntimeError(f"Incorrect CKKS output, maximum error {error}")
    return error


def measure(case, strategy, queries, seed):
    import numpy as np
    import openfhe as fhe

    shape, cap, depth = CASES[case]
    terms, sample = workload(case, shape, seed)
    support = [edges for edges, _ in terms]
    settings = dict(ring_dimension=16384, depth=depth, scale_bits=50, threads=THREADS)
    limit = estimate_ckks(plan(SLOTS, range(1, cap + 1)), **settings)
    if limit.threads != THREADS:
        raise RuntimeError("OMP_THREAD_LIMIT must allow four threads")
    budget = limit.rss_bytes + 2**20
    if budget >= estimate_ckks(plan(SLOTS, range(1, cap + 2)), **settings).rss_bytes:
        raise RuntimeError("Budget admits more keys than the case specifies")

    start = perf_counter_ns()
    if strategy == "joint":
        selected = optimize_joint(SLOTS, shape, support, memory_budget=budget, **settings)
    else:
        selected = prefix_plan(shape, support, memory_budget=budget, **settings)
    planned = perf_counter_ns()
    layout = np.asarray(selected.layout)
    cc, pair, tables = setup(fhe, selected, terms)
    ready = perf_counter_ns()

    if selected.estimate.rss_bytes > budget or len(selected.keys) > cap:
        raise RuntimeError("Plan exceeds the key budget")
    if cc.GetRingDimension() != settings["ring_dimension"] or cc.GetBatchSize() != SLOTS:
        raise RuntimeError("Unexpected OpenFHE context dimensions")
    tag = pair.secretKey.GetKeyTag()
    expected_keys = {cc.FindAutomorphismIndex(k) for k in selected.keys}
    if set(cc.GetExistingEvalAutomorphismKeyIndices(tag)) != expected_keys:
        raise RuntimeError("Unexpected OpenFHE rotation keys")
    for stage, table in zip(selected.stages, tables, strict=True):
        if table.keys() != set(stage.offsets):
            raise RuntimeError("The plan and plaintext masks require different rotations")

    cumulative = ready - start
    samples = []
    for _ in range(queries):
        x, expected = sample()
        if not (np.isfinite(x).all() and np.isfinite(expected).all()):
            raise RuntimeError("Nonfinite input or reference")
        before = perf_counter_ns()
        data = np.zeros(SLOTS)
        data[layout] = x.ravel()
        values, calls = evaluate(cc, pair, selected.stages, tables, data)
        decoded = np.asarray(values)
        logical = decoded[layout].reshape(shape)
        elapsed = perf_counter_ns() - before
        cumulative += elapsed

        if calls != selected.operations:
            raise RuntimeError("Unexpected rotation count")
        error = check_output(decoded, logical, layout, expected)
        samples.append(dict(query_ms=elapsed / 1e6, cumulative_ms=cumulative / 1e6,
                            max_error=error, input_sha256=hashlib.sha256(x.tobytes()).hexdigest()))

    try:
        openfhe_version = version("openfhe")
    except PackageNotFoundError:
        openfhe_version = None
    return dict(case=case, strategy=strategy, seed=seed, queries=queries, slots=SLOTS,
                openfhe=openfhe_version, numpy=np.__version__, **settings,
                budget_bytes=budget, estimated_key_bytes=selected.estimate.rss_bytes,
                keys=list(selected.keys), rotations=selected.operations,
                planning_ms=(planned - start) / 1e6, setup_ms=(ready - planned) / 1e6,
                samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, required=True)
    parser.add_argument("--strategy", choices=("prefix", "joint"), required=True)
    parser.add_argument("--queries", type=int, required=True)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    if args.queries < 1:
        parser.error("--queries must be positive")
    os.environ.update(OMP_NUM_THREADS=str(THREADS), OMP_DYNAMIC="FALSE", OPENBLAS_NUM_THREADS="1")
    try:
        result = measure(**vars(args))
    except ImportError as error:
        parser.error(f"Install NumPy and OpenFHE Python bindings. {error}")
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
