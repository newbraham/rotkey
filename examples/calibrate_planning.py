"""Fit optional search costs on synthetic supports, without running OpenFHE."""

import argparse
import json
import subprocess
import sys
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path
from random import Random
from statistics import median
from time import perf_counter_ns

from examples.measure_queries import SLOTS, prefix_plan
from rotkey import estimate_ckks, plan
from rotkey.joint import _layouts, optimize_joint
from rotkey.timing import PlanningTiming, PlanningWork, SearchTiming, TimeProfile


STRATEGIES = ("prefix", "joint")


@dataclass(frozen=True)
class Sample:
    strategy: str
    edges: int
    layouts: int
    work: PlanningWork
    ms: float


def _cases(depth):
    rng = Random(732018)
    shapes = [(32, 113), (23, 157), (29, 111), (40, 97), (15, 251)]
    for i in range(60):
        shape = shapes[i % len(shapes)]
        rows, cols = shape
        cap = rng.randrange(3, 9)
        stages = []
        for stage in range(depth - 1):
            width = rng.choice([4, 7, 10, 14, 19, 26] if not stage else [3, 5, 9])
            step = rng.choice([1, 1, 2, 5])
            mode = (i + stage) % 4
            if mode == 0:
                shifts = [(0, k) for k in range(width)]
            elif mode == 1:
                shifts = [(0, k) for k in rng.sample(range(cols // 2), width)]
            elif mode == 2:
                shifts = [(k, 0) for k in range(min(width, rows))]
            else:
                shifts = rng.sample([(y, x) for y in range(-3, 4) for x in range(-4, 5)], width)
            stages.append((tuple(shifts), step))
        yield shape, cap, tuple(stages)


def _materialize(shape, cap, stages):
    rows, cols = shape
    return tuple(shape), cap, [
        [(r * cols + c, (r + y) * cols + c + x)
         for y, x in shifts for r in range(max(0, -y), min(rows, rows - y))
         for c in range(max(0, -x), min(cols, cols - x), step)]
        for shifts, step in stages
    ]


def supports(depth):
    for case in _cases(depth):
        yield _materialize(*case)


def _settings(profile):
    return dict(ring_dimension=profile.ring_dimension, scale_bits=profile.scale_bits,
                depth=profile.depth, threads=profile.threads)


def measure(profile, repeats):
    yield from _measure(_settings(profile), repeats, supports(profile.depth), STRATEGIES)


def _measure(settings, repeats, cases, strategies):
    for shape, cap, stages in cases:
        limit = estimate_ckks(plan(SLOTS, range(1, cap + 1)), **settings)
        if limit.threads != settings["threads"]:
            raise ValueError("OMP_THREAD_LIMIT is lower than the profile thread count")
        budget = limit.rss_bytes + 2**20
        for strategy in strategies:
            def build(work=None):
                if strategy == "prefix":
                    return prefix_plan(shape, stages, memory_budget=budget, work=work, **settings)
                return optimize_joint(SLOTS, shape, stages, memory_budget=budget, work=work, **settings)

            times = []
            for _ in range(repeats):
                start = perf_counter_ns()
                selected = build()
                times.append((perf_counter_ns() - start) / 1e6)
            work = PlanningWork()
            if build(work) != selected:
                raise RuntimeError("Counting work changed the plan")
            layouts = 1 if strategy == "prefix" else len(set(_layouts(SLOTS, *shape)))
            yield Sample(strategy, sum(map(len, stages)), layouts, work, median(times))


def _worker():
    settings, case, strategy = json.load(sys.stdin)
    sample, = _measure(settings, 1, [_materialize(*case)], [strategy])
    print(json.dumps(asdict(sample)))


def measure_fresh(profile, repeats):
    """Time each first plan in its own interpreter and combine repeats per strategy."""
    if repeats < 1:
        raise ValueError("repeats must be positive")
    command = [sys.executable, "-c", "from examples.calibrate_planning import _worker; _worker()"]
    root = Path(__file__).resolve().parents[1]
    settings = _settings(profile)
    for case in _cases(profile.depth):
        for strategy in STRATEGIES:
            request = json.dumps((settings, case, strategy))
            times = []
            for _ in range(repeats):
                row = json.loads(subprocess.check_output(command, input=request, text=True, cwd=root))
                times.append(row["ms"])
            yield Sample(strategy, row["edges"], row["layouts"], PlanningWork(**row["work"]),
                         median(times))


def fit(samples):
    """Nonnegative least squares, weighting squared errors by inverse time."""
    import numpy as np

    rows = []
    times = []
    names = [field.name for field in fields(PlanningWork)]
    for sample in samples:
        e, n = sample.edges, sample.layouts
        base = [1, e, 0, 0, 0, 0] if sample.strategy == "prefix" else [0, 0, 1, e, n, e * n]
        rows.append(base + [getattr(sample.work, name) for name in names])
        times.append(sample.ms)
    scale = np.sqrt(times)
    columns = (np.asarray(rows) / scale[:, None]).T
    residual = scale.copy()
    norm = (columns * columns).sum(axis=1)
    rates = np.zeros(len(columns))
    for _ in range(1000):
        change = 0.0
        for i, column in enumerate(columns):
            if not norm[i]:
                continue
            rate = max(0.0, rates[i] + column @ residual / norm[i])
            delta = rate - rates[i]
            rates[i] = rate
            residual -= delta * column
            change = max(change, abs(delta) * norm[i] ** 0.5)
        if change < 1e-8:
            break
    values = rates.tolist()
    work = {f"{key}_ms": rate for key, rate in zip(names, values[6:], strict=True)}
    return SearchTiming(PlanningTiming(*values[:2], 0, 0), PlanningTiming(*values[2:6]), **work)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", type=Path, help="JSON profile from examples.calibrate_time")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--mode", choices=("reuse", "fresh"), default="reuse",
                        help="reuse one interpreter (default) or start a fresh one for each build")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be positive")
    profile = TimeProfile.from_dict(json.loads(args.profile.read_text()))
    if profile.slots != SLOTS or (profile.depth, len(profile.stages)) not in ((2, 1), (3, 2)):
        parser.error("expected 4096 slots and one stage at depth 2 or two at depth 3")
    sample = measure_fresh if args.mode == "fresh" else measure
    search = fit(sample(profile, args.repeats))
    print(json.dumps(asdict(replace(profile, search=search)), indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
