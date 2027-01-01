import os
import unittest
from fractions import Fraction
from itertools import groupby

from rotkey import InfeasibleError, StepLimitError, estimate_ckks, plan
from rotkey.hoist import HoistPrices, optimize_hoisted
from rotkey.joint import Stage
from rotkey.levels import (
    ChainModel,
    CircuitStage,
    Transition,
    default_circuit,
    estimate_level_cost,
    schedule_levels,
)
from rotkey.memory import estimate_memory
from rotkey.precision import stage_tree_depths


def budget(count, depth=2):
    return estimate_ckks(plan(32, range(1, count + 1)), depth=depth, threads=1).rss_bytes


class HoistTests(unittest.TestCase):
    def execute(self, stage):
        ordinary, decomposed, fast = [], [], []
        tokens = {}

        def rotate(parent, key):
            ordinary.append(key)
            return (parent + key) % 32

        def precompute(parent):
            decomposed.append(parent)
            tokens[parent] = object()
            return tokens[parent]

        def fast_rotate(parent, key, digits):
            self.assertIs(digits, tokens[parent])
            fast.append(key)
            return (parent + key) % 32

        outputs = list(stage.rotations(0, rotate, precompute=precompute, fast_rotate=fast_rotate))
        self.assertCountEqual(outputs, [(x, x) for x in stage.offsets])
        return ordinary, decomposed, fast

    def test_interleaved_siblings_share_only_their_own_parent(self):
        stage = Stage((0, 1, 2, 30, 31), (
            (31, 0, -1), (30, 31, -1), (1, 0, 1), (3, 31, 4), (2, 3, -1),
        ))
        ordinary, decomposed, fast = self.execute(stage)
        self.assertEqual(ordinary, [-1])
        self.assertCountEqual(decomposed, [0, 31])
        self.assertCountEqual(fast, [-1, -1, 1, 4])

    def test_queries_pay_for_intermediate_and_direct_keys(self):
        edges = [(0, x) for x in range(1, 9)]
        for queries, width, query in [(1, 1, 10), (8, 4, 8.5), (100, 8, 8.25)]:
            with self.subTest(queries=queries):
                result = optimize_hoisted(32, (1, 32), [edges], layouts=[range(32)],
                                          memory_budget=budget(8), threads=1, queries=queries)
                self.assertEqual(len(result.plan.keys), width)
                self.assertEqual(result.setup, width)
                self.assertEqual(result.query, query)
                self.assertEqual(result.total, width + queries * query)
                self.execute(result.plan.stages[0])

    def test_sparse_stages_share_keys_and_pay_for_actual_callbacks(self):
        offsets = [0, 1, 2, 3, 9, 10, 11]
        prices = HoistPrices(Fraction(1, 10), 3, Fraction(1, 3), Fraction(1, 5), 2)
        limit = budget(3, depth=3)
        result = optimize_hoisted(
            32, (1, 32), (iter([(0, x) for x in offsets]) for _ in range(2)),
            layouts=iter([iter(range(32))]), memory_budget=limit, threads=1,
            depth=3, prices=prices, queries=50,
        )
        self.assertLessEqual(result.plan.estimate.rss_bytes, limit)
        self.assertEqual(len(estimate_memory(result.plan).stages), 2)
        charged = 0
        keys = set()
        for stage in result.plan.stages:
            self.assertEqual(stage.offsets, tuple(offsets))
            ordinary, decomposed, fast = self.execute(stage)
            self.assertTrue(any(decomposed))
            keys.update(ordinary + fast)
            charged += (3 * len(ordinary) + Fraction(len(decomposed), 3)
                        + Fraction(len(fast), 5) + 2 * len(offsets))
        self.assertEqual(result.plan.keys, tuple(sorted(keys)))
        self.assertEqual(result.setup, Fraction(len(keys), 10))
        self.assertEqual(result.query, charged)
        self.assertEqual(result.total, result.setup + 50 * charged)

    def test_expensive_decomposition_favors_a_chain(self):
        result = optimize_hoisted(
            32, (1, 32), [[(0, 1), (0, 31)]], memory_budget=budget(2), threads=1,
            layouts=[range(32)], prices=HoistPrices(rotation=2, precompute=10, hoisted=5),
        )
        ordinary, decomposed, fast = self.execute(result.plan.stages[0])
        self.assertEqual((len(ordinary), decomposed, fast), (2, [], []))
        self.assertEqual(result.query, Fraction(9, 2))

    def test_zero_rotations_and_tight_budget(self):
        identity = optimize_hoisted(32, (1, 2), [[(1, 1)]], memory_budget=0)
        self.assertEqual((identity.setup, identity.query), (0, Fraction(1, 4)))
        self.assertEqual(self.execute(identity.plan.stages[0]), ([], [], []))
        with self.assertRaises(InfeasibleError):
            optimize_hoisted(32, (1, 2), [[(0, 1)]], memory_budget=budget(1) - 1, threads=1)

    def test_step_limit_before_long_walk(self):
        n = 1 << 26
        cap = estimate_ckks(plan(n, [1]), ring_dimension=2 * n, threads=1)
        with self.assertRaises(StepLimitError):
            optimize_hoisted(n, (1, 3), [[(0, 1), (0, 2)]], layouts=[(0, 1, n // 2)],
                              ring_dimension=2 * n, threads=1, memory_budget=cap.rss_bytes)

    def test_sparse_three_key_budget_shares_a_decomposition(self):
        targets = (2, 6, 7, 11, 14)
        result = optimize_hoisted(
            32, (1, 32), [[(0, i) for i in targets]], layouts=[range(32)],
            memory_budget=budget(3), threads=1, queries=100,
        )
        self.assertLessEqual(result.query, Fraction(27, 4))
        self.assertLessEqual(result.plan.estimate.rss_bytes, budget(3))
        ordinary, shared, fast = self.execute(result.plan.stages[0])
        self.assertTrue(shared)
        self.assertEqual(len(ordinary) + len(fast), result.plan.operations)

    def test_each_stage_is_consumed_before_advancing_the_iterator(self):
        edges = [(0, 1), (0, 2), (1, 3), (1, 4)]
        stages = (group for _, group in groupby(edges, key=lambda edge: edge[0]))
        result = optimize_hoisted(
            32, (1, 5), stages, layouts=[range(5)], depth=3,
            memory_budget=budget(3, depth=3), threads=1,
        )
        self.assertEqual([s.offsets for s in result.plan.stages], [(1, 2), (2, 3)])

    def test_hoisted_tie_keeps_first_layout_from_a_single_pass_iterator(self):
        layouts = [(0, 1, 3), (0, 1, 3), (0, 1, 2)]
        result = optimize_hoisted(
            8, (1, 3), [[(0, 1), (0, 2)]], layouts=map(iter, layouts),
            queries=8, memory_budget=10**8, threads=1,
        )
        self.assertEqual(result.plan.layout, layouts[0])
        self.assertEqual(result.total, 20)

    def test_incomplete_callbacks(self):
        stage = Stage((0,), ())
        for kwargs in (dict(precompute=id), dict(fast_rotate=pow)):
            with self.assertRaises(ValueError):
                list(stage.rotations(1, pow, **kwargs))

    def test_invalid_prices(self):
        for name in ("key", "rotation", "precompute", "hoisted", "mask"):
            for value in (0.25, 1.0, float("nan"), float("inf"), False, "1"):
                with self.subTest(name=name, value=value), self.assertRaises(TypeError):
                    HoistPrices(**{name: value})
            for value in (0, -1, Fraction(-1, 4)):
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    HoistPrices(**{name: value})

    def _execute_period(self, stage, slots):
        ordinary, decomposed, fast = [], [], []
        tokens = {}

        def rotate(parent, key):
            ordinary.append(key)
            return (parent + key) % slots

        def precompute(parent):
            decomposed.append(parent)
            tokens[parent] = object()
            return tokens[parent]

        def fast_rotate(parent, key, digits):
            self.assertIs(digits, tokens[parent])
            fast.append(key)
            return (parent + key) % slots

        outputs = list(stage.rotations(0, rotate, precompute=precompute, fast_rotate=fast_rotate))
        self.assertCountEqual(outputs, [(x, x) for x in stage.offsets])
        return ordinary, decomposed, fast

    def test_2d_stencils_and_symmetric_trees_under_tight_budget(self):
        from collections import Counter

        stride, slots = 16, 256
        cap4 = estimate_ckks(plan(slots, range(1, 5)), depth=2, threads=1).rss_bytes
        cap3 = estimate_ckks(plan(slots, range(1, 4)), depth=2, threads=1).rss_bytes

        # 3x3 box stencil (9 points, 8 nonzero shifts) with 4 keys.
        edges_3x3 = [(0, (r * stride + c) % slots) for r in (-1, 0, 1) for c in (-1, 0, 1)]
        res3 = optimize_hoisted(
            slots, (stride, stride), [edges_3x3], layouts=[range(slots)],
            memory_budget=cap4, queries=10, threads=1,
        )
        self.assertEqual(res3.plan.keys, (-stride, -1, 1, stride))
        self.assertEqual(res3.plan.operations, 8)
        self.assertEqual(max(stage_tree_depths(res3.plan.stages[0], slots).values()), 2)
        self.assertEqual(res3.query, Fraction(37, 4))
        ordinary, decomposed, fast = self._execute_period(res3.plan.stages[0], slots)
        self.assertEqual(len(ordinary) + len(fast), 8)
        self.assertGreaterEqual(len(decomposed), 2)

        # 5x5 box stencil (25 points, 24 nonzero shifts) with 4 keys.
        edges_5x5 = [(0, (r * stride + c) % slots) for r in range(-2, 3) for c in range(-2, 3)]
        res5 = optimize_hoisted(
            slots, (stride, stride), [edges_5x5], layouts=[range(slots)],
            memory_budget=cap4, queries=10, threads=1,
        )
        self.assertEqual(res5.plan.keys, (-stride, -1, 1, stride))
        self.assertEqual(res5.plan.operations, 24)
        self._execute_period(res5.plan.stages[0], slots)

        # 1D symmetric stencil (-4..4) with 4 keys.
        edges_1d = [(0, x % 32) for x in range(-4, 5)]
        res1 = optimize_hoisted(
            32, (1, 32), [edges_1d], layouts=[range(32)],
            memory_budget=budget(4), queries=10, threads=1,
        )
        self.assertEqual(res1.plan.operations, 8)
        self.assertEqual(max(stage_tree_depths(res1.plan.stages[0], 32).values()), 2)
        branches = sum(1 for c in Counter(p for _, p, _ in res1.plan.stages[0].steps).values() if c > 1)
        self.assertEqual(branches, 3)
        self._execute_period(res1.plan.stages[0], 32)

        # Diagonal-only 2D stencil with 3 keys.
        edges_diag = [(0, x % slots) for x in (-17, -15, 15, 17)]
        res_diag = optimize_hoisted(
            slots, (stride, stride), [edges_diag], layouts=[range(slots)],
            memory_budget=cap3, queries=10, threads=1,
        )
        self.assertLessEqual(len(res_diag.plan.keys), 3)
        self.assertEqual(res_diag.plan.operations, 4)
        self._execute_period(res_diag.plan.stages[0], slots)

    def test_multistage_level_weighted_hoisting_and_schedule_validation(self):
        sched = schedule_levels(ChainModel(depth=5, scale_bits=50), default_circuit(3))
        ms_stages = [
            [(0, 5), (0, 11)],
            [(0, 1), (0, 2)],
            [(0, 1), (0, 2), (0, 3), (0, 4), (0, 5), (0, 6), (0, 8), (0, 10)],
        ]
        ms_budget = budget(2, depth=5)
        unw = optimize_hoisted(
            32, (1, 32), ms_stages, layouts=[range(32)], depth=5,
            memory_budget=ms_budget, queries=20, threads=1,
        )
        lw = optimize_hoisted(
            32, (1, 32), ms_stages, layouts=[range(32)], depth=5,
            memory_budget=ms_budget, queries=20, threads=1, schedule=sched,
        )
        self.assertLess(
            estimate_level_cost(lw.plan, sched, hoisted=True).total,
            estimate_level_cost(unw.plan, sched, hoisted=True).total,
        )
        for st in lw.plan.stages:
            self._execute_period(st, 32)

        # Custom Transition.none() schedule accepts depth=2 for 2 stages.
        compact_sched = schedule_levels(
            ChainModel(depth=2, scale_bits=50),
            (CircuitStage(after=Transition.none()), CircuitStage(after=Transition.none())),
        )
        compact = optimize_hoisted(
            32, (1, 32), [[(0, 1)], [(0, 2)]], layouts=[range(32)], depth=2,
            memory_budget=budget(2, depth=2), queries=4, threads=1, schedule=compact_sched,
        )
        self.assertEqual(compact.plan.operations, 2)

        # Schedule validation guards.
        with self.assertRaises(TypeError):
            optimize_hoisted(32, (1, 32), [[(0, 1)]], memory_budget=budget(2), threads=1, schedule="bad")  # type: ignore[arg-type]
        infeasible = schedule_levels(ChainModel(depth=0, scale_bits=50), default_circuit(1))
        with self.assertRaises(ValueError):
            optimize_hoisted(32, (1, 32), [[(0, 1)]], depth=0, memory_budget=budget(2, depth=0), threads=1, schedule=infeasible)
        with self.assertRaises(ValueError):
            optimize_hoisted(32, (1, 32), [[(0, 1)]], depth=4, memory_budget=budget(2, depth=4), threads=1, schedule=sched)
        with self.assertRaises(ValueError):
            optimize_hoisted(32, (1, 32), [[(0, 1)]], depth=5, scale_bits=40, memory_budget=budget(2, depth=5), threads=1, schedule=sched)
        with self.assertRaises(ValueError):
            optimize_hoisted(32, (1, 32), [[(0, 1)]], depth=5, memory_budget=budget(2, depth=5), threads=1, schedule=sched)

    @unittest.skipUnless(os.environ.get("ROTKEY_TEST_OPENFHE") == "1", "OpenFHE is opt-in")
    def test_negative_shared_rotations_in_a_partially_filled_ring(self):
        import openfhe as fhe

        params = fhe.CCParamsCKKSRNS()
        params.SetBatchSize(32)
        params.SetMultiplicativeDepth(2)
        params.SetScalingModSize(50)
        cc = fhe.GenCryptoContext(params)
        for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
            cc.Enable(feature)
        pair = cc.KeyGen()
        cc.EvalRotateKeyGen(pair.secretKey, [-1, -2])
        values = [float(i) for i in range(32)]
        ct = cc.Encrypt(pair.publicKey, cc.MakeCKKSPackedPlaintext(values))
        stage = Stage((30, 31, 28, 29), (
            (31, 0, -1), (30, 0, -2), (29, 30, -1), (28, 30, -2),
        ))

        def fast_rotate(parent, key, digits):
            return cc.EvalFastRotation(parent, key % (cc.GetRingDimension() // 2),
                                       cc.GetCyclotomicOrder(), digits)

        outputs = stage.rotations(ct, cc.EvalRotate, precompute=cc.EvalFastRotationPrecompute,
                                  fast_rotate=fast_rotate)
        for offset, result in outputs:
            plain = cc.Decrypt(pair.secretKey, result)
            plain.SetLength(32)
            expected = values[offset:] + values[:offset]
            for got, want in zip(plain.GetRealPackedValue(), expected, strict=True):
                self.assertAlmostEqual(got, want, delta=1e-5)
