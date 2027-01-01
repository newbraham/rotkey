import argparse
import json
import math
import re
import sys
from dataclasses import asdict
from fractions import Fraction
from pathlib import Path

from rotkey import InfeasibleError, Optimization, calibrate_openfhe, estimate_ckks, optimize, plan
from rotkey._search import MAX_STEPS
from rotkey.joint import JointPlan, optimize_joint


def _options(parser: argparse.ArgumentParser, *, joint: bool = False) -> None:
    parser.add_argument("--slots", "--s", required=True, type=int, help="number of slots")
    parser.add_argument("--depth", type=int, help="CKKS multiplicative depth (default: 2)")
    parser.add_argument("--scale-bits", type=int, help="CKKS scaling modulus size (default: 50)")
    parser.add_argument("--ring-dimension", type=int, help="CKKS ring dimension (default: automatic)")
    parser.add_argument("--threads", type=int, help="OpenMP threads for the memory estimate")
    output = parser.add_mutually_exclusive_group() if joint else parser
    output.add_argument("--json", action="store_true", help="emit the result as JSON")
    if joint:
        output.add_argument("--plan-json", action="store_true", help="emit only the selected plan as JSON")


def _budget(value: str) -> int:
    match = re.fullmatch(r"([0-9]+)(B|KiB|MiB|GiB)?", value)
    if not match:
        raise argparse.ArgumentTypeError("use a whole number of bytes or a size such as 512MiB")
    units = {None: 1, "B": 1, "KiB": 1024, "MiB": 1024**2, "GiB": 1024**3}
    return int(match[1]) * units[match[2]]


def _weights(value: str) -> tuple[Fraction, ...]:
    parts = [part.strip() for part in value.split(",")]
    if not parts or any(not re.fullmatch(r"[+-]?[0-9]+(?:/[0-9]+)?", part) for part in parts):
        raise argparse.ArgumentTypeError(
            "use comma-separated integers or fractions such as 1,2,1 or 1/2,1/2,1"
        )
    try:
        return tuple(Fraction(part) for part in parts)
    except ZeroDivisionError as error:
        raise argparse.ArgumentTypeError("weight denominator must be nonzero") from error


def _factor(value: str) -> Fraction:
    if "," in value:
        raise argparse.ArgumentTypeError("use a single price factor such as 2 or 3/2")
    return _weights(value)[0]


def _scale_range(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"([0-9]+):([0-9]+)", value.strip())
    if not match:
        raise argparse.ArgumentTypeError("use LOW:HIGH such as 30:50")
    low, high = int(match[1]), int(match[2])
    if low < 14 or high > 59 or low > high:
        raise argparse.ArgumentTypeError("scale range must satisfy 14 <= LOW <= HIGH <= 59")
    return (low, high)


def _load_joint_workload(path: Path) -> tuple[tuple[int, int], list, list | None]:
    workload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(workload, dict) or workload.keys() not in (
        {"shape", "stages"}, {"shape", "stages", "layouts"},
    ):
        raise ValueError("workload must be a JSON object with shape, stages, and optional layouts")
    shape = workload["shape"]
    if not isinstance(shape, list) or len(shape) != 2:
        raise ValueError("shape must be a JSON array of [rows, cols]")
    stages = workload["stages"]
    if not isinstance(stages, list):
        raise ValueError("stages must be a JSON array")
    for index, stage in enumerate(stages, 1):
        if not isinstance(stage, list) or any(
            not isinstance(edge, list) or len(edge) != 2 for edge in stage
        ):
            raise ValueError(f"stage {index} must be a JSON array of [destination, source] pairs")
    layouts = workload.get("layouts")
    if "layouts" in workload and (
        not isinstance(layouts, list) or any(not isinstance(layout, list) for layout in layouts)
    ):
        raise ValueError("layouts must be a JSON array of slot mapping arrays")
    return tuple(shape), stages, layouts


