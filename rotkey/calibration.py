"""Choose the first minimum among plans using partial measurements."""

from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass

from rotkey.joint import JointPlan


@dataclass(frozen=True)
class CalibrationResult:
    """Counts of started streams, exhausted streams, parts read and plans skipped."""

    selected: JointPlan
    total: int
    measured: int
    exhausted: int
    parts: int
    skipped: int


def _checked_cost(value: int, name: str) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")
    if value < 0:
        raise ValueError(f"{name} must be nonnegative")
    return value


def calibrate(
    plans: Iterable[JointPlan], measure: Callable[[JointPlan], Iterable[int]], *,
    lower_bound: Callable[[JointPlan], int] | None = None,
) -> CalibrationResult:
    """Select the first plan with the smallest sum of fixed time parts.

    Supply a finite sequence of plans and lazy measurements in common integer
    time units. Each part must be nonnegative. Each measurement must yield at least
    one part. A supplied lower bound must never exceed the full total, even
    for plans skipped without measurement. Only consumed parts are checked.

    A plan is skipped if its lower bound cannot beat the incumbent. A started
    measurement stops as soon as its partial sum reaches the incumbent's total.
    Measurement iterables and iterators are closed if they support close().
    """
    selected = None
    best_total = None
    measured = exhausted = parts = skipped = 0

    for plan in plans:
        if not isinstance(plan, JointPlan):
            raise TypeError("plans must contain JointPlan instances")
        if best_total == 0:
            skipped += 1
            continue
        bound = 0 if lower_bound is None else _checked_cost(lower_bound(plan), "lower bound")
        if best_total is not None and bound >= best_total:
            skipped += 1
            continue

        measured += 1
        start = parts
        total = 0
        with ExitStack() as stack:
            stream = measure(plan)
            close = getattr(stream, "close", None)
            if callable(close):
                stack.callback(close)
            iterator = iter(stream)
            if iterator is not stream:
                close = getattr(iterator, "close", None)
                if callable(close):
                    stack.callback(close)

            for part in iterator:
                total += _checked_cost(part, "time part")
                parts += 1
                if best_total is not None and total >= best_total:
                    break
            else:
                if parts == start:
                    raise ValueError("a measurement must yield at least one part")
                if total < bound:
                    raise ValueError("measurement total is below its lower bound")
                exhausted += 1
                selected, best_total = plan, total

    if selected is None or best_total is None:
        raise ValueError("provide at least one plan")

    return CalibrationResult(selected, best_total, measured, exhausted, parts, skipped)
