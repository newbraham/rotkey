"""Profile-free heuristic for shared CKKS rotations."""

from bisect import bisect_right
from collections import Counter
from collections.abc import Iterable
from fractions import Fraction
from functools import cache
from itertools import chain, pairwise
from math import gcd

from rotkey._ckks import _estimate_for_keys
from rotkey._objective import count_vector, rational
from rotkey._search import MAX_STEPS, InfeasibleError, StepLimitError
from rotkey.joint import JointPlan, Stage, _checked_layouts, _edges, _layouts, _shape, _signed


_POPULAR_GENERATORS = 8


def _direct(slots, groups):
    for group in groups:
        yield Stage(group, tuple((x, 0, _signed(x, slots)) for x in group if x))


def _outward(slots, group):
    for direction in (1, -1):
        parent = 0
        for child in (group if direction > 0 else reversed(group)):
            if direction * _signed(child, slots) > 0:
                yield child, parent, _signed(child - parent, slots)
                parent = child


def _walk(slots, groups, direction, rows, paths):
    for group, row in zip(groups, rows):
        parent = 0
        steps = []
        for gap in row:
            for jump, count in paths[gap]:
                key = _signed(jump * direction, slots)
                for _ in range(count):
                    child = (parent + key) % slots
                    steps.append((child, parent, key))
                    parent = child
        yield Stage(group, tuple(steps))


