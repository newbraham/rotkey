import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def _rss_bytes() -> int | None:
    try:
        with open("/proc/self/smaps_rollup", encoding="ascii") as smaps:
            for line in smaps:
                if line.startswith("Rss:"):
                    _, value, unit = line.split()
                    if unit == "kB":
                        return int(value) * 1024
    except (OSError, ValueError):
        pass
    return None


def _calibrate(
    count: int,
    slots: int,
    depth: int,
    scale_bits: int,
    ring_dimension: int | None = None,
) -> dict[str, int | None]:
    try:
        import openfhe as f
    except (ImportError, OSError) as error:
        raise RuntimeError(
            "install OpenFHE Python bindings compatible with this Python and platform "
            f"({error})"
        ) from error

    params = f.CCParamsCKKSRNS()
    params.SetMultiplicativeDepth(depth)
    params.SetScalingModSize(scale_bits)
    params.SetBatchSize(slots)
    if ring_dimension is not None:
        params.SetRingDim(ring_dimension)

    try:
        context = f.GenCryptoContext(params)
    except RuntimeError as error:
        if ring_dimension is None and "batch size" in str(error).lower():
            raise ValueError(
                f"{slots} slots exceed half the automatically selected ring dimension. "
                f"Set ring_dimension (--ring-dimension) to a security-compatible power of two "
                f"of at least {2 * slots}, or reduce the slot count."
            ) from error
        raise

    for feature in (f.PKE, f.KEYSWITCH, f.LEVELEDSHE):
        context.Enable(feature)
    pair = context.KeyGen()

    steps = list(range(1, count + 1))
    before = _rss_bytes()
    context.EvalRotateKeyGen(pair.secretKey, steps)
    after = _rss_bytes()
    growth = after - before if before is not None and after is not None else None

    size = None
    if count <= 2:
        with TemporaryDirectory(prefix="rotkey-") as directory:
            path = Path(directory) / "rotation-keys.bin"
            if not context.SerializeEvalAutomorphismKey(str(path), f.BINARY, pair.secretKey.GetKeyTag()):
                raise RuntimeError("could not serialize the OpenFHE rotation keys")
            size = path.stat().st_size

    return dict(
        slots=context.GetBatchSize(),
        depth=context.GetMultiplicativeDepth(),
        scale_bits=params.GetScalingModSize(),
        ring_dimension=context.GetRingDimension(),
        serialized_bytes=size,
        rss_bytes=growth,
    )


if __name__ == "__main__":
    try:
        print(json.dumps(_calibrate(*map(int, sys.argv[1:]))))
    except Exception as error:
        sys.exit(str(error))