def _optimize(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="rotkey optimize",
        description="Choose rotation keys under an estimated RSS budget after key generation.",
    )
    _options(parser)
    parser.add_argument("--memory-budget", type=_budget, required=True, help="bytes, KiB, MiB or GiB")
    parser.add_argument("--workload", type=Path, required=True, help="JSON array of offset and frequency pairs")
    args = parser.parse_args(argv)
    try:
        rows = json.loads(args.workload.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not rows:
            raise ValueError("workload must be a nonempty JSON array")
        for i, row in enumerate(rows):
            if not isinstance(row, dict) or row.keys() != {"offset", "frequency"}:
                raise ValueError(f"workload row {i + 1} must contain exactly offset and frequency")
        result = optimize(
            args.slots, (r["offset"] for r in rows),
            frequencies=(r["frequency"] for r in rows),
            memory_budget=args.memory_budget,
            **_settings(args),
        )
        if result.plan and result.plan.operations > MAX_STEPS:
            parser.error("output exceeds one million steps. Combine repeated rows into frequencies")
        _print_optimization(result, args.json)
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))
    if not result.feasible:
        raise SystemExit(1)


def _print_optimization(result: Optimization, as_json: bool) -> None:
    if as_json:
        output = asdict(result)
        output.update(
            feasible=result.feasible,
            margin_bytes=result.margin_bytes,
            shortfall_bytes=result.shortfall_bytes,
        )
        print(json.dumps(output))
    elif result.plan is not None:
        print(f"Search: {result.method}")
        print(f"Weighted operations: {result.weighted_operations}")
        print(f"Estimated RSS growth: {result.estimate.rss_bytes} bytes")
        print(f"Budget remaining: {result.margin_bytes} bytes")
        print("Keys:", ", ".join(map(str, result.plan.keys)) or "none")
        for offset, freq, path in zip(result.plan.offsets, result.frequencies, result.plan.paths):
            steps = " -> ".join(map(str, path)) or "identity"
            print(f"{offset} (x{freq}): {steps}")
    else:
        print(f"No feasible plan. Minimum estimated RSS growth: {result.estimate.rss_bytes} bytes")
        print(f"Budget shortfall: {result.shortfall_bytes} bytes")


def _print_plan_json(plan: JointPlan, *, hoisting: bool = False) -> None:
    print(json.dumps({
        "format": "rotkey.plan",
        "version": 1,
        "hoisting": hoisting,
        "slots": plan.slots,
        "layout": plan.layout,
        "keys": plan.keys,
        "stages": [{"offsets": stage.offsets, "steps": stage.steps} for stage in plan.stages],
    }))


def _cost_plan(args, shape, stages, layouts):
    from rotkey.cost import optimize_cost
    from rotkey.timing import TimeProfile

    try:
        profile = TimeProfile.from_dict(json.loads(args.profile.read_text(encoding="utf-8")))
    except (TypeError, KeyError, ValueError) as error:
        raise ValueError(f"invalid timing profile ({error})") from error
    for key, value in _settings(args).items():
        if value != getattr(profile, key):
            raise ValueError(f"{key} does not match the timing profile")
    result = optimize_cost(
        args.slots, shape, stages, profile=profile, queries=args.queries,
        memory_budget=args.memory_budget, intermediate_budget=args.intermediate_budget,
        layouts=layouts, max_candidates=args.max_candidates,
    )
    selected = result.selected
    if args.plan_json:
        _print_plan_json(selected.plan)
        return
    try:
        total = selected.time.total_ms(args.queries)
        average = selected.time.average_ms(args.queries)
    except OverflowError as error:
        raise ValueError("estimated query time exceeds the numeric range") from error
    if args.json:
        print(json.dumps(dict(asdict(result), environment=profile.environment,
                              queries=args.queries, total_ms=total, average_ms=average),
                         allow_nan=False))
        return
    print(f"Profile: {profile.environment}")
    print(f"Strategy: {selected.strategy}")
    print(f"Total (Q={args.queries}): {total:.4f} ms")
    print(f"Average: {average:.4f} ms/query")
    print(f"Planning: {result.planning_ms:.4f} ms")
    print(f"Setup: {selected.time.setup_ms:.4f} ms")
    print(f"Query: {selected.time.query_ms:.4f} ms")
    print(f"Rotation-key RSS estimate: {selected.plan.estimate.rss_bytes} bytes")
    print(f"Peak ciphertext coefficients: {selected.memory.peak_bytes} bytes")
    print(f"Frontier: {len(result.frontier)}")
    _print_joint(selected.plan)


