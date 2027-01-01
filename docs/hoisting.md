# Share the cost of sibling rotations

Use `rotkey joint --hoisted` when your evaluator can reuse a decomposition
of the same ciphertext across several rotations. OpenFHE calls this
operation [hoisting](https://github.com/openfheorg/openfhe-python/blob/main/examples/pke/advanced-real-numbers.py).

## Choose a plan

```sh
rotkey joint --hoisted --slots 16 --threads 1 --memory-budget 64MiB \
  --queries 8 --workload examples/hoist.json --json
```

The [example](../examples/hoist.json) requests offsets 1 through 8.
The planner charges for each distinct rotation key once per session.
For each query, it counts the rotations, decompositions and masks.
With the default prices, these are the selected schedules.

| Queries | Keys | Decompositions per query | Cost per query | Total cost |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1 | 0 | 10 | 11 |
| 8 | 4 | 2 | 8.5 | 72 |
| 100 | 8 | 1 | 8.25 | 833 |

The JSON result contains the joint `plan`, the number of `queries` and the
exact costs `setup`, `query` and `total` as rational strings.
The total is `setup + queries * query`. Divide it by the number of queries
to get the average cost including key generation.

## Execute the plan

```python
from rotkey.hoist import optimize_hoisted

choice = optimize_hoisted(
    16, (1, 16), [[(0, i) for i in range(1, 9)]],
    memory_budget=64 * 1024**2, queries=8, threads=1,
)
assert choice.total == 72
```

Use the layout, keys and masks as in the
[OpenFHE example](optimization.md#shared-rotations-and-masks).
For each stage, pass the input ciphertext and both callbacks to
`Stage.rotations`. The callbacks receive signed keys. OpenFHE expects
a nonnegative index for fast rotation. Reduce the key modulo half the
ring dimension, even when the batch is smaller.

```python
def rotations(cc, stage, ciphertext):
    def fast_rotate(parent, key, digits):
        index = key % (cc.GetRingDimension() // 2)
        return cc.EvalFastRotation(parent, index, cc.GetCyclotomicOrder(), digits)

    return stage.rotations(
        ciphertext, cc.EvalRotate,
        precompute=cc.EvalFastRotationPrecompute, fast_rotate=fast_rotate,
    )
```

A parent with one child uses an ordinary rotation. A parent with several
children pays for a single decomposition and a fast rotation per child.
This rule also applies to intermediate ciphertexts. Each decomposition
expires after its last child. Omitting both callbacks runs ordinary
rotations throughout and changes the execution cost.

## Prices and limits

Set each price to a positive integer or fraction. In Python, use
`HoistPrices(precompute=Fraction(1, 4))` with `Fraction` from `fractions`.
The CLI accepts five prices in order with `--hoist-prices 1,1,1/4,3/4,1/4`.
Both interfaces reject decimal inputs such as `0.25`.

| Price | Default | Charged for |
| --- | ---: | --- |
| `key` | 1 | Each distinct key across all stages |
| `rotation` | 1 | An ordinary rotation |
| `precompute` | 1/4 | One decomposition at a branching parent |
| `hoisted` | 3/4 | One rotation that uses a decomposition |
| `mask` | 1/4 | Each required output, including the identity when requested |

These are illustrative units. The score excludes planning, encoding,
encryption, decryption, network traffic and backend-specific setup costs.
The key budget covers estimated RSS growth for rotation keys. Account for
temporary decomposition buffers separately.

The planner generates the default layouts on each pass. For custom
layouts, it reads the input once and keeps one tuple per distinct layout.
It computes stage offsets on demand. This storage is outside the key
budget. Use `itertools.islice(layouts, limit)` to search a smaller subset.

The search compares a [fast plan](optimization.md#planning-without-a-timing-profile),
direct rotations where feasible, and trees that spend part of the key
budget on shortcuts. It tries forward, reverse, and symmetric traversal
directions, doubling the key limit up to the available capacity. For at
most 128 nonzero stage targets under a binding key limit, it also tries
reconnecting weighted popular keys, cardinal and symmetric key pairs for
2D stencils, and the initial plan's keys with bounded spare steps per
stage. This heuristic can miss better trees. The [stability check](adaptive.md)
uses a different objective and cannot certify this score.

## Weight stages by active CKKS limbs

In multi-stage circuits, earlier stages run with more active `Q` limbs
than later stages. Pass a `LevelSchedule` to `optimize_hoisted` or add
`--level-weighted` to `rotkey joint --hoisted` to scale each stage's
query cost by `input_limbs / q_limbs`.

```sh
rotkey joint --hoisted --level-weighted --slots 16 --depth 3 \
  --threads 1 --memory-budget 64MiB --queries 8 \
  --workload examples/cost.json --json
```

```python
from rotkey.hoist import optimize_hoisted
from rotkey.levels import ChainModel, default_circuit, schedule_levels

schedule = schedule_levels(ChainModel(depth=3, scale_bits=50), default_circuit(2))
choice = optimize_hoisted(
	16, (1, 16), [[(0, 1), (0, 3)], [(0, 2)]],
	depth=3, memory_budget=64 * 1024**2, queries=8, threads=1,
	schedule=schedule,
)
```

With a `schedule`, `optimize_hoisted` checks that the schedule is
feasible and matches `depth`, `scale_bits`, and the stage count.
`--level-weighted` requires `--hoisted` and uses the default
square-transition circuit.