def _strides(gaps, capacity):
    if len(gaps) <= capacity:
        yield sorted(gaps)
    else:
        popular = [g for g, _ in gaps.most_common(capacity) if g != 1]
        yield sorted([1, *popular[:capacity - 1]])

    bits = max(gaps).bit_length()
    if bits > capacity and bits % capacity:
        yield [1 << (i * bits // capacity) for i in range(capacity)]
    for width in range((bits + capacity - 1) // capacity, bits):
        yield [1 << bit for bit in range(0, bits, width)]


def _split(gap, strides):
    while gap:
        jump = strides[bisect_right(strides, gap) - 1]
        count, gap = divmod(gap, jump)
        yield jump, count


def _gap_paths(gaps, capacity):
    """Spend spare keys on gaps with the largest weighted savings."""
    for strides in _strides(gaps, capacity):
        paths = {g: tuple(_split(g, strides)) for g in gaps}
        yield paths
        spare = capacity - len(strides)
        if spare and len(gaps) > capacity:
            savings = Counter({g: gaps[g] * (sum(n for _, n in path) - 1)
                               for g, path in paths.items()})
            shortcuts = {g: ((g, 1),) for g, _ in savings.most_common(spare)}
            yield paths | shortcuts


def _candidates(slots, groups, targets, capacity, minimum, prices):
    if len(targets) <= capacity:
        yield targets, minimum, _direct(slots, groups)
    if len(targets) < 2:
        return

    unit = gcd(slots, *targets)
    period = slots // unit
    popular = Counter()
    for group, price in zip(groups, prices):
        popular.update(dict.fromkeys((x for x in group if (x // unit) % 2), price))
    for key in dict.fromkeys((unit, -unit, *(x for x, _ in popular.most_common(_POPULAR_GENERATORS)))):
        inverse = pow(key // unit, -1, period)
        calls = tuple(max((x // unit * inverse) % period for x in group) for group in groups)
        rows = [(n,) for n in calls]
        paths = {n: ((1, n),) for n in calls}
        yield (key,), calls, _walk(slots, groups, key, rows, paths)
    if capacity == 1:
        return

    keys = {k for group in groups for _, _, k in _outward(slots, group)}
    if len(keys) <= capacity:
        yield keys, minimum, (Stage(g, tuple(_outward(slots, g))) for g in groups)

    for direction in (unit, -unit):
        rows = []
        for group in groups:
            ordered = group if direction > 0 else reversed(group)
            points = (x // direction % period for x in ordered if x)
            rows.append(tuple(b - a for a, b in pairwise(chain((0,), points))))
        frequencies = [Counter(row) for row in rows]
        gaps = Counter()
        for freq, price in zip(frequencies, prices):
            gaps.update({g: count * price for g, count in freq.items()})
        for paths in _gap_paths(gaps, capacity):
            lengths = {g: sum(n for _, n in path) for g, path in paths.items()}
            calls = tuple(sum(count * lengths[g] for g, count in freq.items())
                          for freq in frequencies)
            keys = {jump * direction for path in paths.values() for jump, _ in path}
            yield keys, calls, _walk(slots, groups, direction, rows, paths)


def optimize_fast(
    slots: int, shape: tuple[int, int], stages: Iterable[Iterable[tuple[int, int]]], *,
    memory_budget: int, queries: int = 1, weights: Iterable[int | Fraction] | None = None,
    layouts: Iterable[Iterable[int]] | None = None, depth: int = 2, scale_bits: int = 50,
    ring_dimension: int | None = None, threads: int | None = None,
) -> JointPlan:
    """Find a heuristic plan under an estimated rotation-key RSS budget in bytes.

    Each stage lists row-major (destination, source) pairs. Weights price keys
    once, then rotations and masks per query for each stage, in order. Custom
    layouts replace the default compact and padded layouts.
    """
    choices, effective, estimate = _prepare(
        slots, shape, stages, memory_budget, queries, weights, layouts, depth, scale_bits,
        ring_dimension, threads,
    )
    return _fast_plan(slots, choices(), effective, estimate, memory_budget)


def _prepare(slots, shape, stages, memory_budget, queries, weights, layouts, depth, scale_bits,
             ring_dimension, threads, *, replay=False, min_depth=None):
    rows, cols = _shape(slots, shape)
    if type(memory_budget) is not int:
        raise TypeError("memory_budget must be an integer number of bytes")
    if memory_budget < 0:
        raise ValueError("memory_budget must be nonnegative")
    if type(queries) is not int:
        raise TypeError("queries must be an integer")
    if queries < 1:
        raise ValueError("queries must be positive")

    edges = _edges(rows * cols, stages, regular_cols=cols if layouts is None else None)
    if layouts is not None:
        candidates = _checked_layouts(slots, rows, cols, layouts)
        first = next(candidates, None)
        if first is None:
            raise ValueError("provide at least one layout")
        layouts = chain((first,), candidates)
    size = 1 + 2 * len(edges)
    prices = (1,) * size if weights is None else tuple(map(rational, weights))
    if len(prices) != size or any(price <= 0 for price in prices):
        raise ValueError(f"provide {size} positive weights")
    effective = (prices[0], *(price * queries for price in prices[1:]))

    @cache
    def estimate(width):
        return _estimate_for_keys(slots, width, depth, scale_bits, ring_dimension, threads)

    estimate(0)
    required_depth = 2 * len(edges) - 1 if min_depth is None else min_depth
    if depth < required_depth:
        if min_depth is None:
            raise ValueError("depth must be at least twice the stage count minus one")
        raise ValueError(f"depth must be at least {required_depth}")

    if replay and layouts is not None:
        layouts = tuple(layouts)

    def choices():
        candidates = _layouts(slots, rows, cols) if layouts is None else layouts
        for layout in candidates:
            groups = tuple(tuple(sorted({(layout[s] - layout[d]) % slots for d, s in stage}))
                           for stage in edges)
            yield layout, groups

    return choices, effective, estimate


def _capacity(targets, estimate, memory_budget):
    capacity, upper = 0, len(targets) + 1
    while upper - capacity > 1:
        mid = (upper + capacity) // 2
        if estimate(mid).rss_bytes <= memory_budget:
            capacity = mid
        else:
            upper = mid
    return capacity


def _fast_plan(slots, choices, effective, estimate, memory_budget):
    def rank(width, calls, masks):
        counts = count_vector(width, calls, masks)
        return sum(w * n for w, n in zip(effective, counts)), counts

    best = best_rank = None
    for layout, groups in choices:
        masks = tuple(map(len, groups))
        targets = set().union(*groups) - {0}
        minimum = tuple(len(g) - (0 in g) for g in groups)
        floor = rank(int(bool(targets)), minimum, masks)
        if sum(minimum) > MAX_STEPS or (best_rank is not None and floor >= best_rank):
            continue
        capacity = _capacity(targets, estimate, memory_budget)
        if targets and not capacity:
            raise InfeasibleError("no feasible rotation plan within the memory budget")
        for used, calls, trees in _candidates(
            slots, groups, targets, capacity, minimum, effective[1::2]
        ):
            if sum(calls) > MAX_STEPS:
                continue
            score = rank(len(used), calls, masks)
            if best_rank is None or score < best_rank:
                best_rank = score
                best = layout, used, sum(calls), trees
                if score == floor:
                    break

    if best is None:
        raise StepLimitError("no candidate fits the explicit step limit")
    layout, used, operations, trees = best
    keys = tuple(sorted(_signed(key, slots) for key in used))
    return JointPlan(slots, layout, keys, estimate(len(keys)), operations, tuple(trees))
