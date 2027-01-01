# How rotkey chooses CKKS rotation keys

[`optimize`](../README.md#choose-keys-under-a-memory-budget) counts each
request independently. [`optimize_joint`](../README.md#plan-packing-and-shared-rotations-together)
can change the packing and share intermediate rotations of one ciphertext.
Both use the [analytical memory estimate](../README.md#estimate-rotation-key-memory-without-openfhe)
to limit the number of keys.

## Weighted rotation calls

For a set of keys $K$, let $d_K(s)$ be the fewest rotations needed to
reach shift $s$ modulo the slot count $n$. A key $k$ lets you move from
offset $u$ to $(u+k) \bmod n$ in one call. The identity costs zero.

For each distinct nonzero shift $s$, let $f_s$ be its total frequency.
The objective for `optimize` is to minimize the weighted call count

$$
C(K) = \sum_s f_s\,d_K(s)
$$

subject to the estimated RSS budget. A key set must reach every requested
shift. The count measures rotation calls. It does not predict elapsed time
or peak memory.

In the [16-slot workload](../examples/rotations.json), shifts 3 and 19
coincide. Their frequencies add up to 41. With keys `-1`, `1`, and `3`,
the three requests for shift 2 each need two rotations. The cost is
`5 + 3 × 2 + 41 + 2 = 54`. The eight requests for shift 16 cost nothing.

The result preserves the input order. `plan.operations` counts each row
once, while `weighted_operations` includes every repetition.

## Search methods and limits

The `method` field in `rotkey optimize --json` identifies the result.

- `direct` uses one key per distinct nonzero shift when all fit.
- `exact` finds the minimum weighted cost by breadth-first search over
  offsets for each candidate key set.
- `heuristic` compares fixed and mixed bases, repeated strides, and keys
  for frequent shifts. It can miss the global minimum.
- `infeasible` means at least one rotation is necessary and even one key
  exceeds the budget. `shortfall_bytes` gives the deficit. Both `plan`
  and `weighted_operations` are null.

Suppose the direct plan exceeds the budget and the maximum number of
keys that fit is $k \ge 1$. Adding a key cannot lengthen a shortest path,
so it suffices to check sets of exactly $k$ keys. There are
$\binom{n-1}{k}$ sets and at most $nk$ directed edges
per set. Rotkey uses exact search when

$$
\binom{n-1}{k} n k \le 1{,}000{,}000.
$$

This covers all feasible budgets that require a search for up to 16 slots.
For larger searches, each breadth-first traversal has a limit of one million
edges. On small graphs the heuristic can try two rounds of key replacements.

The heuristic skips plans that exceed one million steps across distinct
shifts. The `optimize` CLI applies the same limit across input rows.
Combine repeated rows into frequencies to reduce output size. The exit
codes are 0 for success, 1 for insufficient budget, and 2 for invalid
input or oversized output.

## Fixed bases and lower bounds

For the same frequencies and estimated budget, `optimize` uses at most
as many weighted calls as any feasible fixed integer base within the step
limit. A different key set can still do better.

With $m$ distinct nonzero shifts and room for $k$ keys, at most $k$ shifts
can take one call. The others need at least two. If each shift occurs once
and $k \le m$, the lower bound is $k + 2(m-k)$. With unequal frequencies,
a lower bound charges one call per nonzero request plus one more for
each request outside the $k$ most frequent nonzero shifts. Identity
requests contribute zero throughout.

### A convolution window

A 7 × 7 window on rows of 256 slots needs 48 nonzero shifts. The memory
estimate for base 256 allows 18 keys. The optimizer reaches the lower
bound of `18 + 2 × 30 = 78` calls.

```python
from rotkey import estimate_ckks, optimize, plan

slots = 65536
offsets = [256 * i + j for i in range(-3, 4) for j in range(-3, 4) if i or j]
settings = dict(threads=4, ring_dimension=2 * slots)
fixed = plan(slots, offsets, radix=256)
budget = estimate_ckks(fixed, **settings).rss_bytes
result = optimize(slots, offsets, memory_budget=budget, **settings)
assert len(result.plan.keys) == 18
assert result.weighted_operations == 78
```

### Why the search can skip bases

Consider $k+1$ distinct nonzero signed shifts in base $b$. Each nonzero
least significant digit needs a key with the sign of its shift. To fit
$k$ keys, at least one digit must be zero or two signed digits must match.
In the first case $b$ divides a shift. In the second it divides the
difference between two shifts of the same sign.

For sparse inputs, rotkey uses these divisibility tests to select large
bases. For large key budgets, it can scan a range instead of storing all
pairwise differences. Widely spaced shifts can still take longer to plan.

## Matrix and irregular workloads

Use the same `optimize` call for both. The planner infers structure from
the signed shifts and their frequencies. Each candidate must fit the key
budget and improve the ranking by weighted calls, key count, and key order.

For a matrix, nearby shifts and row multiples often have different useful
block sizes. The planner looks for a repeated gap and checks whether the
larger shifts are multiples of that gap, including shifts that wrap around
the slot boundary. It can split each group into blocks of its own and reuse
short steps across blocks. A frequent shift can start a block and use one
key directly.

The [matrix rotation pattern](../README.md#compare-rotation-keys-for-matrix-multiplication)
for a 173 × 173 matrix needs 516 distinct shifts. With room for 62 keys,
at most 62 shifts can take one call. The other 454 need at least two each.
The planner reaches the lower bound of 970 calls.

```python
from rotkey import estimate_ckks, optimize, plan

side = 173
slots = 32768
offsets = [s for i in range(1, side) for s in (i, i - side, i * side)]
settings = dict(threads=4, ring_dimension=2 * slots)
budget = estimate_ckks(plan(slots, range(1, 63)), **settings).rss_bytes
result = optimize(slots, offsets, memory_budget=budget, **settings)
assert result.weighted_operations == 62 + 2 * 454
```

### Irregular shifts

For less regular workloads, the planner can exchange one key at a time.
Each bit set records which shifts are reachable within a given number of
calls. A cyclic shift and a union add the destinations reachable with
another key. A proposal scores higher when it reaches frequent targets
sooner. The planner reconstructs paths for the final proposal and compares
their actual cost with the best plan already found.

This extra search uses a fixed local seed. It runs with at most 262,144
slots, 6 to 128 available keys, and up to 4,096 distinct nonzero shifts.
A work limit bounds the number of swaps. Outside these limits, the other
candidates still compete. Planning can take longer even when the selected
plan stays the same. Reuse the plan when the workload and budget repeat.

## Shared rotations and masks

A layout $L$ assigns a distinct slot to each logical element. For a pair
`[destination, source]`, the required left rotation is

$$
s = (L(\mathrm{source}) - L(\mathrm{destination})) \bmod n.
$$

In [the two-row example](../examples/joint.json), compact rows require
shifts of 3 and -3. Padding the rows to a stride of 4 makes both shifts
equal to 4 modulo 8. One rotation supplies all four transfers.

For each stage, `steps` contains triples `[offset, parent, key]`. Each
step rotates the ciphertext at `parent` by `key`. Offset zero is the input.
A stage reuses intermediate results until their last use. A new stage
starts with its own input, even if the offsets match.

The heuristic checks row-major layouts first, then column-major layouts.
For each order, it tries compact packing followed by larger power-of-two
strides that fit. Custom `layouts` replace these candidates. For example,
`layouts=[range(rows * cols)]` fixes the layout to compact rows.

In stage $j$, let $R_j$ count rotation steps and $S_j$ contain the distinct
offsets the output needs. Each offset requires one plaintext mask
multiplication. An identity offset needs a mask but no rotation.
The planner ranks candidates by the total work

$$
\sum_j (R_j + |S_j|).
$$

In the two-row example, one rotation and one mask give a score of 2.
`joint.operations` counts rotations alone. Ties favor fewer
rotations, then a shorter longest chain, then fewer keys. The heuristic
can miss the optimum or reject a workload beyond its planning limits
(`InfeasibleError`, exit status `1` on the CLI; invalid inputs exit `2`).
The score excludes planning time and does not predict latency or noise.

### Planning without a timing profile

`rotkey joint --fast` ranks plans by the same operation counts as the
[small-instance certifier](certified.md). It returns a `JointPlan` that
you can run with the evaluator below. The default is one query and unit
prices. To give keys a higher price, use the Python API.

```python
from rotkey.fast import optimize_fast

options = dict(
    slots=8, shape=(1, 8), stages=[[(0, 1), (0, 3)]], layouts=[range(8)],
    memory_budget=16 * 1024**2, threads=1, weights=(2, 1, 1),
)
once = optimize_fast(**options, queries=1)
repeated = optimize_fast(**options, queries=4)
assert (len(once.keys), once.operations) == (1, 3)
assert (len(repeated.keys), repeated.operations) == (2, 2)
```

For one query, the key for shift 1 also reaches shift 3 in three steps.
A second key costs two units and saves one rotation per query. After four
queries it saves four units for the same two-unit setup cost. Both plans
need two masks per query.

With $q$ queries, the planner minimizes the following score over its
candidates.

$$
w_K |K| + q \sum_j (w_{R,j} R_j + w_{M,j} |S_j|).
$$

Supply positive integers or `Fraction` values in the order
`(keys, rotations_1, masks_1, rotations_2, masks_2, ...)`.
Ties favor the lexicographically smallest count vector in that order.
An offset of zero contributes one mask. `operations` counts rotations
for one query, even when the score covers several.

For each layout, the heuristic tries direct keys, walks with a single
key, and chains through sorted offsets in either direction. It tries
frequent gaps and powers of two as strides. Spare keys can replace the
most expensive gaps with single rotations. It counts shared steps before
expanding the winning plan and skips candidates above one million steps.

The search can miss a feasible plan or a lower score. The score gives
neither a time prediction nor a certificate of optimality. The budget
covers estimated rotation-key RSS. If the budget cannot fit a required
key, `optimize_fast` raises `rotkey.InfeasibleError`. If all candidates
exceed the step limit, it raises `rotkey.StepLimitError`, a subclass of
`InfeasibleError`. The CLI exits with status `1` in both cases and
status `2` for invalid arguments.
Allow at least $2s-1$ levels of depth
for $s$ stages with a square between stages. Use the
[cost planner](cost.md) for a timing profile, an intermediate memory
budget or an explicit candidate limit. Use the
[precision planner](precision.md) to select `scale_bits` and rotation trees
under a predicted CKKS absolute error bound.

### Run the two-row example with OpenFHE

Install the [OpenFHE Python bindings](../README.md#estimate-rotation-key-memory-with-openfhe).
This example encrypts six values and leaves unused slots at zero.
Each edge adds its public coefficient to the destination slot of the mask
for its offset. All coefficients here are one.

```python
import openfhe as fhe
from rotkey.joint import optimize_joint

edges = [(0, 3), (3, 0), (1, 4), (4, 1)]
joint = optimize_joint(8, (2, 3), [edges], memory_budget=8 * 1024**2, threads=1)

params = fhe.CCParamsCKKSRNS()
params.SetBatchSize(joint.slots)
params.SetMultiplicativeDepth(2)
params.SetScalingModSize(50)
params.SetRingDim(joint.estimate.ring_dimension)
cc = fhe.GenCryptoContext(params)
for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
    cc.Enable(feature)
keys = cc.KeyGen()
cc.EvalRotateKeyGen(keys.secretKey, list(joint.keys))

packed = [0.0] * joint.slots
for i, slot in enumerate(joint.layout):
    packed[slot] = float(i + 1)
ct = cc.Encrypt(keys.publicKey, cc.MakeCKKSPackedPlaintext(packed))

stage = joint.stages[0]
masks = {shift: [0.0] * joint.slots for shift in stage.offsets}
for d, s in edges:
    dst, src = joint.layout[d], joint.layout[s]
    masks[(src - dst) % joint.slots][dst] += 1.0

result = None
for shift, rotated in stage.rotations(ct, cc.EvalRotate):
    term = cc.EvalMult(rotated, cc.MakeCKKSPackedPlaintext(masks[shift]))
    result = term if result is None else cc.EvalAdd(result, term)

output = cc.Decrypt(keys.secretKey, result)
output.SetLength(joint.slots)
values = output.GetRealPackedValue()
print([round(values[i], 5) for i in joint.layout])
```

The logical output is `[4, 5, 0, 1, 2, 0]` up to CKKS approximation error.
Treat the ciphertexts yielded by `stage.rotations` as immutable. Budget
separately for live ciphertexts and masks. The RSS estimate covers only
the growth from batch generation of rotation keys.

To see how planning time affects a sequence of encrypted inputs,
[measure repeated queries with OpenFHE](repeated-queries.md).
