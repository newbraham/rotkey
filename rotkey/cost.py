from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cache
from itertools import chain, combinations, pairwise
from math import gcd

from rotkey import PlanningWork, optimize
from rotkey._ckks import _estimate_for_keys
from rotkey._search import MAX_STEPS, InfeasibleError, StepLimitError
from rotkey.joint import (
    JointPlan, Stage, _checked_layouts, _connect, _edges, _from_paths,
    _key_sets, _long_chains, _shape, _signed,
)
from rotkey.memory import MemoryEstimate, estimate_memory
from rotkey.timing import (
    TimeEstimate, TimeProfile, _exact, _execution_costs, _positive_count, estimate_time,
)


@dataclass(frozen=True)
class CostChoice:
    plan: JointPlan
    time: TimeEstimate
    memory: MemoryEstimate
    strategy: str


@dataclass(frozen=True)
class CostResult:
    selected: CostChoice
    frontier: tuple[CostChoice, ...]
    planning_ms: float


def _chains(slots, groups, work):
    for reverse in (False, True):
        stages = []
        for group in groups:
            targets = sorted(set(group) - {0}, reverse=reverse)
            steps = tuple((b, a, _signed(b - a, slots)) for a, b in pairwise([0, *targets]))
            work.tree_edges += len(steps)
            work.tree_visits += len(steps) + 1
            stages.append(Stage(group, steps))
        yield tuple(stages)


