from collections.abc import Iterable
from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    slots: int
    radix: int | None
    offsets: tuple[int, ...]
    paths: tuple[tuple[int, ...], ...]
    keys: tuple[int, ...]
    operations: int


def plan(slots: int, offsets: Iterable[int], *, radix: int | None = None) -> Plan:
    """Plan each rotation and collect the distinct signed steps that need keys."""
    if not isinstance(slots, int) or isinstance(slots, bool):
        raise TypeError("slots must be an integer")
    if slots < 2 or slots & (slots - 1):
        raise ValueError("slots must be a power of two and at least 2")
    if radix is not None:
        if not isinstance(radix, int) or isinstance(radix, bool):
            raise TypeError("radix must be an integer or None")
        if radix < 2:
            raise ValueError("radix must be at least 2")

    original_offsets = tuple(offsets)
    if not original_offsets:
        raise ValueError("at least one offset is required")

    paths: list[tuple[int, ...]] = []
    for offset in original_offsets:
        if not isinstance(offset, int) or isinstance(offset, bool):
            raise TypeError("offsets must be integers")

        shift = offset % slots
        if shift > slots // 2:
            shift -= slots

        if shift == 0:
            paths.append(())
        elif radix is None:
            paths.append((shift,))
        else:
            remaining = abs(shift)
            place = -1 if shift < 0 else 1
            steps: list[int] = []
            while remaining:
                remaining, digit = divmod(remaining, radix)
                if digit:
                    steps.append(digit * place)
                place *= radix
            paths.append(tuple(steps))

    return Plan(
        slots=slots,
        radix=radix,
        offsets=original_offsets,
        paths=tuple(paths),
        keys=tuple(sorted({step for path in paths for step in path})),
        operations=sum(map(len, paths)),
    )
