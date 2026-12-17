# Estimate peak live ciphertext storage

Use `estimate_memory` to compare the space occupied by ciphertexts in the
[OpenFHE query example](repeated-queries.md). Two rotation trees can have
similar operation counts and keep very different numbers of ciphertexts
alive. The function uses the plan alone. It needs no keys, ciphertexts,
calibration data or OpenFHE installation.

```python
from rotkey.joint import optimize_joint
from rotkey.memory import estimate_memory

pairs = [(i, (i + k) % 64) for i in range(64) for k in (0, 1, 3, 7, 12)]
plan = optimize_joint(
    4096, (8, 8), [pairs, pairs], memory_budget=32 * 2**20,
    ring_dimension=16384, depth=3, scale_bits=50, threads=4,
)
usage = estimate_memory(plan)
print(usage.peak_bytes / 2**20, "MiB", usage.peak_live, "live ciphertexts")
print(dict(usage.peak_by_level))
for stage in usage.stages:
    print(stage.input_level, stage.product_level, stage.peak_bytes)
```

## What counts toward the peak

The evaluator packs and encrypts the input, rotates it, multiplies the
requested offsets by plaintext masks and sums the products. A square
connects consecutive transforms. The first stage includes encryption.
Each later stage starts with its incoming square.

At each operation return, the estimator counts the new ciphertext while
the operands and previous variable bindings are still live. It counts a
shared object once even if the rotation tree and the caller both hold it.
A rotation stays in the tree until its final child consumes it. The caller
can keep a reference after that point. Changing the evaluation order,
using in-place operations or retaining more outputs changes the peak.

- `peak_bytes` is the largest live coefficient payload in bytes.
- `peak_live` is the largest number of distinct live ciphertexts.
  These two maxima can occur at different times.
- `peak_by_level` contains the occupied `(level, count)` pairs at the
  first byte peak. Each stage reports its own peaks and levels.

## Payload by level

For the OpenFHE 1.6.1 CKKS profile with FLEXIBLEAUTOEXT, a fresh ciphertext
has two components and $D+2$ moduli at multiplicative depth $D$. For ring
dimension $N$ and level $l$, the coefficient arrays occupy

$$
B(l) = 2 \cdot 8 \cdot N \cdot (D+2-l).
$$

Rotations preserve the level. Each multiplication by a mask and each
interstage square in this evaluator consumes one level. The input of
stage $i$, indexed from zero, has level $2i$. Its products and sums have
level $2i+1$. A circuit with $s$ stages requires at least $2s-1$ depth.
At depth 3 and ring dimension 16,384 the per-ciphertext payload is
1.25 MiB at level 0 and 0.50 MiB at level 3.

## Limits

The estimate includes the input, intermediate results and final output
during one query. It excludes keys, encoded masks, metadata, allocator
overhead and scratch buffers internal to an OpenFHE call. Process RSS
also reflects the runtime and previously allocated pages. Measure its
high-water mark separately when sizing a machine.

The planner still applies `memory_budget` to the estimated growth in
resident memory for rotation keys. The estimate here does not change
the budget or the selected plan.
