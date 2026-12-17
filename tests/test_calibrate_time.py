import json
import os
import subprocess
import sys
import unittest
from importlib.util import find_spec
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from examples.calibrate_time import TimedContext, combine
from examples.measure_queries import evaluate
from rotkey import estimate_ckks, plan
from rotkey.joint import Stage, optimize_joint
from rotkey.timing import TimeProfile, estimate_time


class CalibrationTests(unittest.TestCase):
    def test_square_stays_in_query_base_and_changes_stage_rates(self):
        elapsed = level = 0

        def spend(ms, result):
            nonlocal elapsed
            elapsed += ms * 1_000_000
            return result

        def multiply(left, right):
            nonlocal level
            if left is right:
                level = 1
                return spend(11, object())
            return spend(3 + level, object())

        plain = SimpleNamespace(SetLength=lambda n: None, GetRealPackedValue=lambda: spend(7, []))
        cc = SimpleNamespace(
            MakeCKKSPackedPlaintext=lambda data: data,
            Encrypt=lambda key, data: spend(5, object()),
            EvalRotate=lambda value, key: spend(4 + level, object()),
            EvalMult=multiply,
            EvalAdd=lambda a, b: spend(1 + level, object()),
            Decrypt=lambda key, value: plain,
        )
        stages = [Stage((0, 7), ((1, 0, 1), (3, 1, 2), (7, 3, 4)))] * 2
        tables = [{0: object(), 7: object()} for _ in stages]
        timed = TimedContext(cc, stages)
        pair = SimpleNamespace(publicKey=None, secretKey=None)
        with patch("examples.calibrate_time.perf_counter_ns", lambda: elapsed):
            for _ in range(2):
                level = 0
                evaluate(timed, pair, stages, tables, SimpleNamespace(tolist=list))
        self.assertEqual(timed.rates(elapsed, 2), (23, [
            dict(rotation_ms=4, mask_product_ms=3, addition_ms=1),
            dict(rotation_ms=5, mask_product_ms=4, addition_ms=2),
        ]))

    def test_median_is_per_coefficient_and_per_stage(self):
        rows = [
            dict(key_ms=key, stages=[dict(rotation_ms=first), dict(rotation_ms=second)])
            for key, first, second in [(3, 1, 8), (2, 5, 9), (1, 4, 11)]
        ]
        self.assertEqual(combine(rows), dict(key_ms=2, stages=[
            dict(rotation_ms=4), dict(rotation_ms=9),
        ]))

    def calibrate(self, depth, samples, mode="isolated"):
        return subprocess.run(
            [sys.executable, "-m", "examples.calibrate_time", "--machine=--test CPU",
             "--depth", str(depth), "--samples", str(samples), "--mode", mode],
            capture_output=True, text=True, timeout=120, cwd=Path(__file__).resolve().parents[1],
        )

    def test_sample_count_must_be_positive(self):
        result = self.calibrate(2, 0)
        self.assertEqual(result.returncode, 2)
        self.assertIn("--samples must be positive", result.stderr)

    @unittest.skipUnless(os.environ.get("ROTKEY_TEST_OPENFHE") == "1", "OpenFHE tests are opt-in")
    @unittest.skipUnless(find_spec("numpy") and find_spec("openfhe"), "Requires NumPy and OpenFHE")
    def test_profile_prices_an_unseen_plan(self):
        for mode, depth in product(("isolated", "interleaved", "circuit"), (2, 3)):
            with self.subTest(depth=depth, mode=mode):
                result = self.calibrate(depth, 1, mode)
                self.assertEqual(result.returncode, 0, result.stderr)
                profile = TimeProfile.from_dict(json.loads(result.stdout))
                self.assertIn("--test CPU", profile.environment)
                self.assertIn(mode, profile.environment)
                self.assertEqual(len(profile.stages), depth - 1)
                settings = dict(depth=depth, ring_dimension=16384, threads=4)
                budget = estimate_ckks(plan(4096, [1]), **settings).rss_bytes
                stages = [[(1, 1), (1, 2)]] * (depth - 1)
                selected = optimize_joint(4096, (2, 2), stages, layouts=[range(4)],
                                          memory_budget=budget, **settings)
                cost = estimate_time(selected, profile, strategy="joint", edges=2 * len(stages))
                self.assertGreater(cost.setup_ms, 0)
                self.assertGreater(cost.query_ms, 0)
                self.assertGreater(cost.total_ms(2), cost.total_ms(1))
