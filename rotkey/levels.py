"""Model CKKS stage levels, modulus-chain feasibility, and limb-weighted costs."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from fractions import Fraction
import math

from rotkey._objective import rational
from rotkey.joint import JointPlan
from rotkey.timing import StageTiming, _exact


_TRANSITION_KINDS = ("none", "square", "poly", "levels")
_SCALING_MODES = ("flexibleautoext", "fixed")


def _require_int(name: str, value: object, *, minimum: int = 0, maximum: int | None = None) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} must be at most {maximum}")
    return value


def _require_nonneg_real(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite nonnegative number")
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise ValueError(f"{name} must be a finite nonnegative number")
    return result


@dataclass(frozen=True)
class Transition:
    """Non-linear or explicit level transition applied after a linear stage."""

    kind: str = "none"
    degree: int | None = None
    levels: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.kind, str) or self.kind not in _TRANSITION_KINDS:
            raise ValueError(f"unsupported transition kind: {self.kind!r}")
        if self.kind in ("none", "square"):
            if self.degree is not None or self.levels is not None:
                raise ValueError(f"{self.kind} transition does not accept degree or levels")
        elif self.kind == "poly":
            if self.levels is not None:
                raise ValueError("poly transition does not accept levels")
            _require_int("degree", self.degree, minimum=2)
        else:
            if self.degree is not None:
                raise ValueError("levels transition does not accept degree")
            _require_int("levels", self.levels, minimum=0)

    @classmethod
    def none(cls) -> Transition:
        return cls("none")

    @classmethod
    def square(cls) -> Transition:
        return cls("square")

    @classmethod
    def poly(cls, degree: int) -> Transition:
        return cls("poly", degree=degree)

    @classmethod
    def consume(cls, levels: int) -> Transition:
        return cls("levels", levels=levels)

    @property
    def consumed_levels(self) -> int:
        if self.kind == "none":
            return 0
        if self.kind == "square":
            return 1
        if self.kind == "poly":
            assert self.degree is not None
            return (self.degree - 1).bit_length()
        assert self.levels is not None
        return self.levels


@dataclass(frozen=True)
class CircuitStage:
    """Level consumption and optional magnitude bounds for one linear stage."""

    after: Transition = Transition("none")
    mask_levels: int = 1
    max_input_abs: float | None = None
    max_output_abs: float | None = None
    name: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.after, Transition):
            raise TypeError("after must be a Transition")
        _require_int("mask_levels", self.mask_levels, minimum=0)
        if self.max_input_abs is not None:
            _require_nonneg_real("max_input_abs", self.max_input_abs)
        if self.max_output_abs is not None:
            _require_nonneg_real("max_output_abs", self.max_output_abs)
        if not isinstance(self.name, str):
            raise TypeError("name must be a string")


@dataclass(frozen=True)
class ChainModel:
    """Simplified CKKS modulus-chain parameters for level and headroom checks."""

    depth: int
    scale_bits: int = 50
    first_mod_bits: int = 60
    scaling_mode: str = "flexibleautoext"

    def __post_init__(self) -> None:
        _require_int("depth", self.depth, minimum=0)
        _require_int("scale_bits", self.scale_bits, minimum=14, maximum=59)
        _require_int("first_mod_bits", self.first_mod_bits, minimum=14, maximum=61)
        if not isinstance(self.scaling_mode, str) or self.scaling_mode not in _SCALING_MODES:
            raise ValueError(f"unsupported scaling_mode: {self.scaling_mode!r}")

    @property
    def q_limbs(self) -> int:
        return self.depth + 2 if self.scaling_mode == "flexibleautoext" else self.depth + 1

    @property
    def available_levels(self) -> int:
        return self.depth

    @property
    def headroom_bits(self) -> int:
        return self.first_mod_bits - self.scale_bits

    @property
    def max_magnitude(self) -> float:
        if self.headroom_bits < 1:
            return 0.0
        return float(1 << (self.headroom_bits - 1))


@dataclass(frozen=True)
class StageLevel:
    """Resolved modulus level and active limb counts for one stage."""

    index: int
    name: str
    input_level: int
    product_level: int
    output_level: int
    input_limbs: int
    product_limbs: int
    scale_bits: int
    headroom_bits: int
    feasible: bool


@dataclass(frozen=True)
class LevelViolation:
    """Diagnostic describing why a stage exceeds depth or integer headroom."""

    stage_index: int
    kind: str
    message: str
    required: int
    available: int


@dataclass(frozen=True)
class LevelSchedule:
    """Level assignment and feasibility report for an entire circuit."""

    chain: ChainModel
    stages: tuple[StageLevel, ...]
    total_levels: int
    remaining_levels: int
    violations: tuple[LevelViolation, ...]

    @property
    def feasible(self) -> bool:
        return not self.violations


def default_circuit(stage_count: int) -> tuple[CircuitStage, ...]:
    """Return the default v0.6/v0.7 circuit: square transitions between stages."""
    _require_int("stage_count", stage_count, minimum=1)
    return tuple(
        CircuitStage(
            after=Transition.square() if index < stage_count - 1 else Transition.none(),
            mask_levels=1,
        )
        for index in range(stage_count)
    )


def _required_int_bits(bound: float) -> int:
    if bound <= 0.0:
        return 1
    return int(math.floor(math.log2(bound))) + 2


def _available_int_bits(chain: ChainModel, level: int, *, is_final: bool) -> int:
    if is_final or chain.depth - level <= 0:
        return chain.headroom_bits
    return chain.first_mod_bits + (chain.depth - level - 1) * chain.scale_bits


def schedule_levels(chain: ChainModel, stages: Iterable[CircuitStage]) -> LevelSchedule:
    """Assign levels, active limbs, and feasibility checks across circuit stages."""
    if not isinstance(chain, ChainModel):
        raise TypeError("chain must be a ChainModel")
    stage_list = tuple(stages)
    if not stage_list:
        raise ValueError("provide at least one circuit stage")
    if any(not isinstance(stage, CircuitStage) for stage in stage_list):
        raise TypeError("stages must contain CircuitStage instances")

    level = 0
    resolved: list[StageLevel] = []
    violations: list[LevelViolation] = []
    last_index = len(stage_list) - 1

    for index, stage in enumerate(stage_list):
        stage_violations: list[LevelViolation] = []
        input_level = level
        product_level = input_level + stage.mask_levels
        output_level = product_level + stage.after.consumed_levels
        input_limbs = max(0, chain.q_limbs - input_level)
        product_limbs = max(0, chain.q_limbs - product_level)

        if product_level > chain.depth:
            stage_violations.append(LevelViolation(
                index,
                "depth_exceeded",
                f"stage {index} mask product reaches level {product_level}, exceeding depth {chain.depth}",
                required=product_level,
                available=chain.depth,
            ))
        elif output_level > chain.depth:
            stage_violations.append(LevelViolation(
                index,
                "depth_exceeded",
                f"stage {index} transition reaches level {output_level}, exceeding depth {chain.depth}",
                required=output_level,
                available=chain.depth,
            ))

        if stage.max_input_abs is not None and input_level <= chain.depth:
            required = _required_int_bits(stage.max_input_abs)
            available = _available_int_bits(chain, input_level, is_final=False)
            if required > available:
                stage_violations.append(LevelViolation(
                    index,
                    "integer_headroom",
                    f"stage {index} input bound {stage.max_input_abs:g} needs {required} bits, available {available}",
                    required=required,
                    available=available,
                ))

        is_final = index == last_index
        if stage.max_output_abs is not None and product_level <= chain.depth:
            required = _required_int_bits(stage.max_output_abs)
            available = _available_int_bits(chain, product_level, is_final=is_final)
            if required > available:
                stage_violations.append(LevelViolation(
                    index,
                    "integer_headroom",
                    f"stage {index} output bound {stage.max_output_abs:g} needs {required} bits, available {available}",
                    required=required,
                    available=available,
                ))

        if is_final and chain.headroom_bits < 1:
            stage_violations.append(LevelViolation(
                index,
                "integer_headroom",
                f"first_mod_bits ({chain.first_mod_bits}) must exceed scale_bits ({chain.scale_bits})",
                required=1,
                available=chain.headroom_bits,
            ))

        resolved.append(StageLevel(
            index=index,
            name=stage.name,
            input_level=input_level,
            product_level=product_level,
            output_level=output_level,
            input_limbs=input_limbs,
            product_limbs=product_limbs,
            scale_bits=chain.scale_bits,
            headroom_bits=_available_int_bits(chain, product_level, is_final=is_final),
            feasible=not stage_violations,
        ))
        violations.extend(stage_violations)
        level = output_level

    return LevelSchedule(
        chain=chain,
        stages=tuple(resolved),
        total_levels=level,
        remaining_levels=chain.available_levels - level,
        violations=tuple(violations),
    )


@dataclass(frozen=True)
class LevelCostModel:
    """Relative per-limb weights for rotations, hoisting, masks, and additions."""

    rotation_per_limb: int | float | Fraction = 1
    precompute_per_limb: int | float | Fraction = Fraction(1, 4)
    hoisted_per_limb: int | float | Fraction = Fraction(3, 4)
    mask_per_limb: int | float | Fraction = Fraction(1, 4)
    addition_per_limb: int | float | Fraction = Fraction(1, 16)

    def __post_init__(self) -> None:
        for name in (
            "rotation_per_limb",
            "precompute_per_limb",
            "hoisted_per_limb",
            "mask_per_limb",
            "addition_per_limb",
        ):
            raw = getattr(self, name)
            value = rational(raw)
            if value < 0:
                raise ValueError(f"{name} must be nonnegative")
            object.__setattr__(self, name, value)


@dataclass(frozen=True)
class StageLevelCost:
    """Exact limb-weighted operation prices for one stage."""

    stage_index: int
    input_limbs: int
    product_limbs: int
    rotation: Fraction
    precompute: Fraction
    hoisted: Fraction
    mask: Fraction
    addition: Fraction


@dataclass(frozen=True)
class StageCostBreakdown:
    """Counted operations and exact limb-weighted cost for one stage."""

    stage_index: int
    input_limbs: int
    product_limbs: int
    rotations: int
    hoisted_branches: int
    hoisted_rotations: int
    masks: int
    additions: int
    cost: Fraction


@dataclass(frozen=True)
class LevelCostEstimate:
    """Total and per-stage limb-weighted cost for a scheduled JointPlan."""

    total: Fraction
    stages: tuple[StageCostBreakdown, ...]


def stage_weights(
    schedule: LevelSchedule,
    model: LevelCostModel = LevelCostModel(),
) -> tuple[StageLevelCost, ...]:
    """Compute exact per-stage operation costs scaled by active Q limbs."""
    if not isinstance(schedule, LevelSchedule):
        raise TypeError("schedule must be a LevelSchedule")
    if not schedule.feasible:
        raise ValueError("schedule is infeasible")
    if not isinstance(model, LevelCostModel):
        raise TypeError("model must be a LevelCostModel")

    return tuple(
        StageLevelCost(
            stage_index=stage.index,
            input_limbs=stage.input_limbs,
            product_limbs=stage.product_limbs,
            rotation=model.rotation_per_limb * stage.input_limbs,
            precompute=model.precompute_per_limb * stage.input_limbs,
            hoisted=model.hoisted_per_limb * stage.input_limbs,
            mask=model.mask_per_limb * stage.input_limbs,
            addition=model.addition_per_limb * stage.product_limbs,
        )
        for stage in schedule.stages
    )


def estimate_level_cost(
    plan: JointPlan,
    schedule: LevelSchedule,
    *,
    model: LevelCostModel = LevelCostModel(),
    hoisted: bool = False,
) -> LevelCostEstimate:
    """Price a JointPlan with per-stage costs proportional to active Q limbs."""
    if not isinstance(plan, JointPlan):
        raise TypeError("plan must be a JointPlan")
    if type(hoisted) is not bool:
        raise TypeError("hoisted must be a bool")
    weights = stage_weights(schedule, model)
    if len(plan.stages) != len(weights):
        raise ValueError("schedule stage count does not match plan stage count")

    breakdowns: list[StageCostBreakdown] = []
    total = Fraction(0)
    for stage, weight in zip(plan.stages, weights, strict=True):
        masks = len(stage.offsets)
        if masks < 1:
            raise ValueError("each stage requires at least one mask")
        rotations = len(stage.steps)
        additions = masks - 1
        branches = shared = 0
        if hoisted:
            for count in Counter(parent for _, parent, _ in stage.steps).values():
                if count > 1:
                    branches += 1
                    shared += count
        stage_cost = (
            (rotations - shared) * weight.rotation
            + branches * weight.precompute
            + shared * weight.hoisted
            + masks * weight.mask
            + additions * weight.addition
        )
        total += stage_cost
        breakdowns.append(StageCostBreakdown(
            stage_index=weight.stage_index,
            input_limbs=weight.input_limbs,
            product_limbs=weight.product_limbs,
            rotations=rotations,
            hoisted_branches=branches,
            hoisted_rotations=shared,
            masks=masks,
            additions=additions,
            cost=stage_cost,
        ))

    return LevelCostEstimate(total=total, stages=tuple(breakdowns))


def stage_timings_from_schedule(
    schedule: LevelSchedule,
    base: StageTiming,
    *,
    reference_limbs: int | None = None,
) -> tuple[StageTiming, ...]:
    """Scale a reference StageTiming by each stage's active Q limb count."""
    if not isinstance(schedule, LevelSchedule):
        raise TypeError("schedule must be a LevelSchedule")
    if not schedule.feasible:
        raise ValueError("schedule is infeasible")
    if not isinstance(base, StageTiming):
        raise TypeError("base must be a StageTiming")
    ref = schedule.chain.q_limbs if reference_limbs is None else _require_int(
        "reference_limbs", reference_limbs, minimum=1
    )

    rot = _exact(base.rotation_ms)
    mask = _exact(base.mask_product_ms)
    add = _exact(base.addition_ms)
    return tuple(
        StageTiming(
            rotation_ms=float(rot * stage.input_limbs / ref),
            mask_product_ms=float(mask * stage.input_limbs / ref),
            addition_ms=float(add * stage.product_limbs / ref),
        )
        for stage in schedule.stages
    )
