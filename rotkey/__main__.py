import argparse
import json
from dataclasses import asdict

from rotkey import calibrate_openfhe, plan


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="rotkey",
        description="Plan rotation keys for CKKS slot rotations.",
    )
    parser.add_argument("--slots", "--s", required=True, type=int, help="number of slots")
    parser.add_argument("--radix", "--r", type=int, help="base for decomposing rotations")
    parser.add_argument("--json", action="store_true", help="emit the plan as JSON")
    parser.add_argument("--openfhe", action="store_true", help="estimate rotation-key bytes with OpenFHE")
    parser.add_argument("--depth", type=int, help="OpenFHE multiplicative depth (default: 2)")
    parser.add_argument("--scale-bits", type=int, help="OpenFHE scaling modulus size (default: 50)")
    parser.add_argument("--ring-dimension", type=int, help="OpenFHE ring dimension (default: automatic)")
    parser.add_argument("--threads", type=int, help="OpenMP threads for OpenFHE calibration")
    parser.add_argument("offsets", nargs="+", type=int, help="signed rotation offsets")
    args = parser.parse_intermixed_args()

    settings = {}
    for parameter in ("depth", "scale_bits", "ring_dimension", "threads"):
        value = getattr(args, parameter)
        if value is not None:
            if not args.openfhe:
                parser.error(f"--{parameter.replace('_', '-')} requires --openfhe")
            settings[parameter] = value

    try:
        result = plan(args.slots, args.offsets, radix=args.radix)
    except ValueError as error:
        parser.error(str(error))

    if args.openfhe:
        try:
            calibration = calibrate_openfhe(args.slots, **settings)
            estimate = calibration.estimate(result)
        except (ValueError, RuntimeError) as error:
            parser.error(str(error))
        parameters = {
            "slots": calibration.slots,
            "depth": calibration.depth,
            "scale_bits": calibration.scale_bits,
            "ring_dimension": calibration.ring_dimension,
            "threads": calibration.threads,
        }

    if args.json:
        output = asdict(result)
        if args.openfhe:
            output["memory"] = {"backend": "openfhe", "parameters": parameters, **asdict(estimate)}
        print(json.dumps(output))
        return

    keys = ", ".join(map(str, result.keys))
    print(f"Keys ({len(result.keys)}): {keys or 'none'}")
    print(f"Operations: {result.operations}")
    for offset, path in zip(result.offsets, result.paths):
        steps = " -> ".join(map(str, path))
        print(f"{offset}: {steps or 'identity'}")
    if args.openfhe:
        detail = ", ".join(f"{name}={value}" for name, value in parameters.items())
        print(f"OpenFHE CKKS ({detail})")
        print(f"Estimated serialized rotation keys: {estimate.serialized_bytes} bytes")
        rss = "unavailable" if estimate.rss_bytes is None else f"{estimate.rss_bytes} bytes"
        print(f"Estimated rotation-key RSS growth: {rss}")


if __name__ == "__main__":
    main()
