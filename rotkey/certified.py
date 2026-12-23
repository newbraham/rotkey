"""Exact static CKKS rotation planning for at most 16 slots."""

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
from itertools import chain, combinations
from math import comb, gcd, inf
from typing import Literal

from rotkey._ckks import _estimate_for_keys
from rotkey._search import InfeasibleError
from rotkey.joint import JointPlan, Stage, _checked_layouts, _edges, _shape, _signed


@dataclass(frozen=True)
class SearchStats:
    """Key sets per layout, classified before or during exact tree construction."""

    base_pruned: int
    strengthened_pruned: int
    infeasible: int
    solved: int

    @property
    def pruned(self) -> int:
        """Count candidates pruned by frontier dominance."""
        return self.base_pruned + self.strengthened_pruned


@dataclass(frozen=True)
class Certificate:
    """A Pareto frontier and the selected plan's multiplicative stability."""

    selected: JointPlan
    frontier: tuple[JointPlan, ...]
    radius_squared: Fraction | float
    rival: JointPlan | None
    stats: SearchStats
    weights: tuple[Fraction, ...]
    queries: int

    def stable(self, factor: int | Fraction) -> bool:
        """Check every independent weight multiplier in [1/factor, factor], including ties."""
        factor = _rational(factor)
        if factor < 1:
            raise ValueError("factor must be at least 1")
        return factor * factor <= self.radius_squared


def _rational(value: int | Fraction) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, Fraction)):
        raise TypeError("weights and factors must be integers or fractions")
    return Fraction(value)


def _suffix_height(slots: int, targets: set[int], keys: tuple[int, ...]) -> int:
    owners = {target: target for target in targets}
    frontier = list(targets)
    height = 1
    while frontier:
        next_frontier = []
        for child in frontier:
            owner = owners[child]
            for key in keys:
                parent = (child - key) % slots
                if parent == 0:
                    return height
                if parent in owners:
                    if owners[parent] != owner:
                        return height
                else:
                    owners[parent] = owner
                    next_frontier.append(parent)
        frontier = next_frontier
        height += 1
    raise AssertionError("reachable targets must lead back to the root")


def _rotation_bound(
    slots: int, offsets: Iterable[int], keys: tuple[int, ...], *, bound: str
) -> int | float:
    targets = set(offsets) - {0}
    if not targets:
        return 0
    period_divisor = gcd(slots, *keys)
    if any(target % period_divisor for target in targets):
        return inf

    terminals = targets | {0}
    distance = [slots] * slots
    distance[0] = 0
    queue = deque([0])
    while queue:
        parent = queue.popleft()
        for key in keys:
            child = (parent + key) % slots
            auxiliary = child not in terminals
            cost = distance[parent] + auxiliary
            if cost < distance[child]:
                distance[child] = cost
                if auxiliary:
                    queue.append(child)
                else:
                    queue.appendleft(child)

    path = max(distance[target] for target in targets)
    if bound == "path" or len(targets) == 1 or len(keys) == 1:
        return len(targets) + path

    used_parents = terminals.copy()
    packed = 0
    for target in sorted(targets):
        parents = {(target - key) % slots for key in keys}
        if parents.isdisjoint(used_parents):
            used_parents.update(parents)
            packed += 1
    combined = len(targets) + max(packed, path)
    if bound == "suffix" and packed == len(targets):
        return max(combined, len(targets) * _suffix_height(slots, targets, keys))
    return combined


def _minimum_stage(
    slots: int, offsets: tuple[int, ...], keys: tuple[int, ...], floor: int
) -> Stage:
    required = {0, *offsets}
    optional = sorted(set(range(slots)) - required)
    for size in range(floor - len(required) + 1, len(optional) + 1):
        for auxiliaries in combinations(optional, size):
            unseen = (required - {0}).union(auxiliaries)
            queue = deque([0])
            steps = []
            while queue:
                parent = queue.popleft()
                for key in keys:
                    child = (parent + key) % slots
                    if child in unseen:
                        unseen.remove(child)
                        queue.append(child)
                        steps.append((child, parent, key))
            if not unseen:
                return Stage(offsets, tuple(steps))
    raise AssertionError("reachable targets have no rotation tree")


def _counts(width: int, rotations: Iterable[int], masks: Iterable[int]) -> tuple[int, ...]:
    return (width, *(count for stage in zip(rotations, masks) for count in stage))


def _dominates(left: tuple[int, ...], right: tuple[int, ...]) -> bool:
    return all(a <= b for a, b in zip(left, right))