def _keys(slots, groups, base, capacity):
    if slots <= 8:
        steps = [k for k in range(1 - slots // 2, slots // 2 + 1) if k]
        for width in range(1, capacity + 1):
            yield from combinations(steps, width)
        return

    gaps = Counter()
    for group in groups:
        points = sorted({0, *group})
        for a, b in pairwise([*points, slots]):
            if b - a < slots:
                gaps.update((_signed(b - a, slots), _signed(a - b, slots)))
    popular = [k for k, _ in gaps.most_common(capacity)]
    for key in popular[:4]:
        yield (key,)
    for width in (2, len(popular) // 2, len(popular)):
        if 0 < width <= len(popular):
            yield tuple(sorted(popular[:width]))
    if base is not None and len(base.keys) < len(set(base.offsets) - {0}):
        yield from _key_sets(slots, groups, base.keys)


def _used(trees):
    return tuple(sorted({key for stage in trees for _, _, key in stage.steps}))


def _candidates(slots, groups, compact, capacity, settings, work):
    weights = Counter(x for group in groups for x in group)
    if capacity == 1 and slots * len(weights) > MAX_STEPS:
        for trees in _long_chains(slots, groups, weights):
            work.tree_edges += sum(len(t.steps) for t in trees)
            work.tree_visits += sum(len(t.steps) + 1 for t in trees)
            yield "joint", tuple(trees)
        return

    chains = [] if compact else list(_chains(slots, groups, work))
    base = None
    direct = len(weights.keys() - {0}) <= capacity
    if compact or direct or not any(len(_used(t)) <= capacity for t in chains):
        try:
            result = optimize(slots, weights, frequencies=weights.values(), work=work, **settings)
            base = result.plan
        except StepLimitError:
            pass
        if base is not None:
            paths = dict(zip(base.offsets, base.paths, strict=True))
            trees = tuple(_from_paths(slots, group, paths) for group in groups)
            yield "prefix" if compact else "joint", trees
    if not capacity:
        return

    for trees in chains or _chains(slots, groups, work):
        yield "joint", trees
        if slots > 8 and len(_used(trees)) == 1:
            return

    unit = gcd(slots, *weights)
    for keys in dict.fromkeys(_keys(slots, groups, base, capacity)):
        if unit % gcd(slots, *keys):
            continue
        trees = []
        for group in groups:
            stage_spare_steps = max(32, len(group))
            tree = _connect(slots, group, keys, stage_spare_steps, work)
            if tree is None:
                break
            trees.append(tree)
        else:
            yield "joint", tuple(trees)


def _cost_edges(size, stages, regular_cols, need_floor):
    edge_count = 0
    floors = [] if need_floor else None

    def counted(stage):
        nonlocal edge_count
        sources = defaultdict(set)
        identity = False
        for dest, source in stage:
            yield dest, source
            edge_count += 1
            if floors is not None:
                if dest == source:
                    identity = True
                else:
                    sources[dest].add(source)
        if floors is not None:
            rotations = max(map(len, sources.values()), default=0)
            floors.append((rotations, rotations + identity))

    edges = _edges(size, map(counted, stages), regular_cols=regular_cols)
    return edges, edge_count, floors


def _next_layout_floor(profile, counts, edge_count, queries):
    keys = int(any(rotations for rotations, _ in counts))
    setup, query = _execution_costs(profile, edge_count, keys, counts)
    rates = (profile.search or profile).joint
    extra = _exact(rates.layout_ms) + edge_count * _exact(rates.layout_edge_ms)
    return _exact(setup) + queries * _exact(query) + extra


def _dominates(a, b):
    return a[0] <= b[0] and a[1] <= b[1] and a[2] <= b[2]


def optimize_cost(
    slots: int, shape: tuple[int, int], stages: Iterable[Iterable[tuple[int, int]]], *,
    profile: TimeProfile, queries: int, memory_budget: int, intermediate_budget: int | None = None,
    layouts: Iterable[Iterable[int]] | None = None, max_candidates: int | None = None,
) -> CostResult:
    """Minimize predicted total time within separate key RSS and ciphertext budgets.

    The frontier contains one plan per nondominated (time, key bytes, peak bytes)
    triple among the candidates examined. Ties prefer fewer key bytes, then
    fewer intermediate bytes, then the first plan generated. Custom layouts
    replace the default layouts. Set max_candidates=1 to try just the first
    candidate, normally the compact prefix plan. The limit counts distinct
    plans that fit the key budget, including those over the intermediate budget.

    Above eight slots, the uncapped default search stops when even an
    ideal layout cannot repay the cost of scanning another layout.
    The joint search includes the prefix pass. Every alternative pays for all
    distinct layouts scanned and the same accumulated search work.
    """
    if not isinstance(profile, TimeProfile):
        raise TypeError("profile must be a TimeProfile")
    rows, cols = _shape(slots, shape)
    if slots != profile.slots:
        raise ValueError("profile slots do not match the plan")
    _positive_count("queries", queries)
    if max_candidates is not None:
        _positive_count("max_candidates", max_candidates)
    budgets = {"memory_budget": memory_budget}
    if intermediate_budget is not None:
        budgets["intermediate_budget"] = intermediate_budget
    for name, value in budgets.items():
        if type(value) is not int:
            raise TypeError(f"{name} must be an integer number of bytes")
        if value < 0:
            raise ValueError(f"{name} must be nonnegative")

    settings = dict(depth=profile.depth, scale_bits=profile.scale_bits,
                    ring_dimension=profile.ring_dimension, threads=profile.threads)

    @cache
    def estimate(n):
        return _estimate_for_keys(slots, n, **settings)

    if estimate(0).threads != profile.threads:
        raise ValueError(
            f"effective threads ({estimate(0).threads}) do not match profile threads "
            f"({profile.threads}); check OMP_THREAD_LIMIT"
        )
    edges, edge_count, floors = _cost_edges(
        rows * cols, stages, regular_cols=cols if layouts is None else None,
        need_floor=layouts is None and slots > 8 and max_candidates is None,
    )
    if len(edges) != len(profile.stages):
        raise ValueError("profile must match the plan's stage count")
    if profile.depth < 2 * len(edges) - 1:
        raise ValueError("insufficient depth for mask products and interstage squares")
    layout_candidates = _checked_layouts(slots, rows, cols, layouts)
    first_layout = next(layout_candidates, None)
    if first_layout is None:
        raise ValueError("provide at least one layout")
    floor = None
    if floors is not None:
        floor = _next_layout_floor(profile, floors, edge_count, queries)

    frontier = {}
    work = PlanningWork()
    scanned = examined = 0
    compact = tuple(range(rows * cols))
    for layout in chain((first_layout,), layout_candidates):
        scanned += 1
        groups = [tuple(sorted({(layout[s] - layout[d]) % slots for d, s in stage}))
                  for stage in edges]
        targets = set().union(*groups) - {0}
        capacity, upper = 0, len(targets) + 1
        while upper - capacity > 1:
            mid = (capacity + upper) // 2
            if estimate(mid).rss_bytes <= memory_budget:
                capacity = mid
            else:
                upper = mid
        if targets and not capacity:
            raise InfeasibleError("memory budget cannot fit a rotation key")
        seen = set()
        candidates = _candidates(slots, groups, layout == compact, capacity,
                                 dict(settings, memory_budget=memory_budget), work)
        for strategy, trees in candidates:
            if trees in seen:
                continue
            seen.add(trees)
            calls = sum(len(stage.steps) for stage in trees)
            keys = _used(trees)
            if calls > MAX_STEPS or estimate(len(keys)).rss_bytes > memory_budget:
                continue
            examined += 1
            plan = JointPlan(slots, layout, keys, estimate(len(keys)), calls, trees)
            memory = estimate_memory(plan)
            if intermediate_budget is None or memory.peak_bytes <= intermediate_budget:
                time = estimate_time(plan, profile, strategy=strategy, edges=edge_count)
                total = _exact(time.setup_ms) + queries * _exact(time.query_ms)
                point = (total, plan.estimate.rss_bytes, memory.peak_bytes)
                if not any(_dominates(p, point) for p in frontier):
                    frontier = {p: c for p, c in frontier.items() if not _dominates(point, p)}
                    frontier[point] = CostChoice(plan, time, memory, strategy)
            if examined == max_candidates:
                break
        if examined == max_candidates:
            break
        if floor is not None and frontier and min(frontier)[0] <= floor:
            break

    if not frontier:
        raise InfeasibleError("no plan fits the budgets and planning limits")
    choices = [frontier[p] for p in sorted(frontier)]
    first = choices[0]
    policy = first.strategy if scanned == 1 and max_candidates == 1 else "joint"
    planning = estimate_time(first.plan, profile, strategy=policy, edges=edge_count,
                             layouts=scanned, work=work).planning_ms
    result = tuple(replace(c, time=replace(c.time, planning_ms=planning)) for c in choices)
    return CostResult(result[0], result, planning)
