import os
import unittest
import weakref

from rotkey import InfeasibleError, estimate_ckks, plan
from rotkey.joint import optimize_joint


def budget(slots, keys):
    return estimate_ckks(plan(slots, range(1, keys + 1)), threads=1).rss_bytes


class JointTests(unittest.TestCase):
    def test_sparse_masks_with_wraparound_and_separate_inputs(self):
        layout = (7, 0, 3, 5)
        edges = [(0, 1), (1, 0), (1, 2), (0, 0), (3, 2), (0, 1)]
        result = optimize_joint(
            8, (2, 2), (iter(edges) for _ in range(2)), layouts=[iter(layout)],
            memory_budget=budget(8, 2), threads=1,
        )
        self.assertEqual(result.layout, layout)
        self.assertEqual(result.estimate, estimate_ckks(result, threads=1))
        self.assertLessEqual(result.estimate.rss_bytes, budget(8, 2))
        calls = []

        def rotate(value, key):
            calls.append(key)
            return value[key:] + value[:key]

        for stage, start in zip(result.stages, [10, 20], strict=True):
            self.assertEqual(set(stage.offsets), {0, 1, 3, 6, 7})
            for delta in (0, 1):
                packed = list(range(start + delta, start + delta + 8))
                before = len(calls)
                rotated = list(stage.rotations(packed, rotate))
                self.assertCountEqual([x for x, _ in rotated], stage.offsets)
                self.assertEqual(len(calls) - before, len(stage.steps))
                expected = [0] * 4
                actual = [0] * 8
                for coeff, (dst, src) in enumerate(edges, start=1):
                    expected[dst] += coeff * packed[layout[src]]
                    offset = (layout[src] - layout[dst]) % 8
                    actual[layout[dst]] += coeff * dict(rotated)[offset][layout[dst]]
                self.assertEqual([actual[i] for i in layout], expected)
        self.assertEqual(set(calls), set(result.keys))
        self.assertEqual(len(calls), 2 * result.operations)

    def test_shared_tree_hits_one_call_per_target(self):
        result = optimize_joint(8, (1, 8), [[(0, 1), (0, 3), (0, 5)]],
                                memory_budget=budget(8, 2), threads=1)
        self.assertEqual(result.operations, 3)
        calls = []

        def rotate(offset, key):
            calls.append(key)
            return (offset + key) % 8

        self.assertCountEqual(result.stages[0].rotations(0, rotate), [(1, 1), (3, 3), (5, 5)])
        self.assertEqual(len(calls), 3)
        self.assertLessEqual(len(set(calls)), 2)

    def test_padded_stride_merges_opposite_offsets(self):
        edges = [[(0, 3), (3, 0), (1, 4), (4, 1)]]
        options = dict(memory_budget=budget(8, 2), threads=1)
        compact = optimize_joint(8, (2, 3), edges, layouts=[range(6)], **options)
        joint = optimize_joint(8, (2, 3), edges, **options)
        self.assertEqual(compact.operations, 2)
        self.assertEqual(joint.operations, 1)
        self.assertEqual(joint.layout, (0, 1, 2, 4, 5, 6))
        self.assertEqual(joint.keys, (4,))

    def test_identity_and_insufficient_budget(self):
        identity = optimize_joint(8, (2, 2), [[(0, 0)]], memory_budget=0)
        self.assertEqual(identity.keys, ())
        self.assertEqual(identity.estimate.rss_bytes, 0)
        self.assertEqual(list(identity.stages[0].rotations(9, self.fail)), [(0, 9)])
        with self.assertRaises(InfeasibleError):
            optimize_joint(8, (2, 2), [[(0, 1)]], memory_budget=budget(8, 1) - 1, threads=1)

    def test_releases_consumed_intermediates(self):
        class Cipher:
            pass

        refs = weakref.WeakSet()

        def rotate(value, key):
            self.assertLessEqual(len(refs), 1)
            output = Cipher()
            refs.add(output)
            return output

        result = optimize_joint(8, (1, 8), [[(0, 3), (0, 5)]],
                                memory_budget=budget(8, 1), threads=1)
        self.assertEqual(result.operations, 5)
        for _, output in result.stages[0].rotations(Cipher(), rotate):
            del output
        self.assertFalse(refs)

    def test_dense_single_key_chain_needs_only_linear_space(self):
        edges = [(0, i) for i in range(2048)]
        result = optimize_joint(2048, (1, 2048), [edges],
                                memory_budget=budget(2048, 1), threads=1)
        self.assertEqual(result.operations, 2047)
        self.assertEqual(len(result.keys), 1)
        outputs = result.stages[0].rotations(0, lambda i, key: (i + key) % 2048)
        self.assertCountEqual(outputs, [(i, i) for i in range(2048)])

    def test_invalid_input(self):
        for shape, edges, layouts, error in [
            ((2, 5), [[(1, 0)]], None, ValueError),
            ((True, 2), [[(0, 1)]], None, TypeError),
            ((1, 2), [], None, ValueError),
            ((1, 2), [[]], None, ValueError),
            ((1, 2), [[(-1, 0)]], None, ValueError),
            ((1, 2), [[(0, 2)]], None, ValueError),
            ((1, 2), [[(0, False)]], None, TypeError),
            ((1, 2), [[(0, 1)]], [[0, 1], [2, 2]], ValueError),
            ((1, 2), [[(0, 1)]], [[0, 8]], ValueError),
            ((1, 2), [[(0, 1)]], [[0]], ValueError),
        ]:
            with self.subTest(shape=shape, edges=edges, layouts=layouts):
                with self.assertRaises(error):
                    optimize_joint(8, shape, edges, layouts=layouts, memory_budget=10**8)
        for layouts in ([], iter(())):
            with self.subTest(layouts=layouts), self.assertRaisesRegex(
                ValueError, "^provide at least one layout$"
            ) as caught:
                optimize_joint(8, (1, 2), [[(0, 1)]], layouts=layouts, memory_budget=10**8)
            self.assertNotIsInstance(caught.exception, InfeasibleError)

    def test_shared_routes_can_favor_a_different_key_set(self):
        targets = (1, 2, 3, 5)
        result = optimize_joint(
            8, (1, 8), [[(0, t) for t in targets]], memory_budget=budget(8, 2),
            threads=1, layouts=[range(8)],
        )
        self.assertEqual(len(result.keys), 2)
        self.assertEqual(result.operations, len(targets))
        self.assertEqual(result.stages[0].offsets, targets)


