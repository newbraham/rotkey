"""Calibrate a local timing profile for the circuits in measure_queries."""

import argparse
import json
import os
import subprocess
import sys
from importlib.metadata import version
from statistics import median
from time import perf_counter_ns

from examples.measure_queries import SLOTS, THREADS, check_output, evaluate, prefix_plan
from rotkey import estimate_ckks, plan
from rotkey.joint import Stage, optimize_joint


def duration(call, repeats=1):
    start = perf_counter_ns()
    for _ in range(repeats):
        result = call()
    return (perf_counter_ns() - start) / (1e6 * repeats), result


def isolated_stage(cc, value, plain):
    rotation, _ = duration(lambda: cc.EvalRotate(value, 1), 32)
    product, term = duration(lambda: cc.EvalMult(value, plain), 24)
    addition, _ = duration(lambda: cc.EvalAdd(term, term), 24)
    return term, dict(rotation_ms=rotation, mask_product_ms=product, addition_ms=addition)


def interleaved_stage(cc, value, plain, shifts):
    total = None
    rotation = product = addition = 0
    for key in shifts:
        start = perf_counter_ns()
        value = cc.EvalRotate(value, key)
        rotated = perf_counter_ns()
        term = cc.EvalMult(value, plain)
        multiplied = perf_counter_ns()
        if total is None:
            total = term
        else:
            total = cc.EvalAdd(total, term)
            addition += perf_counter_ns() - multiplied
        rotation += rotated - start
        product += multiplied - rotated
    count = len(shifts)
    rates = dict(rotation_ms=rotation / count / 1e6, mask_product_ms=product / count / 1e6,
                 addition_ms=addition / (count - 1) / 1e6)
    return total, rates


class TimedContext:
    def __init__(self, cc, stages):
        self.cc = cc
        self.times = [dict(rotation_ms=[], mask_product_ms=[], addition_ms=[]) for _ in stages]

    def __getattr__(self, name):
        return getattr(self.cc, name)

    def Encrypt(self, public_key, plain):
        self.index = 0
        return self.cc.Encrypt(public_key, plain)

    def record(self, name, operation, left, right):
        start = perf_counter_ns()
        result = operation(left, right)
        self.times[self.index][name].append(perf_counter_ns() - start)
        return result

    def EvalRotate(self, value, key):
        return self.record("rotation_ms", self.cc.EvalRotate, value, key)

    def EvalMult(self, value, other):
        if value is other:
            self.index += 1
            return self.cc.EvalMult(value, other)
        return self.record("mask_product_ms", self.cc.EvalMult, value, other)

    def EvalAdd(self, left, right):
        return self.record("addition_ms", self.cc.EvalAdd, left, right)

    def rates(self, elapsed, queries):
        stages = []
        for times in self.times:
            rates = {}
            for name, durations in times.items():
                total = sum(durations)
                elapsed -= total
                rates[name] = total / len(durations) / 1e6
            stages.append(rates)
        return elapsed / queries / 1e6, stages


def circuit_queries(cc, pair, layout, keys, depth):
    import numpy as np

    size = len(layout)
    stages = []
    tables = []
    for width in (8, 4)[:depth - 1]:
        steps = tuple((k + parent, parent, k) for k in keys for parent in range(min(k, width)))
        offsets = (0,) + tuple(dst for dst, _, _ in steps if dst >= width)
        stages.append(Stage(offsets, steps))
        masks = {}
        for k in offsets:
            mask = np.zeros(SLOTS)
            mask[:size - k] = 1 / len(offsets)
            masks[k] = cc.MakeCKKSPackedPlaintext(mask.tolist())
        tables.append(masks)

    rng = np.random.default_rng(0)
    timed = TimedContext(cc, stages)
    elapsed = 0
    queries = 3
    for _ in range(queries):
        x = rng.uniform(-1, 1, size)
        expected = x
        for index, stage in enumerate(stages):
            if index:
                expected = expected**2
            padded = np.pad(expected, (0, max(stage.offsets)))
            expected = sum(padded[k:k + size] for k in stage.offsets) / len(stage.offsets)

        before = perf_counter_ns()
        data = np.zeros(SLOTS)
        data[layout] = x.ravel()
        values, _ = evaluate(timed, pair, stages, tables, data)
        decoded = np.asarray(values)
        logical = decoded[layout].reshape(x.shape)
        elapsed += perf_counter_ns() - before
        check_output(decoded, logical, layout, expected)
    return timed.rates(elapsed, queries)


def micro_query(cc, pair, layout, plain, shifts, depth, mode):
    import numpy as np

    size = len(layout)
    x = np.linspace(0.1, 0.9, size)

    def encrypt():
        packed = np.zeros(SLOTS)
        packed[layout] = x
        return cc.Encrypt(pair.publicKey, cc.MakeCKKSPackedPlaintext(packed.tolist()))

    query, value = duration(encrypt, 5)
    expected = np.pad(x, (0, SLOTS - size))
    stages = []
    for index in range(depth - 1):
        if index:
            square, value = duration(lambda: cc.EvalMult(value, value), 5)
            query += square
            expected = expected**2
        if mode == "isolated":
            value, rates = isolated_stage(cc, value, plain)
        else:
            value, rates = interleaved_stage(cc, value, plain, shifts)
            expected = sum(np.roll(expected, -k) for k in np.cumsum(shifts)) / len(shifts)
        stages.append(rates)

    def read():
        output = cc.Decrypt(pair.secretKey, value)
        output.SetLength(SLOTS)
        decoded = np.asarray(output.GetRealPackedValue())
        return decoded, decoded[layout]

    decrypt, (decoded, result) = duration(read, 5)
    np.testing.assert_allclose(decoded, expected, atol=1e-5, rtol=0)
    np.testing.assert_allclose(result, expected[:size], atol=1e-5, rtol=0)
    return query + decrypt, stages


