from collections import deque
from typing import NamedTuple

import numpy as np


class Limits(NamedTuple):
    slots: int
    depth: int
    key_budget_mib: dict[str, int]


WORKLOAD_LIMITS = {
    "moon": Limits(8192, 2, {"wide": 80, "tight": 24}),
    "energy": Limits(16384, 3, {"wide": 360, "tight": 64}),
}


def moon():
    image = np.fromfile("moon.bin", dtype="u1").reshape(484, 128) / 255.0
    tiles = np.stack([image[i:i + 64] for i in range(0, 480, 60)])
    offsets_2d = [(dr, dc) for dr in range(-2, 3) for dc in range(-2, 3) if dr * dr + dc * dc <= 5]
    sigma = 1.0
    weights = np.array(
        [((dr * dr + dc * dc - 2.0 * sigma**2) / sigma**4) * np.exp(-(dr * dr + dc * dc) / (2.0 * sigma**2))
         for dr, dc in offsets_2d],
        dtype=np.float64,
    )
    weights -= weights.mean()
    weights /= np.abs(weights).sum()
    expected = np.zeros((480, 124), dtype=np.float64)
    for (dr, dc), weight in zip(offsets_2d, weights, strict=True):
        expected += weight * image[2 + dr:482 + dr, 2 + dc:126 + dc]
    ref = np.zeros_like(tiles)
    ref[:, 2:-2, 2:-2] = expected.reshape(8, 60, 124)
    offsets = [128 * dr + dc for dr, dc in offsets_2d]
    dest = [128 * r + c for r in range(2, 62) for c in range(2, 126)]
    pairs = [(i, i + k) for i in dest for k in offsets]
    coeff = np.tile(weights, len(dest))
    return (64, 128), [(pairs, coeff)], tiles.reshape(8, -1), ref.reshape(8, -1), None


def peaks(tiles):
    image = tiles.reshape(8, 64, 128)[:, 2:-2, 2:-2].reshape(480, 124)
    patches = np.lib.stride_tricks.sliding_window_view(image, (3, 3)).reshape(478, 122, 9)
    center = patches[:, :, 4]
    neighbors = np.delete(patches, 4, axis=2).max(axis=2)
    return (center > 0.02) & (center > neighbors + 1e-6)


def energy():
    data = np.fromfile("energy.bin", dtype="<f8").reshape(-1, 26)
    test = 4096
    train = data[:-test]
    y_train = np.log1p(train[:, 0])
    y_mean, y_std = float(y_train.mean()), float(y_train.std())
    f_mean, f_std = train[:, 1:].mean(0), train[:, 1:].std(0)
    z_x = (data[:, 1:] - f_mean) / f_std
    _, _, vt = np.linalg.svd(z_x[:-test], full_matrices=False)
    w1 = np.vstack((vt[:16].T / 8.0, np.full((1, 16), 2.0)))
    x_all = np.column_stack((z_x, np.ones(len(data))))
    features = (x_all @ w1) ** 2
    a = features[:-test]
    w2 = np.linalg.solve(a.T @ a + np.eye(16), a.T @ ((y_train - y_mean) / y_std)).reshape(16, 1)
    expected = features[-test:] @ w2
    inputs = np.pad(x_all[-test:], ((0, 0), (0, 6))).reshape(8, -1)
    ref = np.pad(expected, ((0, 0), (0, 31))).reshape(8, -1)

    def layer(weights):
        rows, cols = weights.shape
        edges = [(32 * i + d, 32 * i + s) for d in range(cols)
                 for s in range(rows) for i in range(512)]
        return edges, np.repeat(weights.T.ravel(), 512)

    return (512, 32), [layer(w1), layer(w2)], inputs, ref, (data[-test:, 0], y_mean, y_std)


def workload(name):
    return {"moon": moon, "energy": energy}[name]()


def _signed(shift, slots):
    shift %= slots
    return shift - slots if shift > slots // 2 else shift


def _bfs_inside_targets(slots, offsets, keys):
    allowed = set(offsets) | {0}
    seen = {0}
    steps = []
    queue = deque([0])
    while len(seen) < len(allowed) and queue:
        parent = queue.popleft()
        for key in keys:
            child = (parent + key) % slots
            if child in allowed and child not in seen:
                seen.add(child)
                steps.append((child, parent, key))
                queue.append(child)
    assert seen == allowed, f"missing targets: {sorted(allowed - seen)}"
    return tuple(sorted(offsets)), tuple(steps)


def manual_schedule(app, budget):
    slots, _, _ = WORKLOAD_LIMITS[app]
    shape, terms, _, _, _ = workload(app)
    items = shape[0] * shape[1]
    layout = tuple(range(items))
    groups = [
        tuple(sorted({(layout[s] - layout[d]) % slots for d, s in pairs}))
        for pairs, _ in terms
    ]
    if budget == "wide":
        keys = tuple(sorted({_signed(k, slots) for g in groups for k in g if k}))
        stages = [
            (g, tuple((k, 0, _signed(k, slots)) for k in g if k))
            for g in groups
        ]
    elif app == "moon":
        keys = (-128, -1, 1, 128)
        stages = [_bfs_inside_targets(slots, g, keys) for g in groups]
    elif app == "energy":
        keys = (-5, -1, 1, 5, 10)
        stages = [_bfs_inside_targets(slots, g, keys) for g in groups]
    else:
        raise ValueError(app)
    return layout, keys, stages
