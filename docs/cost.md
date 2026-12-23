# Choose a plan for a CKKS session

Use `optimize_cost` when you know how many inputs will reuse the same
packing, keys and plaintext masks. The planner uses a
[timing profile](timing.md) from the target machine. It runs without
OpenFHE. The input pairs and layout follow the
[joint planner](optimization.md#shared-rotations-and-masks).

## When does another key pay for itself?

The [example](../examples/cost.json) needs shifts 1 and 3. With only key 1,
the evaluator rotates by 1 three times and uses both the first and last
results. With keys 1 and 3, it performs two rotations per query. The
[illustrative rates](../examples/time-profile.json) price each key at
3 ms, each rotation and mask product at 1 ms, and planning at 1 ms.

| Keys | Setup | Per query | Total for 1 | Total for 3 | Total for 4 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 1 | 3 ms | 5 ms | 9 ms | 19 ms | 24 ms |
| 1, 3 | 6 ms | 4 ms | 11 ms | 19 ms | 23 ms |

At three queries the plans tie on time. The single key uses fewer key
bytes and wins the tie. At four queries the two keys save 1 ms.

```python
import json
from pathlib import Path
from rotkey.cost import optimize_cost
from rotkey.timing import TimeProfile

profile = TimeProfile.from_dict(json.loads(Path("examples/time-profile.json").read_text()))
job = json.loads(Path("examples/cost.json").read_text())
result = optimize_cost(
    8, tuple(job["shape"]), job["stages"], layouts=job["layouts"],
    profile=profile, queries=4, memory_budget=48 * 1024**2,
    intermediate_budget=16 * 1024**2,
)
assert result.selected.plan.keys == (1, 3)
assert result.selected.time.total_ms(4) == 23
for choice in result.frontier:
    print(choice.plan.keys, choice.time.average_ms(4),
          choice.plan.estimate.rss_bytes, choice.memory.peak_bytes)
```

```sh
rotkey joint --slots 8 --workload examples/cost.json --memory-budget 48MiB \
  --profile examples/time-profile.json --queries 4 --intermediate-budget 16MiB --json
```

The JSON includes `environment`, `queries`, `total_ms`, `average_ms`,
`planning_ms`, `selected` and `frontier`. The first entry is the selection.
Within an entry, `strategy` indicates how the plan was generated. Even if a
compact prefix plan wins, its time includes work spent on alternatives.
The CLI exits with status `0` on success, `1` when no plan satisfies the
budgets or planning limits (`InfeasibleError`), and `2` on invalid inputs
or mismatched profile settings.

## Constraints and search

- `memory_budget` bounds estimated RSS growth for rotation keys.
  `intermediate_budget` optionally bounds the [peak coefficient storage
  of live ciphertexts](memory.md). Neither bounds process RSS. Leave
  space for masks, the context, allocator overhead and scratch buffers.
- Use the profile's slot count, stage count and CKKS parameters. Explicit
  CLI overrides must match. A lower local `OMP_THREAD_LIMIT` can invalidate
  the profile. Use rates calibrated for the effective thread count.
- The objective is $T(Q) = P + S + Q C$. The search pays planning $P$
  once, including discarded work. Setup $S$ prices keys and masks. Query
  time $C$ prices rotations, products and sums separately at each stage.
  The frontier retains one representative per nondominated triple of
  total time, key bytes and live coefficient bytes. Ties prefer fewer
  key bytes, then fewer live bytes, then the first plan found.
- Built-in layouts try compact and padded strides in both orientations.
  The search tries prefix sharing, chains of shifts and bounded rotation
  trees. A cheaper stage may use extra steps. A single-key chain can
  replace independent paths that would exceed the step limit.
- With more than eight slots, the default search may stop early. A
  destination with $r$ distinct nonidentity sources needs at least $r$
  rotations. Each stage uses the largest such $r$ as a lower bound,
  plus one mask if any destination uses its own input. If even that
  optimistic cost with the minimum key count and one more layout cannot
  beat the current plan, the search stops.
- Explicit `layouts` replace the defaults. Setting `max_candidates`
  (`--max-candidates`) replaces the automatic stop with a cap on distinct
  plans within the key budget. A plan rejected by the intermediate limit
  still counts. A cap of 1 usually tests just the compact prefix plan.
  This cap does not bound wall time or the number of failed attempts.

The frontier covers evaluated candidates only. Failure to find a plan
within the limits does not prove infeasibility. Planning rates are
estimates learned from earlier search kernels. Measure the full session
on your machine, especially when the predicted difference is small.
Omit the cost options to keep the original `joint` objective.

See [the OpenFHE comparison](cost-validation.md) for measurements of
eight held-out applications and the cases where planning cost outweighed
the savings.
