# Rotation plan JSON v1

`--plan-json` writes one selected rotation schedule to standard output.
Use it with `joint` (including `--fast`, `--hoisted`, and `--profile`),
`precision`, `adaptive`, or `certify`. Use `--json` separately for the
planner's report, including any estimates or stability guarantees.

```sh
rotkey joint --hoisted --slots 8 --threads 1 --memory-budget 64MiB \
  --queries 8 --workload examples/cost.json --plan-json > plan.json
```

Both rotations in this [workload](../examples/cost.json) use the same input.

```json
{
  "format": "rotkey.plan",
  "version": 1,
  "slots": 8,
  "layout": [0, 1, 2, 3],
  "keys": [1, 3],
  "hoisting": true,
  "stages": [
    {"offsets": [1, 3], "steps": [[1, 0, 1], [3, 0, 3]]}
  ]
}
```

## Fields

| Field | Meaning |
| --- | --- |
| `format`, `version` | The string `"rotkey.plan"` and the integer `1`. The format version is independent of the package version. |
| `slots` | Cyclic rotation period, a power of two of at least 2. |
| `layout` | Slot for each logical item in row-major order. Slots must be distinct. |
| `keys` | Distinct signed rotation indices shared by all stages. An identity-only plan uses `[]`. |
| `hoisting` | `true` when hoisting is enabled (such as `joint --hoisted`, or `precision` when it selects hoisting). Share a decomposition for each parent with multiple children in the same stage. Otherwise use ordinary rotations. |
| `stages` | One entry per input ciphertext in workload order. Each stage starts with its own input at offset 0. |
| `stages[].offsets` | Distinct output offsets. Zero requests the original input without a rotation. |
| `stages[].steps` | Ordered triples `[child, parent, key]`. An identity stage has no steps. |

The application supplies the CKKS context, ciphertexts, [masks and
coefficients](optimization.md#shared-rotations-and-masks), and operations
between stages. The exporter writes rotation indices without any key material.

## Reader checks

The [C++17 reader](cpp.md) implements these checks.

Check the [JSON Schema](plan-v1.schema.json) and the rules below before
generating keys. Reject unknown formats, versions, and fields. Version 1
requires every field shown above. Object member order has no meaning.
Changes to the fields or their meaning require a new format version.

1. Check that the rotation period matches the application. Slot indices
   and offsets must lie in `[0, slots)`. Each key must be nonzero and lie
   in `(-slots/2, slots/2]`. A positive key rotates left.
2. Start each stage with offset 0 available. Read steps in order. The
   parent must already exist, the child must be new, and the key must
   appear in `keys`. Require `child = (parent + key) mod slots` with a
   nonnegative remainder. For eight slots, `[7, 0, -1]` rotates right by one.
3. Check that every requested offset is available after the last step.
   A child outside `offsets` is an intermediate. Keep each parent and
   any shared decomposition until its last use in that stage. Across all
   stages, the set of keys used by the steps must equal `keys`.
4. Match the layout and stages to the original workload. A pair
   `[destination, source]` requires offset
   `(layout[source] - layout[destination]) mod slots`.
   Check each stage's offset set against its pairs. The layout length
   must equal the number of logical items, and the stage counts must match.
