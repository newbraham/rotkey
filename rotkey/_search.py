from collections import Counter, deque
from itertools import combinations, cycle, pairwise, product
from math import comb, gcd, isqrt
from random import Random

from rotkey._native import UNAVAILABLE, shortest_native
from rotkey._work import PlanningWork


_MAX_EDGES = 1_000_000
MAX_STEPS = 1_000_000


class InfeasibleError(ValueError):
    """No plan satisfies the supplied budgets or planning limits."""


class StepLimitError(InfeasibleError):
    """The decomposed plan exceeds the explicit step limit."""


def _shortest(slots, weights, keys, limit=float("inf"), *, work=None):
    paths = shortest_native(slots, weights, keys, limit, work)
    if paths is not UNAVAILABLE:
        return paths
    previous = {0: 0}
    queue = deque([(0, 0)])
    missing = {shift % slots: weight for shift, weight in weights.items()}
    remaining = sum(missing.values())
    edges = 0
    width = len(keys)
    cost = calls = 0
    while queue and missing:
        start, depth = queue.popleft()
        if edges + width > _MAX_EDGES or cost + (depth + 1) * remaining > limit:
            break
        for key in keys:
            end = (start + key) % slots
            if end not in previous:
                previous[end] = key
                if end in missing:
                    calls += depth + 1
                    weight = missing.pop(end)
                    remaining -= weight
                    cost += weight * (depth + 1)
                    if cost > limit or calls > MAX_STEPS:
                        if work is not None:
                            work.bfs_edges += edges + keys.index(key) + 1
                        return None
                queue.append((end, depth + 1))
        edges += width
    if work is not None:
        work.bfs_edges += edges
    if missing:
        return None

    paths = {}
    for shift in weights:
        pos = shift % slots
        steps = []
        while pos:
            key = previous[pos]
            steps.append(key)
            pos = (pos - key) % slots
        paths[shift] = tuple(steps)
    return paths


def _rank(paths, weights):
    cost = sum(weights[s] * len(path) for s, path in paths.items())
    keys = {k for path in paths.values() for k in path}
    return cost, len(keys), tuple(sorted(keys))


def _digits(shift, bases):
    value, place = abs(shift), -1 if shift < 0 else 1
    path = {}
    for base in cycle(bases):
        value, digit = divmod(value, base)
        if digit:
            path[place * digit] = 1
        if not value:
            return path
        place *= base


def _stride(value, place, width):
    path = {}
    while value:
        value, digit = divmod(value, 1 << width)
        if digit:
            path[place] = digit
        place <<= width
    return path


