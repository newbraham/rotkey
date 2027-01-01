from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, fields
from fractions import Fraction
from math import gcd

from rotkey._objective import rational
from rotkey._search import MAX_STEPS
from rotkey.fast import _capacity, _direct, _fast_plan, _prepare
from rotkey.joint import JointPlan, Stage, _connect, _signed
from rotkey.levels import LevelSchedule


_MAX_RECONNECT_TARGETS = 128


@dataclass(frozen=True)
class HoistPrices:
    """Relative prices. A branch always pays one precompute and one hoisted fee per child."""

    key: int | Fraction = 1
    rotation: int | Fraction = 1
    precompute: int | Fraction = Fraction(1, 4)
    hoisted: int | Fraction = Fraction(3, 4)
    mask: int | Fraction = Fraction(1, 4)

    def __post_init__(self):
        for field in fields(self):
            price = rational(getattr(self, field.name))
            if price <= 0:
                raise ValueError(f"{field.name} must be positive")
            object.__setattr__(self, field.name, price)


@dataclass(frozen=True)
class HoistResult:
    plan: JointPlan
    setup: Fraction
    query: Fraction
    total: Fraction


def _cost(plan, prices, queries, stage_multipliers=None):
    setup = len(plan.keys) * prices.key
    if stage_multipliers is None:
        stage_multipliers = (Fraction(1),) * len(plan.stages)
    query = Fraction(0)
    for stage, weight in zip(plan.stages, stage_multipliers, strict=True):
        branches = shared = 0
        for count in Counter(parent for _, parent, _ in stage.steps).values():
            if count > 1:
                branches += 1
                shared += count
        stage_query = (
            prices.mask * len(stage.offsets)
            + prices.rotation * (len(stage.steps) - shared)
            + prices.precompute * branches
            + prices.hoisted * shared
        )
        query += weight * stage_query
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


def _symmetric_branches(slots, groups, width):
    available_keys = set()
    split_targets = []
    for group in groups:
        pos = sorted(_signed(x, slots) for x in group if x and _signed(x, slots) > 0)
        neg = sorted((_signed(x, slots) for x in group if x and _signed(x, slots) < 0), reverse=True)
        split_targets.append((pos, neg))
        for side in (pos, neg):
            previous = 0
            for child in side:
                available_keys.add(child - previous)
                if len(available_keys) > width:
                    return None
                previous = child

    trees = []
    for group, (pos, neg) in zip(groups, split_targets, strict=True):
        steps = []
        pos_parent = pos_prev = 0
        neg_parent = neg_prev = 0
        limit = max(len(pos), len(neg))
        for idx in range(limit):
            if idx < len(pos):
                signed_child = pos[idx]
                key = signed_child - pos_parent
                if key not in available_keys and len(available_keys) == width:
                    pos_parent = pos_prev
                    key = signed_child - pos_parent
                available_keys.add(key)
                steps.append((signed_child % slots, pos_parent % slots, key))
                pos_prev = signed_child
            if idx < len(neg):
                signed_child = neg[idx]
                key = signed_child - neg_parent
                if key not in available_keys and len(available_keys) == width:
                    neg_parent = neg_prev
                    key = signed_child - neg_parent
                available_keys.add(key)
                steps.append((signed_child % slots, neg_parent % slots, key))
                neg_prev = signed_child
        trees.append(Stage(group, tuple(steps)))
    return tuple(trees)


