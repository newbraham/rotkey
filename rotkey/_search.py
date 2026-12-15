from collections import Counter, deque
from itertools import combinations, cycle
from math import comb, gcd


_MAX_EDGES = 1_000_000
MAX_STEPS = 1_000_000


def _shortest(slots, weights, keys, limit=float("inf")):
    previous = {0: 0}
    queue = deque([(0, 0)])
    missing = {shift % slots: weight for shift, weight in weights.items()}
    cost = calls = 0
    while queue and missing:
        start, depth = queue.popleft()
        for key in keys:
            end = (start + key) % slots
            if end not in previous:
                previous[end] = key
                if end in missing:
                    calls += depth + 1
                    cost += missing.pop(end) * (depth + 1)
                    if cost > limit or calls > MAX_STEPS:
                        return None
                queue.append((end, depth + 1))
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


def search(
    slots: int, weights: dict[int, int], capacity: int
) -> tuple[dict[int, tuple[int, ...]], str]:
    shifts = sorted(weights)
    edges = slots * capacity
    if edges <= _MAX_EDGES and comb(slots - 1, capacity) * edges <= _MAX_EDGES:
        steps = [k for k in range(1 - slots // 2, slots // 2 + 1) if k]
        candidates = (
            _shortest(slots, weights, keys)
            for keys in combinations(steps, capacity)
        )
        return min(filter(None, candidates), key=lambda p: _rank(p, weights)), "exact"

    best = None
    best_paths = {}

    def consider(rows):
        nonlocal best, best_paths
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
            best, best_paths = rank, paths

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

    result = None
    if capacity > 1 and edges <= _MAX_EDGES:
        hot = popular[:capacity]
        if gcd(slots, *hot) != unit:
            hot[-1] = generators[0]
        proposals = [sorted(hot)]
        if best is not None:
            proposals.insert(0, best[2])
        for keys in proposals:
            paths = _shortest(slots, weights, keys, best[0] if best else float("inf"))
            if paths is None:
                continue
            rank = _rank(paths, weights)
            if best is None or rank < best:
                result, best = paths, rank
    if best is not None and capacity * (slots - 1) * edges <= _MAX_EDGES:
        for _ in range(2):
            current = best[2]
            unused = sorted(set(range(1 - slots // 2, slots // 2 + 1)) - {0, *current})
            for old in current:
                others = set(current) - {old}
                for new in unused:
                    keys = sorted(others | {new})
                    paths = _shortest(slots, weights, keys, best[0])
                    if paths is not None and (rank := _rank(paths, weights)) < best:
                        best, result = rank, paths
            if best[2] == current:
                break

    if result is not None:
        return result, "heuristic"
    if best is None:
        raise ValueError("plan exceeds one million explicit steps. Increase the memory budget")
    expanded = {
        s: tuple(k for k, count in path.items() for _ in range(count))
        for s, path in best_paths.items()
    }
    return expanded, "heuristic"