@unittest.skipUnless(os.environ.get("ROTKEY_TEST_OPENFHE") == "1", "OpenFHE smoke tests are opt-in")
class JointOpenFHETests(unittest.TestCase):
    def test_sparse_sum_with_one_rotation_key(self):
        import openfhe as fhe

        edges = [(0, 1), (0, 2), (3, 6), (5, 5)]
        joint = optimize_joint(
            8, (2, 4), [edges], layouts=[range(8)], memory_budget=budget(8, 1), threads=1,
        )
        params = fhe.CCParamsCKKSRNS()
        params.SetBatchSize(8)
        params.SetMultiplicativeDepth(2)
        params.SetScalingModSize(50)
        params.SetRingDim(joint.estimate.ring_dimension)
        cc = fhe.GenCryptoContext(params)
        for feature in (fhe.PKE, fhe.KEYSWITCH, fhe.LEVELEDSHE):
            cc.Enable(feature)
        keys = cc.KeyGen()
        cc.EvalRotateKeyGen(keys.secretKey, list(joint.keys))
        data = cc.MakeCKKSPackedPlaintext([float(i) for i in range(8)])
        ct = cc.Encrypt(keys.publicKey, data)
        result = None
        for offset, rotated in joint.stages[0].rotations(ct, cc.EvalRotate):
            mask = [0.0] * 8
            for dest, src in edges:
                if (src - dest) % 8 == offset:
                    mask[dest] += 1.0
            term = cc.EvalMult(rotated, cc.MakeCKKSPackedPlaintext(mask))
            result = term if result is None else cc.EvalAdd(result, term)
        output = cc.Decrypt(keys.secretKey, result)
        output.SetLength(8)
        expected = [3, 0, 0, 6, 0, 5, 0, 0]
        for actual, want in zip(output.GetRealPackedValue(), expected, strict=True):
            self.assertAlmostEqual(actual, want, delta=1e-5)
