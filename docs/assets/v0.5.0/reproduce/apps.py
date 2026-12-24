from typing import NamedTuple

import numpy as np


class Limits(NamedTuple):
    slots: int
    depth: int
    key_budget_mib: dict[str, int]


WORKLOAD_LIMITS = {
    "field": Limits(8192, 2, {"wide": 48, "tight": 18}),
    "turbine": Limits(16384, 3, {"wide": 192, "tight": 56}),
}


def field():
    image = np.fromfile("field.bin", dtype="u1").reshape(498, 128) / 255.0
    tiles = np.stack([image[i:i + 64] for i in range(0, 496, 62)])
    weights = np.array([1., 2., 1.]) / 4
    along = np.apply_along_axis(np.convolve, 1, image, weights, "valid")
    expected = np.apply_along_axis(np.convolve, 0, along, weights, "valid")
    ref = np.zeros_like(tiles)
    ref[:, 1:-1, 1:-1] = expected.reshape(8, 62, 126)
    offsets = [128 * i + j for i in (-1, 0, 1) for j in (-1, 0, 1)]
    dest = [128 * i + j for i in range(1, 63) for j in range(1, 127)]
    pairs = [(i, i + k) for i in dest for k in offsets]
    coeff = np.tile(np.outer(weights, weights).ravel(), len(dest))
    return (64, 128), [(pairs, coeff)], tiles.reshape(8, -1), ref.reshape(8, -1), None


def peaks(tiles):
    image = tiles.reshape(8, 64, 128)[:, 1:-1, 1:-1].reshape(496, 126)
    patches = np.lib.stride_tricks.sliding_window_view(image, (3, 3)).reshape(494, 124, 9)
    center = patches[:, :, 4]
    neighbors = np.delete(patches, 4, axis=2).max(axis=2)
    return (center > 0.16) & (center > neighbors + 1e-6)


def turbine():
    data = np.fromfile("turbine.bin", dtype="<f8").reshape(-1, 11)
    test = 7384
    train = data[:-test]
    mean, scale = train.mean(0), train.std(0)
    z = (data - mean) / scale
    x = np.column_stack((z[:, :9], np.ones(len(data))))
    w1 = np.random.default_rng(50623).normal(size=(10, 8)) / 4
    features = (x @ w1) ** 2
    a = features[:-test]
    w2 = np.linalg.solve(a.T @ a + np.eye(8), a.T @ z[:-test, 9:])
    expected = features[-test:] @ w2
    pad = 8192 - test
    inputs = np.pad(x[-test:], ((0, pad), (0, 6))).reshape(8, -1)
    ref = np.pad(expected, ((0, pad), (0, 14))).reshape(8, -1)

    def layer(w):
        rows, cols = w.shape
        edges = [(16 * i + d, 16 * i + s) for d in range(cols)
                 for s in range(rows) for i in range(1024)]
        return edges, np.repeat(w.T.ravel(), 1024)

    return (1024, 16), [layer(w1), layer(w2)], inputs, ref, (data[-test:, 9:], mean[9:], scale[9:])


def workload(name):
    return {"field": field, "turbine": turbine}[name]()
