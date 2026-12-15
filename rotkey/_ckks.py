from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from math import prod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from rotkey import Plan


_CLASSIC_128_RING_LIMITS = (
    (218, 8192),
    (438, 16384),
    (881, 32768),
    (1747, 65536),
    (3523, 131072),
)


@dataclass(frozen=True)
class CKKSEstimate:
    """Raw rotation-key coefficient bytes and heuristic RSS growth."""

    coefficient_bytes: int
    rss_bytes: int
    ring_dimension: int
    threads: int
    q_limbs: int
    p_limbs: int
    digits: int
    depth: int
    scale_bits: int


def _validate_slots(slots: int) -> None:
    if not isinstance(slots, int) or isinstance(slots, bool):
        raise TypeError("slots must be an integer")
    if slots < 2 or slots & (slots - 1):
        raise ValueError("slots must be a power of two and at least 2")


def _validate_ckks_parameters(
    slots: int, depth: int, scale_bits: int, ring_dimension: int | None
) -> None:
    _validate_slots(slots)
    for name, value, minimum in (("depth", depth, 0), ("scale_bits", scale_bits, 1)):
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError(f"{name} must be an integer")
        if value < minimum:
            raise ValueError(f"{name} must be at least {minimum}")
    if ring_dimension is not None:
        if not isinstance(ring_dimension, int) or isinstance(ring_dimension, bool):
            raise TypeError("ring_dimension must be an integer or None")
        if ring_dimension < 2 * slots or ring_dimension & (ring_dimension - 1):
            raise ValueError("ring_dimension must be a power of two and at least twice slots")


def _thread_count(threads: int | None) -> int:
    if threads is not None:
        if not isinstance(threads, int) or isinstance(threads, bool):
            raise TypeError("threads must be an integer or None")
        if threads < 1:
            raise ValueError("threads must be at least 1")
    else:
        setting = os.environ.get("OMP_NUM_THREADS", "").split(",")[0].strip()
        if setting.isdecimal() and int(setting) > 0:
            threads = int(setting)
        else:
            try:
                threads = len(os.sched_getaffinity(0))
            except (AttributeError, OSError):
                threads = os.cpu_count() or 1
    limit = os.environ.get("OMP_THREAD_LIMIT", "").strip()
    return min(threads, int(limit)) if limit.isdecimal() and int(limit) > 0 else threads


def _ceil_div(dividend: int, divisor: int) -> int:
    return (dividend + divisor - 1) // divisor


def _is_prime(candidate: int) -> bool:
    odd = candidate - 1
    twos = 0
    while odd % 2 == 0:
        odd //= 2
        twos += 1
    for base in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        residue = pow(base, odd, candidate)
        if residue in (1, candidate - 1):
            continue
        for _ in range(twos - 1):
            residue = residue * residue % candidate
            if residue == candidate - 1:
                break
        else:
            return False
    return True


@lru_cache(maxsize=64)
def _leading_digit_p_limbs(ring: int, depth: int, scale_bits: int, digit_limbs: int) -> int:
    step = 2 * ring
    moduli: list[int] = []

    def find_prime(candidate: int, stride: int) -> int:
        while 1 < candidate < 2**64:
            if candidate not in moduli and _is_prime(candidate):
                return candidate
            candidate += stride
        raise ValueError("cannot construct the CKKS modulus chain for these settings")

    # FLEXIBLEAUTOEXT selects scaling primes from the last level back to the first.
    moduli.append(find_prime(_ceil_div(1 << scale_bits, step) * step + 1, step))
    scale = float(moduli[0])
    for level in range(1, depth):
        scale = scale**2 / moduli[-1]
        if not 0 < scale < 2**63:
            raise ValueError("CKKS scaling factor exceeds the signed 64-bit range")
        rounded = int(scale + 0.5)
        stride = -step if level % 2 else step
        candidate = rounded - rounded % step + 1 + 2 * stride
        moduli.append(find_prime(candidate, stride))
    first = find_prime((1 << 60) - step + 1, -step)
    digit = first * prod(moduli[-(digit_limbs - 1):])
    return _ceil_div(digit.bit_length() + 4, 60)


