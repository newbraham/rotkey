"""Choose a static CKKS packing, shared keys and one rotation tree per input."""

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from heapq import heappop, heappush
from itertools import chain, combinations, pairwise
from math import comb, gcd
from typing import TypeVar

from rotkey import CKKSEstimate, PlanningWork, optimize
from rotkey._ckks import _estimate_for_keys, _validate_slots
from rotkey._search import MAX_STEPS, InfeasibleError, StepLimitError


T = TypeVar("T")
D = TypeVar("D")


@dataclass(frozen=True)
class Stage:
    offsets: tuple[int, ...]
    steps: tuple[tuple[int, int, int], ...]

    def rotations(
        self, value: T, rotate: Callable[[T, int], T], *,
        precompute: Callable[[T], D] | None = None,
        fast_rotate: Callable[[T, int, D], T] | None = None,
    ) -> Iterator[tuple[int, T]]:
        """Yield each requested left rotation once. Treat inputs as immutable.

        Supply both callbacks to share a decomposition among siblings.
        Both rotation callbacks receive signed keys.
        """
        if (precompute is None) != (fast_rotate is None):
            raise ValueError("provide both precompute and fast_rotate")
        digits: dict[int, D] = {}
        wanted = set(self.offsets)
        uses = Counter(parent for _, parent, _ in self.steps)
        live = {0: value}
        if 0 in wanted:
            yield 0, value
        del value
        for offset, parent, key in self.steps:
            if precompute is not None and uses[parent] > 1 and parent not in digits:
                digits[parent] = precompute(live[parent])
            if fast_rotate is not None and parent in digits:
                result = fast_rotate(live[parent], key, digits[parent])
            else:
                result = rotate(live[parent], key)
            uses[parent] -= 1
            if not uses[parent]:
                del live[parent]
                digits.pop(parent, None)
            if uses[offset]:
                live[offset] = result
            if offset in wanted:
                yield offset, result
            del result


@dataclass(frozen=True)
class JointPlan:
    slots: int
    layout: tuple[int, ...]
    keys: tuple[int, ...]
    estimate: CKKSEstimate
    operations: int
    stages: tuple[Stage, ...]


def _layouts(slots, rows, cols):
    if rows == 1 or cols == 1:
        size = rows * cols
        yield tuple(range(size))
        stride = 2
        while size > 1 and (size - 1) * stride < slots:
            yield tuple(range(0, size * stride, stride))
            stride *= 2
        return

    for major, minor, transpose in ((rows, cols, False), (cols, rows, True)):
        stride = minor
        while (major - 1) * stride + minor <= slots:
            yield tuple(c * stride + r if transpose else r * stride + c
                        for r in range(rows) for c in range(cols))
            stride = 1 << stride.bit_length()


def _signed(offset, slots):
    offset %= slots
    return offset - slots if offset > slots // 2 else offset


def _from_paths(slots, offsets, paths):
    seen = {0}
    steps = []
    for target in offsets:
        if target in seen:
            continue
        parent = 0
        for key in paths[target]:
            offset = (parent + key) % slots
            if offset not in seen:
                steps.append((offset, parent, key))
                seen.add(offset)
            parent = offset
    needed = set(offsets)
    tree = []
    for step in reversed(steps):
        child, parent, _ = step
        if child in needed:
            tree.append(step)
            needed.add(parent)
    return Stage(offsets, tuple(reversed(tree)))


