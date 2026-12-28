import unittest
from dataclasses import replace
from fractions import Fraction

from rotkey.joint import Stage, optimize_joint
from rotkey.levels import (
    ChainModel,
    CircuitStage,
    LevelCostModel,
    Transition,
    default_circuit,
    estimate_level_cost,
    schedule_levels,
    stage_timings_from_schedule,
    stage_weights,
)
from rotkey.memory import estimate_memory
from rotkey.timing import PlanningTiming, StageTiming, TimeProfile, estimate_time


class LevelsTests(unittest.TestCase):
    def test_transition_consumed_levels(self):
        self.assertEqual(Transition.none().consumed_levels, 0)
        self.assertEqual(Transition.square().consumed_levels, 1)
        for degree, expected in ((2, 1), (3, 2), (4, 2), (5, 3), (8, 3), (9, 4)):
            with self.subTest(degree=degree):
                self.assertEqual(Transition.poly(degree).consumed_levels, expected)
        for levels in (0, 1, 3):
            with self.subTest(levels=levels):
                self.assertEqual(Transition.consume(levels).consumed_levels, levels)

    def test_invalid_transitions_and_chain_models(self):
        for kwargs, err in (
            (dict(kind="bogus"), ValueError),
            (dict(kind="none", degree=2), ValueError),
            (dict(kind="square", levels=1), ValueError),
            (dict(kind="poly", degree=1), ValueError),
            (dict(kind="poly", degree=3, levels=1), ValueError),
            (dict(kind="poly", degree=True), TypeError),
            (dict(kind="levels", levels=-1), ValueError),
            (dict(kind="levels", levels=1, degree=2), ValueError),
            (dict(kind="levels", levels=1.0), TypeError),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(err):
                Transition(**kwargs)

        for kwargs, err in (
            (dict(depth=-1), ValueError),
            (dict(depth=True), TypeError),
            (dict(depth=2, scale_bits=13), ValueError),
            (dict(depth=2, scale_bits=60), ValueError),
            (dict(depth=2, first_mod_bits=62), ValueError),
            (dict(depth=2, scaling_mode="unknown"), ValueError),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(err):
                ChainModel(**kwargs)

        with self.assertRaises(ValueError):
            CircuitStage(mask_levels=-1)
        with self.assertRaises(TypeError):
            CircuitStage(max_input_abs=True)
        with self.assertRaises(ValueError):
            CircuitStage(max_output_abs=float("inf"))

    def test_chain_model_properties(self):
        flex = ChainModel(depth=3, scale_bits=50, first_mod_bits=60, scaling_mode="flexibleautoext")
        self.assertEqual(flex.q_limbs, 5)
        self.assertEqual(flex.available_levels, 3)
        self.assertEqual(flex.headroom_bits, 10)
        self.assertEqual(flex.max_magnitude, 512.0)

        fixed = ChainModel(depth=3, scale_bits=50, first_mod_bits=60, scaling_mode="fixed")
        self.assertEqual(fixed.q_limbs, 4)
        self.assertEqual(fixed.headroom_bits, 10)

        tight = ChainModel(depth=1, scale_bits=50, first_mod_bits=50)
        self.assertEqual(tight.headroom_bits, 0)
        self.assertEqual(tight.max_magnitude, 0.0)

    def test_schedule_levels_multi_stage_and_mixed_transitions(self):
        chain = ChainModel(depth=7, scale_bits=50, first_mod_bits=60)
        stages = (
            CircuitStage(after=Transition.none(), mask_levels=1, name="linear"),
            CircuitStage(after=Transition.square(), mask_levels=1, name="quad"),
            CircuitStage(after=Transition.poly(4), mask_levels=1, name="cubic_poly"),
            CircuitStage(after=Transition.none(), mask_levels=1, name="head"),
        )
        sched = schedule_levels(chain, stages)
        self.assertTrue(sched.feasible)
        self.assertEqual(sched.total_levels, 7)
        self.assertEqual(sched.remaining_levels, 0)
        self.assertEqual(
            [(s.input_level, s.product_level, s.output_level) for s in sched.stages],
            [(0, 1, 1), (1, 2, 3), (3, 4, 6), (6, 7, 7)],
        )
        self.assertEqual(
            [(s.input_limbs, s.product_limbs) for s in sched.stages],
            [(9, 8), (8, 7), (6, 5), (3, 2)],
        )

    def test_depth_and_headroom_violations(self):
        short_mask = schedule_levels(ChainModel(depth=1), default_circuit(2))
        self.assertFalse(short_mask.feasible)
        self.assertEqual(short_mask.violations[0].kind, "depth_exceeded")
        self.assertEqual(short_mask.violations[0].stage_index, 0)

        short_prod = schedule_levels(ChainModel(depth=2), default_circuit(2))
        self.assertFalse(short_prod.feasible)
        self.assertEqual(short_prod.violations[0].kind, "depth_exceeded")
        self.assertEqual(short_prod.violations[0].stage_index, 1)

        bad_headroom = schedule_levels(
            ChainModel(depth=1, scale_bits=50, first_mod_bits=50),
            default_circuit(1),
        )
        self.assertFalse(bad_headroom.feasible)
        self.assertEqual(bad_headroom.violations[0].kind, "integer_headroom")

        ok_bound = schedule_levels(
            ChainModel(depth=1, scale_bits=50, first_mod_bits=60),
            (CircuitStage(after=Transition.none(), mask_levels=1, max_output_abs=511.9),),
        )
        self.assertTrue(ok_bound.feasible)

        over_bound = schedule_levels(
            ChainModel(depth=1, scale_bits=50, first_mod_bits=60),
            (CircuitStage(after=Transition.none(), mask_levels=1, max_output_abs=512.0),),
        )
        self.assertFalse(over_bound.feasible)
        self.assertEqual(over_bound.violations[0].kind, "integer_headroom")
        self.assertEqual(over_bound.violations[0].required, 11)
        self.assertEqual(over_bound.violations[0].available, 10)

    def test_estimate_memory_backward_compatible_with_schedule(self):
        for stage_count, depth in ((1, 1), (2, 3), (3, 5)):
            with self.subTest(stage_count=stage_count):
                selected = optimize_joint(
                    8, (1, 2), [[(0, 0), (0, 1)]] * stage_count,
                    depth=depth, memory_budget=10**8, threads=1,
                )
                chain = ChainModel(depth=depth, scale_bits=selected.estimate.scale_bits)
                sched = schedule_levels(chain, default_circuit(stage_count))
                self.assertEqual(estimate_memory(selected), estimate_memory(selected, schedule=sched))

    def test_estimate_memory_custom_schedule_and_fixed_chain(self):
        selected = optimize_joint(
            8, (1, 2), [[(0, 0), (0, 1)]] * 2,
            depth=3, memory_budget=10**8, threads=1,
        )
        no_sq = schedule_levels(
            ChainModel(depth=3, scale_bits=50),
            (CircuitStage(after=Transition.none()), CircuitStage(after=Transition.none())),
        )
        mem_no_sq = estimate_memory(selected, schedule=no_sq)
        self.assertEqual((mem_no_sq.stages[0].input_level, mem_no_sq.stages[1].input_level), (0, 1))
        self.assertGreater(mem_no_sq.stages[1].peak_bytes, estimate_memory(selected).stages[1].peak_bytes)

        fixed = schedule_levels(
            ChainModel(depth=3, scale_bits=50, scaling_mode="fixed"),
            default_circuit(2),
        )
        mem_fixed = estimate_memory(selected, schedule=fixed)
        self.assertLess(mem_fixed.peak_bytes, estimate_memory(selected).peak_bytes)

        infeasible = schedule_levels(ChainModel(depth=1), default_circuit(2))
        with self.assertRaises(ValueError):
            estimate_memory(selected, schedule=infeasible)
        with self.assertRaises(TypeError):
            estimate_memory(selected, schedule={})

    def test_level_costs_and_stage_timings(self):
        base_plan = optimize_joint(8, (1, 4), [[(0, 0), (0, 1), (0, 2)]], depth=3, memory_budget=10**8, threads=1)
        tree = Stage((1, 2), ((1, 0, 1), (2, 0, 2)))
        two_stage = replace(base_plan, stages=(tree, tree), keys=(1, 2), operations=4)
        sched = schedule_levels(ChainModel(depth=3, scale_bits=50), default_circuit(2))
        weights = stage_weights(sched, LevelCostModel())
        self.assertGreater(weights[0].rotation, weights[1].rotation)
        self.assertEqual(weights[0].input_limbs, 5)
        self.assertEqual(weights[1].input_limbs, 3)

        plain_cost = estimate_level_cost(two_stage, sched, hoisted=False)
        hoist_cost = estimate_level_cost(two_stage, sched, hoisted=True)
        self.assertLess(hoist_cost.total, plain_cost.total)
        self.assertEqual(hoist_cost.stages[0].hoisted_branches, 1)
        self.assertEqual(hoist_cost.stages[0].hoisted_rotations, 2)
        self.assertGreater(plain_cost.stages[0].cost, plain_cost.stages[1].cost)
        self.assertIsInstance(plain_cost.total, Fraction)

        base_timing = StageTiming(10.0, 4.0, 1.0)
        scaled = stage_timings_from_schedule(sched, base_timing)
        self.assertEqual(scaled[0].rotation_ms, 10.0)
        self.assertEqual(scaled[1].rotation_ms, 6.0)
        self.assertEqual(scaled[0].addition_ms, 0.8)
        self.assertEqual(scaled[1].addition_ms, 0.4)

        profile = TimeProfile(
            "test", 8, two_stage.estimate.ring_dimension, 3, 50, two_stage.estimate.threads,
            prefix=PlanningTiming(1, 1, 1, 1),
            joint=PlanningTiming(1, 1, 1, 1),
            setup_base_ms=10, key_ms=5, mask_ms=2, mask_edge_ms=1, query_base_ms=3,
            stages=scaled,
        )
        time_est = estimate_time(two_stage, profile, strategy="joint", edges=4)
        self.assertGreater(time_est.query_ms, 3.0)
