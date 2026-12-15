import argparse
import json
from dataclasses import asdict

from rotkey import calibrate_openfhe, estimate_ckks, plan


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="rotkey",
        description="Plan rotation keys for CKKS slot rotations.",
    )
    parser.add_argument("--slots", "--s", required=True, type=int, help="number of slots")
    parser.add_argument("--radix", "--r", type=int, help="base for decomposing rotations")
    parser.add_argument("--json", action="store_true", help="emit the plan as JSON")
    backend = parser.add_mutually_exclusive_group()
    backend.add_argument("--openfhe", action="store_true", help="estimate rotation-key bytes with OpenFHE")
    backend.add_argument("--analytical", action="store_true", help="estimate rotation-key bytes without OpenFHE")
    parser.add_argument("--depth", type=int, help="CKKS multiplicative depth (default: 2)")
    parser.add_argument("--scale-bits", type=int, help="CKKS scaling modulus size (default: 50)")
    parser.add_argument("--ring-dimension", type=int, help="CKKS ring dimension (default: automatic)")
    parser.add_argument("--threads", type=int, help="OpenMP threads for the memory estimate")
    parser.add_argument("offsets", nargs="+", type=int, help="signed rotation offsets")
    args = parser.parse_intermixed_args()

    settings = {}
    for parameter in ("depth", "scale_bits", "ring_dimension", "threads"):
        value = getattr(args, parameter)
        if value is not None:
            if not (args.openfhe or args.analytical):
                parser.error(f"--{parameter.replace('_', '-')} requires --openfhe or --analytical")
            settings[parameter] = value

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