def _cardinal_key_sets(slots, groups, targets, capacity, stage_weights):
    if capacity < 2:
        return
    target_scores = Counter()
    diff_scores = Counter()
    for group, weight in zip(groups, stage_weights, strict=True):
        signed_pts = sorted({_signed(x, slots) for x in group} | {0})
        for pt in signed_pts:
            if pt:
                target_scores[pt] += weight
        if len(signed_pts) <= 64:
            for i, left in enumerate(signed_pts):
                for right in signed_pts[i + 1:]:
                    diff = right - left
                    if 0 < diff <= slots // 2:
                        diff_scores[diff] += weight
        else:
            for i in range(len(signed_pts) - 1):
                adj = signed_pts[i + 1] - signed_pts[i]
                if 0 < adj <= slots // 2:
                    diff_scores[adj] += weight
            for pt in signed_pts:
                if pt and abs(pt) <= slots // 2:
                    diff_scores[abs(pt)] += weight

    strides = sorted(
        {d for d in diff_scores} | {abs(k) for k in target_scores},
        key=lambda d: (
            -(diff_scores[d] + 2 * (target_scores[d] + target_scores[-d])),
            not (target_scores[d] > 0 and target_scores[-d] > 0),
            d,
        ),
    )
    has_pos = any(k > 0 for k in target_scores)
    has_neg = any(k < 0 for k in target_scores)
    seen = set()

    def emit(raw_keys):
        subset = tuple(sorted(set(raw_keys)))
        if 2 <= len(subset) <= capacity and subset not in seen:
            seen.add(subset)
            return subset
        return None

    if has_neg and strides:
        pairs = []
        for d in strides:
            candidates = (-d, d) if d < slots // 2 else (d,)
            if len(pairs) + len(candidates) <= capacity:
                pairs.extend(candidates)
            if len(pairs) >= capacity - 1:
                break
        if len(pairs) < capacity:
            for k, _ in sorted(target_scores.items(), key=lambda kv: (-kv[1], abs(kv[0]), kv[0])):
                if k not in pairs:
                    pairs.append(k)
                    if len(pairs) == capacity:
                        break
        subset = emit(pairs)
        if subset is not None:
            yield subset

    directed = []
    for d in strides:
        if d == slots // 2:
            if target_scores[d] or target_scores[-d]:
                directed.append(d)
        elif has_pos and has_neg:
            if target_scores[d] >= target_scores[-d] and d not in directed:
                directed.append(d)
            elif -d not in directed:
                directed.append(-d)
        elif has_neg:
            directed.append(-d)
        else:
            directed.append(d)
        if len(directed) == capacity:
            break
    subset = emit(directed)
    if subset is not None:
        yield subset

    if has_pos and has_neg:
        sym_targets = sorted(
            {abs(k) for k in target_scores if k in target_scores and -k in target_scores},
            key=lambda d: (-(target_scores[d] + target_scores[-d]), d),
        )
        sym_keys = []
        for d in sym_targets:
            pair = (-d, d) if d < slots // 2 else (d,)
            if len(sym_keys) + len(pair) <= capacity:
                sym_keys.extend(pair)
            if len(sym_keys) == capacity:
                break
        subset = emit(sym_keys)
        if subset is not None:
            yield subset

    if len(groups) > 1 and len(set(stage_weights)) > 1:
        heaviest_idx = max(range(len(groups)), key=lambda idx: (stage_weights[idx], -idx))
        heavy_targets = sorted(
            (_signed(k, slots) for k in groups[heaviest_idx] if k),
            key=lambda k: (abs(k), k),
        )
        picked = list(heavy_targets[:capacity])
        if len(picked) < capacity:
            for k, _ in sorted(target_scores.items(), key=lambda kv: (-kv[1], abs(kv[0]), kv[0])):
                if k not in picked:
                    picked.append(k)
                    if len(picked) == capacity:
                        break
        subset = emit(picked)
        if subset is not None:
            yield subset


