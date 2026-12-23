"""Bounded CKKS rotation planning for independent price changes."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from fractions import Fraction
from functools import partial
from itertools import combinations
from math import gcd, inf
from typing import Literal

from rotkey._objective import count_vector, rational, stability_threshold
from rotkey._search import MAX_STEPS
from rotkey.certified import _minimum_stage, _rotation_bound
from rotkey.fast import _fast_plan, _prepare
from rotkey.joint import JointPlan, Stage, _signed


@dataclass(frozen=True)
class AdaptiveResult:
    """A feasible plan and the outcome of the stability search.

    Only weight uncertainty includes a limiting rival and its exact squared
    threshold. A search limit leaves stability unknown and the plan provisional.
    """

    selected: JointPlan
    reason: Literal["stable", "weight_uncertainty", "candidate_limit", "slot_limit"]
    examined: int
    rival: JointPlan | None = None
    radius_squared: Fraction | None = None

    @property
    def stable(self) -> bool | None:
        if self.reason == "stable":
            return True
        if self.reason == "weight_uncertainty":
            return False
        return None


def _counts(plan: JointPlan) -> tuple[int, ...]:
    return count_vector(len(plan.keys), (len(s.steps) for s in plan.stages),
                        (len(s.offsets) for s in plan.stages))


def _distances(period, opposite):
    if opposite and period > 2:
        half = period // 2
        for delta in range(1, half, 2):
            yield half - delta, half + delta
            yield half + delta, half + delta
    else:
        for distance in range(1, period, 2):
            yield distance, distance


def _single_keys(slots, groups, targets, minimum):
    unit = gcd(slots, *targets)
    period = slots // unit
    anchor = min(t for t in targets if (t // unit) % 2)
    stage = next(i for i, group in enumerate(groups) if anchor in group)
    opposite = slots - anchor in groups[stage]
    for distance, floor in _distances(period, opposite):
        lower = list(minimum)
        lower[stage] = max(lower[stage], floor)
        key = _signed(anchor * pow(distance, -1, period), slots)
        yield key, lower


def _one_key_calls(slots, groups, key):
    unit = gcd(slots, key)
    period = slots // unit
    inverse = pow(key // unit, -1, period)
    return tuple(max((x // unit * inverse) % period for x in group) for group in groups)


def _one_key_plan(slots, layout, groups, key, calls, estimate):
    trees = tuple(Stage(group, tuple(((i + 1) * key % slots, i * key % slots, key)
                                     for i in range(n)))
                  for group, n in zip(groups, calls))
    return JointPlan(slots, layout, (key,), estimate, sum(calls), trees)


def optimize_adaptive(
    slots: int, shape: tuple[int, int], stages: Iterable[Iterable[tuple[int, int]]], *,
    memory_budget: int, factor: int | Fraction, queries: int = 1,
    weights: Iterable[int | Fraction] | None = None, layouts: Iterable[Iterable[int]] | None = None,
    depth: int = 2, scale_bits: int = 50, ring_dimension: int | None = None,
    threads: int | None = None, max_candidates: int = 256,
    bound: Literal["path", "combined", "suffix"] = "path",
) -> AdaptiveResult:
    """Check a fast plan under independent price multipliers in [1/factor, factor].

    Supply the same workload, key RSS budget and relative prices as optimize_fast.
    max_candidates limits individual key sets examined after the initial plan.
    The initial pass reads all custom layouts and retains each distinct layout.
    Only workloads with at most 16 slots use exact multi-key search. Ties are stable.
    """
    factor = rational(factor)
    if factor < 1:
        raise ValueError("factor must be at least 1")
    if type(max_candidates) is not int:
        raise TypeError("max_candidates must be an integer")
    if max_candidates < 0:
        raise ValueError("max_candidates must be nonnegative")
    if bound not in ("path", "combined", "suffix"):
        raise ValueError("bound must be path, combined or suffix")

    choices, effective, estimate = _prepare(
        slots, shape, stages, memory_budget, queries, weights, layouts, depth, scale_bits,
        ring_dimension, threads, replay=True,
    )
    initial = _fast_plan(slots, choices(), effective, estimate, memory_budget)
    squared = factor * factor
    witnesses: dict[tuple[int, ...], Callable[[], JointPlan]] = {_counts(initial): lambda: initial}
    pending = set()
    examined = 0

    def best():
        return min(witnesses, key=lambda v: sum(w * n for w, n in zip(effective, v)))

    def covered(lower):
        return any(stability_threshold(effective, old, lower) >= squared for old in witnesses)

    def remember(counts, build):
        if covered(counts):
            return
        for old in tuple(witnesses):
            if stability_threshold(effective, counts, old) >= squared:
                del witnesses[old]
        witnesses[counts] = build

    for layout, groups in choices():
        masks = tuple(map(len, groups))
        minimum = tuple(len(group) - (0 in group) for group in groups)
        targets = set().union(*groups) - {0}
        base = count_vector(1, minimum, masks)
        if not targets or covered(base):
            continue
        if sum(minimum) > MAX_STEPS:
            pending.add(base)
            continue
        for key, lower in _single_keys(slots, groups, targets, minimum):
            if covered(count_vector(1, lower, masks)):
                break
            if examined == max_candidates:
                return AdaptiveResult(witnesses[best()](), "candidate_limit", examined)
            examined += 1
            calls = _one_key_calls(slots, groups, key)
            counts = count_vector(1, calls, masks)
            if sum(calls) > MAX_STEPS:
                pending.add(counts)
                continue
            remember(counts, partial(_one_key_plan, slots, layout, groups, key, calls, estimate(1)))

        for width in range(2, len(targets) + 1):
            base = count_vector(width, minimum, masks)
            if covered(base) or estimate(width).rss_bytes > memory_budget:
                break
            if slots > 16:
                pending.add(base)
                break
            generators = (k for k in range(1 - slots // 2, slots // 2 + 1) if k)
            for keys in combinations(generators, width):
                if examined == max_candidates:
                    return AdaptiveResult(witnesses[best()](), "candidate_limit", examined)
                examined += 1
                floors = tuple(_rotation_bound(slots, group, keys, bound=bound) for group in groups)
                if inf in floors or covered(count_vector(width, floors, masks)):
                    continue
                trees = tuple(_minimum_stage(slots, g, keys, f) for g, f in zip(groups, floors))
                if len({k for tree in trees for _, _, k in tree.steps}) < width:
                    continue
                calls = tuple(len(tree.steps) for tree in trees)
                counts = count_vector(width, calls, masks)
                if sum(calls) > MAX_STEPS:
                    pending.add(counts)
                    continue
                remember(counts, partial(JointPlan, slots, layout, keys, estimate(width), sum(calls), trees))
                if counts == base:
                    break

    selected = best()
    plan = witnesses[selected]()
    if any(not covered(lower) for lower in pending):
        return AdaptiveResult(plan, "slot_limit", examined)
    radius = squared
    rival = None
    for counts, build in witnesses.items():
        threshold = stability_threshold(effective, selected, counts)
        if threshold < radius:
            radius, rival = threshold, build
    if rival is None:
        return AdaptiveResult(plan, "stable", examined)
    return AdaptiveResult(plan, "weight_uncertainty", examined, rival(), radius)