def _rss_growth_bytes(
    coefficient_bytes: int,
    limb_bytes: int,
    q_limbs: int,
    qp_limbs: int,
    digits: int,
    threads: int,
    key_count: int,
) -> int:
    if key_count == 0:
        return 0

    key_workers = min(key_count, threads)
    # Model static scheduling of the Q-limb a*s temporary from KeyGen.
    if key_count == 1:
        reused_limbs = q_limbs
        digit_workers = min(digits, threads)
        extension_workers = min(qp_limbs, threads)
    else:
        limbs_per_thread, extra_limbs = divmod(q_limbs, threads)
        reused_limbs = key_workers * limbs_per_thread + min(extra_limbs, key_workers)
        digit_workers = 1
        extension_workers = key_workers

    # A permuted secret, an extension, an error, and three scratch limbs per key.
    temporary_limbs = key_workers * (q_limbs + 2 * qp_limbs + 3)
    temporary_limbs += (digit_workers - 1) * (qp_limbs + 2)
    # Each permutation map uses 32-bit entries. One map's worth is offset per batch.
    permutation_bytes = (key_workers - 1) * (limb_bytes // 2)

    # Empirical allowances from Linux x86-64 with glibc and OpenFHE 1.6.1.
    overhead_kib = 128 + 20 * (key_workers + digit_workers - 2)
    overhead_kib += 16 * max(0, extension_workers - q_limbs)
    return (
        coefficient_bytes
        + (temporary_limbs - reused_limbs) * limb_bytes
        + permutation_bytes
        + overhead_kib * 1024
    )


def estimate_ckks(
    plan: Plan,
    *,
    depth: int = 2,
    scale_bits: int = 50,
    ring_dimension: int | None = None,
    threads: int | None = None,
) -> CKKSEstimate:
    """Size rotation keys for the default 64-bit OpenFHE 1.6.1 CKKS profile."""
    return _estimate_for_keys(
        plan.slots, len(set(plan.keys)), depth, scale_bits, ring_dimension, threads
    )


def _estimate_for_keys(
    slots: int,
    count: int,
    depth: int,
    scale_bits: int,
    ring_dimension: int | None,
    threads: int | None,
) -> CKKSEstimate:
    _validate_ckks_parameters(slots, depth, scale_bits, ring_dimension)
    if not 14 <= scale_bits <= 59:
        raise ValueError("scale_bits must be between 14 and 59 for analytical CKKS")
    width = _thread_count(threads)

    q_limbs = depth + 2
    if depth == 0:
        digits = 1
    elif depth <= 3:
        digits = 2
    else:
        digits = 3
    digit_limbs = _ceil_div(q_limbs, digits)
    # Q starts with a 60-bit modulus and ends with the 20-bit FLEXIBLEAUTOEXT modulus.
    largest_digit_bits = 80 if depth == 0 else 60 + (digit_limbs - 1) * scale_bits
    p_limbs = _ceil_div(largest_digit_bits + 4, 60)
    # OpenFHE uses a more conservative P bound for ring selection than for precomputation.
    p_bound = _ceil_div(largest_digit_bits + 5, 60)
    modulus_bound = 81 + depth * scale_bits + 60 * p_bound
    for bit_limit, minimum_ring in _CLASSIC_128_RING_LIMITS:
        if modulus_bound <= bit_limit:
            break
    else:
        raise ValueError("CKKS modulus bound exceeds 3523 bits in the analytical profile")

    if ring_dimension is None:
        if minimum_ring < 2 * slots:
            raise ValueError(
                f"{slots} slots exceed half the automatically selected ring dimension. "
                "Set ring_dimension (--ring-dimension) to a security-compatible power of two "
                f"of at least {2 * slots}, or reduce the slot count."
            )
        ring_dimension = minimum_ring
    elif ring_dimension < minimum_ring:
        raise ValueError(f"ring_dimension must be at least {minimum_ring} for these CKKS settings")
    elif ring_dimension > 2**30:
        raise ValueError("ring_dimension must be at most 2**30 for analytical CKKS")

    if p_limbs != p_bound or digit_limbs > 2:
        p_limbs = _leading_digit_p_limbs(ring_dimension, depth, scale_bits, digit_limbs)
        if p_limbs > p_bound:
            raise ValueError("CKKS modulus chain exceeds the estimated P limb bound")

    limb_bytes = ring_dimension * 8
    qp_limbs = q_limbs + p_limbs
    coefficient_bytes = 2 * digits * qp_limbs * limb_bytes * count
    rss_bytes = _rss_growth_bytes(
        coefficient_bytes, limb_bytes, q_limbs, qp_limbs, digits, width, count
    )

    return CKKSEstimate(
        coefficient_bytes=coefficient_bytes,
        rss_bytes=rss_bytes,
        ring_dimension=ring_dimension,
        threads=width,
        q_limbs=q_limbs,
        p_limbs=p_limbs,
        digits=digits,
        depth=depth,
        scale_bits=scale_bits,
    )
