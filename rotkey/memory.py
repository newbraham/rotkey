"""Estimate live CKKS ciphertext coefficients in examples.measure_queries.evaluate."""

from collections import Counter
from dataclasses import dataclass

from rotkey._ckks import _validate_ckks_parameters
from rotkey.joint import JointPlan, Stage
from rotkey.levels import LevelSchedule


@dataclass(frozen=True)
class StageMemory:
    """Peak usage from encryption or the incoming square through the last sum."""

    input_level: int
    product_level: int
    peak_bytes: int
    peak_live: int
    peak_by_level: tuple[tuple[int, int], ...]


@dataclass(frozen=True)
class MemoryEstimate:
    """Independent maxima for coefficient bytes and live ciphertext count.

    Both here and per stage, peak_by_level lists (level, count) pairs for
    occupied levels at the first byte peak. Counts may sum to less than peak_live.
    """

    peak_bytes: int
    peak_live: int
    peak_by_level: tuple[tuple[int, int], ...]
    stages: tuple[StageMemory, ...]


@dataclass(frozen=True, eq=False)
class _Ciphertext:
    level: int
    offset: int = 0


def _uses(stage: Stage, slots: int, keys: set[int]) -> Counter[int]:
    seen = {0}
    uses: Counter[int] = Counter()
    for child, parent, key in stage.steps:
        if (parent not in seen or child in seen or key not in keys
                or child != (parent + key) % slots):
            raise ValueError("expected a rotation tree rooted at zero")
        seen.add(child)
        uses[parent] += 1
    if len(set(stage.offsets)) != len(stage.offsets):
        raise ValueError("stage offsets must be distinct")
    if not stage.offsets or not seen.issuperset(stage.offsets):
        raise ValueError("each stage requires at least one mask and a path to every mask")
    return uses


def estimate_memory(
    plan: JointPlan,
    *,
    schedule: LevelSchedule | None = None,
) -> MemoryEstimate:
    """Estimate one query with OpenFHE 1.6.1 CKKS FLEXIBLEAUTOEXT or a LevelSchedule.

    Each degree-one ciphertext has two components. Each remaining Q limb
    stores eight bytes per coefficient per component. Sample each native
    return before Python replaces the old binding. Exclude keys, masks, native
    scratch, metadata and allocator costs.
    """
    if not isinstance(plan, JointPlan):
        raise TypeError("plan must be a JointPlan")
    if not plan.stages:
        raise ValueError("provide at least one stage")
    config = plan.estimate
    _validate_ckks_parameters(plan.slots, config.depth, config.scale_bits, config.ring_dimension)
    if schedule is None:
        if config.q_limbs != config.depth + 2:
            raise ValueError("expected depth + 2 Q limbs for FLEXIBLEAUTOEXT")
        if config.depth < 2 * len(plan.stages) - 1:
            raise ValueError("insufficient depth for the mask products and interstage squares")
        q_limbs = config.q_limbs
        level_pairs = tuple((2 * index, 2 * index + 1) for index in range(len(plan.stages)))
    else:
        if not isinstance(schedule, LevelSchedule):
            raise TypeError("schedule must be a LevelSchedule or None")
        if not schedule.feasible:
            raise ValueError("schedule is infeasible")
        if len(schedule.stages) != len(plan.stages):
            raise ValueError("schedule stage count does not match plan stage count")
        if schedule.chain.depth != config.depth:
            raise ValueError("schedule depth does not match plan depth")
        if schedule.chain.scale_bits != config.scale_bits:
            raise ValueError("schedule scale_bits does not match plan scale_bits")
        q_limbs = schedule.chain.q_limbs
        level_pairs = tuple((s.input_level, s.product_level) for s in schedule.stages)

    keys = set(plan.keys)
    stages: list[StageMemory] = []
    value = rotated = term = total = None
    for stage, (input_level, product_level) in zip(plan.stages, level_pairs, strict=True):
        uses = _uses(stage, plan.slots, keys)
        retained: set[_Ciphertext] = set()
        peak_bytes = peak_live = 0
        peak_by_level: tuple[tuple[int, int], ...] = ()

        def allocate(level: int, offset: int = 0) -> _Ciphertext:
            nonlocal peak_live, peak_bytes, peak_by_level
            result = _Ciphertext(level, offset)
            refs = {value, rotated, term, total, result}
            counts = Counter(x.level for x in refs if x is not None and x not in retained)
            if retained:
                counts[input_level] += len(retained)
            live = sum(counts.values())
            limbs = sum((q_limbs - k) * n for k, n in counts.items())
            size = 2 * 8 * config.ring_dimension * limbs
            peak_live = max(peak_live, live)
            if size > peak_bytes:
                peak_bytes = size
                peak_by_level = tuple(sorted(counts.items()))
            return result

        def rotate(parent: _Ciphertext, key: int) -> _Ciphertext:
            result = allocate(input_level, (parent.offset + key) % plan.slots)
            uses[parent.offset] -= 1
            if not uses[parent.offset]:
                retained.discard(parent)
            if uses[result.offset]:
                retained.add(result)
            return result

        value = allocate(input_level)
        total = None
        for _, rotated in stage.rotations(value, rotate):
            term = allocate(product_level)
            total = term if total is None else allocate(product_level)
        value = total
        stages.append(StageMemory(input_level, product_level, peak_bytes, peak_live, peak_by_level))

    peak = max(stages, key=lambda s: s.peak_bytes)
    return MemoryEstimate(peak.peak_bytes, max(s.peak_live for s in stages),
                          peak.peak_by_level, tuple(stages))
