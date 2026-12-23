# Check a decision under a search limit

Use `rotkey adaptive` when you have a range of plausible prices for keys,
rotations, and masks. It starts with a [fast plan](optimization.md#planning-without-a-timing-profile)
and tests whether any plan can beat it in that range. It can replace the
initial plan with a cheaper one.

```sh
rotkey adaptive --slots 8 --threads 1 --memory-budget 48MiB \
  --workload examples/cost.json --queries 4 --factor 5/2 --json
```

The [example](../examples/cost.json) requests shifts 1 and 3. Two keys
save one rotation per query. At unit prices, the four saved rotations
outweigh the extra key. At twice the key price and half the rotation price,
the plans tie. With a factor of 5/2, a single key can win.

```python
from fractions import Fraction
from rotkey.adaptive import optimize_adaptive

def decide(factor, limit=256):
    return optimize_adaptive(
        8, (1, 4), [[(0, 1), (0, 3)]], layouts=[range(4)],
        memory_budget=48 * 1024**2, threads=1, queries=4,
        factor=factor, max_candidates=limit,
    )

assert decide(2).stable is True
answer = decide(Fraction(5, 2))
assert answer.stable is False
assert answer.radius_squared == 4
assert len(answer.rival.keys) == 1
assert decide(2, limit=0).stable is None
```

## Read the result

`selected` is an executable [joint plan](optimization.md#shared-rotations-and-masks).
Check `reason` before relying on its optimality.

| `reason` | JSON `stable` | What the search proved |
| --- | --- | --- |
| `stable` | `true` | The plan minimizes weighted counts throughout the requested range. Ties count. |
| `weight_uncertainty` | `false` | The plan minimizes cost at the supplied prices. A rival wins at other allowed prices. |
| `candidate_limit` | `null` | Another key set needs examination beyond the specified limit. |
| `slot_limit` | `null` | An unresolved branch requires a multi-key search above 16 slots or exceeds the explicit step limit. |

Only `weight_uncertainty` returns a `rival` and the exact
[`radius_squared`](certified.md#what-stability-means) for the selected plan.
JSON encodes the fraction as a string. A stable result only proves the
requested factor. Use [`rotkey certify`](certified.md) for the entire
frontier and the largest stable factor on small instances. The two
searches may select different plans at a tie.

Each price varies independently between its supplied value divided by
`factor` and its value multiplied by `factor`. Pass an integer or fraction
of at least one. Use the same workload, weights, query count, CKKS settings,
and `--bound` as for `certify`. The default bound is `path`.

`--max-candidates` defaults to 256. The `examined` count includes each
individual key set tested per layout, even if unreachable. It excludes the
initial heuristic and checks that discard groups of candidates. With zero,
layout bounds alone can settle a decision. The limit does not cap elapsed
time or the cost of solving one tree.

The initial pass reads all custom layouts, even with `max_candidates=0`.
It keeps one tuple per distinct layout in input order. The second pass
recomputes stage offsets as needed. The key budget excludes this storage.
Use `itertools.islice(layouts, limit)` to bound a large input. The stability
result then covers only the supplied subset.

On a limit, the plan is provisional even at the supplied prices. The CLI
exits with status 0 for every returned plan, 1 if the fast planner cannot
supply a plan within its limits, and 2 for invalid inputs. The budget covers
estimated key RSS. The guarantee covers the given layouts and weighted
counts. It excludes execution time and intermediate memory.

## How the search can stop early

For a branch with lower count vector $B$, compare a feasible plan $A$
against $B$ using the [price test](certified.md#what-stability-means).
If $G \ge r^2 D$, then $A$ costs at most as much as any plan in that branch
at every allowed price. The search can discard the whole branch. If a
later plan replaces $A$ by the same rule, the inequality still holds by
transitivity. A plan that loses only at the center can still limit stability.

For each layout, count the nonzero targets per stage. They give a lower
bound on rotations. The number of masks is fixed. Increasing the key count
can only raise this lower bound on cost. Up to 16 slots, the search refines
it with the [exact solver's tree bounds](certified.md#why-pruning-preserves-the-frontier).

For one key, let $g$ be the greatest common divisor of the slot count $n$
and the nonzero targets. A feasible key $k$ has $d=\gcd(n,k)$ dividing $g$.
It can visit a target only at multiples of $g/d$ steps. Using $(g/d)k$
instead reaches all targets in at most as many steps with one key.
It therefore suffices to consider generators of the subgroup of multiples
of $g$.

Choose a target $t$ with $t/g$ odd. Since $n/g$ is a power of two, each
odd distance $j$ below $n/g$ specifies one such key by
$j(k/g) \equiv t/g \pmod{n/g}$. The stage that requests $t$ needs at
least $j$ calls. Testing distances in increasing order lets the planner
exclude all remaining one-key walks at once.

If the same stage needs both $t$ and $-t$, their distances are $j$ and
$n/g-j$. The search starts near the midpoint and visits odd distances in
order of increasing maximum. For example, reaching shifts 3 and -3 in
4,096 slots with one key takes at least 2,049 rotations. Distance 2,048
cannot reach an odd target. A single candidate attains the bound.
After the initial fast plan, the search expands a one-key walk only if
it returns that walk as the selected plan or its rival.