def _connect(slots, offsets, keys, spare, work):
    """Grow a tree by attaching a closest missing target, reusing each branch."""
    missing = set(offsets) - {0}
    steps = []
    queue = [(0, 0, 0)]
    distance = {0: (0, 0)}
    previous = {}
    edges = 0
    width = len(keys)
    while missing and queue:
        cost, depth, offset = heappop(queue)
        if distance[offset] != (cost, depth):
            continue
        if cost > spare + 1:
            break
        if offset in missing:
            spare -= cost - 1
            missing.remove(offset)
            path = []
            while distance[offset][0]:
                parent, key = previous[offset]
                path.append((offset, parent, key))
                offset = parent
            steps.extend(reversed(path))
            for child, _, _ in path:
                child_depth = distance[child][1]
                distance[child] = (0, child_depth)
                heappush(queue, (0, child_depth, child))
            continue

        if edges + width > 250_000:
            break
        edges += width
        candidate = (cost + 1, depth + 1)
        for key in keys:
            child = (offset + key) % slots
            if child not in distance or candidate < distance[child]:
                distance[child] = candidate
                previous[child] = (offset, key)
                heappush(queue, (*candidate, child))
    if work is not None:
        work.tree_edges += edges
        work.tree_visits += len(distance)
    return None if missing else Stage(offsets, tuple(steps))