def _hoisted_plan(args, shape, stages, layouts):
    from rotkey.hoist import HoistPrices, optimize_hoisted
    from rotkey.levels import ChainModel, default_circuit, schedule_levels

    queries = 1 if args.queries is None else args.queries
    prices = HoistPrices() if args.hoist_prices is None else HoistPrices(*args.hoist_prices)
    settings = _settings(args)
    schedule = None
    if args.level_weighted:
        depth = settings.setdefault("depth", max(2, 2 * len(stages) - 1))
        scale_bits = settings.setdefault("scale_bits", 50)
        schedule = schedule_levels(
            ChainModel(depth=depth, scale_bits=scale_bits),
            default_circuit(len(stages)),
        )
    choice = optimize_hoisted(
        args.slots, shape, stages, layouts=layouts, memory_budget=args.memory_budget,
        queries=queries, prices=prices, schedule=schedule, **settings,
    )
    if args.plan_json:
        _print_plan_json(choice.plan, hoisting=True)
        return
    if args.json:
        print(json.dumps(dict(plan=asdict(choice.plan), queries=queries, setup=str(choice.setup),
                              query=str(choice.query), total=str(choice.total)), allow_nan=False))
        return
    print(f"Rotation keys: {choice.setup} units")
    print(f"Per query: {choice.query} units")
    print(f"Total (Q={queries}): {choice.total} units")
    _print_joint(choice.plan)


def _joint(argv: list[str]) -> None:
    parser = argparse.ArgumentParser(
        prog="rotkey joint",
        description="Choose a packing layout and shared rotation keys under an estimated RSS budget.",
    )
    _options(parser, joint=True)
    parser.add_argument("--memory-budget", type=_budget, required=True, help="bytes, KiB, MiB or GiB")
    parser.add_argument(
        "--workload", type=Path, required=True, help="JSON object with shape, stages, and optional layouts",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fast", action="store_true", help="use a count-based heuristic without a profile")
    mode.add_argument("--hoisted", action="store_true", help="price shared rotation decompositions")
    parser.add_argument("--hoist-prices", type=_weights, metavar="K,R,P,H,M",
                        help="key, rotation, precompute, hoisted rotation and mask prices")
    parser.add_argument("--level-weighted", action="store_true",
                        help="weight hoisted stage costs by active Q limbs (requires --hoisted)")
    parser.add_argument("--profile", type=Path, help="timing profile JSON for cost-based planning")
    parser.add_argument("--queries", type=int, help="positive number of queries sharing one setup")
    parser.add_argument("--intermediate-budget", type=_budget, help="peak ciphertext coefficient bytes")
    parser.add_argument("--max-candidates", type=int, help="stop after this many candidate plans")
    args = parser.parse_args(argv)
    cost = any(x is not None for x in (args.profile, args.intermediate_budget, args.max_candidates))
    if args.hoist_prices is not None and (not args.hoisted or len(args.hoist_prices) != 5):
        parser.error("--hoist-prices requires --hoisted and five prices")
    if args.level_weighted and not args.hoisted:
        parser.error("--level-weighted requires --hoisted")
    if args.fast or args.hoisted:
        if cost:
            parser.error("profile options cannot be combined with --fast or --hoisted")
    elif cost or args.queries is not None:
        if args.profile is None or args.queries is None:
            parser.error("cost-based planning requires both --profile and --queries")
    try:
        shape, stages, layouts = _load_joint_workload(args.workload)
        if args.hoisted:
            _hoisted_plan(args, shape, stages, layouts)
            return
        if cost:
            _cost_plan(args, shape, stages, layouts)
            return
        settings = _settings(args)
        planner = optimize_joint
        if args.fast:
            from rotkey.fast import optimize_fast
            planner = optimize_fast
            if args.queries is not None:
                settings["queries"] = args.queries
        result = planner(args.slots, shape, stages, memory_budget=args.memory_budget,
                         layouts=layouts, **settings)
    except InfeasibleError as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))

    if args.plan_json:
        _print_plan_json(result)
        return
    if args.json:
        print(json.dumps(asdict(result)))
        return

    _print_joint(result)


