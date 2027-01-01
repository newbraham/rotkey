# Plan with CKKS precision constraints

Use `optimize_precision` or `rotkey precision` when you want to bound rotation-key RSS, optional live ciphertext bytes, and predicted CKKS absolute error at the same time. The planner searches `scale_bits`, layouts, keys, rotation trees, and hoisting modes. It keeps the [`rotkey.plan` v1](plan-json.md) export format unchanged for C++ and Go executors.

## Quick start

Pass a joint workload, a key RSS budget, and a maximum allowed absolute error.

```sh
rotkey precision --slots 8 --threads 1 --memory-budget 64MiB \
  --max-error 1e-6 --workload examples/cost.json --json
```

Replace `--json` with `--plan-json` to export only the selected schedule in `rotkey.plan` v1 format. The `hoisting` field in the exported plan reflects whether hoisting was chosen.

```sh
rotkey precision --slots 8 --threads 1 --memory-budget 64MiB \
  --max-error 1e-6 --workload examples/cost.json --plan-json > plan.json
```

## Automatic `scale_bits` reduction

Use `--scale-range LOW:HIGH` in the CLI or `scale_range=(low, high)` in Python to let the planner reduce `scale_bits` when a looser error bound allows a smaller modulus chain or ring dimension.

```python
from rotkey.precision import optimize_precision

result = optimize_precision(
	16,
	(1, 4),
	[[(0, 1), (0, 3)]],
	memory_budget=256 * 1024**2,
	max_error=1e-4,
	depth=5,
	scale_range=(30, 50),
	threads=1,
)
assert result.feasible
assert result.selected.scale_bits == 35
assert result.selected.plan.estimate.ring_dimension == 16384
```

In this example, lowering `scale_bits` from 50 to 35 keeps the predicted error below `1e-4` and shrinks the ring dimension from 32,768 to 16,384. Higher-precision candidates remain on `result.frontier`.

## Cost model and Pareto frontier

The planner groups valid `scale_bits` values by `(ring_dimension, q_limbs, p_limbs, digits)` so each modulus regime builds candidate rotation trees once. It weights candidate selection by active `Q` limbs and passes those stage weights into `rotkey.hoist` schedules, including cardinal and symmetric trees for 2D stencils under tight key budgets. For each feasible candidate, it computes exact `Fraction` costs using `estimate_level_cost` from `rotkey.levels`:

- `setup_cost` scales key count by `digits * (q_limbs + p_limbs)` and `ring_dimension / 8192`.
- `query_cost` scales the limb-weighted stage cost by `ring_dimension / 8192`.
- `total_cost` equals `setup_cost + queries * query_cost`.

`result.frontier` keeps one representative per nondominated quadruple `(total_cost, rss_bytes, peak_bytes, max_error)`, sorted ascending. `result.selected` is the first entry.

## Calibrated error profiles

By default, `rotkey precision` uses the built-in `openfhe` error profile. Use `--backend` to select `openfhe`, `analytical`, `lattigo`, or `seal`, or pass a calibrated JSON file with `--error-profile`.

```sh
python -m examples.calibrate_error --backend seal \
  --from-summary-csv docs/assets/v0.7.0/summary.csv --out seal-error.json
rotkey precision --slots 8 --threads 1 --memory-budget 64MiB \
  --max-error 1e-4 --error-profile seal-error.json \
  --workload examples/cost.json --json
```

## Infeasibility diagnostics and exit codes

When no candidate meets every constraint, `optimize_precision` returns `result.feasible == False`, `result.selected == None`, `result.frontier == ()`, and a structured `PrecisionDiagnostics` object in `result.diagnostics`.

- `max_error_exceeded` reports `best_achievable_error`, `best_scale_bits`, and `bit_shortfall`.
- `depth_exceeded`, `memory_budget`, `intermediate_budget`, `integer_headroom`, `error_overflow`, and `step_limit` identify the active constraint that blocked every candidate.

CLI exit codes follow the other subcommands.

- `0` means a feasible plan was found.
- `1` means no feasible plan was found. With `--json`, the report is written to stdout with `diagnostics`. With `--plan-json`, stdout stays empty and the reason is written to stderr.
- `2` means an argument, workload, or profile file was invalid.

## Model limits

- Error predictions are conservative analytical bounds anchored to default backend coefficients, not runtime guarantees. Calibrate against your target backend with `examples/calibrate_error.py`.
- Rotation-key RSS and ring selection follow the OpenFHE 1.6.1 analytical model (`FLEXIBLEAUTOEXT`, `HYBRID` key switching). Verify actual key sizes and peak memory directly on Microsoft SEAL and Lattigo.
- The search explores heuristic candidates from `rotkey.fast` and `rotkey.hoist`. Failure to find a plan does not prove global infeasibility outside the evaluated candidate set.
