"""Exact weights and operation counts for profile-free rotation planning."""

from collections.abc import Iterable
from fractions import Fraction


def rational(value: int | Fraction) -> Fraction:
    if isinstance(value, bool) or not isinstance(value, (int, Fraction)):
        raise TypeError("weights and factors must be integers or fractions")
    return Fraction(value)


def count_vector(width: int, rotations: Iterable[int], masks: Iterable[int]) -> tuple[int, ...]:
    return (width, *(count for stage in zip(rotations, masks) for count in stage))
