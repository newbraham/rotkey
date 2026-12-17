"""Estimate wall time for a static CKKS circuit with reusable keys and masks."""

from __future__ import annotations

from dataclasses import dataclass, fields
from fractions import Fraction
from math import inf

from rotkey._ckks import _validate_ckks_parameters
from rotkey._work import PlanningWork
from rotkey.joint import JointPlan


def _positive_count(name: str, value: int) -> None:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")
    if value < 1:
        raise ValueError(f"{name} must be positive")


def _validate_costs(**costs: float) -> None:
    for name, value in costs.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} must be a number")
        if not 0 <= value < inf:
            raise ValueError(f"{name} must be finite and nonnegative")


def _exact(ms: float) -> Fraction:
    return Fraction(ms) if isinstance(ms, int) else Fraction(str(ms))


@dataclass(frozen=True)
class StageTiming:
    """Per-operation costs at one stage of the circuit."""

    rotation_ms: float
    mask_product_ms: float
    addition_ms: float

    def __post_init__(self):
        _validate_costs(**vars(self))


@dataclass(frozen=True)
class PlanningTiming:
    """Costs for one strategy, including work repeated for every candidate."""

    fixed_ms: float
    edge_ms: float
    layout_ms: float
    layout_edge_ms: float

    def __post_init__(self):
        _validate_costs(**vars(self))


@dataclass(frozen=True)
class SearchTiming:
    """Replacement planning rates and costs per counted search operation."""

    prefix: PlanningTiming
    joint: PlanningTiming
    searches_ms: float
    targets_ms: float
    radix_trials_ms: float
    swap_layers_ms: float
    bfs_edges_ms: float
    tree_edges_ms: float
    tree_visits_ms: float

    def __post_init__(self):
        if not all(isinstance(rate, PlanningTiming) for rate in (self.prefix, self.joint)):
            raise TypeError("prefix and joint must be PlanningTiming instances")
        costs = {f"{field.name}_ms": getattr(self, f"{field.name}_ms")
                 for field in fields(PlanningWork)}
        _validate_costs(**costs)


@dataclass(frozen=True)
class TimeProfile:
    """Coefficients for one environment and circuit.

    Setup includes the context, key pair and any multiplication keys in its
    base cost. The query base covers input, output and interstage squares.
    """

    environment: str
    slots: int
    ring_dimension: int
    depth: int
    scale_bits: int
    threads: int
    prefix: PlanningTiming
    joint: PlanningTiming
    setup_base_ms: float
    key_ms: float
    mask_ms: float
    mask_edge_ms: float
    query_base_ms: float
    stages: tuple[StageTiming, ...]
    search: SearchTiming | None = None

    def __post_init__(self):
        if not isinstance(self.environment, str):
            raise TypeError("environment must be a string")
        if not self.environment.strip():
            raise ValueError("environment must be nonempty")
        _positive_count("ring_dimension", self.ring_dimension)
        _positive_count("threads", self.threads)
        _validate_ckks_parameters(self.slots, self.depth, self.scale_bits, self.ring_dimension)
        if not 14 <= self.scale_bits <= 59:
            raise ValueError("scale_bits must be between 14 and 59 for analytical CKKS")
        if not all(isinstance(rate, PlanningTiming) for rate in (self.prefix, self.joint)):
            raise TypeError("prefix and joint must be PlanningTiming instances")
        if self.search is not None and not isinstance(self.search, SearchTiming):
            raise TypeError("search must be a SearchTiming instance")
        if not isinstance(self.stages, tuple) or not all(
            isinstance(rate, StageTiming) for rate in self.stages
        ):
            raise TypeError("stages must be a tuple of StageTiming instances")
        if not self.stages:
            raise ValueError("provide rates for at least one stage")
        _validate_costs(
            setup_base_ms=self.setup_base_ms, key_ms=self.key_ms, mask_ms=self.mask_ms,
            mask_edge_ms=self.mask_edge_ms, query_base_ms=self.query_base_ms,
        )

    @classmethod
    def from_dict(cls, data: dict) -> TimeProfile:
        """Read the nested profile emitted by examples.calibrate_time."""
        def planning_rates(section):
            return {
                **section,
                "prefix": PlanningTiming(**section["prefix"]),
                "joint": PlanningTiming(**section["joint"]),
            }

        values = planning_rates(data)
        if values.get("search") is not None:
            values["search"] = SearchTiming(**planning_rates(values["search"]))
        values["stages"] = tuple(StageTiming(**rate) for rate in values["stages"])
        return cls(**values)