def _decision(command: str, argv: list[str]) -> None:
    adaptive = command == "adaptive"
    parser = argparse.ArgumentParser(
        prog=f"rotkey {command}",
        description=("Check price stability under a search limit." if adaptive else
                     "Certify exact small CKKS rotation plans and weight stability."),
    )
    if adaptive:
        parser.add_argument("--factor", type=_factor, required=True, help="price factor of at least 1")
        parser.add_argument("--max-candidates", type=int, default=256,
                            help="maximum key sets to examine after the fast plan (default: 256)")
    _options(parser, joint=True)
    parser.add_argument("--memory-budget", type=_budget, required=True, help="bytes, KiB, MiB or GiB")
    parser.add_argument(
        "--workload", type=Path, required=True, help="JSON object with shape, stages, and optional layouts",
    )
    parser.add_argument("--queries", type=int, default=1, help="positive number of queries (default: 1)")
    parser.add_argument(
        "--weights", type=_weights,
        help="comma-separated positive integers or fractions for (keys, rot1, mask1, ...)",
    )
    parser.add_argument(
        "--bound", choices=("path", "combined", "suffix"), default="path",
        help="lower bound used during pruning (default: path)",
    )
    args = parser.parse_args(argv)
    try:
        shape, stages, layouts = _load_joint_workload(args.workload)
        settings = _settings(args)
        if adaptive:
            from rotkey.adaptive import optimize_adaptive as solve
            settings = dict(settings, factor=args.factor, max_candidates=args.max_candidates)
        else:
            from rotkey.certified import certify as solve
        result = solve(
            args.slots, shape, stages, memory_budget=args.memory_budget,
            queries=args.queries, weights=args.weights, layouts=layouts,
            bound=args.bound, **settings,
        )
    except InfeasibleError as error:
        print(f"{parser.prog}: {error}", file=sys.stderr)
        raise SystemExit(1) from None
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))

    if args.plan_json:
        _print_plan_json(result.selected)
        return

    try:
        radius = None if result.rival is None else str(result.radius_squared)
    except ValueError:
        parser.error("stability radius exceeds Python's decimal conversion limit")

    weights = args.weights if args.weights is not None else (1,) * (1 + 2 * len(stages))
    if args.json:
        output = {
            "selected": asdict(result.selected),
            "rival": None if result.rival is None else asdict(result.rival),
            "radius_squared": radius,
            "weights": list(map(str, weights)),
            "queries": args.queries,
            "bound": args.bound,
        }
        if adaptive:
            output.update(factor=str(args.factor), max_candidates=args.max_candidates,
                          stable=result.stable, reason=result.reason, examined=result.examined)
        else:
            output.update(frontier=[asdict(item) for item in result.frontier], universal=radius is None,
                          stats={**asdict(result.stats), "pruned": result.stats.pruned})
        print(json.dumps(output, allow_nan=False))
        return

    print(f"Bound: {args.bound}")
    print(f"Queries: {args.queries}")
    print("Weights:", ", ".join(map(str, weights)))
    if adaptive:
        print(f"Factor: {args.factor}")
        print(f"Decision: {result.reason}")
        print(f"Key sets examined: {result.examined}")
        if result.rival is not None:
            print(f"Stability radius^2: {radius}")
            print(f"Rival: keys={len(result.rival.keys)}, operations={result.rival.operations}")
        _print_joint(result.selected)
        return
    print(f"Frontier: {len(result.frontier)}")
    if radius is None:
        print("Stability radius^2: inf (universal)")
        print("Rival: none")
    else:
        try:
            factor = f" (max factor: {math.sqrt(float(result.radius_squared)):.4f})"
        except OverflowError:
            factor = ""
        print(f"Stability radius^2: {radius}{factor}")
        print(f"Rival: keys={len(result.rival.keys)}, operations={result.rival.operations}")
    stats = result.stats
    print(
        f"Search stats: solved={stats.solved}, pruned={stats.pruned} "
        f"(base={stats.base_pruned}, strengthened={stats.strengthened_pruned}), "
        f"infeasible={stats.infeasible}"
    )
    _print_joint(result.selected)


