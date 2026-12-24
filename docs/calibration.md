# Selective calibration

Use `rotkey.calibration.calibrate` when several feasible schedules for the
same workload remain plausible and you can measure them in parts. Pass
plans in the order you want to try them. Starting with a promising plan
can save work on later plans.

## Replay a measurement

Here each list contains a setup time followed by eight query times.
The numbers are illustrative, in milliseconds.

```python
from rotkey.calibration import calibrate
from rotkey.fast import optimize_fast
from rotkey.hoist import optimize_hoisted

edges = [(i, i + k) for i in range(8) for k in range(1, 5)]
settings = dict(memory_budget=64 * 1024**2, queries=8, threads=1)
fast = optimize_fast(16, (1, 16), [edges], **settings)
shared = optimize_hoisted(16, (1, 16), [edges], **settings).plan

def measure(plan):
    if plan is shared:
        yield from [12] + [3] * 8
    else:
        yield from [6] + [5] * 8

result = calibrate([shared, fast], measure)
assert result.selected is shared
assert result.total == 36
assert result.parts == 16
```

The shared plan costs 36 ms. The second plan reaches 36 ms after setup
and six queries. Since ties go to the first plan, the last two queries
cannot change the choice.

## Measure live

Return a generator that does the work between yields. For example, supply
your own `prepare` context manager and `batch` of queries. Materialize the
batch once so every plan receives the same inputs, even for a generator.

```python
from time import perf_counter_ns

queries = tuple(batch)

def measure_live(plan):
    start = perf_counter_ns()
    with prepare(plan) as session:
        yield perf_counter_ns() - start
        for query in queries:
            start = perf_counter_ns()
            session.run(query)
            yield perf_counter_ns() - start
```

Wait for each operation to finish before yielding. Include setup once and
choose the query count that matches the intended key reuse. The example
excludes teardown from the objective. Keep cleanup in a context manager or
`finally` block. The calibrator calls `close()` on measurement iterators and
iterables that support it, including on early exit. Returning precomputed
timings saves no benchmark work.

## What the result means

- `selected` is the first plan with the smallest total among the supplied
  plans for fixed measurements. `total` uses the input time unit.
- `measured` counts started plans. `skipped` counts plans whose measurement
  never started. `parts` counts the durations consumed across all plans.
- `exhausted` counts streams read to exhaustion. A tie on the final part can
  stop a stream before exhaustion is observed. Count actual operations or
  compare `parts` against a full run to quantify work saved.

Each stream must contain at least one nonnegative integer duration. A partial
sum is a lower bound on its final sum. When this bound reaches the best
complete total, the remaining work can only tie or lose. An optional
`lower_bound(plan)` in the same units can rule out a whole plan before
measurement. Only use a guaranteed floor, such as the cost of an already
measured prefix included in that plan's stream. Relative prices and predicted
latencies are unsafe for this purpose. Without a bound, every plan starts
unless an earlier plan costs zero.

Only consumed values can be checked. An invalid bound or an unseen negative
duration can invalidate the result. Independent timings can change the order
of close plans. This procedure makes no claim about unlisted schedules,
future timings or the stability of a planner's cost model.
