"""Analytical and calibrable CKKS numerical error model for rotation plans."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from fractions import Fraction
from functools import cache
import math

from rotkey._ckks import _estimate_for_keys, _validate_slots
from rotkey._objective import rational
from rotkey._search import MAX_STEPS
from rotkey.fast import _candidates as _fast_candidates, _capacity
from rotkey.hoist import _schedules as _hoist_schedules
from rotkey.joint import JointPlan, Stage, _checked_layouts, _edges, _shape
from rotkey.levels import (
    ChainModel,
    CircuitStage,
    LevelCostEstimate,
    LevelCostModel,
    LevelSchedule,
    Transition,
    default_circuit,
    estimate_level_cost,
    schedule_levels,
)
from rotkey.memory import MemoryEstimate, estimate_memory


_KEY_SWITCH_MODES = ("hybrid", "single_prime")
_SCALING_MODES = ("flexibleautoext", "fixed")


def _require_nonneg_real(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a finite nonnegative number")
    result = float(value)
    if not math.isfinite(result) or result < 0.0:
        raise ValueError(f"{name} must be a finite nonnegative number")
    return result


def _require_int(name: str, value: object, *, minimum: int = 0) -> int:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")
    if value < minimum:
        raise ValueError(f"{name} must be at least {minimum}")
    return value


@dataclass(frozen=True)
class ErrorProfile:
    """Backend noise coefficients calibrated in units of sqrt(N) * 2^(-scale_bits)."""

    backend: str
    key_switch: str = "hybrid"
    scaling_mode: str = "flexibleautoext"
    encoding_coeff: float = 20.0
    rotation_coeff: float = 6.0
    mask_coeff: float = 4.0
    rescale_coeff: float = 12.0
    relin_coeff: float = 15.0
    scale_drift_coeff: float = 0.0
    safety_factor: float = 2.0

    def __post_init__(self) -> None:
        if not isinstance(self.backend, str):
            raise TypeError("backend must be a string")
        if not self.backend.strip():
            raise ValueError("backend must be nonempty")
        if not isinstance(self.key_switch, str) or self.key_switch not in _KEY_SWITCH_MODES:
            raise ValueError(f"unsupported key_switch mode: {self.key_switch!r}")
        if not isinstance(self.scaling_mode, str) or self.scaling_mode not in _SCALING_MODES:
            raise ValueError(f"unsupported scaling_mode: {self.scaling_mode!r}")
        for name in (
            "encoding_coeff",
            "rotation_coeff",
            "mask_coeff",
            "rescale_coeff",
            "relin_coeff",
            "scale_drift_coeff",
        ):
            object.__setattr__(self, name, _require_nonneg_real(name, getattr(self, name)))
        sf = _require_nonneg_real("safety_factor", self.safety_factor)
        if sf < 1.0:
            raise ValueError("safety_factor must be at least 1.0")
        object.__setattr__(self, "safety_factor", sf)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> ErrorProfile:
        if not isinstance(data, dict):
            raise TypeError("data must be a dict")
        return cls(**data)


def default_error_profile(backend: str = "openfhe") -> ErrorProfile:
    """Return built-in noise coefficients anchored to v0.7 measurements."""
    if not isinstance(backend, str):
        raise TypeError("backend must be a string")
    name = backend.strip().lower()
    if name in ("openfhe", "analytical"):
        return ErrorProfile(
            backend=name,
            key_switch="hybrid",
            scaling_mode="flexibleautoext",
            encoding_coeff=55.0,
            rotation_coeff=17.0,
            mask_coeff=11.0,
            rescale_coeff=33.0,
            relin_coeff=42.0,
            scale_drift_coeff=0.0,
            safety_factor=2.0,
        )
    if name == "lattigo":
        return ErrorProfile(
            backend="lattigo",
            key_switch="single_prime",
            scaling_mode="fixed",
            encoding_coeff=120.0,
            rotation_coeff=50.0,
            mask_coeff=30.0,
            rescale_coeff=90.0,
            relin_coeff=100.0,
            scale_drift_coeff=40.0,
            safety_factor=2.0,
        )
    if name == "seal":
        return ErrorProfile(
            backend="seal",
            key_switch="single_prime",
            scaling_mode="fixed",
            encoding_coeff=640.0,
            rotation_coeff=960.0,
            mask_coeff=480.0,
            rescale_coeff=2000.0,
            relin_coeff=2000.0,
            scale_drift_coeff=1200.0,
            safety_factor=2.0,
        )
    raise ValueError(f"unsupported backend: {backend!r}")


@dataclass(frozen=True)
class StageSignal:
    """Optional magnitude and per-offset norm metadata for one stage."""

    mask_l1_norm: float = 1.0
    offset_norms: tuple[tuple[int, float], ...] | None = None
    max_output_abs: float | None = None
    poly_lipschitz: float | None = None
    after: Transition | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "mask_l1_norm", _require_nonneg_real("mask_l1_norm", self.mask_l1_norm))
        if self.offset_norms is not None:
            seen: set[int] = set()
            cleaned: list[tuple[int, float]] = []
            for entry in self.offset_norms:
                if not isinstance(entry, tuple) or len(entry) != 2:
                    raise TypeError("offset_norms entries must be (offset, norm) pairs")
                offset = _require_int("offset", entry[0], minimum=0)
                if offset in seen:
                    raise ValueError(f"duplicate offset in offset_norms: {offset}")
                seen.add(offset)
                cleaned.append((offset, _require_nonneg_real("norm", entry[1])))
            object.__setattr__(self, "offset_norms", tuple(cleaned))
        if self.max_output_abs is not None:
            object.__setattr__(self, "max_output_abs", _require_nonneg_real("max_output_abs", self.max_output_abs))
        if self.poly_lipschitz is not None:
            object.__setattr__(self, "poly_lipschitz", _require_nonneg_real("poly_lipschitz", self.poly_lipschitz))
        if self.after is not None and not isinstance(self.after, Transition):
            raise TypeError("after must be a Transition or None")


@dataclass(frozen=True)
class StageError:
    """Estimated error breakdown and headroom status for one stage."""

    stage_index: int
    input_error: float
    rotation_error: float
    mask_error: float
    rescale_error: float
    transition_error: float
    output_error: float
    max_tree_depth: int
    output_magnitude: float
    headroom_bits: int
    headroom_ok: bool


@dataclass(frozen=True)
class PrecisionEstimate:
    """End-to-end CKKS error bound and feasibility report for a JointPlan."""

    max_error: float
    effective_bits: float
    output_magnitude: float
    headroom_bits: int
    feasible: bool
    infeasibility_reason: str | None
    stages: tuple[StageError, ...]
    schedule: LevelSchedule
    profile: ErrorProfile
    encoding_error: float
    rotation_error: float
    mask_error: float
    rescale_error: float
    transition_error: float


def stage_tree_depths(stage: Stage, slots: int) -> dict[int, int]:
    """Return distance from root 0 to every reached offset in a stage tree."""
    if not isinstance(stage, Stage):
        raise TypeError("stage must be a Stage")
    _validate_slots(slots)

    depths: dict[int, int] = {0: 0}
    for child, parent, key in stage.steps:
        if parent not in depths or child in depths or child != (parent + key) % slots:
            raise ValueError("expected a rotation tree rooted at zero")
        depths[child] = depths[parent] + 1
    if len(set(stage.offsets)) != len(stage.offsets):
        raise ValueError("stage offsets must be distinct")
    if not stage.offsets or not all(offset in depths for offset in stage.offsets):
        raise ValueError("each stage requires at least one mask and a path to every mask")
    return depths


def _effective_depths(stage: Stage, slots: int, hoisted: bool) -> tuple[dict[int, int], dict[int, float]]:
    depths = stage_tree_depths(stage, slots)
    if not hoisted:
        return depths, {node: float(d) for node, d in depths.items()}
    parent_counts = Counter(parent for _, parent, _ in stage.steps)
    eff: dict[int, float] = {0: 0.0}
    for child, parent, _ in stage.steps:
        weight = 0.85 if parent_counts[parent] > 1 else 1.0
        eff[child] = eff[parent] + weight
    return depths, eff


def _fits_headroom(magnitude: float, error: float, headroom_bits: int) -> bool:
    if headroom_bits < 1:
        return False
    total = magnitude + error
    if not math.isfinite(total):
        return False
    if total <= 0.0:
        return True
    return math.log2(total) < (headroom_bits - 1)


def estimate_error(
    plan: JointPlan,
    *,
    schedule: LevelSchedule | None = None,
    profile: ErrorProfile | None = None,
    input_bound: float = 1.0,
    stage_signals: Iterable[StageSignal] | None = None,
    hoisted: bool = False,
) -> PrecisionEstimate:
    """Estimate a conservative upper bound on slotwise CKKS absolute error."""
    if not isinstance(plan, JointPlan):
        raise TypeError("plan must be a JointPlan")
    if not plan.stages:
        raise ValueError("provide at least one stage")
    if profile is None:
        profile = default_error_profile("openfhe")
    elif not isinstance(profile, ErrorProfile):
        raise TypeError("profile must be an ErrorProfile or None")
    if type(hoisted) is not bool:
        raise TypeError("hoisted must be a bool")
    bound = _require_nonneg_real("input_bound", input_bound)

    if schedule is None:
        chain = ChainModel(
            depth=plan.estimate.depth,
            scale_bits=plan.estimate.scale_bits,
            scaling_mode=profile.scaling_mode,
        )
        schedule = schedule_levels(chain, default_circuit(len(plan.stages)))
    else:
        if not isinstance(schedule, LevelSchedule):
            raise TypeError("schedule must be a LevelSchedule or None")
        if len(schedule.stages) != len(plan.stages):
            raise ValueError("schedule stage count does not match plan stage count")
        if schedule.chain.depth != plan.estimate.depth:
            raise ValueError("schedule depth does not match plan depth")
        if schedule.chain.scale_bits != plan.estimate.scale_bits:
            raise ValueError("schedule scale_bits does not match plan scale_bits")

    if stage_signals is None:
        signals = tuple(StageSignal() for _ in plan.stages)
    else:
        signals = tuple(stage_signals)
        if len(signals) != len(plan.stages):
            raise ValueError("stage_signals length must match plan stage count")
        if any(not isinstance(sig, StageSignal) for sig in signals):
            raise TypeError("stage_signals must contain StageSignal instances")

    unit = math.sqrt(plan.estimate.ring_dimension) * math.ldexp(1.0, -schedule.chain.scale_bits)
    ks_mult = 1.0 if profile.key_switch == "hybrid" else 1.25
    sf = profile.safety_factor

    enc_err = sf * profile.encoding_coeff * unit
    cur_err = enc_err
    cur_mag = bound

    total_rot = 0.0
    total_mask = 0.0
    total_rescale = 0.0
    total_trans = 0.0
    stage_errors: list[StageError] = []

    for index, (stage, st_level, signal) in enumerate(zip(plan.stages, schedule.stages, signals, strict=True)):
        depths, eff_depths = _effective_depths(stage, plan.slots, hoisted)
        max_depth = max(depths[offset] for offset in stage.offsets)
        limb_scale = math.sqrt(max(1, st_level.input_limbs))
        step_err = sf * profile.rotation_coeff * ks_mult * limb_scale * unit

        if signal.offset_norms is not None:
            offset_set = set(stage.offsets)
            norm_map = dict(signal.offset_norms)
            unknown = set(norm_map) - offset_set
            if unknown:
                raise ValueError(f"offset_norms contains offsets not in stage {index}: {sorted(unknown)}")
            l1 = sum(norm_map.get(offset, 0.0) for offset in stage.offsets)
            rot_added = sum(norm_map.get(offset, 0.0) * eff_depths[offset] * step_err for offset in stage.offsets)
        else:
            l1 = signal.mask_l1_norm
            max_eff = max(eff_depths[offset] for offset in stage.offsets)
            rot_added = l1 * max_eff * step_err

        prop_in = l1 * cur_err
        mask_added = sf * profile.mask_coeff * math.sqrt(len(stage.offsets)) * max(1.0, cur_mag) * unit
        prod_mag = l1 * cur_mag
        if signal.max_output_abs is not None:
            prod_mag = min(prod_mag, signal.max_output_abs)
        rescale_added = (
            0.0
            if st_level.product_level == st_level.input_level
            else sf * (profile.rescale_coeff + profile.scale_drift_coeff * prod_mag) * unit
        )
        prod_err = prop_in + rot_added + mask_added + rescale_added

        delta = st_level.output_level - st_level.product_level
        if signal.after is not None:
            if signal.after.consumed_levels != delta:
                raise ValueError(
                    f"stage {index} signal.after consumes {signal.after.consumed_levels} levels, "
                    f"schedule consumes {delta}"
                )
            transition = signal.after
        elif delta == 0:
            transition = Transition.none()
        elif delta == 1:
            transition = Transition.square()
        else:
            transition = Transition.consume(delta)

        prod_limb_scale = math.sqrt(max(1, st_level.product_limbs))
        if transition.kind == "none":
            out_mag = prod_mag
            out_err = prod_err
            trans_added = 0.0
        elif transition.kind == "square":
            out_mag = prod_mag * prod_mag
            mul_noise = sf * (
                profile.relin_coeff * prod_limb_scale
                + profile.rescale_coeff
                + profile.scale_drift_coeff * out_mag
            ) * unit
            out_err = 2.0 * prod_mag * prod_err + prod_err * prod_err + mul_noise
            trans_added = max(0.0, out_err - prod_err)
        elif transition.kind == "poly":
            assert transition.degree is not None
            deg = transition.degree
            lip = (
                signal.poly_lipschitz
                if signal.poly_lipschitz is not None
                else float(deg) * (max(1.0, prod_mag) ** (deg - 1))
            )
            out_mag = max(prod_mag, prod_mag ** deg)
            mul_noise = delta * sf * (
                profile.relin_coeff * prod_limb_scale
                + profile.rescale_coeff
                + profile.scale_drift_coeff * out_mag
            ) * unit
            out_err = lip * prod_err + mul_noise
            trans_added = max(0.0, out_err - prod_err)
        else:
            out_mag = prod_mag
            mul_noise = delta * sf * (
                profile.relin_coeff * prod_limb_scale
                + profile.rescale_coeff
                + profile.scale_drift_coeff * out_mag
            ) * unit
            out_err = prod_err + mul_noise
            trans_added = mul_noise

        headroom_ok = _fits_headroom(out_mag, out_err, st_level.headroom_bits)
        stage_errors.append(StageError(
            stage_index=index,
            input_error=cur_err,
            rotation_error=rot_added,
            mask_error=mask_added,
            rescale_error=rescale_added,
            transition_error=trans_added,
            output_error=out_err,
            max_tree_depth=max_depth,
            output_magnitude=out_mag,
            headroom_bits=st_level.headroom_bits,
            headroom_ok=headroom_ok,
        ))
        total_rot += rot_added
        total_mask += mask_added
        total_rescale += rescale_added
        total_trans += trans_added
        cur_err = out_err
        cur_mag = out_mag

    if any(v.kind == "depth_exceeded" for v in schedule.violations):
        feasible = False
        reason: str | None = "depth_exceeded"
    elif any(v.kind == "integer_headroom" for v in schedule.violations) or any(
        not s.headroom_ok for s in stage_errors
    ):
        feasible = False
        reason = "integer_headroom"
    elif not math.isfinite(cur_err):
        feasible = False
        reason = "error_overflow"
    else:
        feasible = True
        reason = None

    if cur_err == 0.0:
        eff_bits = math.inf
    elif math.isfinite(cur_err) and cur_err > 0.0:
        eff_bits = -math.log2(cur_err)
    else:
        eff_bits = 0.0

    return PrecisionEstimate(
        max_error=cur_err,
        effective_bits=eff_bits,
        output_magnitude=cur_mag,
        headroom_bits=stage_errors[-1].headroom_bits,
        feasible=feasible,
        infeasibility_reason=reason,
        stages=tuple(stage_errors),
        schedule=schedule,
        profile=profile,
        encoding_error=enc_err,
        rotation_error=total_rot,
        mask_error=total_mask,
        rescale_error=total_rescale,
        transition_error=total_trans,
    )


def _json_safe(value: object) -> object:
    if isinstance(value, Fraction):
        return str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return value


@dataclass(frozen=True)
class PrecisionChoice:
    """One feasible plan on the (cost, key RSS, peak bytes, max error) frontier."""

    plan: JointPlan
    scale_bits: int
    hoisted: bool
    strategy: str
    setup_cost: Fraction
    query_cost: Fraction
    total_cost: Fraction
    level_cost: LevelCostEstimate
    memory: MemoryEstimate
    precision: PrecisionEstimate


@dataclass(frozen=True)
class PrecisionDiagnostics:
    """Structured explanation returned when no candidate satisfies all constraints."""

    reason: str
    message: str
    best_achievable_error: float | None
    best_scale_bits: int | None
    bit_shortfall: float | None
    evaluated_candidates: int
    rejected_by_memory: int
    rejected_by_intermediate: int
    rejected_by_depth: int
    rejected_by_headroom: int
    rejected_by_error: int


@dataclass(frozen=True)
class PrecisionResult:
    """Selected plan, Pareto frontier, and diagnostics for optimize_precision."""

    feasible: bool
    selected: PrecisionChoice | None
    frontier: tuple[PrecisionChoice, ...]
    max_error: float
    memory_budget: int
    intermediate_budget: int | None
    queries: int
    scale_bits_tried: tuple[int, ...]
    profile: ErrorProfile
    diagnostics: PrecisionDiagnostics | None

    def to_dict(self) -> dict:
        return _json_safe(asdict(self))  # type: ignore[return-value]


def _dominates_4d(a: tuple, b: tuple) -> bool:
    return a[0] <= b[0] and a[1] <= b[1] and a[2] <= b[2] and a[3] <= b[3]


def _has_shared_parent(trees: tuple[Stage, ...]) -> bool:
    for stage in trees:
        counts = Counter(parent for _, parent, _ in stage.steps)
        if any(count > 1 for count in counts.values()):
            return True
    return False


def _trees_used_keys(trees: tuple[Stage, ...]) -> tuple[int, ...]:
    return tuple(sorted({key for stage in trees for _, _, key in stage.steps}))


def _regime_candidates(
    slots: int,
    layouts: tuple[tuple[int, ...], ...],
    edges: list[list[tuple[int, int]]],
    est_for,
    memory_budget: int,
    stage_rot_prices: tuple[int, ...],
    max_candidates: int | None,
) -> tuple[list[tuple[tuple[int, ...], tuple[Stage, ...], str]], int]:
    collected: list[tuple[tuple[int, ...], tuple[Stage, ...], str]] = []
    seen: set[tuple[tuple[int, ...], tuple[Stage, ...]]] = set()
    rejected_by_memory = 0
    for layout in layouts:
        groups = tuple(
            tuple(sorted({(layout[s] - layout[d]) % slots for d, s in stage}))
            for stage in edges
        )
        targets = set().union(*groups) - {0}
        capacity = _capacity(targets, est_for, memory_budget)
        if targets and capacity == 0:
            rejected_by_memory += 1
            continue

        local_candidates: list[tuple[tuple[Stage, ...], str]] = []
        if not targets:
            local_candidates.append((tuple(Stage(g, ()) for g in groups), "direct"))
        else:
            minimum = tuple(len(g) - (0 in g) for g in groups)
            fallback_keys: tuple[int, ...] = ()
            best_calls: int | None = None
            for used, calls, trees_iter in _fast_candidates(
                slots, groups, targets, capacity, minimum, stage_rot_prices,
            ):
                total_calls = sum(calls)
                if total_calls > MAX_STEPS:
                    continue
                weighted_calls = sum(w * c for w, c in zip(stage_rot_prices, calls, strict=True))
                trees = tuple(trees_iter)
                if best_calls is None or weighted_calls < best_calls:
                    best_calls = weighted_calls
                    fallback_keys = _trees_used_keys(trees)
                local_candidates.append((trees, "fast"))

            calls_hint = sum(minimum)
            if calls_hint >= 2 and calls_hint <= MAX_STEPS:
                for trees in _hoist_schedules(
                    slots, groups, targets, capacity, calls_hint, fallback_keys,
                    stage_weights=stage_rot_prices,
                ):
                    local_candidates.append((trees, "hoist"))

        for trees, strategy in local_candidates:
            marker = (layout, trees)
            if marker in seen:
                continue
            ops = sum(len(stage.steps) for stage in trees)
            if ops > MAX_STEPS:
                continue
            keys = _trees_used_keys(trees)
            if est_for(len(keys)).rss_bytes > memory_budget:
                rejected_by_memory += 1
                continue
            seen.add(marker)
            collected.append((layout, trees, strategy))
            if max_candidates is not None and len(collected) >= max_candidates:
                return collected, rejected_by_memory
    return collected, rejected_by_memory


def optimize_precision(
    slots: int,
    shape: tuple[int, int],
    stages: Iterable[Iterable[tuple[int, int]]],
    *,
    memory_budget: int,
    max_error: float,
    depth: int | None = None,
    scale_bits: int | None = None,
    scale_range: tuple[int, int] | None = None,
    first_mod_bits: int = 60,
    ring_dimension: int | None = None,
    threads: int | None = None,
    queries: int = 1,
    intermediate_budget: int | None = None,
    layouts: Iterable[Iterable[int]] | None = None,
    circuit: Iterable[CircuitStage] | None = None,
    profile: ErrorProfile | None = None,
    backend: str | None = None,
    input_bound: float = 1.0,
    stage_signals: Iterable[StageSignal] | None = None,
    hoisted: bool | None = None,
    cost_model: LevelCostModel = LevelCostModel(),
    key_weight: int | float | Fraction = 1,
    max_candidates: int | None = None,
) -> PrecisionResult:
    """Choose scale_bits, layout, keys, trees, and hoisting under memory and error bounds."""
    rows, cols = _shape(slots, shape)
    edges = _edges(rows * cols, stages, regular_cols=cols if layouts is None else None)

    if type(memory_budget) is not int:
        raise TypeError("memory_budget must be an integer number of bytes")
    if memory_budget < 0:
        raise ValueError("memory_budget must be nonnegative")
    if intermediate_budget is not None:
        if type(intermediate_budget) is not int:
            raise TypeError("intermediate_budget must be an integer number of bytes")
        if intermediate_budget < 0:
            raise ValueError("intermediate_budget must be nonnegative")
    if isinstance(max_error, bool) or not isinstance(max_error, (int, float)):
        raise TypeError("max_error must be a finite positive number")
    max_err = float(max_error)
    if not math.isfinite(max_err) or max_err <= 0.0:
        raise ValueError("max_error must be a finite positive number")
    _require_int("queries", queries, minimum=1)
    if max_candidates is not None:
        _require_int("max_candidates", max_candidates, minimum=1)
    _require_int("first_mod_bits", first_mod_bits, minimum=14)
    if first_mod_bits > 61:
        raise ValueError("first_mod_bits must be at most 61")
    bound = _require_nonneg_real("input_bound", input_bound)
    if hoisted is not None and type(hoisted) is not bool:
        raise TypeError("hoisted must be a bool or None")
    if not isinstance(cost_model, LevelCostModel):
        raise TypeError("cost_model must be a LevelCostModel")
    key_w = rational(key_weight)
    if key_w < 0:
        raise ValueError("key_weight must be nonnegative")

    if profile is not None and backend is not None:
        raise ValueError("specify either profile or backend, not both")
    if profile is None:
        profile = default_error_profile("openfhe" if backend is None else backend)
    elif not isinstance(profile, ErrorProfile):
        raise TypeError("profile must be an ErrorProfile or None")

    if scale_bits is not None and scale_range is not None:
        raise ValueError("specify either scale_bits or scale_range, not both")
    fixed_scale = scale_bits is not None
    if scale_bits is not None:
        _require_int("scale_bits", scale_bits, minimum=14)
        if scale_bits > 59:
            raise ValueError("scale_bits must be at most 59")
        candidate_scales = (scale_bits,)
    elif scale_range is not None:
        if not isinstance(scale_range, (tuple, list)) or len(scale_range) != 2:
            raise TypeError("scale_range must be a (low, high) pair of integers")
        low, high = scale_range
        _require_int("scale_range[0]", low, minimum=14)
        _require_int("scale_range[1]", high, minimum=14)
        if low > high or high > 59:
            raise ValueError("scale_range must satisfy 14 <= low <= high <= 59")
        candidate_scales = tuple(range(low, high + 1))
    else:
        upper = min(59, first_mod_bits - 1)
        if upper < 20:
            candidate_scales = (max(14, upper),)
        else:
            candidate_scales = tuple(range(20, upper + 1))

    if circuit is None:
        circuit_stages = default_circuit(len(edges))
    else:
        circuit_stages = tuple(circuit)
        if len(circuit_stages) != len(edges):
            raise ValueError("circuit stage count does not match workload stage count")
        if any(not isinstance(st, CircuitStage) for st in circuit_stages):
            raise TypeError("circuit must contain CircuitStage instances")

    if depth is None:
        resolved_depth = max(1, sum(st.mask_levels + st.after.consumed_levels for st in circuit_stages))
    else:
        resolved_depth = _require_int("depth", depth, minimum=0)

    if stage_signals is None:
        raw_signals = tuple(StageSignal() for _ in edges)
    else:
        raw_signals = tuple(stage_signals)
        if len(raw_signals) != len(edges):
            raise ValueError("stage_signals length must match workload stage count")
        if any(not isinstance(sig, StageSignal) for sig in raw_signals):
            raise TypeError("stage_signals must contain StageSignal instances")

    effective_signals = tuple(
        StageSignal(
            mask_l1_norm=sig.mask_l1_norm,
            offset_norms=sig.offset_norms,
            max_output_abs=sig.max_output_abs if sig.max_output_abs is not None else st.max_output_abs,
            poly_lipschitz=sig.poly_lipschitz,
            after=sig.after if sig.after is not None else st.after,
        )
        for sig, st in zip(raw_signals, circuit_stages, strict=True)
    )

    layout_list = tuple(_checked_layouts(slots, rows, cols, layouts))
    if not layout_list:
        raise ValueError("provide at least one layout")

    regimes: dict[tuple[int, int, int, int], list[int]] = {}
    last_error: ValueError | None = None
    for sb in candidate_scales:
        try:
            est0 = _estimate_for_keys(slots, 0, resolved_depth, sb, ring_dimension, threads)
        except ValueError as error:
            if fixed_scale:
                raise
            last_error = error
            continue
        key = (est0.ring_dimension, est0.q_limbs, est0.p_limbs, est0.digits)
        regimes.setdefault(key, []).append(sb)
    if not regimes:
        assert last_error is not None
        raise last_error

    schedules = {
        sb: schedule_levels(
            ChainModel(
                depth=resolved_depth,
                scale_bits=sb,
                first_mod_bits=first_mod_bits,
                scaling_mode=profile.scaling_mode,
            ),
            circuit_stages,
        )
        for scales in regimes.values()
        for sb in scales
    }
    scales_tried = tuple(sorted(schedules))

    frontier: dict[tuple, PrecisionChoice] = {}
    tie_keys: dict[tuple, tuple[int, int, int]] = {}
    evaluated = 0
    rejected_by_memory = 0
    rejected_by_intermediate = 0
    rejected_by_depth = 0
    rejected_by_headroom = 0
    rejected_by_error = 0
    best_valid_error: float | None = None
    best_valid_scale: int | None = None

    for (_, q_limbs, _, _), regime_scales in regimes.items():
        rep_sb = regime_scales[0]

        @cache
        def est_for(width: int, _sb: int = rep_sb):
            return _estimate_for_keys(slots, width, resolved_depth, _sb, ring_dimension, threads)

        rep_sched = schedules[rep_sb]
        stage_rot_prices = tuple(max(1, q_limbs - st.input_level) for st in rep_sched.stages)
        regime_plans, mem_rejects = _regime_candidates(
            slots, layout_list, edges, est_for, memory_budget, stage_rot_prices, max_candidates,
        )
        rejected_by_memory += mem_rejects

        for layout, trees, strategy in regime_plans:
            keys = _trees_used_keys(trees)
            ops = sum(len(stage.steps) for stage in trees)
            base_est = est_for(len(keys))
            hoist_modes = (
                (hoisted,)
                if hoisted is not None
                else ((False, True) if _has_shared_parent(trees) else (False,))
            )
            cached_memory: MemoryEstimate | None = None

            for sb in regime_scales:
                sched = schedules[sb]
                for h_mode in hoist_modes:
                    evaluated += 1
                    if not sched.feasible:
                        if any(v.kind == "depth_exceeded" for v in sched.violations):
                            rejected_by_depth += 1
                        else:
                            rejected_by_headroom += 1
                        continue
                    if cached_memory is None:
                        plan_mem = JointPlan(slots, layout, keys, base_est, ops, trees)
                        cached_memory = estimate_memory(plan_mem, schedule=sched)
                    if intermediate_budget is not None and cached_memory.peak_bytes > intermediate_budget:
                        rejected_by_intermediate += 1
                        continue
                    plan_sb = JointPlan(slots, layout, keys, replace(base_est, scale_bits=sb), ops, trees)
                    prec = estimate_error(
                        plan_sb,
                        schedule=sched,
                        profile=profile,
                        input_bound=bound,
                        stage_signals=effective_signals,
                        hoisted=h_mode,
                    )
                    if not prec.feasible:
                        if prec.infeasibility_reason == "depth_exceeded":
                            rejected_by_depth += 1
                        elif prec.infeasibility_reason == "integer_headroom":
                            rejected_by_headroom += 1
                        else:
                            rejected_by_error += 1
                        continue
                    if prec.max_error > max_err:
                        rejected_by_error += 1
                        if best_valid_error is None or prec.max_error < best_valid_error:
                            best_valid_error = prec.max_error
                            best_valid_scale = sb
                        continue

                    level_cost = estimate_level_cost(plan_sb, sched, model=cost_model, hoisted=h_mode)
                    ring_factor = Fraction(plan_sb.estimate.ring_dimension, 8192)
                    setup_cost = (
                        key_w * ring_factor * len(keys)
                        * plan_sb.estimate.digits * (plan_sb.estimate.q_limbs + plan_sb.estimate.p_limbs)
                    )
                    query_cost = ring_factor * level_cost.total
                    total_cost = setup_cost + queries * query_cost
                    point = (total_cost, plan_sb.estimate.rss_bytes, cached_memory.peak_bytes, prec.max_error)
                    tie = (len(keys), ops, int(h_mode))
                    if point in frontier:
                        if tie < tie_keys[point]:
                            frontier[point] = PrecisionChoice(
                                plan=plan_sb,
                                scale_bits=sb,
                                hoisted=h_mode,
                                strategy=strategy,
                                setup_cost=setup_cost,
                                query_cost=query_cost,
                                total_cost=total_cost,
                                level_cost=level_cost,
                                memory=cached_memory,
                                precision=prec,
                            )
                            tie_keys[point] = tie
                        continue
                    if any(_dominates_4d(existing, point) for existing in frontier):
                        continue
                    for existing in [p for p in frontier if _dominates_4d(point, p)]:
                        del frontier[existing]
                        del tie_keys[existing]
                    frontier[point] = PrecisionChoice(
                        plan=plan_sb,
                        scale_bits=sb,
                        hoisted=h_mode,
                        strategy=strategy,
                        setup_cost=setup_cost,
                        query_cost=query_cost,
                        total_cost=total_cost,
                        level_cost=level_cost,
                        memory=cached_memory,
                        precision=prec,
                    )
                    tie_keys[point] = tie

    if frontier:
        choices = tuple(frontier[point] for point in sorted(frontier))
        return PrecisionResult(
            feasible=True,
            selected=choices[0],
            frontier=choices,
            max_error=max_err,
            memory_budget=memory_budget,
            intermediate_budget=intermediate_budget,
            queries=queries,
            scale_bits_tried=scales_tried,
            profile=profile,
            diagnostics=None,
        )

    bit_shortfall: float | None = None
    if best_valid_error is not None:
        reason = "max_error_exceeded"
        bit_shortfall = math.log2(best_valid_error / max_err)
        message = (
            f"best achievable error {best_valid_error:.3e} at scale_bits={best_valid_scale} "
            f"exceeds max_error {max_err:.3e} by {bit_shortfall:.2f} bits"
        )
    elif rejected_by_depth:
        reason = "depth_exceeded"
        message = f"depth {resolved_depth} is insufficient for the circuit stages"
    elif rejected_by_memory:
        reason = "memory_budget"
        message = f"no candidate rotation plan fits memory_budget {memory_budget} bytes"
    elif rejected_by_intermediate:
        reason = "intermediate_budget"
        message = f"no candidate plan fits intermediate_budget {intermediate_budget} bytes"
    elif rejected_by_headroom:
        reason = "integer_headroom"
        message = "no candidate scale_bits satisfies integer headroom constraints"
    elif rejected_by_error:
        reason = "error_overflow"
        message = "predicted CKKS error overflowed for every candidate"
    else:
        reason = "step_limit"
        message = "no candidate fits the explicit planning step limit"

    diagnostics = PrecisionDiagnostics(
        reason=reason,
        message=message,
        best_achievable_error=best_valid_error,
        best_scale_bits=best_valid_scale,
        bit_shortfall=bit_shortfall,
        evaluated_candidates=evaluated,
        rejected_by_memory=rejected_by_memory,
        rejected_by_intermediate=rejected_by_intermediate,
        rejected_by_depth=rejected_by_depth,
        rejected_by_headroom=rejected_by_headroom,
        rejected_by_error=rejected_by_error,
    )
    return PrecisionResult(
        feasible=False,
        selected=None,
        frontier=(),
        max_error=max_err,
        memory_budget=memory_budget,
        intermediate_budget=intermediate_budget,
        queries=queries,
        scale_bits_tried=scales_tried,
        profile=profile,
        diagnostics=diagnostics,
    )
