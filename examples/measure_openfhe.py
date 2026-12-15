"""Compare a calibrated estimate with a fresh CKKS key set on Linux."""

import argparse
import json
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import openfhe as fhe

from rotkey import calibrate_openfhe, plan


def memory_kib(file, field):
    for line in Path("/proc/self", file).read_text().splitlines():
        if line.startswith(field + ":"):
            return int(line.split()[1])
    raise RuntimeError(f"Missing {field} in /proc/self/{file}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--radix", type=int)
    parser.add_argument("--depth", type=int, default=2)
    args = parser.parse_args()

    slots = 16
    workload = plan(slots, range(-7, 9), radix=args.radix)
    calibration = calibrate_openfhe(slots, depth=args.depth)
    estimate = calibration.estimate(workload)

    params = fhe.CCParamsCKKSRNS()
    params.SetBatchSize(slots)
    params.SetMultiplicativeDepth(args.depth)
    params.SetScalingModSize(calibration.scale_bits)
    params.SetRingDim(calibration.ring_dimension)
    cc = fhe.GenCryptoContext(params)
    for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
        cc.Enable(feature)
    pair = cc.KeyGen()
    tag = pair.secretKey.GetKeyTag()
    before = memory_kib("smaps_rollup", "Rss")
    start = perf_counter()
    cc.EvalRotateKeyGen(pair.secretKey, list(workload.keys))
    keygen_seconds = perf_counter() - start
    after = memory_kib("smaps_rollup", "Rss")
    peak = memory_kib("status", "VmHWM")
    expected = {cc.FindAutomorphismIndex(k) for k in workload.keys}
    if set(cc.GetExistingEvalAutomorphismKeyIndices(tag)) != expected:
        raise RuntimeError("Unexpected OpenFHE rotation keys")

    with TemporaryDirectory() as directory:
        output = Path(directory) / "keys.bin"
        if not cc.SerializeEvalAutomorphismKey(str(output), fhe.BINARY, tag):
            raise RuntimeError("Could not serialize rotation keys")
        size = output.stat().st_size

    values = [i / slots for i in range(slots)]
    ciphertext = cc.Encrypt(pair.publicKey, cc.MakeCKKSPackedPlaintext(values))
    max_error = 0.0
    rotation_seconds = 0.0
    for offset, path in zip(workload.offsets, workload.paths, strict=True):
        rotated = ciphertext
        start = perf_counter()
        for step in path:
            rotated = cc.EvalRotate(rotated, step)
        rotation_seconds += perf_counter() - start
        plaintext = cc.Decrypt(pair.secretKey, rotated)
        plaintext.SetLength(slots)
        target = values[offset:] + values[:offset]
        for value, reference in zip(plaintext.GetRealPackedValue(), target, strict=True):
            error = abs(value - reference)
            if not error < 1e-5:
                raise RuntimeError(f"Incorrect rotation at offset {offset}")
            max_error = max(max_error, error)

    print(json.dumps({
        "openfhe": version("openfhe"),
        "slots": slots,
        "depth": args.depth,
        "scale_bits": calibration.scale_bits,
        "ring_dimension": cc.GetRingDimension(),
        "radix": workload.radix,
        "keys": len(workload.keys),
        "operations": workload.operations,
        "estimate": asdict(estimate),
        "serialized_bytes": size,
        "rss_delta_bytes": (after - before) * 1024,
        "process_peak_through_keygen_bytes": peak * 1024,
        "keygen_seconds": keygen_seconds,
        "rotation_seconds": rotation_seconds,
        "max_absolute_error": max_error,
    }, indent=2))


if __name__ == "__main__":
    main()
