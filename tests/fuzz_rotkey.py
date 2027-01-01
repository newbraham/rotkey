import json
import math
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import asdict
from fractions import Fraction
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import atheris

with atheris.instrument_imports(include=["rotkey"]):
    from rotkey import InfeasibleError, PlanningWork, estimate_ckks, optimize, plan
    from rotkey.__main__ import main
    from rotkey.certified import certify
    from rotkey.cost import optimize_cost
    from rotkey.joint import optimize_joint
    from rotkey.memory import estimate_memory
    from rotkey.precision import optimize_precision
    from rotkey.timing import (
        PlanningTiming,
        SearchTiming,
        StageTiming,
        TimeEstimate,
        TimeProfile,
        estimate_time,
    )
    from tests._helpers import budget, counts_vector, dominates, verify_memory_matches_trace


def check_paths(result, slots, offsets):
    assert result.slots == slots
    assert result.offsets == offsets
    for offset, path in zip(offsets, result.paths, strict=True):
        assert sum(path) % slots == offset % slots
    assert set(result.keys) == {step for path in result.paths for step in path}
    assert result.operations == sum(map(len, result.paths))


def verify_joint_execution(result, stages):
    slots = result.slots
    layout = result.layout
    assert len(layout) == len(set(layout))
    assert set(layout) <= set(range(slots))
    calls = []

    def rotate(values, key):
        calls.append(key)
        shift = key % slots
        return values[shift:] + values[:shift]

    for stage, edges in zip(result.stages, stages, strict=True):
        expected = {(layout[src] - layout[dst]) % slots for dst, src in edges}
        for shift, values in stage.rotations(tuple(range(slots)), rotate):
            expected.remove(shift)
            assert values == tuple((i + shift) % slots for i in range(slots))
        assert not expected
    assert set(calls) == set(result.keys)
    assert len(calls) == result.operations


def exact_cost(weights, queries, vector):
    effective = (weights[0], *(w * queries for w in weights[1:]))
    return sum(w * n for w, n in zip(effective, vector, strict=True))


