import unittest
from collections import Counter
from dataclasses import replace
from types import SimpleNamespace
from weakref import WeakSet

from examples.measure_queries import evaluate, prefix_plan
from rotkey import estimate_ckks, plan
from rotkey.joint import Stage, optimize_joint
from rotkey.memory import estimate_memory


class Trace:
    class Cipher:
        def __init__(self, level):
            self.level = level

    def __init__(self):
        self.live = WeakSet()
        self.stages = []

    def record(self, level):
        result = self.Cipher(level)
        self.live.add(result)
        self.stages[-1].append(Counter(x.level for x in self.live))
        return result

    def MakeCKKSPackedPlaintext(self, data):
        return data

    def Encrypt(self, public, plaintext):
        self.stages.append([])
        return self.record(0)

    def EvalRotate(self, value, key):
        return self.record(value.level)

    def EvalMult(self, left, right):
        if left is right:
            self.stages.append([])
        return self.record(left.level + 1)

    def EvalAdd(self, left, right):
        return self.record(left.level)

    def Decrypt(self, secret, value):
        return SimpleNamespace(SetLength=lambda n: None, GetRealPackedValue=list)


class MemoryTests(unittest.TestCase):
    def test_single_mask_aliases_and_square(self):
        selected = optimize_joint(8, (1, 1), [[(0, 0)]] * 2, depth=3, memory_budget=0)
        result = estimate_memory(selected)
        unit = 2 * 8 * selected.estimate.ring_dimension
        first, second = result.stages
        self.assertEqual((first.input_level, first.product_level), (0, 1))
        self.assertEqual((second.input_level, second.product_level), (2, 3))
        self.assertEqual((first.peak_bytes, first.peak_live), (9 * unit, 2))
        self.assertEqual((second.peak_bytes, second.peak_live), (12 * unit, 3))
        self.assertEqual(result.peak_by_level, ((0, 1), (1, 1), (2, 1)))
        self.assertEqual(result.peak_bytes, second.peak_bytes)

    def test_byte_peak_precedes_count_peak(self):
        selected = optimize_joint(8, (1, 2), [[(0, 0), (0, 1)]] * 2,
                                  depth=3, memory_budget=10**8, threads=1)
        first, second = estimate_memory(selected).stages
        self.assertEqual(first.peak_by_level, ((0, 2), (1, 3)))
        self.assertEqual(second.peak_by_level, ((0, 1), (1, 2), (2, 1)))
        self.assertEqual(second.peak_live, 5)

    def check_trace(self, selected):
        trace = Trace()
        pair = SimpleNamespace(publicKey=None, secretKey=None)
        tables = [dict.fromkeys(stage.offsets) for stage in selected.stages]
        evaluate(trace, pair, selected.stages, tables, SimpleNamespace(tolist=list))
        self.assertFalse(trace.live)

        def size(counts):
            limbs = sum((selected.estimate.depth + 2 - k) * n for k, n in counts.items())
            return 16 * selected.estimate.ring_dimension * limbs

        result = estimate_memory(selected)
        for stage, calls in zip(result.stages, trace.stages, strict=True):
            peak = max(calls, key=size)
            self.assertEqual(stage.peak_bytes, size(peak))
            self.assertEqual(stage.peak_live, max(c.total() for c in calls))
            self.assertEqual(stage.peak_by_level, tuple(sorted(peak.items())))
        all_calls = [call for calls in trace.stages for call in calls]
        self.assertEqual(result.peak_live, max(c.total() for c in all_calls))
        self.assertEqual(result.peak_bytes, max(map(size, all_calls)))
        self.assertEqual(dict(result.peak_by_level), max(all_calls, key=size))

    def test_trace_for_prefix_and_joint_plans(self):
        support = [[(0, i) for i in offsets]
                   for offsets in ((0, 1, 3, 4, 5, 6), (3, 5, 7), (0, 1))]
        settings = dict(depth=5, threads=1)
        budget = estimate_ckks(plan(4096, [1, 2]), **settings).rss_bytes
        self.check_trace(prefix_plan((1, 8), support, memory_budget=budget, **settings))
        self.check_trace(optimize_joint(4096, (1, 8), support, memory_budget=budget,
                                        layouts=[range(8)], **settings))

    def test_trace_for_shared_and_unmasked_parents(self):
        selected = optimize_joint(8, (1, 8), [[(0, 0)]], depth=3, memory_budget=0)
        tree = Stage((2, 3, 5, 7), ((1, 0, 1), (2, 1, 1), (3, 1, 2),
                                    (4, 2, 2), (5, 4, 1), (7, 3, 4)))
        self.check_trace(replace(selected, stages=(*selected.stages, tree),
                                 keys=(1, 2, 4), operations=6))

    def test_invalid_input(self):
        selected = optimize_joint(8, (1, 8), [[(0, 0)]], memory_budget=0)
        with self.assertRaises(TypeError):
            estimate_memory(plan(8, [1]))
        with self.assertRaises(ValueError):
            estimate_memory(replace(selected, estimate=replace(selected.estimate, q_limbs=1)))
        for stages in ((), selected.stages * 2, (Stage((), ()),), (Stage((1,), ()),),
                       (Stage((0, 0), ()),), (Stage((1,), ((1, 0, 1),)),),
                       (Stage((2,), ((2, 1, 1),)),), (Stage((2,), ((2, 0, 1),)),)):
            with self.subTest(stages=stages), self.assertRaises(ValueError):
                estimate_memory(replace(selected, stages=stages))
