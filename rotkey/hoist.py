from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, fields
from fractions import Fraction
from math import isfinite

from rotkey._search import MAX_STEPS
from rotkey.fast import _capacity, _direct, _fast_plan, _prepare
from rotkey.joint import JointPlan, Stage, _connect, _signed


_MAX_RECONNECT_TARGETS = 128


@dataclass(frozen=True)
class HoistPrices:
    """Relative prices. A branch always pays one precompute and one hoisted fee per child."""

    key: int | float | Fraction = 1
    rotation: int | float | Fraction = 1
    precompute: int | float | Fraction = 0.25
    hoisted: int | float | Fraction = 0.75
    mask: int | float | Fraction = 0.25

    def __post_init__(self):
        for field in fields(self):
            value = getattr(self, field.name)
            if isinstance(value, bool) or not isinstance(value, (int, float, Fraction)):
                raise TypeError(f"{field.name} must be an integer, float or fraction")
            if value <= 0 or (isinstance(value, float) and not isfinite(value)):
                raise ValueError(f"{field.name} must be finite and positive")
            price = Fraction(str(value)) if isinstance(value, float) else Fraction(value)
            object.__setattr__(self, field.name, price)


@dataclass(frozen=True)
class HoistResult:
    plan: JointPlan
    setup: Fraction
    query: Fraction
    total: Fraction


def _cost(plan, prices, queries):
    setup = len(plan.keys) * prices.key
    branches = shared = 0
    for stage in plan.stages:
        for count in Counter(parent for _, parent, _ in stage.steps).values():
            if count > 1:
                branches += 1
                shared += count
    query = (prices.mask * sum(len(stage.offsets) for stage in plan.stages)
             + prices.rotation * (plan.operations - shared)
             + prices.precompute * branches + prices.hoisted * shared)
    return HoistResult(plan, setup, query, setup + queries * query)


def _branches(slots, groups, direction, width):
    available_keys = set()
    ordered_targets = []
    for group in groups:
        row = [x for x in (group if direction > 0 else reversed(group)) if x]
        ordered_targets.append(row)
        previous_target = 0
        for child in row:
            available_keys.add(_signed(child - previous_target, slots))
            if len(available_keys) > width:
                return None
            previous_target = child

    trees = []
    for group, row in zip(groups, ordered_targets):
        steps = []
        parent = previous_target = 0
        for child in row:
            key = _signed(child - parent, slots)
            if key not in available_keys and len(available_keys) == width:
                parent = previous_target
                key = _signed(child - parent, slots)
            available_keys.add(key)
            steps.append((child, parent, key))
            previous_target = child
        trees.append(Stage(group, tuple(steps)))
    return tuple(trees)


def _schedules(slots, groups, targets, capacity, calls, fallback_keys):
    if capacity == len(targets):
        yield tuple(_direct(slots, groups))
    if 1 < capacity < len(targets) and calls <= _MAX_RECONNECT_TARGETS:
        popular = Counter(k for group in groups for k in group if k)
        keys = tuple(_signed(k, slots) for k, _ in popular.most_common(capacity))
        for subset in dict.fromkeys((keys, fallback_keys)):
            if len(subset) < 2:
                continue
            trees = tuple(_connect(slots, g, subset, 1, None) for g in groups)
            if all(trees):
                yield trees

    width = 2
    while width <= capacity:
        for direction in (1, -1):
            trees = _branches(slots, groups, direction, width)
            if trees is not None:
                yield trees
        if width == capacity:
            break
        width = min(2 * width, capacity)


def optimize_hoisted(
    slots: int, shape: tuple[int, int], stages: Iterable[Iterable[tuple[int, int]]], *,
    memory_budget: int, queries: int = 1, prices: HoistPrices = HoistPrices(),
    layouts: Iterable[Iterable[int]] | None = None, depth: int = 2, scale_bits: int = 50,
    ring_dimension: int | None = None, threads: int | None = None,
) -> HoistResult:
    """Minimize estimated setup plus queries times per-query cost heuristically.

    Inputs and the estimated rotation-key RSS budget follow optimize_fast.
    Prices are relative units. Scratch memory for decompositions is excluded.
    """
    if not isinstance(prices, HoistPrices):
        raise TypeError("prices must be HoistPrices")
    choices, _, estimate = _prepare(
        slots, shape, stages, memory_budget, queries, None, layouts, depth, scale_bits,
        ring_dimension, threads,
    )
    choices = tuple(choices)
    stage_count = len(choices[0][1])
    effective = (prices.key,) + (prices.rotation * queries, prices.mask * queries) * stage_count
    incumbent = _fast_plan(slots, choices, effective, estimate, memory_budget)
    best = _cost(incumbent, prices, queries)
    for layout, groups in choices:
        calls = sum(len(g) - (0 in g) for g in groups)
        if calls > MAX_STEPS or calls < 2:
            continue
        targets = set().union(*groups) - {0}
        capacity = _capacity(targets, estimate, memory_budget)

        for trees in _schedules(slots, groups, targets, capacity, calls, incumbent.keys):
            keys = tuple(sorted({k for tree in trees for _, _, k in tree.steps}))
            operations = sum(len(tree.steps) for tree in trees)
            plan = JointPlan(slots, layout, keys, estimate(len(keys)), operations, trees)
            candidate = _cost(plan, prices, queries)
            if candidate.total < best.total:
                best = candidate
    return best