def _precision(argv: list[str]) -> None:
    from rotkey.precision import ErrorProfile, optimize_precision

    parser = argparse.ArgumentParser(
        prog="rotkey precision",
        description="Choose scale_bits, layout, keys, and rotation trees under memory and error bounds.",
    )
    _options(parser, joint=True)
    parser.add_argument("--memory-budget", type=_budget, required=True, help="bytes, KiB, MiB or GiB")
    parser.add_argument(
        "--workload", type=Path, required=True, help="JSON object with shape, stages, and optional layouts",
    )
    parser.add_argument("--max-error", type=float, required=True, help="maximum allowed absolute CKKS error")
    parser.add_argument("--scale-range", type=_scale_range, metavar="LOW:HIGH",
                        help="inclusive scale_bits search range (default: automatic)")
    parser.add_argument("--first-mod-bits", type=int, default=60, help="first modulus prime size (default: 60)")
    parser.add_argument("--intermediate-budget", type=_budget, help="peak ciphertext coefficient bytes")
    parser.add_argument("--queries", type=int, default=1, help="positive number of queries (default: 1)")
    parser.add_argument("--input-bound", type=float, default=1.0, help="maximum input magnitude (default: 1.0)")
    parser.add_argument("--max-candidates", type=int, help="stop after this many candidates per regime")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--backend", choices=("openfhe", "analytical", "lattigo", "seal"),
                        help="built-in error profile backend (default: openfhe)")
    source.add_argument("--error-profile", type=Path, help="calibrated ErrorProfile JSON file")
    hoist_group = parser.add_mutually_exclusive_group()
    hoist_group.add_argument("--hoisted", action="store_true", help="require hoisted evaluation")
    hoist_group.add_argument("--no-hoisted", action="store_true", help="disable hoisted evaluation")
    args = parser.parse_args(argv)
    if args.scale_bits is not None and args.scale_range is not None:
        parser.error("use either --scale-bits or --scale-range, not both")

    hoisted = True if args.hoisted else (False if args.no_hoisted else None)
    try:
        shape, stages, layouts = _load_joint_workload(args.workload)
        profile = None
        if args.error_profile is not None:
            profile = ErrorProfile.from_dict(json.loads(args.error_profile.read_text(encoding="utf-8")))
        result = optimize_precision(
            args.slots, shape, stages,
            memory_budget=args.memory_budget,
            max_error=args.max_error,
            depth=args.depth,
            scale_bits=args.scale_bits,
            scale_range=args.scale_range,
            first_mod_bits=args.first_mod_bits,
            ring_dimension=args.ring_dimension,
            threads=args.threads,
            queries=args.queries,
            intermediate_budget=args.intermediate_budget,
            layouts=layouts,
            profile=profile,
            backend=args.backend,
            input_bound=args.input_bound,
            hoisted=hoisted,
            max_candidates=args.max_candidates,
        )
    except (OSError, ValueError, TypeError) as error:
        parser.error(str(error))

    if args.plan_json:
        if not result.feasible or result.selected is None:
            assert result.diagnostics is not None
            print(f"{parser.prog}: {result.diagnostics.message}", file=sys.stderr)
            raise SystemExit(1)
        _print_plan_json(result.selected.plan, hoisting=result.selected.hoisted)
        return

    if args.json:
        print(json.dumps(result.to_dict(), allow_nan=False))
        if not result.feasible:
            raise SystemExit(1)
        return

    if not result.feasible or result.selected is None:
        assert result.diagnostics is not None
        diag = result.diagnostics
        print(f"No feasible plan ({diag.reason}): {diag.message}")
        if diag.best_achievable_error is not None:
            print(f"Best achievable error: {diag.best_achievable_error:.3e} (scale_bits={diag.best_scale_bits})")
        if diag.bit_shortfall is not None:
            print(f"Bit shortfall: {diag.bit_shortfall:.2f} bits")
        print(f"Scales tried: {result.scale_bits_tried[0]}..{result.scale_bits_tried[-1]}")
        raise SystemExit(1)

    sel = result.selected
    print(f"Scale bits: {sel.scale_bits}")
    print(f"Ring dimension: {sel.plan.estimate.ring_dimension}")
    print(f"Hoisted: {sel.hoisted}")
    print(f"Strategy: {sel.strategy}")
    print(f"Total cost (Q={result.queries}): {float(sel.total_cost):.4f} units")
    print(f"Setup cost: {float(sel.setup_cost):.4f} units")
    print(f"Query cost: {float(sel.query_cost):.4f} units")
    print(f"Predicted max error: {sel.precision.max_error:.3e} ({sel.precision.effective_bits:.2f} effective bits)")
    print(f"Rotation-key RSS estimate: {sel.plan.estimate.rss_bytes} bytes")
    print(f"Peak ciphertext coefficients: {sel.memory.peak_bytes} bytes")
    print(f"Frontier: {len(result.frontier)}")
    _print_joint(sel.plan)


