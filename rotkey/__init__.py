import json
import os
import subprocess
import sys
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from rotkey._ckks import (
    CKKSEstimate,
    _estimate_for_keys,
    _thread_count,
    _validate_ckks_parameters,
    _validate_slots,
    estimate_ckks,
)
from rotkey import _search
from rotkey._search import InfeasibleError, StepLimitError
from rotkey._work import PlanningWork


@dataclass(frozen=True)
class Plan:
    slots: int
    radix: int | None
    offsets: tuple[int, ...]
    paths: tuple[tuple[int, ...], ...]
    keys: tuple[int, ...]
    operations: int


def plan(slots: int, offsets: Iterable[int], *, radix: int | None = None) -> Plan:
    """Plan each rotation and collect the distinct signed steps that need keys."""
    _validate_slots(slots)
    if radix is not None:
        if not isinstance(radix, int) or isinstance(radix, bool):
            raise TypeError("radix must be an integer or None")
        if radix < 2:
            raise ValueError("radix must be at least 2")

    original_offsets = tuple(offsets)
    if not original_offsets:
        raise ValueError("at least one offset is required")

    paths: list[tuple[int, ...]] = []
    for offset in original_offsets:
        if not isinstance(offset, int) or isinstance(offset, bool):
            raise TypeError("offsets must be integers")

        shift = offset % slots
        if shift > slots // 2:
            shift -= slots

        if shift == 0:
            paths.append(())
        elif radix is None:
            paths.append((shift,))
        else:
            remaining = abs(shift)
            place = -1 if shift < 0 else 1
            steps: list[int] = []
            while remaining:
                remaining, digit = divmod(remaining, radix)
                if digit:
                    steps.append(digit * place)
                place *= radix
            paths.append(tuple(steps))

    return Plan(
        slots=slots,
        radix=radix,
        offsets=original_offsets,
        paths=tuple(paths),
        keys=tuple(sorted({step for path in paths for step in path})),
        operations=sum(map(len, paths)),
    )


@dataclass(frozen=True)
class Optimization:
    """Plan under a post-keygen RSS budget, or the minimum estimate if infeasible."""

    plan: Plan | None
    frequencies: tuple[int, ...]
    weighted_operations: int | None
    estimate: CKKSEstimate
    memory_budget: int
    method: str

    @property
    def feasible(self) -> bool:
        return self.plan is not None

    @property
    def margin_bytes(self) -> int:
        return self.memory_budget - self.estimate.rss_bytes

    @property
    def shortfall_bytes(self) -> int:
        return max(0, -self.margin_bytes)


def optimize(
    slots: int,
    offsets: Iterable[int],
    *,
    memory_budget: int,
    frequencies: Iterable[int] | None = None,
    depth: int = 2,
    scale_bits: int = 50,
    ring_dimension: int | None = None,
    threads: int | None = None,
    work: PlanningWork | None = None,
) -> Optimization:
    """Minimize frequency-weighted rotation calls under an estimated RSS budget in bytes."""
    if type(memory_budget) is not int:
        raise TypeError("memory_budget must be an integer number of bytes")
    if memory_budget < 0:
        raise ValueError("memory_budget must be nonnegative")
    direct = plan(slots, offsets)
    counts = (1,) * len(direct.offsets) if frequencies is None else tuple(frequencies)
    if len(counts) != len(direct.offsets):
        raise ValueError("provide one frequency per offset")
    if any(type(n) is not int for n in counts):
        raise TypeError("frequencies must be integers")
    if any(n < 1 for n in counts):
        raise ValueError("frequencies must be positive")

    def estimate(count: int) -> CKKSEstimate:
        return _estimate_for_keys(slots, count, depth, scale_bits, ring_dimension, threads)

    size = estimate(len(direct.keys))
    if size.rss_bytes <= memory_budget:
        cost = sum(n for path, n in zip(direct.paths, counts) if path)
        return Optimization(direct, counts, cost, size, memory_budget, "direct")

    minimum = estimate(1)
    if minimum.rss_bytes > memory_budget:
        return Optimization(None, counts, None, minimum, memory_budget, "infeasible")

    capacity, upper = 1, len(direct.keys)
    while upper - capacity > 1:
        middle = (capacity + upper) // 2
        if estimate(middle).rss_bytes <= memory_budget:
            capacity = middle
        else:
            upper = middle

    weights = Counter()
    for path, count in zip(direct.paths, counts):
        if path:
            weights[path[0]] += count
    routes, method = _search.search(slots, weights, capacity, work=work)
    paths = tuple(routes[path[0]] if path else () for path in direct.paths)
    keys = tuple(sorted({k for route in routes.values() for k in route}))
    result = Plan(slots, None, direct.offsets, paths, keys, sum(map(len, paths)))
    cost = sum(weights[shift] * len(route) for shift, route in routes.items())
    return Optimization(result, counts, cost, estimate(len(keys)), memory_budget, method)


@dataclass(frozen=True)
class MemoryEstimate:
    """Estimated bytes for one plan's rotation keys."""

    serialized_bytes: int
    rss_bytes: int | None