def _schedules(slots, groups, targets, capacity, calls, fallback_keys, *, stage_weights=None):
    if stage_weights is None:
        weights = (Fraction(1),) * len(groups)
    else:
        weights = tuple(Fraction(w) for w in stage_weights)
    if capacity == len(targets):
        yield tuple(_direct(slots, groups))
    has_pos = any(_signed(x, slots) > 0 for x in targets)
    has_neg = any(_signed(x, slots) < 0 for x in targets)
    if 1 < capacity < len(targets) and calls <= _MAX_RECONNECT_TARGETS:
        popular = Counter()
        for group, weight in zip(groups, weights, strict=True):
            for k in group:
                if k:
                    popular[k] += weight
        ranked_popular = sorted(
            popular.items(),
            key=lambda item: (-item[1], abs(_signed(item[0], slots)), _signed(item[0], slots)),
        )
        keys = tuple(_signed(k, slots) for k, _ in ranked_popular[:capacity])
        unit = gcd(slots, *targets)
        subsets = [keys, fallback_keys, *_cardinal_key_sets(slots, groups, targets, capacity, weights)]
        for subset in dict.fromkeys(subsets):
            if len(subset) < 2 or unit % gcd(slots, *subset):
                continue
            trees = tuple(_connect(slots, g, subset, max(2, min(4, len(g))), None) for g in groups)
            if all(trees):
                yield trees

    width = 2
    while width <= capacity:
        for direction in (1, -1):
            trees = _branches(slots, groups, direction, width)
            if trees is not None:
                yield trees
        if has_pos and has_neg:
            trees = _symmetric_branches(slots, groups, width)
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
    schedule: LevelSchedule | None = None,
) -> HoistResult:
    """Minimize estimated setup plus queries times per-query cost heuristically.

    Inputs and the estimated rotation-key RSS budget follow optimize_fast.
    The search retains each distinct custom layout for its second pass.
    Prices are relative units. Scratch memory for decompositions is excluded.
    When schedule is provided, per-stage query costs scale by active Q limbs.
    """
    if not isinstance(prices, HoistPrices):
        raise TypeError("prices must be HoistPrices")
    min_depth = None
    if schedule is not None:
        if not isinstance(schedule, LevelSchedule):
            raise TypeError("schedule must be a LevelSchedule or None")
        if not schedule.feasible:
            raise ValueError("schedule is infeasible")
        if schedule.chain.depth != depth:
            raise ValueError("schedule depth does not match depth")
        if schedule.chain.scale_bits != scale_bits:
            raise ValueError("schedule scale_bits does not match scale_bits")
        min_depth = schedule.total_levels
    choices, weights, estimate = _prepare(
        slots, shape, stages, memory_budget, queries, None, layouts, depth, scale_bits,
        ring_dimension, threads, replay=True, min_depth=min_depth,
    )
    stage_count = (len(weights) - 1) // 2
    if schedule is not None:
        if len(schedule.stages) != stage_count:
            raise ValueError("schedule stage count does not match workload stage count")
        stage_multipliers = tuple(
            Fraction(st.input_limbs, schedule.chain.q_limbs) for st in schedule.stages
        )
    else:
        stage_multipliers = (Fraction(1),) * stage_count
    effective = (prices.key,) + tuple(
        item
        for weight in stage_multipliers
        for item in (prices.rotation * queries * weight, prices.mask * queries * weight)
    )
    incumbent = _fast_plan(slots, choices(), effective, estimate, memory_budget)
    best = _cost(incumbent, prices, queries, stage_multipliers)
    for layout, groups in choices():
        calls = sum(len(g) - (0 in g) for g in groups)
        if calls > MAX_STEPS or calls < 2:
            continue
        targets = set().union(*groups) - {0}
        capacity = _capacity(targets, estimate, memory_budget)

        for trees in _schedules(
            slots, groups, targets, capacity, calls, incumbent.keys,
            stage_weights=stage_multipliers,
        ):
            keys = tuple(sorted({k for tree in trees for _, _, k in tree.steps}))
            operations = sum(len(tree.steps) for tree in trees)
            plan = JointPlan(slots, layout, keys, estimate(len(keys)), operations, trees)
            candidate = _cost(plan, prices, queries, stage_multipliers)
            if candidate.total < best.total:
                best = candidate
    return best