def _print_joint(result) -> None:
    print("Layout:", ", ".join(map(str, result.layout)))
    print("Keys:", ", ".join(map(str, result.keys)) or "none")
    print(f"Operations: {result.operations}")
    for index, stage in enumerate(result.stages, 1):
        print(f"Stage {index} offsets:", ", ".join(map(str, stage.offsets)))
        for offset, parent, key in stage.steps:
            print(f"  {parent} -> {offset} using key {key}")


def _settings(args: argparse.Namespace) -> dict[str, int]:
    names = ("depth", "scale_bits", "ring_dimension", "threads")
    return {name: getattr(args, name) for name in names if getattr(args, name) is not None}


def main() -> None:
    if sys.argv[1:2] == ["optimize"]:
        _optimize(sys.argv[2:])
        return
    if sys.argv[1:2] == ["joint"]:
        _joint(sys.argv[2:])
        return
    if sys.argv[1:2] == ["precision"]:
        _precision(sys.argv[2:])
        return
    if len(sys.argv) > 1 and sys.argv[1] in ("certify", "adaptive"):
        _decision(sys.argv[1], sys.argv[2:])
        return

    parser = argparse.ArgumentParser(
        prog="rotkey",
        description="Plan rotation keys for CKKS slot rotations.",
        epilog=(
            "See rotkey optimize --help, rotkey joint --help, rotkey precision --help, "
            "rotkey adaptive --help, or rotkey certify --help."
        ),
    )
    _options(parser)
    parser.add_argument("--radix", "--r", type=int, help="base for decomposing rotations")
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--openfhe", action="store_true", help="estimate rotation-key bytes with OpenFHE")
    backend.add_argument("--analytical", action="store_true", help="estimate rotation-key bytes without OpenFHE")
    parser.add_argument("offsets", nargs="+", type=int, help="signed rotation offsets")
    args = parser.parse_intermixed_args()

    settings = _settings(args)
    if settings and not (args.openfhe or args.analytical):
        option = next(iter(settings)).replace("_", "-")
        parser.error(f"--{option} requires --openfhe or --analytical")

    memory = None
    try:
        result = plan(args.slots, args.offsets, radix=args.radix)
        if args.openfhe:
            calibration = calibrate_openfhe(args.slots, **settings)
            estimate = calibration.estimate(result)
            parameters = {
                "slots": calibration.slots,
                "depth": calibration.depth,
                "scale_bits": calibration.scale_bits,
                "ring_dimension": calibration.ring_dimension,
                "threads": calibration.threads,
            }
            memory = {"backend": "openfhe", "parameters": parameters, **asdict(estimate)}
            profile_label = "OpenFHE CKKS"
            size_label = "Estimated serialized rotation keys"
            size = estimate.serialized_bytes
            rss_label = "Estimated rotation-key RSS growth"
        elif args.analytical:
            estimate = estimate_ckks(result, **settings)
            parameters = {
                "slots": result.slots,
                "depth": estimate.depth,
                "scale_bits": estimate.scale_bits,
                "ring_dimension": estimate.ring_dimension,
                "threads": estimate.threads,
                "q_limbs": estimate.q_limbs,
                "p_limbs": estimate.p_limbs,
                "digits": estimate.digits,
            }
            memory = {
                "backend": "analytical",
                "parameters": parameters,
                "coefficient_bytes": estimate.coefficient_bytes,
                "rss_bytes": estimate.rss_bytes,
            }
            profile_label = "Analytical CKKS"
            size_label = "Raw rotation-key coefficients"
            size = estimate.coefficient_bytes
            rss_label = "Heuristic rotation-key RSS growth"
    except (ValueError, RuntimeError) as error:
        parser.error(str(error))

    if args.json:
        output = asdict(result)
        if memory is not None:
            output["memory"] = memory
        print(json.dumps(output))
        return

    keys = ", ".join(map(str, result.keys))
    print(f"Keys ({len(result.keys)}): {keys or 'none'}")
    print(f"Operations: {result.operations}")
    for offset, path in zip(result.offsets, result.paths):
        steps = " -> ".join(map(str, path))
        print(f"{offset}: {steps or 'identity'}")
    if memory is not None:
        detail = ", ".join(f"{name}={value}" for name, value in parameters.items())
        print(f"{profile_label} ({detail})")
        print(f"{size_label}: {size} bytes")
        rss = "unavailable" if estimate.rss_bytes is None else f"{estimate.rss_bytes} bytes"
        print(f"{rss_label}: {rss}")


if __name__ == "__main__":
    main()
