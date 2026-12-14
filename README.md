# rotkey

Plan CKKS slot rotations before generating evaluation keys. Give rotkey a
list of shifts and compare the number of distinct keys with the number of
rotation calls. It works offline with Python 3.10 or newer.

## Try a plan

From a checkout, run `python -m pip install .` in a virtual environment.
You can also run `python -m rotkey` from the repository root without installing.

```sh
rotkey --slots 16 1 2 3 -1 3 16
rotkey --slots 16 --radix 2 1 2 3 -1 3 16
```

The direct plan uses four keys and five calls. The binary plan uses three
keys and seven calls. It replaces each rotation by 3 with rotations by 1
and 2. A shift of 16 is the identity and needs no key.

Add `--json` for machine-readable output. Each entry in `paths` corresponds
to the entry at the same position in `offsets`, including repeated requests.
Use `keys` for the set of logical shifts to generate in your backend.

## Compare rotation keys for matrix multiplication

Jiang et al. pack a square matrix of side `d` into `d²` slots in row-major
order. Their diagonal decomposition uses shifts of `k`, `k - d` and `d * k`
for `1 <= k < d`. See [*Secure Outsourced Matrix Computation and Application
to Neural Networks*](https://doi.org/10.1145/3243734.3243837) (ACM CCS 2018),
especially [Sections 3.2 and 3.3.1](https://eprint.iacr.org/2018/1041.pdf#page=7).

For a 128 × 128 matrix, the three families give 381 distinct nonzero shifts.
To compare key sets, request each shift once.

```python
from rotkey import plan

d = 128
offsets = [shift for k in range(1, d) for shift in (k, k - d, d * k)]
for base in (None, 2, 4, 8, 16):
    result = plan(d * d, offsets, radix=base)
    print(base, len(result.keys), result.operations)
```

| Plan | Distinct keys | Rotation calls |
| --- | ---: | ---: |
| Direct | 381 | 381 |
| Base 2 | 27 | 1,281 |
| Base 4 | 37 | 1,025 |
| Base 8 | 53 | 849 |
| Base 16 | 79 | 713 |

These are rotkey's counts for the 381 requests. A full matrix product can
use the same shift on multiple ciphertexts. The rotation period also matters.
For example, a shift of 16,256 wraps to -128 in 16,384 slots but stays
positive in 32,768 slots.

## How to read the counts

- `slots` is the cyclic rotation period, a power of two at least 2. Supply
  the period of the packed vector, even if some slots hold zero.
- `offsets` is a nonempty iterable of signed integers. Shifts wrap modulo
  `slots`. A half-turn always uses the positive shift.
- By default, each distinct nonzero normalized shift gets a key. With an
  integer `radix` of at least 2, rotkey decomposes the magnitude into
  nonzero digit contributions, lowest place first, and restores the sign.
  For example, in 32 slots, a shift of -11 in base 4 uses -3 and -8.
- Each step costs one rotation. Keys are reusable across requests. The
  model counts each request independently and assumes no shared partial
  results. The sign convention follows the input shifts.

Version 0.1 produces a plan for a single rotation period and key context.
It does not generate cryptographic material, select security parameters,
or predict memory, execution time or precision. A radix plan can use more
keys than a direct plan on a sparse workload. Compare both before choosing.

## Tests

```sh
python -m unittest discover -v
```

## License

[MIT](LICENSE)