def certify(
    slots: int, shape: tuple[int, int], stages: Iterable[Iterable[tuple[int, int]]], *,
    memory_budget: int, queries: int = 1, weights: Iterable[int | Fraction] | None = None,
    layouts: Iterable[Iterable[int]] | None = None, depth: int = 2, scale_bits: int = 50,
    ring_dimension: int | None = None, threads: int | None = None,
    bound: Literal["path", "combined", "suffix"] = "path",
) -> Certificate:
    """Certify plans for row-major logical (destination, source) pairs per stage.

    The budget covers estimated rotation-key RSS in bytes. Custom layouts
    replace the compact and padded strides used by optimize_joint. Weights
    follow (keys, first-stage rotations, first-stage masks, ...). Each
    query invokes every stage, so only the key weight is independent of queries.
    Allow at least 2 * len(stages) - 1 levels for masks and interstage squares.

    The path bound counts unavoidable intermediate rotations. The combined
    bound accounts for targets that need distinct intermediate parents.
    The suffix bound also checks for disjoint final segments of rotation paths.
    The frontier contains one executable witness per nondominated count vector,
    sorted by that vector. The first minimum-cost vector wins a center tie.
    A stable choice stays optimal, possibly tied, for every price in the box.
    This covers count costs, excluding ciphertext memory and wall-clock time.
    """
    rows, cols = _shape(slots, shape)
    if bound not in ("path", "combined", "suffix"):
        raise ValueError("bound must be path, combined or suffix")
    if slots > 16:
        raise ValueError("certification supports at most 16 slots")
    if type(memory_budget) is not int:
        raise TypeError("memory_budget must be an integer number of bytes")
    if memory_budget < 0:
        raise ValueError("memory_budget must be nonnegative")
    if type(queries) is not int:
        raise TypeError("queries must be an integer")
    if queries < 1:
        raise ValueError("queries must be positive")

    edges = _edges(rows * cols, stages)
    candidates = _checked_layouts(slots, rows, cols, layouts)
    first_layout = next(candidates, None)
    if first_layout is None:
        raise ValueError("provide at least one layout")

    dimensions = 1 + 2 * len(edges)
    center = (Fraction(1),) * dimensions if weights is None else tuple(map(_rational, weights))
    if len(center) != dimensions or any(weight <= 0 for weight in center):
        raise ValueError(f"provide {dimensions} positive weights")
    effective = (center[0], *(weight * queries for weight in center[1:]))

    empty_estimate = _estimate_for_keys(slots, 0, depth, scale_bits, ring_dimension, threads)
    if depth < 2 * len(edges) - 1:
        raise ValueError("depth must be at least twice the stage count minus one")
    estimates = (empty_estimate, *(
        _estimate_for_keys(slots, width, depth, scale_bits, ring_dimension, empty_estimate.threads)
        for width in range(1, slots)
    ))
    widths = [width for width, estimate in enumerate(estimates)
              if estimate.rss_bytes <= memory_budget]
    generators = tuple(sorted(_signed(offset, slots) for offset in range(1, slots)))

    frontier: dict[tuple[int, ...], JointPlan] = {}
    base_pruned = strengthened_pruned = infeasible = solved = 0
    for layout in chain((first_layout,), candidates):
        groups = tuple(tuple(sorted({(layout[src] - layout[dst]) % slots for dst, src in stage}))
                       for stage in edges)
        masks = tuple(map(len, groups))
        minimum = tuple(len(group) - (0 in group) for group in groups)
        targets = set().union(*groups) - {0}
        for width in widths:
            if width > len(targets):
                break
            base = _counts(width, minimum, masks)
            if any(_dominates(counts, base) for counts in frontier):
                base_pruned += comb(slots - 1, width)
                continue
            for i, keys in enumerate(combinations(generators, width)):
                bounds = tuple(_rotation_bound(slots, group, keys, bound=bound) for group in groups)
                if inf in bounds:
                    infeasible += 1
                    continue
                floors = tuple(map(int, bounds))
                lower_counts = _counts(width, floors, masks)
                if any(_dominates(counts, lower_counts) for counts in frontier):
                    strengthened_pruned += 1
                    continue

                solved += 1
                trees = tuple(_minimum_stage(slots, group, keys, floor)
                              for group, floor in zip(groups, floors))
                used = {key for stage in trees for _, _, key in stage.steps}
                if len(used) < width:
                    continue
                rotations = tuple(len(stage.steps) for stage in trees)
                counts = _counts(width, rotations, masks)
                if any(_dominates(old, counts) for old in frontier):
                    continue
                for old in tuple(frontier):
                    if _dominates(counts, old):
                        del frontier[old]
                frontier[counts] = JointPlan(slots, layout, keys, estimates[width],
                                             sum(rotations), trees)
                if _dominates(counts, base):
                    base_pruned += comb(slots - 1, width) - i - 1
                    break

    if not frontier:
        raise InfeasibleError("no feasible rotation plan within the memory budget")

    ordered = sorted(frontier)
    selected = min(ordered, key=lambda counts: sum(w * n for w, n in zip(effective, counts)))
    radius_squared = inf
    rival = None
    for counts in ordered:
        if counts == selected:
            continue
        difference = tuple(w * (b - a) for w, a, b in zip(effective, selected, counts))
        gain = sum(delta for delta in difference if delta > 0)
        loss = -sum(delta for delta in difference if delta < 0)
        rival_radius_squared = gain / loss
        if rival_radius_squared < radius_squared:
            radius_squared = rival_radius_squared
            rival = frontier[counts]

    return Certificate(frontier[selected], tuple(frontier[counts] for counts in ordered),
                       radius_squared, rival,
                       SearchStats(base_pruned, strengthened_pruned, infeasible, solved),
                       center, queries)
