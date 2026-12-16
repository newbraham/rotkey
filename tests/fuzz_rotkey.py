"""Fuzz rotation plans, memory budgets, shared rotations and CLI input validation."""

import json
import sys
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from unittest.mock import patch

import atheris

with atheris.instrument_imports(include=["rotkey"]):
    from rotkey import estimate_ckks, optimize, plan
    from rotkey.__main__ import main
    from rotkey.joint import optimize_joint


def check_paths(result, slots, offsets):
    assert result.slots == slots
    assert result.offsets == offsets
    for offset, path in zip(offsets, result.paths, strict=True):
        assert sum(path) % slots == offset % slots
    assert set(result.keys) == {step for path in result.paths for step in path}
    assert result.operations == sum(map(len, result.paths))


def fuzz_plan(data):
    slots = 1 << data.ConsumeIntInRange(1, 16)
    offsets = tuple(data.ConsumeInt(4) for _ in range(data.ConsumeIntInRange(1, 12)))
    radix = data.PickValueInList([None, 2, 3, 4, 8, 16])
    check_paths(plan(slots, offsets, radix=radix), slots, offsets)


def budget(slots, keys):
    return estimate_ckks(plan(slots, range(keys + 1)), threads=1).rss_bytes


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


def fuzz_joint(data):
    slots = data.PickValueInList([4, 8, 16])
    rows = data.ConsumeIntInRange(1, 4)
    cols = data.ConsumeIntInRange(1, slots // rows)
    size = rows * cols
    stages = [
        [(data.ConsumeIntInRange(0, size - 1), data.ConsumeIntInRange(0, size - 1))
         for _ in range(data.ConsumeIntInRange(1, 6))]
        for _ in range(data.ConsumeIntInRange(1, 2))
    ]
    capacity = data.ConsumeIntInRange(1, 2)
    limit = budget(slots, capacity)
    result = optimize_joint(slots, (rows, cols), stages, memory_budget=limit, threads=1)
    assert len(result.keys) <= capacity
    assert result.estimate == estimate_ckks(result, threads=1)
    assert result.estimate.rss_bytes <= limit
    layout = result.layout
    assert len(layout) == len(set(layout)) == size
    assert set(layout) <= set(range(slots))
    calls = []

    def rotate(values, key):
        calls.append(key)
        return values[key:] + values[:key]

    for stage, edges in zip(result.stages, stages, strict=True):
        expected = {(layout[src] - layout[dst]) % slots for dst, src in edges}
        for shift, values in stage.rotations(tuple(range(slots)), rotate):
            expected.remove(shift)
            assert values == tuple((i + shift) % slots for i in range(slots))
        assert not expected
    assert set(calls) == set(result.keys)
    assert len(calls) == result.operations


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


@atheris.instrument_func
def fuzz_one(data):
    provider = atheris.FuzzedDataProvider(data)
    target = provider.PickValueInList([fuzz_plan, fuzz_optimize, fuzz_joint, fuzz_cli])
    target(provider)


if __name__ == "__main__":
    atheris.Setup(sys.argv, fuzz_one)
    atheris.Fuzz()
