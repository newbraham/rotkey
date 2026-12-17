# OpenFHE measurements for rotkey v0.4.0

[View the five figures](rotkey-v0.4.0-openfhe.pdf) or read the
[experimental setup and limitations](../../cost-validation.md).
The tables summarize eight matched runs per workload. The measurements
come from the v0.4 candidate. The merged planner reproduced all 32 plan
choices and time predictions.

| CSV | What it measures |
| --- | --- |
| [Session results](summary.csv) | Total time, operation counts, memory and predictions for each strategy and query count |
| [Paired savings](paired.csv) | Median time saved, range and wins against each baseline |
| [Cost breakdown](components.csv) | Planning, setup, mean query time and memory for eight-query sessions |
| [First response](first-response.csv) | Time to the first result when planning for one query versus two, four or eight |

## Read the tables

`Q` is the number of queries sharing one setup. The four strategies are
`direct`, `binary`, `v03` and `v04`. The tables also include `prefix`, a
separate control that keeps the compact layout. Only eight-query runs
have comparable peak process memory measurements. The column
`peak_RSS_MiB` in `summary.csv` uses MiB. The `rss_peak` rows in
`components.csv` use bytes. Times are in milliseconds.

In `summary.csv`, `est_total_ms` predicts the v0.4 candidate's session
time. All 32 predictions were below the candidate's fastest measured
time for the corresponding workload and query count.

Positive `saving_pct` means the candidate used less time or memory than
the control. Each value is the median of eight paired percentages.

The first-response table compares v0.4 plans using the eight primary
runs per workload. It excludes the separate 12-pair follow-up on image
blocks described in the [study](../../cost-validation.md).
`cost2`, `cost4` and `cost8` give the query count used to choose the
control plan. `same_plan` tells you when both choices were identical.

## Verify the files

Run this command in this directory to check the four CSVs, two PNGs
and the PDF against [their SHA-256 hashes](measurements.sha256).

```sh
sha256sum --check --strict measurements.sha256
```

The signed Python package manifest covers the wheel and source distribution.
