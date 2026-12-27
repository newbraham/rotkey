"""Deterministic profiling suite for rotkey's Python planners."""

from __future__ import annotations

import argparse
import cProfile
import csv
import json
import pstats
import random
import statistics
import time
from collections import Counter
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

import rotkey
import rotkey.cost as _cost_module
from rotkey import Optimization, PlanningWork, estimate_ckks, optimize, plan
from rotkey.adaptive import optimize_adaptive
from rotkey.cost import optimize_cost
from rotkey.fast import optimize_fast
from rotkey.hoist import optimize_hoisted
from rotkey.joint import JointPlan, optimize_joint
from rotkey.timing import PlanningTiming, StageTiming, TimeProfile

REPO_ROOT = Path(__file__).resolve().parents[1]
ROTKEY_DIR = Path(rotkey.__file__).resolve().parent
ALL_MODES = ("optimize", "joint", "fast", "hoisted", "cost", "adaptive")
JOINT_PLAN_MODES = frozenset(("joint", "fast", "hoisted", "cost", "adaptive"))


@dataclass(frozen=True)
class WorkloadSpec:
    name: str
    description: str
    slots: int
    shape: tuple[int, int]
    stages: tuple[tuple[tuple[int, int], ...], ...]
    budget_keys: int
    depth: int
    queries: int
    modes: tuple[str, ...]


@dataclass(frozen=True)
class FunctionStat:
    function: str
    file: str
    line: int
    calls: int
    self_ms: float
    cumulative_ms: float
    share_pct: float


@dataclass(frozen=True)
class CaseMeasurement:
    workload: str
    mode: str
    slots: int
    stage_count: int
    edge_count: int
    target_count: int
    budget_keys: int
    selected_keys: int
    operations: int
    work: dict[str, int]
    rounds_ms: tuple[float, ...]
    median_ms: float
    min_ms: float
    max_ms: float
    spread_pct: float
    plan_valid: bool
    profiled_total_ms: float
    top_functions: tuple[FunctionStat, ...]


def _is_power_of_two(value: int) -> bool:
    return value > 0 and (value & (value - 1)) == 0


