import json
import os
import subprocess
import sys
import unittest
from importlib.util import find_spec
from pathlib import Path

from examples.calibrate_time import combine
from rotkey import estimate_ckks, plan
from rotkey.joint import optimize_joint
from rotkey.timing import TimeProfile, estimate_time


class CalibrationTests(unittest.TestCase):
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
        for depth, mode in ((2, "isolated"), (3, "isolated"), (2, "interleaved"), (3, "interleaved")):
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