def sample(depth, mode):
    import numpy as np
    import openfhe as fhe

    def context():
        params = fhe.CCParamsCKKSRNS()
        params.SetBatchSize(SLOTS)
        params.SetMultiplicativeDepth(depth)
        params.SetScalingModSize(50)
        params.SetRingDim(16384)
        cc = fhe.GenCryptoContext(params)
        for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
            cc.Enable(feature)
        pair = cc.KeyGen()
        if depth == 3:
            cc.EvalMultKeyGen(pair.secretKey)
        return cc, pair

    if estimate_ckks(plan(SLOTS, [1]), threads=THREADS).threads != THREADS:
        raise RuntimeError("OMP_THREAD_LIMIT must allow four threads")
    setup, (cc, pair) = duration(context)
    keys = [1, 2, 4, 8, 16, 32]
    batch, _ = duration(lambda: cc.EvalRotateKeyGen(pair.secretKey, keys))
    size = 3584
    layout = np.arange(size)
    shifts = keys * 4
    mask = [1.0 if mode == "isolated" else 1 / len(shifts)] * SLOTS
    encoding, plain = duration(lambda: cc.MakeCKKSPackedPlaintext(mask), 20)

    if mode == "circuit":
        query, stages = circuit_queries(cc, pair, layout, keys, depth)
    else:
        query, stages = micro_query(cc, pair, layout, plain, shifts, depth, mode)
    mapping = tuple(range(size))
    edges = [(i, (i + k) % size) for k in range(12) for i in range(size)]
    weights = [1 / 12] * len(edges)

    def masks():
        table = {}
        for (dst, src), weight in zip(edges, weights, strict=True):
            pos = mapping[dst]
            offset = (mapping[src] - pos) % SLOTS
            if offset not in table:
                table[offset] = [0.0] * SLOTS
            table[offset][pos] += float(weight)
        return table

    construction, _ = duration(masks, 3)
    return dict(setup_base_ms=setup, key_ms=batch / len(keys), mask_ms=encoding,
                mask_edge_ms=construction / len(edges), query_base_ms=query,
                stages=stages)


def planning(depth):
    settings = dict(ring_dimension=16384, depth=depth, scale_bits=50, threads=THREADS)
    budget = estimate_ckks(plan(SLOTS, range(1, 7)), **settings).rss_bytes + 2**20
    points = []
    shape = (31, 123)
    size = shape[0] * shape[1]
    compact = tuple(range(size))
    for width in (9, 15, 25, 39):
        support = [[(i, i - k) for k in range(width) for i in range(k, size)]]
        if depth == 3:
            support.append([(i, i - k) for k in range(4) for i in range(k, size)])
        n = sum(map(len, support))

        def joint(layouts=None):
            return optimize_joint(SLOTS, shape, support, layouts=layouts, memory_budget=budget,
                                  **settings)

        prefix, _ = duration(lambda: prefix_plan(shape, support, memory_budget=budget, **settings))
        one, _ = duration(lambda: joint([compact]))
        four, _ = duration(joint)
        points.append((n, prefix, one, four))

    def fit(data):
        slopes = [(b - a) / (j - i) for i, a in data for j, b in data if j > i]
        slope = max(0.0, median(slopes))
        return max(0.0, median(t - slope * n for n, t in data)), slope

    base, edge = fit([(n, p) for n, p, _, _ in points])
    fixed, unit = fit([(n, t) for n, _, t, _ in points])
    overhead, layout_edge = fit([(n, (four - one) / 3) for n, _, one, four in points])
    return dict(prefix=dict(fixed_ms=base, edge_ms=edge, layout_ms=0, layout_edge_ms=0),
                joint=dict(fixed_ms=max(0.0, fixed - overhead), edge_ms=max(0.0, unit - layout_edge),
                           layout_ms=overhead, layout_edge_ms=layout_edge))


def combine(rows):
    first = rows[0]
    if isinstance(first, dict):
        return {key: combine([row[key] for row in rows]) for key in first}
    if isinstance(first, list):
        return [combine(column) for column in zip(*rows, strict=True)]
    return median(rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--depth", required=True, type=int, choices=(2, 3))
    parser.add_argument("--samples", type=int, default=7)
    parser.add_argument("--machine", required=True, help="machine label for this profile")
    parser.add_argument("--mode", choices=("isolated", "interleaved", "circuit"), default="isolated")
    parser.add_argument("--sample", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not args.machine.strip():
        parser.error("--machine must be nonempty")
    if args.samples < 1:
        parser.error("--samples must be positive")
    os.environ.update(OMP_NUM_THREADS=str(THREADS), OMP_DYNAMIC="FALSE", OPENBLAS_NUM_THREADS="1")
    if args.sample:
        print(json.dumps({**sample(args.depth, args.mode), **planning(args.depth)}, allow_nan=False))
        return
    command = [sys.executable, "-m", "examples.calibrate_time", "--depth", str(args.depth),
               f"--machine={args.machine}", "--mode", args.mode, "--sample"]
    rows = [json.loads(subprocess.check_output(command, text=True)) for _ in range(args.samples)]
    environment = (f"{args.machine} / Python {sys.version.split()[0]} / "
                   f"OpenFHE {version('openfhe')} / {args.mode}")
    print(json.dumps(dict(environment=environment, slots=SLOTS, depth=args.depth, scale_bits=50,
                          threads=THREADS, ring_dimension=16384, **combine(rows)),
                     indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