@dataclass(frozen=True)
class TimeEstimate:
    """One planning pass and setup followed by identical per-query costs."""

    planning_ms: float
    setup_ms: float
    query_ms: float

    def __post_init__(self):
        _validate_costs(**vars(self))

    def _fixed(self) -> Fraction:
        return _exact(self.planning_ms) + _exact(self.setup_ms)

    @property
    def fixed_ms(self) -> float:
        return float(self._fixed())

    def total_ms(self, queries: int) -> float:
        """Return the first response time for one query, or cumulative time for many."""
        _positive_count("queries", queries)
        return float(self._fixed() + queries * _exact(self.query_ms))

    def average_ms(self, queries: int) -> float:
        """Amortize planning and setup over the queries."""
        _positive_count("queries", queries)
        return float(self._fixed() / queries + _exact(self.query_ms))

    def first_faster_than(self, other: TimeEstimate) -> int | None:
        """Return the first positive query count with a strictly lower total.

        Compare the three components as exact decimals before rounding totals
        to floats. A tie at an integer count never qualifies.
        """
        premium = self._fixed() - other._fixed()
        saving = _exact(other.query_ms) - _exact(self.query_ms)
        if premium < saving:
            return 1
        if saving <= 0:
            return None
        return premium // saving + 1


def estimate_time(
    plan: JointPlan, profile: TimeProfile, *, strategy: str, edges: int,
    layouts: int = 1, extra_planning_ms: float = 0.0, work: PlanningWork | None = None,
) -> TimeEstimate:
    """Price one static plan. Count all weighted pairs and all layouts scanned.

    Include discarded layouts in layouts and other searches in extra_planning_ms.
    When both work and profile.search are present, use the search profile's
    planning rates and charge for each counted operation.
    Each component rounds to a float once after summing its decimal costs.
    """
    _positive_count("edges", edges)
    _positive_count("layouts", layouts)
    _validate_costs(extra_planning_ms=extra_planning_ms)
    if work is not None and not isinstance(work, PlanningWork):
        raise TypeError("work must be a PlanningWork instance")
    pricing = profile.search if work is not None and profile.search is not None else profile
    if strategy == "prefix":
        if layouts != 1 or any(i != slot for i, slot in enumerate(plan.layout)):
            raise ValueError("prefix requires a single compact row-major layout")
        rates = pricing.prefix
    elif strategy == "joint":
        rates = pricing.joint
    else:
        raise ValueError("strategy must be 'prefix' or 'joint'")

    if plan.slots != profile.slots:
        raise ValueError("profile slots do not match the plan")
    for name in ("ring_dimension", "depth", "scale_bits", "threads"):
        if getattr(plan.estimate, name) != getattr(profile, name):
            raise ValueError(f"profile {name} does not match the plan")
    if len(plan.stages) != len(profile.stages):
        raise ValueError("profile must match the plan's stage count")

    planning = (
        _exact(rates.fixed_ms) + edges * _exact(rates.edge_ms)
        + layouts * (_exact(rates.layout_ms) + edges * _exact(rates.layout_edge_ms))
        + _exact(extra_planning_ms)
    )
    if work is not None:
        for field in fields(PlanningWork):
            count = getattr(work, field.name)
            if type(count) is not int:
                raise TypeError(f"{field.name} must be an integer")
            if count < 0:
                raise ValueError(f"{field.name} must be nonnegative")
            if profile.search is not None:
                planning += count * _exact(getattr(profile.search, f"{field.name}_ms"))
    counts = ((len(stage.steps), len(stage.offsets)) for stage in plan.stages)
    setup, query = _execution_costs(profile, edges, len(plan.keys), counts)
    return TimeEstimate(float(planning), setup, query)


def _execution_costs(profile, edges, keys, counts):
    masks = 0
    query = _exact(profile.query_base_ms)
    for (rotations, count), rate in zip(counts, profile.stages, strict=True):
        if not count:
            raise ValueError("each stage requires at least one mask")
        masks += count
        query += rotations * _exact(rate.rotation_ms)
        query += count * _exact(rate.mask_product_ms)
        query += (count - 1) * _exact(rate.addition_ms)
    if edges < masks:
        raise ValueError("each mask requires at least one edge")
    setup = (
        _exact(profile.setup_base_ms) + keys * _exact(profile.key_ms)
        + masks * _exact(profile.mask_ms) + edges * _exact(profile.mask_edge_ms)
    )
    return float(setup), float(query)