def _irregular_shifts(rng: random.Random, size: int, count: int, *, min_shift: int = 3) -> tuple[int, ...]:
    upper = min(size - 1, size // 2)
    candidates = [s for s in range(min_shift, upper + 1) if not _is_power_of_two(s)]
    if len(candidates) < count:
        raise ValueError(f"cannot pick {count} irregular shifts for size {size}")
    return tuple(sorted(rng.sample(candidates, count)))


def _edges_for_shifts(
    size: int,
    shifts: tuple[int, ...],
    *,
    frequencies: tuple[int, ...] | None = None,
) -> tuple[tuple[int, int], ...]:
    freqs = frequencies if frequencies is not None else (1,) * len(shifts)
    if len(freqs) != len(shifts):
        raise ValueError("frequencies must match shifts length")
    edges: list[tuple[int, int]] = []
    for index, (shift, freq) in enumerate(zip(shifts, freqs, strict=True)):
        if shift == 0 or abs(shift) >= size:
            raise ValueError(f"shift {shift} out of range for size {size}")
        start = index % max(1, size - abs(shift))
        for copy in range(freq):
            if shift > 0:
                dest = (start + copy) % (size - shift)
                src = dest + shift
            else:
                dest = (-shift) + ((start + copy) % (size + shift))
                src = dest + shift
            edges.append((dest, src))
    return tuple(edges)


def _stencil_edges(rows: int, cols: int, radius_sq: int = 10) -> tuple[tuple[int, int], ...]:
    center_r = rows // 2
    center_c = cols // 2
    edges: list[tuple[int, int]] = []
    for dr in range(-radius_sq, radius_sq + 1):
        for dc in range(-radius_sq, radius_sq + 1):
            if (dr == 0 and dc == 0) or (dr * dr + dc * dc > radius_sq):
                continue
            r = center_r
            c = center_c
            if not (0 <= r + dr < rows and 0 <= c + dc < cols):
                raise ValueError("stencil offset exceeds matrix bounds")
            edges.append((r * cols + c, (r + dr) * cols + (c + dc)))
    return tuple(edges)


def _is_prime(n: int) -> bool:
    if n < 2:
        return False
    if n % 2 == 0:
        return n == 2
    d = 3
    while d * d <= n:
        if n % d == 0:
            return False
        d += 2
    return True


def _prime_and_random_shifts(rng: random.Random, size: int, count: int) -> tuple[int, ...]:
    upper = size // 2 - 1
    primes = [p for p in range(11, upper + 1) if _is_prime(p)]
    chosen: set[int] = set(rng.sample(primes, count // 2))
    while len(chosen) < count:
        candidate = rng.randrange(5, upper + 1)
        if not _is_power_of_two(candidate):
            chosen.add(candidate)
    return tuple(sorted(chosen))


def build_workloads() -> tuple[WorkloadSpec, ...]:
    """Return deterministic large irregular workloads for planner profiling."""
    rng_sparse = random.Random(101)
    sparse_shifts = _irregular_shifts(rng_sparse, 64 * 128, 48)

    stencil_stage = _stencil_edges(128, 128, radius_sq=10)

    rng_multi = random.Random(202)
    multi_stage_1 = _irregular_shifts(rng_multi, 256 * 64, 40)
    multi_pool = [s for s in range(3, (256 * 64) // 2 + 1) if not _is_power_of_two(s) and s not in multi_stage_1]
    multi_stage_2 = tuple(sorted(rng_multi.sample(multi_pool, 24)))

    rng_32k = random.Random(303)
    shifts_32k = _prime_and_random_shifts(rng_32k, 32768, 64)
    freqs_32k = tuple(1 + (64 - i) // 12 for i in range(len(shifts_32k)))

    rng_65k = random.Random(404)
    shifts_65k = _irregular_shifts(rng_65k, 65536, 48, min_shift=7)

    rng_adapt = random.Random(505)
    shifts_adapt = _irregular_shifts(rng_adapt, 64 * 128, 20)

    return (
        WorkloadSpec(
            name="sparse_matrix_8k",
            description="8192-slot 64x128 sparse matrix with 48 irregular non-power-of-two shifts",
            slots=8192,
            shape=(64, 128),
            stages=(_edges_for_shifts(8192, sparse_shifts),),
            budget_keys=6,
            depth=2,
            queries=8,
            modes=("optimize", "joint", "fast", "hoisted", "cost"),
        ),
        WorkloadSpec(
            name="stencil_2d_16k",
            description="16384-slot 128x128 7x7 circular stencil (dr^2 + dc^2 <= 10, 36 shifts)",
            slots=16384,
            shape=(128, 128),
            stages=(stencil_stage,),
            budget_keys=5,
            depth=2,
            queries=8,
            modes=("optimize", "joint", "fast", "hoisted", "cost"),
        ),
        WorkloadSpec(
            name="irregular_multistage_16k",
            description="16384-slot 256x64 two-stage irregular sparse workload (40 and 24 shifts)",
            slots=16384,
            shape=(256, 64),
            stages=(
                _edges_for_shifts(16384, multi_stage_1),
                _edges_for_shifts(16384, multi_stage_2),
            ),
            budget_keys=6,
            depth=3,
            queries=8,
            modes=("joint", "fast", "hoisted", "cost"),
        ),
        WorkloadSpec(
            name="irregular_offsets_32k",
            description="32768-slot 1D workload with 64 prime and pseudo-random shifts and skewed frequencies",
            slots=32768,
            shape=(1, 32768),
            stages=(_edges_for_shifts(32768, shifts_32k, frequencies=freqs_32k),),
            budget_keys=8,
            depth=2,
            queries=8,
            modes=("optimize", "joint", "fast", "hoisted"),
        ),
        WorkloadSpec(
            name="wide_irregular_65k",
            description="65536-slot 1D workload with 48 irregular non-power-of-two shifts",
            slots=65536,
            shape=(1, 65536),
            stages=(_edges_for_shifts(65536, shifts_65k),),
            budget_keys=6,
            depth=2,
            queries=8,
            modes=("optimize", "joint", "fast", "hoisted"),
        ),
        WorkloadSpec(
            name="adaptive_irregular_8k",
            description="8192-slot 64x128 adaptive stability check with 20 irregular shifts",
            slots=8192,
            shape=(64, 128),
            stages=(_edges_for_shifts(8192, shifts_adapt),),
            budget_keys=4,
            depth=2,
            queries=8,
            modes=("adaptive",),
        ),
    )


def _zero_work() -> dict[str, int]:
    return {f.name: 0 for f in fields(PlanningWork)}


def _work_dict(work: PlanningWork) -> dict[str, int]:
    return {f.name: int(getattr(work, f.name)) for f in fields(PlanningWork)}


def _ring_dimension(spec: WorkloadSpec) -> int | None:
    return 2 * spec.slots if spec.slots >= 8192 else None


def _budget_bytes(spec: WorkloadSpec, threads: int) -> int:
    return estimate_ckks(
        plan(spec.slots, range(spec.budget_keys + 1)),
        depth=spec.depth,
        ring_dimension=_ring_dimension(spec),
        threads=threads,
    ).rss_bytes


def _synthetic_profile(spec: WorkloadSpec, threads: int) -> TimeProfile:
    planning = PlanningTiming(fixed_ms=1.0, edge_ms=0.01, layout_ms=0.5, layout_edge_ms=0.005)
    stage_rates = tuple(StageTiming(1.0, 0.25, 0.05) for _ in range(len(spec.stages)))
    ring_dim = _ring_dimension(spec)
    if ring_dim is None:
        ring_dim = estimate_ckks(plan(spec.slots, (0,)), depth=spec.depth, threads=threads).ring_dimension
    return TimeProfile(
        environment="synthetic-profile",
        slots=spec.slots,
        ring_dimension=ring_dim,
        depth=spec.depth,
        scale_bits=50,
        threads=threads,
        prefix=planning,
        joint=planning,
        setup_base_ms=10.0,
        key_ms=5.0,
        mask_ms=0.5,
        mask_edge_ms=0.01,
        query_base_ms=2.0,
        stages=stage_rates,
    )


def _derive_stage_zero_offsets(spec: WorkloadSpec) -> tuple[tuple[int, ...], tuple[int, ...]]:
    rows, cols = spec.shape
    layout = tuple(range(rows * cols))
    counts = Counter(
        (layout[src] - layout[dest]) % spec.slots
        for dest, src in spec.stages[0]
    )
    counts.pop(0, None)
    offsets = tuple(sorted(counts))
    frequencies = tuple(counts[offset] for offset in offsets)
    return offsets, frequencies


def _target_count(spec: WorkloadSpec) -> int:
    rows, cols = spec.shape
    layout = tuple(range(rows * cols))
    targets = {
        (layout[src] - layout[dest]) % spec.slots
        for stage in spec.stages
        for dest, src in stage
    }
    targets.discard(0)
    return len(targets)


def verify_plan(spec: WorkloadSpec, joint_plan: JointPlan) -> None:
    """Validate structural, key-budget, and reachability invariants of a JointPlan."""
    rows, cols = spec.shape
    size = rows * cols
    slots = spec.slots

    if joint_plan.slots != slots:
        raise ValueError(f"plan slots {joint_plan.slots} != spec slots {slots}")
    if len(joint_plan.layout) != size or len(set(joint_plan.layout)) != size:
        raise ValueError("layout must contain one distinct slot per logical element")
    if any(slot < 0 or slot >= slots for slot in joint_plan.layout):
        raise ValueError("layout contains slot outside [0, slots)")

    if len(joint_plan.keys) > spec.budget_keys:
        raise ValueError(f"plan uses {len(joint_plan.keys)} keys, exceeding budget {spec.budget_keys}")

    half = slots // 2
    if len(set(joint_plan.keys)) != len(joint_plan.keys):
        raise ValueError("plan.keys contains duplicates")
    for key in joint_plan.keys:
        if key == 0 or not (-half < key <= half):
            raise ValueError(f"key {key} outside valid signed range ({-half}, {half}]")

    if len(joint_plan.stages) != len(spec.stages):
        raise ValueError(f"stage count {len(joint_plan.stages)} != expected {len(spec.stages)}")

    key_set = set(joint_plan.keys)
    used_keys: set[int] = set()
    layout = joint_plan.layout

    for idx, (stage_spec, stage_plan) in enumerate(zip(spec.stages, joint_plan.stages, strict=True)):
        if len(set(stage_plan.offsets)) != len(stage_plan.offsets):
            raise ValueError(f"stage {idx} contains duplicate offsets")
        expected_offsets = {(layout[src] - layout[dest]) % slots for dest, src in stage_spec}
        actual_offsets = set(stage_plan.offsets)
        if actual_offsets != expected_offsets:
            missing = expected_offsets - actual_offsets
            extra = actual_offsets - expected_offsets
            raise ValueError(f"stage {idx} offset mismatch: missing={sorted(missing)}, extra={sorted(extra)}")

        available = {0}
        for child, parent, key in stage_plan.steps:
            if parent not in available:
                raise ValueError(f"stage {idx} step ({child}, {parent}, {key}) uses unavailable parent")
            if child in available:
                raise ValueError(f"stage {idx} step ({child}, {parent}, {key}) redefines available offset")
            if key not in key_set:
                raise ValueError(f"stage {idx} step uses undeclared key {key}")
            if (parent + key) % slots != child:
                raise ValueError(f"stage {idx} step ({child}, {parent}, {key}) violates (parent + key) % slots == child")
            available.add(child)
            used_keys.add(key)

        unreached = actual_offsets - available
        if unreached:
            raise ValueError(f"stage {idx} offsets not reached by steps: {sorted(unreached)}")

    if used_keys != key_set:
        unused = key_set - used_keys
        missing = used_keys - key_set
        raise ValueError(f"plan.keys mismatch against used step keys: unused={sorted(unused)}, missing={sorted(missing)}")


def verify_optimization(
    spec: WorkloadSpec,
    offsets: tuple[int, ...],
    opt_result: Optimization,
) -> None:
    """Validate feasibility, key budget, and path sums for an Optimization result."""
    if not opt_result.feasible or opt_result.plan is None:
        raise ValueError("optimization result is infeasible or missing plan")

    opt_plan = opt_result.plan
    slots = spec.slots
    half = slots // 2

    if len(opt_plan.keys) > spec.budget_keys:
        raise ValueError(f"optimization uses {len(opt_plan.keys)} keys, exceeding budget {spec.budget_keys}")
    if len(set(opt_plan.keys)) != len(opt_plan.keys):
        raise ValueError("optimization plan.keys contains duplicates")
    for key in opt_plan.keys:
        if key == 0 or not (-half < key <= half):
            raise ValueError(f"key {key} outside valid signed range ({-half}, {half}]")

    key_set = set(opt_plan.keys)
    used_keys: set[int] = set()
    if len(opt_plan.offsets) != len(opt_plan.paths):
        raise ValueError("optimization offsets and paths length mismatch")
    for offset, path in zip(opt_plan.offsets, opt_plan.paths, strict=True):
        for step in path:
            if step not in key_set:
                raise ValueError(f"path step {step} not in optimization plan.keys")
            used_keys.add(step)
        if sum(path) % slots != offset % slots:
            raise ValueError(f"path {path} sums to {sum(path) % slots}, expected {offset % slots}")

    expected_offsets = {offset % slots for offset in offsets}
    actual_offsets = {offset % slots for offset in opt_plan.offsets}
    if expected_offsets and actual_offsets != expected_offsets:
        missing = expected_offsets - actual_offsets
        extra = actual_offsets - expected_offsets
        raise ValueError(f"optimization offset mismatch: missing={sorted(missing)}, extra={sorted(extra)}")
    if used_keys != key_set:
        unused = key_set - used_keys
        raise ValueError(f"optimization plan.keys contains unused keys: {sorted(unused)}")


def plan_to_v1_dict(joint_plan: JointPlan, *, hoisting: bool = False) -> dict[str, Any]:
    """Serialize a JointPlan using the rotkey.plan version 1 schema."""
    return {
        "format": "rotkey.plan",
        "version": 1,
        "slots": joint_plan.slots,
        "layout": list(joint_plan.layout),
        "keys": list(joint_plan.keys),
        "hoisting": bool(hoisting),
        "stages": [
            {"offsets": list(stage.offsets), "steps": [list(step) for step in stage.steps]}
            for stage in joint_plan.stages
        ],
    }


def _execute_case(
    spec: WorkloadSpec,
    mode: str,
    *,
    threads: int,
) -> tuple[JointPlan | Optimization, PlanningWork]:
    budget = _budget_bytes(spec, threads)
    ring_dim = _ring_dimension(spec)
    if mode == "optimize":
        offsets, frequencies = _derive_stage_zero_offsets(spec)
        work = PlanningWork()
        result = optimize(
            spec.slots,
            offsets,
            frequencies=frequencies,
            memory_budget=budget,
            depth=spec.depth,
            ring_dimension=ring_dim,
            threads=threads,
            work=work,
        )
        return result, work

    if mode == "joint":
        work = PlanningWork()
        result = optimize_joint(
            spec.slots,
            spec.shape,
            spec.stages,
            memory_budget=budget,
            depth=spec.depth,
            ring_dimension=ring_dim,
            threads=threads,
            work=work,
        )
        return result, work

    if mode == "fast":
        result = optimize_fast(
            spec.slots,
            spec.shape,
            spec.stages,
            memory_budget=budget,
            queries=spec.queries,
            depth=spec.depth,
            ring_dimension=ring_dim,
            threads=threads,
        )
        return result, PlanningWork()

    if mode == "hoisted":
        hoist_result = optimize_hoisted(
            spec.slots,
            spec.shape,
            spec.stages,
            memory_budget=budget,
            queries=spec.queries,
            depth=spec.depth,
            ring_dimension=ring_dim,
            threads=threads,
        )
        return hoist_result.plan, PlanningWork()

    if mode == "cost":
        profile = _synthetic_profile(spec, threads)
        captured: list[PlanningWork] = []
        original_work_cls = _cost_module.PlanningWork

        def _capture_work() -> PlanningWork:
            instance = original_work_cls()
            captured.append(instance)
            return instance

        _cost_module.PlanningWork = _capture_work
        try:
            cost_result = optimize_cost(
                spec.slots,
                spec.shape,
                spec.stages,
                profile=profile,
                queries=spec.queries,
                memory_budget=budget,
            )
        finally:
            _cost_module.PlanningWork = original_work_cls
        work = captured[-1] if captured else PlanningWork()
        return cost_result.selected.plan, work

    if mode == "adaptive":
        adaptive_result = optimize_adaptive(
            spec.slots,
            spec.shape,
            spec.stages,
            memory_budget=budget,
            factor=2,
            queries=spec.queries,
            depth=spec.depth,
            ring_dimension=ring_dim,
            threads=threads,
        )
        return adaptive_result.selected, PlanningWork()

    raise ValueError(f"unknown mode: {mode}")


def _verify_case_result(spec: WorkloadSpec, mode: str, result: JointPlan | Optimization) -> tuple[int, int]:
    if mode == "optimize":
        assert isinstance(result, Optimization)
        offsets, _ = _derive_stage_zero_offsets(spec)
        verify_optimization(spec, offsets, result)
        assert result.plan is not None
        return len(result.plan.keys), result.plan.operations

    assert isinstance(result, JointPlan)
    verify_plan(spec, result)
    return len(result.keys), result.operations


def _extract_rotkey_profile(profiler: cProfile.Profile, *, limit: int = 10) -> tuple[float, tuple[FunctionStat, ...]]:
    stats = pstats.Stats(profiler).stats
    rotkey_root = ROTKEY_DIR.resolve()
    raw_entries: list[tuple[str, str, int, int, float, float]] = []
    total_self_ms = 0.0

    for (filename, line, funcname), (prim_calls, total_calls, self_s, cum_s, _callers) in stats.items():
        if not filename or filename.startswith("<"):
            continue
        try:
            resolved = Path(filename).resolve()
            resolved.relative_to(rotkey_root)
        except (OSError, ValueError):
            continue
        rel_path = resolved.relative_to(REPO_ROOT).as_posix()
        self_ms = self_s * 1000.0
        cum_ms = cum_s * 1000.0
        total_self_ms += self_ms
        label = f"{rel_path}:{funcname}"
        raw_entries.append((label, rel_path, int(line), int(total_calls or prim_calls), self_ms, cum_ms))

    raw_entries.sort(key=lambda item: (-item[4], -item[5], item[0]))
    top = tuple(
        FunctionStat(
            function=label,
            file=rel_path,
            line=line,
            calls=calls,
            self_ms=self_ms,
            cumulative_ms=cum_ms,
            share_pct=(100.0 * self_ms / total_self_ms) if total_self_ms > 0 else 0.0,
        )
        for label, rel_path, line, calls, self_ms, cum_ms in raw_entries[:limit]
    )
    return total_self_ms, top


def run_profile(
    workloads: tuple[WorkloadSpec, ...] | list[WorkloadSpec],
    *,
    rounds: int = 7,
    threads: int = 4,
    modes: tuple[str, ...] | list[str] | None = None,
    export_dir: Path | None = None,
) -> list[CaseMeasurement]:
    """Run separated timing rounds and one cProfile pass per workload/mode case."""
    if rounds < 1:
        raise ValueError("rounds must be at least 1")
    if threads < 1:
        raise ValueError("threads must be at least 1")

    mode_filter = set(modes) if modes is not None else None
    cases: list[tuple[WorkloadSpec, str]] = []
    for spec in workloads:
        for mode in spec.modes:
            if mode_filter is None or mode in mode_filter:
                cases.append((spec, mode))

    if not cases:
        return []

    if export_dir is not None:
        export_dir.mkdir(parents=True, exist_ok=True)

    timings: dict[tuple[str, str], list[float]] = {(spec.name, mode): [] for spec, mode in cases}
    metadata: dict[tuple[str, str], tuple[int, int, dict[str, int], bool]] = {}

    for round_index in range(rounds):
        ordered = cases if round_index % 2 == 0 else list(reversed(cases))
        for spec, mode in ordered:
            start_ns = time.perf_counter_ns()
            result, work = _execute_case(spec, mode, threads=threads)
            elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000.0
            selected_keys, operations = _verify_case_result(spec, mode, result)
            timings[(spec.name, mode)].append(elapsed_ms)
            if round_index == rounds - 1:
                work_map = _work_dict(work) if mode in ("optimize", "joint", "cost") else _zero_work()
                metadata[(spec.name, mode)] = (selected_keys, operations, work_map, True)
                if export_dir is not None and mode in JOINT_PLAN_MODES:
                    assert isinstance(result, JointPlan)
                    out_path = export_dir / f"{spec.name}__{mode}.plan.json"
                    out_path.write_text(
                        json.dumps(plan_to_v1_dict(result, hoisting=(mode == "hoisted")), indent=2),
                        encoding="utf-8",
                    )

    measurements: list[CaseMeasurement] = []
    for spec, mode in cases:
        profiler = cProfile.Profile()
        profiler.enable()
        result, _ = _execute_case(spec, mode, threads=threads)
        profiler.disable()
        _verify_case_result(spec, mode, result)
        profiled_total_ms, top_functions = _extract_rotkey_profile(profiler)

        round_samples = tuple(timings[(spec.name, mode)])
        median_ms = float(statistics.median(round_samples))
        min_ms = float(min(round_samples))
        max_ms = float(max(round_samples))
        spread_pct = 0.0 if median_ms <= 0 else 100.0 * (max_ms - min_ms) / median_ms
        selected_keys, operations, work_map, plan_valid = metadata[(spec.name, mode)]

        measurements.append(
            CaseMeasurement(
                workload=spec.name,
                mode=mode,
                slots=spec.slots,
                stage_count=len(spec.stages),
                edge_count=sum(len(stage) for stage in spec.stages),
                target_count=_target_count(spec),
                budget_keys=spec.budget_keys,
                selected_keys=selected_keys,
                operations=operations,
                work=work_map,
                rounds_ms=round_samples,
                median_ms=median_ms,
                min_ms=min_ms,
                max_ms=max_ms,
                spread_pct=spread_pct,
                plan_valid=plan_valid,
                profiled_total_ms=profiled_total_ms,
                top_functions=top_functions,
            )
        )
    return measurements


def _write_json(path: Path, measurements: list[CaseMeasurement]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {"measurements": [asdict(m) for m in measurements]}
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_csv(path: Path, measurements: list[CaseMeasurement]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    work_names = [f.name for f in fields(PlanningWork)]
    header = [
        "workload",
        "mode",
        "slots",
        "stage_count",
        "edge_count",
        "target_count",
        "budget_keys",
        "selected_keys",
        "operations",
        "median_ms",
        "min_ms",
        "max_ms",
        "spread_pct",
        "plan_valid",
        "profiled_total_ms",
        "top_function",
        "top_share_pct",
        *work_names,
    ]
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(header)
        for m in measurements:
            top_fn = m.top_functions[0].function if m.top_functions else ""
            top_share = f"{m.top_functions[0].share_pct:.2f}" if m.top_functions else "0.00"
            writer.writerow([
                m.workload,
                m.mode,
                m.slots,
                m.stage_count,
                m.edge_count,
                m.target_count,
                m.budget_keys,
                m.selected_keys,
                m.operations,
                f"{m.median_ms:.4f}",
                f"{m.min_ms:.4f}",
                f"{m.max_ms:.4f}",
                f"{m.spread_pct:.2f}",
                m.plan_valid,
                f"{m.profiled_total_ms:.4f}",
                top_fn,
                top_share,
                *(m.work.get(name, 0) for name in work_names),
            ])


def _print_summary(measurements: list[CaseMeasurement]) -> None:
    print(f"{'Workload':<26} {'Mode':<9} {'Med(ms)':>9} {'Spread%':>8} {'Keys':>5} {'Ops':>6} {'Valid':>5} {'Top Function (share)'}")
    print("-" * 112)
    for m in measurements:
        top = f"{m.top_functions[0].function} ({m.top_functions[0].share_pct:.1f}%)" if m.top_functions else "-"
        print(
            f"{m.workload:<26} {m.mode:<9} {m.median_ms:9.2f} {m.spread_pct:8.1f} "
            f"{m.selected_keys:5d} {m.operations:6d} {str(m.plan_valid):>5} {top}"
        )


def _split_csv_arg(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    items = tuple(item.strip() for item in value.split(",") if item.strip())
    return items or None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m examples.profile_planner",
        description="Profile rotkey planners on deterministic large irregular workloads.",
    )
    parser.add_argument("--rounds", type=int, default=7, help="timing rounds per case (default: 7)")
    parser.add_argument("--threads", type=int, default=4, help="thread count for memory estimates (default: 4)")
    parser.add_argument("--cases", type=str, default=None, help="comma-separated workload names")
    parser.add_argument("--modes", type=str, default=None, help="comma-separated planner modes")
    parser.add_argument("--json", type=Path, default=None, help="write full JSON report to PATH")
    parser.add_argument("--csv", type=Path, default=None, help="write summary CSV to PATH")
    parser.add_argument("--export-dir", type=Path, default=None, help="export rotkey.plan v1 JSON files")
    args = parser.parse_args(argv)

    registry = {spec.name: spec for spec in build_workloads()}
    case_names = _split_csv_arg(args.cases)
    if case_names is not None:
        unknown = [name for name in case_names if name not in registry]
        if unknown:
            parser.error(f"unknown workload(s): {', '.join(unknown)}")
        workloads = tuple(registry[name] for name in case_names)
    else:
        workloads = tuple(registry.values())

    modes = _split_csv_arg(args.modes)
    if modes is not None:
        unknown_modes = [mode for mode in modes if mode not in ALL_MODES]
        if unknown_modes:
            parser.error(f"unknown mode(s): {', '.join(unknown_modes)}")

    measurements = run_profile(
        workloads,
        rounds=args.rounds,
        threads=args.threads,
        modes=modes,
        export_dir=args.export_dir,
    )
    if args.json is not None:
        _write_json(args.json, measurements)
    if args.csv is not None:
        _write_csv(args.csv, measurements)
    _print_summary(measurements)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