def _radices(shifts, capacity):
    sample = sorted(shifts, key=abs)[:capacity + 1]
    upper = abs(sample[-1])
    cutoff = max(1024, isqrt(upper))
    if capacity >= cutoff:
        yield from range(17, min(upper, max(sample) - min(sample)) + 1)
        return
    yield from range(17, min(upper, cutoff) + 1)
    if upper <= cutoff:
        return

    deltas = {abs(s) for s in sample}
    deltas.update(abs(a - b) for a, b in combinations(sample, 2) if (a < 0) == (b < 0))
    yield from sorted({
        delta // q for delta in deltas
        for q in range(1, delta // (cutoff + 1) + 1) if delta % q == 0
    })


def _pitches(shifts, slots):
    sample = sorted([0, *sorted(shifts, key=abs)[:256]])
    gaps = Counter()
    for lag in range(1, min(len(sample), 33)):
        gaps.update(b - a for a, b in zip(sample, sample[lag:]))
    return [gap for gap, count in gaps.most_common(32) if 1 < gap <= slots // 2 and count > 1]


def _centered(shift, pitch, slots):
    remainder = (shift + pitch // 2) % pitch - pitch // 2
    multiple = (shift - remainder) % slots
    if multiple > slots // 2:
        multiple -= slots
    return {key: 1 for key in (remainder, multiple) if key}


def _blocks(points, step, slots, weights):
    points.sort()
    minimum = min(weights.values())
    hot = {s for _, s in points if s and weights[s] > minimum}
    half = slots // 2
    for depth in (2, 3):
        center = round(len(points) ** (1 / depth))
        for anchors in ([hot, set()] if hot else [set()]):
            best = None
            for width in range(max(2, center - 2), center + 3):
                span = width ** (depth - 1)
                anchor, key = points[0]
                rows = []
                keys = set()
                for index, shift in points:
                    if not shift or shift in anchors or index - anchor >= span:
                        anchor, key = index, shift
                    if not shift:
                        continue
                    high, low = divmod(index - anchor, width)
                    parts = (key, high * width * step, low * step)
                    path = Counter((k + half - 1) % slots - half + 1 for k in parts if k % slots)
                    keys.update(path)
                    rows.append((shift, path))
                if best is None or len(keys) < best[0]:
                    best = len(keys), rows
            yield best[1]


def _split_progressions(shifts, unit, slots, weights):
    gaps = Counter(b - a for a, b in pairwise(shifts) if b - a > unit)
    if not gaps:
        return
    pitch, count = gaps.most_common(1)[0]
    if count < 2:
        return
    small, large = [(0, 0)], [(0, 0)]
    for shift in shifts:
        if abs(shift) < pitch:
            small.append((shift // unit, shift))
            continue
        for value in (shift, shift + slots, shift - slots):
            if value % pitch == 0:
                large.append((value // pitch, shift))
                break
        else:
            return
    if len(small) > 1 and len(large) > 1:
        yield from product(
            _blocks(small, unit, slots, weights), _blocks(large, pitch, slots, weights)
        )


def _fits(shifts, radix, capacity):
    keys = set()
    for shift in shifts:
        value, place = abs(shift), -1 if shift < 0 else 1
        while value >= radix:
            value, digit = divmod(value, radix)
            if digit:
                keys.add(place * digit)
            place *= radix
        keys.add(value * place)
        if len(keys) > capacity:
            return False
    return True


def _swap_paths(slots, weights, capacity, pitches, work):
    if slots > 1 << 18 or not 6 <= capacity <= 128 or len(weights) > 4096:
        return None

    depth = 1
    while depth < 12 and comb(capacity + depth, depth) < 4 * slots:
        depth += 1
    if (depth + 4) * len(weights) > MAX_STEPS:
        return None
    mask = (1 << slots) - 1

    def extend_reachability(layers, key):
        key %= slots
        updated = [1]
        for layer in layers[1:]:
            prev = updated[-1]
            updated.append(layer | ((prev << key) & mask) | (prev >> (slots - key)))
        return updated

    rng = Random(0)
    shifts = sorted(weights)
    rng.shuffle(shifts)
    shifts.sort(key=weights.get, reverse=True)
    keys = shifts[:capacity]
    gaps = [k for p in pitches[:6] for k in (p, -p) if k > -slots // 2]
    trials = 32
    group_count = len(set(weights.values()))
    bits_per_swap = max(1024, slots) * depth * (capacity + trials * (1 + group_count))
    swaps = min(2 * capacity, (1 << 31) // bits_per_swap)
    groups = {}
    for s in shifts:
        w = weights[s] if swaps else 1
        groups[w] = groups.get(w, 0) | (1 << (s % slots))

    def score(layers):
        return sum(w * (layer & targets).bit_count()
                   for layer in layers[1:] for w, targets in groups.items())

    for i in range(swaps):
        j = capacity - 1 - i % capacity
        old = keys.pop(j)
        layers = [1] * (depth + 1)
        for key in keys:
            layers = extend_reachability(layers, key)
        options = gaps + rng.sample(shifts, min(trials - 1 - len(gaps), len(shifts)))
        candidates = [old] + [k for k in options if k not in keys]
        if work is not None:
            work.swap_layers += depth * (len(keys) + len(candidates) * (1 + len(groups)))
        choice = max(candidates, key=lambda k: score(extend_reachability(layers, k)))
        keys.insert(j, choice)

    if work is not None:
        work.swap_layers += (depth + 4) * len(keys)
    layers = [1] * (depth + 5)
    for key in keys:
        layers = extend_reachability(layers, key)
    if any(targets & ~layers[-1] for targets in groups.values()):
        return None

    def reached(row, pos):
        return row[pos // 8] & (1 << (pos % 8))

    rows = [layer.to_bytes(slots // 8, "little") for layer in layers[:-1]]
    paths = {}
    for s in shifts:
        pos = s % slots
        steps = []
        for row in reversed(rows):
            if not reached(row, pos):
                key = next(k for k in keys if reached(row, (pos - k) % slots))
                steps.append(key)
                pos = (pos - key) % slots
        paths[s] = tuple(steps)
    return paths


def search(
    slots: int, weights: dict[int, int], capacity: int, *, work: PlanningWork | None = None,
) -> tuple[dict[int, tuple[int, ...]], str]:
    if work is not None:
        work.searches += 1
        work.targets += len(weights)
    shifts = sorted(weights)
    edges = slots * capacity
    if edges <= _MAX_EDGES and comb(slots - 1, capacity) * edges <= _MAX_EDGES:
        steps = [k for k in range(1 - slots // 2, slots // 2 + 1) if k]
        candidates = (
            _shortest(slots, weights, keys, work=work)
            for keys in combinations(steps, capacity)
        )
        return min(filter(None, candidates), key=lambda p: _rank(p, weights)), "exact"

    best = None
    best_paths = {}
    result = None

    def consider(rows):
        nonlocal best, best_paths, result
        uses = Counter()
        paths = {}
        for shift, path in rows:
            uses.update(path.keys())
            if len(uses) > capacity:
                return
            paths[shift] = path

        savings = {s: weights[s] * (sum(paths[s].values()) - 1) for s in shifts}
        for shift in sorted(shifts, key=savings.get, reverse=True):
            if savings[shift] == 0:
                break
            previous = paths[shift]
            if shift not in uses and len(uses) == capacity and all(uses[k] > 1 for k in previous):
                continue
            for key in previous:
                uses[key] -= 1
                if not uses[key]:
                    del uses[key]
            paths[shift] = {shift: 1}
            uses[shift] += 1

        if sum(sum(path.values()) for path in paths.values()) > MAX_STEPS:
            return
        cost = sum(weights[s] * sum(paths[s].values()) for s in shifts)
        rank = cost, len(uses), tuple(sorted(uses))
        if best is None or rank < best:
            best, best_paths, result = rank, paths, None

    def consider_paths(paths):
        nonlocal best, result
        if paths is None:
            return
        rank = _rank(paths, weights)
        if best is None or rank < best:
            best, result = rank, paths

    def refine(keys):
        limit = best[0] if best else float("inf")
        consider_paths(_shortest(slots, weights, keys, limit, work=work))

    unit = gcd(slots, *shifts)
    period = slots // unit
    popular = sorted(shifts, key=weights.get, reverse=True)
    generators = [s for s in popular if (s // unit) % 2]
    for key in dict.fromkeys([unit, -unit, *generators[:8]]):
        inverse = pow(key // unit, -1, period)
        consider((s, {key: (s // unit * inverse) % period}) for s in shifts)

    bits = period.bit_length() - 1
    for width in range((bits + capacity - 1) // capacity, bits + 1):
        if width < bits:
            consider((s, _stride((s % slots) // unit, unit, width)) for s in shifts)
        if capacity > 1:
            consider((s, _stride(abs(s) // unit, unit if s > 0 else -unit, width)) for s in shifts)

    bases = [(base,) for base in range(2, 17)]
    bases.extend([(2, 3), (3, 2), (2, 4), (4, 2), (2, 8), (8, 2), (3, 5), (5, 3), (4, 8), (8, 4)])
    for pattern in bases:
        consider((s, _digits(s, pattern)) for s in shifts)

    if capacity > 1:
        hot = popular[:capacity]
        if gcd(slots, *hot) != unit:
            hot[-1] = generators[0]
        if best is not None:
            refine(best[2])
        refine(sorted(hot))
    if best is not None and capacity * (slots - 1) * edges <= _MAX_EDGES:
        for _ in range(2):
            current = best[2]
            unused = sorted(set(range(1 - slots // 2, slots // 2 + 1)) - {0, *current})
            for old in current:
                others = set(current) - {old}
                for new in unused:
                    keys = sorted(others | {new})
                    refine(keys)
            if best[2] == current:
                break

    floor = sum(weights.values()) + sum(weights[s] for s in popular[capacity:])
    previous = best
    if capacity > 1 and (best is None or best[0] > floor):
        pitches = _pitches(shifts, slots)
        for pitch in pitches:
            consider((s, _centered(s, pitch, slots)) for s in shifts)
            if best is not None and best[0] == floor:
                break
        for radix in _radices(shifts, capacity):
            if best is not None and best[0] == floor:
                break
            if work is not None:
                work.radix_trials += 1
            if _fits(shifts, radix, capacity):
                consider((s, _digits(s, (radix,))) for s in shifts)
        if best != previous and best[0] > floor:
            refine(best[2])

        if (best is None or best[0] > floor) and len(shifts) * 40 <= _MAX_EDGES:
            for small, large in _split_progressions(shifts, unit, slots, weights):
                consider(small + large)
                if best is not None and best[0] == floor:
                    break

        if best is None or best[0] > floor:
            consider_paths(_swap_paths(slots, weights, capacity, pitches, work))

    if result is not None:
        return result, "heuristic"
    if best is None:
        raise StepLimitError("plan exceeds one million explicit steps. Increase the memory budget")
    expanded = {
        s: tuple(k for k, count in path.items() for _ in range(count))
        for s, path in best_paths.items()
    }
    return expanded, "heuristic"