@dataclass(frozen=True)
class OpenFHECalibration:
    """Samples for one OpenFHE CKKS context, reusable across rotation plans."""

    slots: int
    depth: int
    scale_bits: int
    ring_dimension: int
    first_serialized_bytes: int
    first_rss_bytes: int | None
    additional_serialized_bytes: int | None
    additional_rss_bytes: int | None
    threads: int | None = None
    rss_samples: tuple[tuple[int, int], ...] = ()

    def estimate(self, plan: Plan) -> MemoryEstimate:
        """Estimate rotation-key bytes from the number of distinct keys."""
        if plan.slots != self.slots:
            raise ValueError(f"plan uses {plan.slots} slots, calibration uses {self.slots}")

        count = len(set(plan.keys))
        if count == 0:
            return MemoryEstimate(0, 0)
        if count == 1:
            return MemoryEstimate(self.first_serialized_bytes, self.first_rss_bytes)
        if self.additional_serialized_bytes is None:
            raise ValueError("calibration has only one rotation-key sample")

        serialized = self.first_serialized_bytes + (count - 1) * self.additional_serialized_bytes
        return MemoryEstimate(serialized, self._estimate_rss(count))

    def _estimate_rss(self, count: int) -> int | None:
        if self.threads is None and not self.rss_samples:
            if self.first_rss_bytes is None or self.additional_rss_bytes is None:
                return None
            return self.first_rss_bytes + (count - 1) * self.additional_rss_bytes

        for size, rss in self.rss_samples:
            if count == size:
                return rss

        for (left, low), (right, high) in pairwise(self.rss_samples):
            if count > right:
                if right != self.rss_samples[-1][0]:
                    continue
                if self.threads is None or left < self.threads:
                    return None
            if count < left or high <= low:
                return None
            return low + round((count - left) * (high - low) / (right - left))
        return None


def calibrate_openfhe(
    slots: int,
    *,
    depth: int = 2,
    scale_bits: int = 50,
    ring_dimension: int | None = None,
    threads: int | None = None,
) -> OpenFHECalibration:
    """Measure whole batches in separate processes using the optional OpenFHE bindings."""
    _validate_ckks_parameters(slots, depth, scale_bits, ring_dimension)
    width = _thread_count(threads)
    env = None if threads is None else dict(os.environ, OMP_NUM_THREADS=str(threads))
    counts = {1, 2}
    if width > 1:
        counts.add(min(width, 16))
        if width <= 16:
            counts.add(width + 4)

    worker = Path(__file__).with_name("_openfhe_worker.py")
    arguments = [str(slots), str(depth), str(scale_bits)]
    if ring_dimension is not None:
        arguments.append(str(ring_dimension))

    sizes = {}
    rss = {}
    parameters = {}
    for count in sorted({min(n, slots - 1) for n in counts}):
        command = [sys.executable, str(worker), str(count), *arguments]
        sample = _measure_batch(command, env)
        size = sample.pop("serialized_bytes")
        growth = sample.pop("rss_bytes")
        if parameters and parameters != sample:
            raise RuntimeError("OpenFHE context parameters changed between batches")
        parameters = sample
        if count <= 2:
            if size is None or size <= 0:
                raise RuntimeError("OpenFHE produced an empty rotation-key serialization")
            sizes[count] = size
            if count == 2 and size <= sizes[1]:
                raise RuntimeError("OpenFHE serialization did not grow after adding a rotation key")
        if growth is not None and growth > 0:
            rss[count] = growth
        elif count >= 2:
            break

    additional_rss = None
    if 1 in rss and 2 in rss and rss[2] > rss[1]:
        additional_rss = rss[2] - rss[1]
    return OpenFHECalibration(
        **parameters,
        first_serialized_bytes=sizes[1],
        first_rss_bytes=rss.get(1),
        additional_serialized_bytes=sizes[2] - sizes[1] if 2 in sizes else None,
        additional_rss_bytes=additional_rss,
        threads=width,
        rss_samples=tuple(rss.items()),
    )


def _measure_batch(command: list[str], env: dict[str, str] | None) -> dict[str, int | None]:
    try:
        result = subprocess.run(command, capture_output=True, text=True, env=env)
    except OSError as error:
        raise RuntimeError(f"could not start the OpenFHE calibration process: {error}") from error
    if result.returncode:
        error = result.stderr.strip() or f"worker exited with status {result.returncode}"
        raise RuntimeError(f"OpenFHE calibration failed: {error}")

    try:
        sample = json.loads(result.stdout)
        fields = {"slots", "depth", "scale_bits", "ring_dimension", "serialized_bytes", "rss_bytes"}
        if not isinstance(sample, dict) or sample.keys() != fields:
            raise ValueError
        for key, value in sample.items():
            if value is None and key in ("serialized_bytes", "rss_bytes"):
                continue
            if type(value) is not int:
                raise ValueError
        return sample
    except ValueError as error:
        raise RuntimeError("OpenFHE calibration process returned invalid measurements") from error