def _key_sets(slots, groups, keys):
    width = len(keys)
    if slots <= 256 and comb(slots - 1, width) <= 256:
        steps = (k for k in range(1 - slots // 2, slots // 2 + 1) if k)
        yield from combinations(steps, width)
        return

    yield keys
    gaps = Counter()
    for group in groups:
        points = sorted({0, *group})
        for left, right in pairwise(points + [slots]):
            if right - left < slots:
                gaps.update((_signed(right - left, slots), _signed(left - right, slots)))
    popular = [k for k, _ in gaps.most_common(width + 4)]
    if len(popular) >= width:
        yield tuple(sorted(popular[:width]))
    for gap in [k for k in popular if k not in keys][:3]:
        for old in keys[:2]:
            yield tuple(sorted(set(keys) - {old} | {gap}))


def _long_chains(slots, groups, weights):
    """Skip the expansion of independent paths when one key must serve all outputs."""
    unit = gcd(slots, *weights)
    period = slots // unit
    popular = [x if x <= slots // 2 else x - slots for x, _ in weights.most_common(8)
               if (x // unit) % 2]
    for key in dict.fromkeys((unit, -unit, *popular)):
        inverse = pow(key // unit, -1, period)
        lengths = [max((s // unit * inverse) % period for s in group) for group in groups]
        if sum(lengths) <= MAX_STEPS:
            yield [Stage(group, tuple(((i + 1) * key % slots, i * key % slots, key)
                                       for i in range(n)))
                   for group, n in zip(groups, lengths)]


def _trees(slots, groups, base, work):
    paths = dict(zip(base.offsets, base.paths))
    initial = tuple(_from_paths(slots, group, paths) for group in groups)
    yield initial
    if len(base.keys) == len(paths.keys() - {0}):
        return
    floor = sum(len(group) - (0 in group) for group in groups)
    limit = sum(len(tree.steps) for tree in initial) - floor
    for keys in dict.fromkeys(_key_sets(slots, groups, base.keys)):
        spare = limit
        trees = []
        for group in groups:
            tree = _connect(slots, group, keys, spare, work)
            if tree is None:
                break
            spare -= len(tree.steps) - len(group) + (0 in group)
            trees.append(tree)
        else:
            limit -= spare
            yield tuple(trees)


def _longest(stage):
    depth = {0: 0}
    for child, parent, _ in stage.steps:
        depth[child] = depth[parent] + 1
    return max(depth.values())


def _shape(slots, shape):
    _validate_slots(slots)
    rows, cols = shape
    if type(rows) is not int or type(cols) is not int:
        raise TypeError("shape must contain two integers")
    size = rows * cols
    if min(rows, cols) <= 0 or size > slots:
        raise ValueError("shape must be positive and fit in slots")
    return rows, cols


def _edges(size, stages, *, regular_cols=None):
    vector = regular_cols == 1 or regular_cols == size
    edges = []
    for stage in stages:
        group = []
        seen = set()
        for d, s in stage:
            if type(d) is not int or type(s) is not int:
                raise TypeError("edge indices must be integers")
            if not (0 <= d < size and 0 <= s < size):
                raise ValueError("edge index out of range")
            if regular_cols is not None:
                shift = s - d
                if not vector:
                    shift = shift, s // regular_cols - d // regular_cols
                if shift in seen:
                    continue
                seen.add(shift)
            group.append((d, s))
        edges.append(group)
    if not edges or not all(edges):
        raise ValueError("provide one or more nonempty stages")
    return edges


def _representative_edges_by_displacement(rows, cols, edges):
    row = [i // cols for i in range(rows * cols)]
    return [list({(s - d, row[s] - row[d]): (d, s) for d, s in stage}.values())
            for stage in edges]


def _checked_layouts(slots, rows, cols, layouts):
    if layouts is None:
        yield from _layouts(slots, rows, cols)
        return
    size = rows * cols
    seen = set()
    for candidate in layouts:
        layout = tuple(candidate)
        if any(type(i) is not int for i in layout):
            raise TypeError("slot indices must be integers")
        if (len(layout) != size or len(set(layout)) != size
                or any(i < 0 or i >= slots for i in layout)):
            raise ValueError("layout must assign a distinct slot to every logical item")
        if layout in seen:
            continue
        seen.add(layout)
        yield layout


def optimize_joint(
    slots: int, shape: tuple[int, int], stages: Iterable[Iterable[tuple[int, int]]], *,
    memory_budget: int, depth: int = 2, scale_bits: int = 50,
    ring_dimension: int | None = None, threads: int | None = None,
    layouts: Iterable[Iterable[int]] | None = None,
    work: PlanningWork | None = None,
) -> JointPlan:
    """Search for fewer rotations plus one plaintext mask per distinct stage offset.

    Pass row-major logical (destination, source) pairs per input. Pack logical
    item i at plan.layout[i]. Iterate plan.stages[i].rotations(ct, cc.EvalRotate)
    and apply your own mask for each returned offset, including zero.

    The search is heuristic. The byte budget covers estimated rotation-key
    RSS only. Custom layouts replace the compact and padded stride candidates.
    """
    rows, cols = _shape(slots, shape)
    if type(memory_budget) is not int:
        raise TypeError("memory_budget must be an integer number of bytes")
    if memory_budget < 0:
        raise ValueError("memory_budget must be nonnegative")

    def estimate(n):
        return _estimate_for_keys(slots, n, depth, scale_bits, ring_dimension, threads)

    estimate(0)
    edges = _edges(rows * cols, stages)
    candidates = _checked_layouts(slots, rows, cols, layouts)
    first_layout = next(candidates, None)
    if first_layout is None:
        raise ValueError("provide at least one layout")
    best = score = None
    for layout in chain((first_layout,), candidates):
        groups = [tuple(sorted({(layout[s] - layout[d]) % slots for d, s in stage}))
                  for stage in edges]
        masks = sum(map(len, groups))
        minimum = masks - sum(0 in group for group in groups)
        if score and (masks + minimum, minimum) > score[:2]:
            continue
        weights = Counter(x for offsets in groups for x in offsets)
        if minimum and estimate(1).rss_bytes > memory_budget:
            raise InfeasibleError("memory budget cannot fit a rotation key")
        if minimum and estimate(2).rss_bytes > memory_budget and slots * len(weights) > MAX_STEPS:
            plan_candidates = _long_chains(slots, groups, weights)
        else:
            try:
                base = optimize(
                    slots, weights, frequencies=weights.values(), memory_budget=memory_budget,
                    depth=depth, scale_bits=scale_bits, ring_dimension=ring_dimension,
                    threads=threads, work=work,
                ).plan
            except StepLimitError:
                continue
            plan_candidates = _trees(slots, groups, base, work)
        for trees in plan_candidates:
            calls = sum(len(stage.steps) for stage in trees)
            if calls > MAX_STEPS:
                continue
            used = tuple(sorted({key for stage in trees for _, _, key in stage.steps}))
            rank = calls + masks, calls, max(map(_longest, trees)), len(used)
            if score is None or rank < score:
                score = rank
                best = JointPlan(slots, layout, used, estimate(len(used)), calls, tuple(trees))
    if best is None:
        raise InfeasibleError("no layout fits the planning limits")
    return best