def make_small_workload(data, slot_choices=(4, 8), max_stages=2, max_edges=5):
    slots = data.PickValueInList(list(slot_choices))
    rows = data.ConsumeIntInRange(1, min(4, slots))
    cols = data.ConsumeIntInRange(1, slots // rows)
    size = rows * cols
    stage_count = data.ConsumeIntInRange(1, max_stages)
    stages = [
        [
            (data.ConsumeIntInRange(0, size - 1), data.ConsumeIntInRange(0, size - 1))
            for _ in range(data.ConsumeIntInRange(1, max_edges))
        ]
        for _ in range(stage_count)
    ]
    return slots, (rows, cols), stages


def fuzz_plan(data):
    slots = 1 << data.ConsumeIntInRange(1, 16)
    offsets = tuple(data.ConsumeInt(4) for _ in range(data.ConsumeIntInRange(1, 12)))
    radix = data.PickValueInList([None, 2, 3, 4, 8, 16])
    check_paths(plan(slots, offsets, radix=radix), slots, offsets)


def fuzz_optimize(data):
    slots = data.PickValueInList([4, 8, 16, 64])
    capacity = data.ConsumeIntInRange(0, 3)
    limit = budget(slots, capacity)
    offsets = tuple(data.ConsumeInt(1) for _ in range(data.ConsumeIntInRange(1, 8)))
    weights = tuple(data.ConsumeIntInRange(1, 20) for _ in offsets)
    result = optimize(slots, offsets, frequencies=weights, memory_budget=limit, threads=1)
    if capacity == 0 and any(offset % slots for offset in offsets):
        assert not result.feasible and result.shortfall_bytes > 0
        return
    assert result.plan is not None
    assert len(result.plan.keys) <= capacity
    assert result.estimate == estimate_ckks(result.plan, threads=1)
    assert result.estimate.rss_bytes <= limit
    check_paths(result.plan, slots, offsets)
    assert result.weighted_operations == sum(
        weight * len(path) for weight, path in zip(weights, result.plan.paths, strict=True)
    )
    if result.method == "exact":
        for radix in (2, 3, 4):
            fixed = plan(slots, offsets, radix=radix)
            if estimate_ckks(fixed, threads=1).rss_bytes <= limit:
                fixed_cost = sum(
                    w * len(p) for w, p in zip(weights, fixed.paths, strict=True)
                )
                assert result.weighted_operations <= fixed_cost


def fuzz_joint(data):
    slots, shape, stages = make_small_workload(data, slot_choices=(4, 8, 16), max_stages=2, max_edges=6)
    capacity = data.ConsumeIntInRange(1, 2)
    depth = max(2, 2 * len(stages) - 1)
    limit = budget(slots, capacity, depth=depth)
    result = optimize_joint(slots, shape, stages, memory_budget=limit, depth=depth, threads=1)
    assert len(result.keys) <= capacity
    assert result.estimate == estimate_ckks(result, depth=depth, threads=1)
    assert result.estimate.rss_bytes <= limit
    assert len(result.layout) == shape[0] * shape[1]
    verify_joint_execution(result, stages)
    verify_memory_matches_trace(result)


def fuzz_certified_and_cross_validate(data):
    slots, shape, stages = make_small_workload(data, slot_choices=(2, 4, 8), max_stages=2, max_edges=5)
    size = shape[0] * shape[1]
    depth = max(2, 2 * len(stages) - 1)
    capacity = data.ConsumeIntInRange(0, min(3, slots - 1))
    limit = budget(slots, capacity, depth=depth)
    queries = data.ConsumeIntInRange(1, 4)
    dims = 1 + 2 * len(stages)
    weights = tuple(
        Fraction(data.ConsumeIntInRange(1, 5), data.ConsumeIntInRange(1, 4)) for _ in range(dims)
    )
    fixed_layout = [range(size)] if data.ConsumeBool() else None
    has_non_identity = any(dst != src for stage in stages for dst, src in stage)

    def certificate(bound):
        return certify(
            slots, shape, stages, memory_budget=limit, queries=queries, weights=weights,
            layouts=fixed_layout, depth=depth, threads=1, bound=bound,
        )

    if capacity == 0 and has_non_identity:
        for fn in (
            lambda: certificate("path"),
            lambda: certificate("combined"),
            lambda: certificate("suffix"),
            lambda: optimize_joint(
                slots, shape, stages, memory_budget=limit, layouts=fixed_layout, depth=depth, threads=1,
            ),
        ):
            try:
                fn()
            except InfeasibleError:
                pass
            else:
                raise AssertionError("expected infeasibility error with zero key budget")
        return

    path_cert = certificate("path")
    previous = path_cert
    for bound in ("combined", "suffix"):
        current = certificate(bound)
        assert current.frontier == path_cert.frontier
        assert current.selected == path_cert.selected
        assert current.rival == path_cert.rival
        assert current.radius_squared == path_cert.radius_squared
        assert current.stats.strengthened_pruned >= previous.stats.strengthened_pruned
        assert current.stats.solved <= previous.stats.solved
        previous = current

    vectors = [counts_vector(witness) for witness in path_cert.frontier]
    assert vectors == sorted(vectors)
    for i, left in enumerate(vectors):
        for j, right in enumerate(vectors):
            if i != j:
                assert not dominates(left, right)

    for witness in path_cert.frontier:
        assert witness.estimate == estimate_ckks(witness, depth=depth, threads=1)
        assert witness.estimate.rss_bytes <= limit
        verify_joint_execution(witness, stages)
        verify_memory_matches_trace(witness)

    sel_vec = counts_vector(path_cert.selected)
    sel_cost = exact_cost(weights, queries, sel_vec)
    for vec in vectors:
        assert sel_cost <= exact_cost(weights, queries, vec)

    if path_cert.rival is None:
        assert len(path_cert.frontier) == 1
        assert math.isinf(path_cert.radius_squared)
        assert path_cert.stable(10**6)
    else:
        assert isinstance(path_cert.radius_squared, Fraction)
        assert path_cert.radius_squared >= 1
        rival_vec = counts_vector(path_cert.rival)
        effective = (weights[0], *(w * queries for w in weights[1:]))
        num, den = path_cert.radius_squared.numerator, path_cert.radius_squared.denominator
        scale = 100
        root = math.isqrt(num * den * scale * scale)
        low = max(Fraction(1), Fraction(root, den * scale))
        high = Fraction(root + 1, den * scale)
        assert path_cert.stable(low)
        assert not path_cert.stable(high)
        low_diff = sum(
            (w / low if b > a else w * low) * (b - a)
            for w, a, b in zip(effective, sel_vec, rival_vec, strict=True)
        )
        high_diff = sum(
            (w / high if b > a else w * high) * (b - a)
            for w, a, b in zip(effective, sel_vec, rival_vec, strict=True)
        )
        assert low_diff >= 0
        assert high_diff < 0

    joint = optimize_joint(
        slots, shape, stages, memory_budget=limit, layouts=fixed_layout, depth=depth, threads=1,
    )
    joint_vec = counts_vector(joint)
    assert any(dominates(vec, joint_vec) for vec in vectors)


def fuzz_cost_and_timing(data):
    slots, shape, stages = make_small_workload(data, slot_choices=(4, 8), max_stages=2, max_edges=5)
    depth = max(2, 2 * len(stages) - 1)
    ring = estimate_ckks(plan(slots, [0]), depth=depth, threads=1).ring_dimension
    plan_rates = PlanningTiming(
        data.ConsumeIntInRange(0, 4),
        data.ConsumeIntInRange(0, 2) / 2,
        data.ConsumeIntInRange(0, 3),
        data.ConsumeIntInRange(0, 2) / 4,
    )
    search_rates = None
    if data.ConsumeBool():
        search_rates = SearchTiming(
            plan_rates,
            plan_rates,
            *(data.ConsumeIntInRange(0, 2) / 10 for _ in range(7)),
        )
    profile = TimeProfile(
        environment="fuzz",
        slots=slots,
        ring_dimension=ring,
        depth=depth,
        scale_bits=50,
        threads=1,
        prefix=plan_rates,
        joint=plan_rates,
        setup_base_ms=data.ConsumeIntInRange(0, 5),
        key_ms=data.ConsumeIntInRange(1, 6),
        mask_ms=data.ConsumeIntInRange(0, 3) / 2,
        mask_edge_ms=data.ConsumeIntInRange(0, 2) / 4,
        query_base_ms=data.ConsumeIntInRange(0, 4),
        stages=tuple(
            StageTiming(
                data.ConsumeIntInRange(1, 5),
                data.ConsumeIntInRange(0, 3) / 2,
                data.ConsumeIntInRange(0, 2) / 4,
            )
            for _ in stages
        ),
        search=search_rates,
    )
    assert TimeProfile.from_dict(json.loads(json.dumps(asdict(profile)))) == profile

    capacity = data.ConsumeIntInRange(1, min(3, slots - 1))
    key_budget = budget(slots, capacity, depth=depth)
    queries = data.ConsumeIntInRange(1, 8)
    max_candidates = data.PickValueInList([None, 1, 4])
    result = optimize_cost(
        slots, shape, stages, profile=profile, queries=queries,
        memory_budget=key_budget, max_candidates=max_candidates,
    )
    assert result.selected == result.frontier[0]
    points = []
    for choice in result.frontier:
        assert choice.plan.estimate.rss_bytes <= key_budget
        assert choice.time.planning_ms == result.planning_ms
        usage = verify_memory_matches_trace(choice.plan)
        assert choice.memory == usage
        verify_joint_execution(choice.plan, stages)
        total = Fraction(str(choice.time.setup_ms)) + queries * Fraction(str(choice.time.query_ms))
        points.append((total, choice.plan.estimate.rss_bytes, choice.memory.peak_bytes))
    assert points == sorted(points)
    for i, left in enumerate(points):
        for j, right in enumerate(points):
            if i != j:
                assert not dominates(left, right)

    tight = result.selected.memory.peak_bytes
    exact_fit = optimize_cost(
        slots, shape, stages, profile=profile, queries=queries,
        memory_budget=key_budget, intermediate_budget=tight, max_candidates=max_candidates,
    )
    assert all(c.memory.peak_bytes <= tight for c in exact_fit.frontier)

    if max_candidates is None:
        cert = certify(slots, shape, stages, memory_budget=key_budget, depth=depth, threads=1)
        cert_vectors = [counts_vector(w) for w in cert.frontier]
        for choice in result.frontier:
            vec = counts_vector(choice.plan)
            assert any(dominates(cv, vec) for cv in cert_vectors)

    work = PlanningWork()
    joint_plan = optimize_joint(
        slots, shape, stages, memory_budget=key_budget, depth=depth, threads=1, work=work,
    )
    edge_count = sum(map(len, stages))
    timed = estimate_time(joint_plan, profile, strategy="joint", edges=edge_count, work=work)
    assert timed.total_ms(queries) >= timed.fixed_ms

    a = TimeEstimate(
        data.ConsumeIntInRange(0, 10) / 2,
        data.ConsumeIntInRange(0, 10) / 2,
        data.ConsumeIntInRange(0, 10) / 2,
    )
    b = TimeEstimate(
        data.ConsumeIntInRange(0, 10) / 2,
        data.ConsumeIntInRange(0, 10) / 2,
        data.ConsumeIntInRange(0, 10) / 2,
    )
    first = a.first_faster_than(b)
    fixed_a = Fraction(str(a.planning_ms)) + Fraction(str(a.setup_ms))
    fixed_b = Fraction(str(b.planning_ms)) + Fraction(str(b.setup_ms))
    qa, qb = Fraction(str(a.query_ms)), Fraction(str(b.query_ms))
    if first is None:
        assert fixed_a + qa >= fixed_b + qb
        assert qa >= qb
    else:
        assert first >= 1
        assert fixed_a + first * qa < fixed_b + first * qb
        if first > 1:
            assert fixed_a + (first - 1) * qa >= fixed_b + (first - 1) * qb


def fuzz_precision(data):
    slots, shape, stages = make_small_workload(data, slot_choices=(4, 8), max_stages=2, max_edges=4)
    depth = max(2, 2 * len(stages) - 1)
    capacity = data.ConsumeIntInRange(0, min(2, slots - 1))
    key_budget = budget(slots, capacity, depth=depth)
    low = data.ConsumeIntInRange(30, 48)
    high = data.ConsumeIntInRange(low, min(52, low + 6))
    max_error = data.PickValueInList([1e-2, 1e-5, 1e-9, 1e-20])
    queries = data.ConsumeIntInRange(1, 4)
    hoisted = data.PickValueInList([None, True, False])
    result = optimize_precision(
        slots, shape, stages,
        memory_budget=key_budget, max_error=max_error, depth=depth,
        scale_range=(low, high), queries=queries, hoisted=hoisted, threads=1,
    )
    encoded = json.dumps(result.to_dict(), allow_nan=False)
    assert isinstance(json.loads(encoded), dict)
    if not result.feasible:
        assert result.selected is None
        assert result.frontier == ()
        assert result.diagnostics is not None
        if result.diagnostics.reason == "max_error_exceeded":
            assert result.diagnostics.best_achievable_error is not None
            assert result.diagnostics.best_achievable_error > max_error
            assert result.diagnostics.bit_shortfall is not None
            assert result.diagnostics.bit_shortfall > 0.0
        return

    assert result.selected == result.frontier[0]
    assert result.diagnostics is None
    points = []
    for choice in result.frontier:
        assert choice.plan.estimate.rss_bytes <= key_budget
        assert choice.precision.feasible
        assert choice.precision.max_error <= max_error
        assert choice.scale_bits == choice.plan.estimate.scale_bits
        if hoisted is not None:
            assert choice.hoisted is hoisted
        usage = estimate_memory(choice.plan, schedule=choice.precision.schedule)
        assert choice.memory == usage
        verify_joint_execution(choice.plan, stages)
        points.append((
            choice.total_cost,
            choice.plan.estimate.rss_bytes,
            choice.memory.peak_bytes,
            choice.precision.max_error,
        ))
    assert points == sorted(points)
    for i, left in enumerate(points):
        for j, right in enumerate(points):
            if i != j:
                assert not dominates(left, right)


def fuzz_cli(data):
    slots = data.ConsumeIntInRange(-2, 18)
    radix = data.ConsumeIntInRange(-2, 8)
    offset = data.ConsumeInt(2)
    argv = ["rotkey", "--slots", str(slots), "--radix", str(radix), "--json", str(offset)]
    valid = slots in (2, 4, 8, 16) and radix >= 2
    output = StringIO()
    with patch.object(sys, "argv", argv), redirect_stdout(output), redirect_stderr(StringIO()):
        try:
            main()
        except SystemExit as error:
            assert not valid and error.code == 2
            return
    assert valid
    result = json.loads(output.getvalue())
    assert sum(result["paths"][0]) % slots == offset % slots


def fuzz_cli_subcommands(data):
    subcommand = data.PickValueInList(["optimize", "joint", "joint_cost", "precision"])
    expected_exit = None
    with TemporaryDirectory() as tmp:
        workload_path = Path(tmp, "workload.json")
        if subcommand == "optimize":
            if data.ConsumeBool():
                rows = [
                    {"offset": data.ConsumeInt(1), "frequency": data.ConsumeIntInRange(1, 10)}
                    for _ in range(data.ConsumeIntInRange(1, 5))
                ]
                workload_path.write_text(json.dumps(rows), encoding="utf-8")
                budget_arg = data.PickValueInList(["0", "5MiB", "16MiB", "bad"])
            else:
                workload_path.write_text(data.ConsumeUnicodeNoSurrogates(24), encoding="utf-8")
                budget_arg = "16MiB"
            argv = [
                "rotkey", "optimize", "--slots", "8", "--threads", "1",
                "--memory-budget", budget_arg, "--workload", str(workload_path), "--json",
            ]
        elif subcommand == "precision":
            if data.ConsumeBool():
                slots, shape, stages = make_small_workload(data, slot_choices=(4, 8), max_stages=1, max_edges=3)
                payload = {"shape": list(shape), "stages": [[list(e) for e in s] for s in stages]}
                workload_path.write_text(json.dumps(payload), encoding="utf-8")
                budget_arg = data.PickValueInList(["1MiB", "48MiB"])
                max_err = data.PickValueInList(["1e-4", "1e-25"])
                out_flag = data.PickValueInList(["--json", "--plan-json"])
                needs_key = any(d != s for stage in stages for d, s in stage)
                expected_exit = 1 if (max_err == "1e-25" or (needs_key and budget_arg == "1MiB")) else 0
            else:
                slots = 8
                budget_arg = "48MiB"
                max_err = "1e-4"
                out_flag = "--json"
                expected_exit = 2
                workload_path.write_text(data.ConsumeUnicodeNoSurrogates(24), encoding="utf-8")
            argv = [
                "rotkey", "precision", "--slots", str(slots), "--threads", "1",
                "--memory-budget", budget_arg, "--max-error", max_err,
                "--workload", str(workload_path), out_flag,
            ]
        else:
            if data.ConsumeBool():
                slots, shape, stages = make_small_workload(data, slot_choices=(4, 8), max_stages=1, max_edges=4)
                payload = {"shape": list(shape), "stages": [[list(e) for e in s] for s in stages]}
                workload_path.write_text(json.dumps(payload), encoding="utf-8")
                budget_arg = data.PickValueInList(["1MiB", "16MiB", "48MiB"])
                needs_key = any(d != s for stage in stages for d, s in stage)
                expected_exit = 1 if needs_key and budget_arg == "1MiB" else 0
            else:
                slots = 8
                expected_exit = 2
                workload_path.write_text(data.ConsumeUnicodeNoSurrogates(24), encoding="utf-8")
                budget_arg = "16MiB"
            argv = [
                "rotkey", "joint", "--slots", str(slots), "--threads", "1",
                "--memory-budget", budget_arg, "--workload", str(workload_path), "--json",
            ]
            if subcommand == "joint_cost":
                profile_path = Path(tmp, "profile.json")
                ring = estimate_ckks(plan(slots, [0]), depth=2, threads=1).ring_dimension
                base = PlanningTiming(1, 0, 0, 0)
                prof = TimeProfile(
                    "fuzz", slots, ring, 2, 50, 1, base, base,
                    0, 3, 0, 0, 0, (StageTiming(1, 1, 0),),
                )
                profile_path.write_text(json.dumps(asdict(prof)), encoding="utf-8")
                queries = data.ConsumeIntInRange(0, 4)
                if queries == 0:
                    expected_exit = 2
                argv.extend(["--profile", str(profile_path), "--queries", str(queries)])

        output, errors = StringIO(), StringIO()
        with patch.object(sys, "argv", argv), redirect_stdout(output), redirect_stderr(errors):
            try:
                main()
            except SystemExit as error:
                assert "Traceback" not in errors.getvalue()
                if subcommand == "optimize" and error.code == 1:
                    parsed = json.loads(output.getvalue())
                    assert not parsed["feasible"]
                elif subcommand == "precision" and error.code == 1 and "--json" in argv:
                    parsed = json.loads(output.getvalue())
                    assert not parsed["feasible"]
                    assert parsed["diagnostics"] is not None
                else:
                    assert error.code == (2 if subcommand == "optimize" else expected_exit)
                    assert output.getvalue() == ""
                return
        assert expected_exit in (None, 0)
        parsed = json.loads(output.getvalue())
        assert isinstance(parsed, dict)


@atheris.instrument_func
def fuzz_one(data):
    provider = atheris.FuzzedDataProvider(data)
    target = provider.PickValueInList([
        fuzz_plan,
        fuzz_optimize,
        fuzz_joint,
        fuzz_certified_and_cross_validate,
        fuzz_cost_and_timing,
        fuzz_precision,
        fuzz_cli,
        fuzz_cli_subcommands,
    ])
    target(provider)


if __name__ == "__main__":
    atheris.Setup(sys.argv, fuzz_one)
    atheris.Fuzz()
