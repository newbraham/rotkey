"""Analytical and calibrable CKKS numerical error model for rotation plans."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import asdict, dataclass
import math

from rotkey._ckks import _validate_slots
from rotkey.joint import JointPlan, Stage
from rotkey.levels import (
    ChainModel,
    LevelSchedule,
    Transition,
    default_circuit,
    schedule_levels,
)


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
