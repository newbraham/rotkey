import argparse
import json
from dataclasses import asdict

from rotkey import plan


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="rotkey",
        description="Plan rotation keys for CKKS slot rotations.",
    )
    parser.add_argument("--slots", required=True, type=int, help="number of slots")
    parser.add_argument("--radix", type=int, help="base for decomposing rotations")
    parser.add_argument("--json", action="store_true", help="emit the plan as JSON")
    parser.add_argument("offsets", nargs="+", type=int, help="signed rotation offsets")
    args = parser.parse_intermixed_args()

    try:
        result = plan(args.slots, args.offsets, radix=args.radix)
    except ValueError as error:
        parser.error(str(error))

    if args.json:
        print(json.dumps(asdict(result)))
        return

    keys = ", ".join(map(str, result.keys))
    print(f"Keys ({len(result.keys)}): {keys or 'none'}")
    print(f"Operations: {result.operations}")
    for offset, path in zip(result.offsets, result.paths):
        steps = " -> ".join(map(str, path))
        print(f"{offset}: {steps or 'identity'}")


if __name__ == "__main__":
    main()
