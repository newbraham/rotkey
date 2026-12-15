import io
import json
import os
import subprocess
import sys
import unittest
from contextlib import redirect_stdout
from dataclasses import FrozenInstanceError, replace
from unittest.mock import patch

from rotkey import OpenFHECalibration, calibrate_openfhe, plan
from rotkey.__main__ import main


CALIBRATION = OpenFHECalibration(
    slots=16,
    depth=2,
    scale_bits=50,
    ring_dimension=16384,
    first_serialized_bytes=120,
    first_rss_bytes=80,
    additional_serialized_bytes=100,
    additional_rss_bytes=60,
)


def batch_response(size, rss, **parameters):
    sample = {"slots": 16, "depth": 2, "scale_bits": 50, "ring_dimension": 16384} | parameters
    sample.update(serialized_bytes=size, rss_bytes=rss)
    return subprocess.CompletedProcess([], 0, json.dumps(sample), "")


class CalibrationTests(unittest.TestCase):
    def test_parallel_batch_growth_changes_after_four_keys(self):
        calibration = replace(
            CALIBRATION, threads=4, rss_samples=((1, 80), (2, 140), (4, 300), (8, 420))
        )
        for count, expected in ((4, 300), (3, 220), (5, 330), (8, 420), (12, 540)):
            with self.subTest(count=count):
                estimate = calibration.estimate(plan(16, range(1, count + 1)))
                self.assertEqual(estimate.rss_bytes, expected)
                self.assertEqual(estimate.serialized_bytes, 20 + 100 * count)

    def test_missing_post_parallel_sample_prevents_extrapolation(self):
        calibration = replace(CALIBRATION, threads=4, rss_samples=((1, 80), (2, 140), (4, 300)))
        self.assertIsNone(calibration.estimate(plan(16, range(1, 6))).rss_bytes)

    def test_estimates_distinct_keys_for_multiple_plans(self):
        offsets = [1, 2, 3, -1, 3, 16]
        direct = CALIBRATION.estimate(plan(16, offsets))
        decomposed = CALIBRATION.estimate(plan(16, offsets, radix=2))

        self.assertEqual((direct.serialized_bytes, direct.rss_bytes), (420, 260))
        self.assertEqual((decomposed.serialized_bytes, decomposed.rss_bytes), (320, 200))
        with self.assertRaises(FrozenInstanceError):
            CALIBRATION.depth = 3
        with self.assertRaises(FrozenInstanceError):
            direct.serialized_bytes = 0

    def test_requires_matching_slots(self):
        with self.assertRaisesRegex(ValueError, "plan uses 32 slots, calibration uses 16"):
            CALIBRATION.estimate(plan(32, [0]))

    def test_unavailable_rss_and_zero_keys(self):
        calibration = replace(CALIBRATION, additional_rss_bytes=None)
        self.assertEqual(calibration.estimate(plan(16, [1])).rss_bytes, 80)
        self.assertIsNone(calibration.estimate(plan(16, [1, 2])).rss_bytes)

        calibration = replace(calibration, first_rss_bytes=None)
        identity = calibration.estimate(plan(16, [0, 16]))
        self.assertEqual((identity.serialized_bytes, identity.rss_bytes), (0, 0))
        self.assertIsNone(calibration.estimate(plan(16, [1])).rss_bytes)
        self.assertEqual(calibration.estimate(plan(16, [1, 2])).serialized_bytes, 220)

    def test_invalid_calibration_parameters(self):
        for settings, error in (
            ({"slots": 3}, ValueError),
            ({"slots": False}, TypeError),
            ({"depth": -1}, ValueError),
            ({"depth": True}, TypeError),
            ({"scale_bits": 0}, ValueError),
            ({"scale_bits": 50.0}, TypeError),
            ({"ring_dimension": 48}, ValueError),
            ({"ring_dimension": 16}, ValueError),
            ({"ring_dimension": "32768"}, TypeError),
            ({"threads": 0}, ValueError),
            ({"threads": -2}, ValueError),
            ({"threads": True}, TypeError),
            ({"threads": 1.5}, TypeError),
        ):
            with self.subTest(settings=settings), self.assertRaises(error):
                calibrate_openfhe(**({"slots": 16} | settings))

    def test_calibration_runs_in_current_python_subprocess(self):
        parameters = dict(depth=3, scale_bits=45, ring_dimension=32768)
        samples = ((1, 80), (2, 140), (4, 300), (8, 420))
        responses = [
            batch_response(size, rss, **parameters)
            for size, (_, rss) in zip((120, 220, None, None), samples)
        ]
        with patch.dict(os.environ, OMP_NUM_THREADS="1", OMP_THREAD_LIMIT="8"):
            with patch("rotkey.subprocess.run", side_effect=responses) as run:
                result = calibrate_openfhe(16, **parameters, threads=4)
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "1")

        self.assertEqual(result, replace(CALIBRATION, **parameters, threads=4, rss_samples=samples))
        self.assertEqual(run.call_count, 4)
        for call, (count, _) in zip(run.call_args_list, samples):
            command = call.args[0]
            self.assertEqual(command[0], sys.executable)
            self.assertEqual(command[2:], [str(count), "16", "3", "45", "32768"])
            self.assertEqual(call.kwargs["env"]["OMP_NUM_THREADS"], "4")

    def test_inherited_thread_list_and_limit(self):
        for limit, threads, expected in (("8", 2, 260), ("1", 1, 380)):
            responses = [batch_response(120, 80), batch_response(220, 140), batch_response(None, 260)]
            with (
                self.subTest(limit=limit),
                patch.dict(os.environ, OMP_NUM_THREADS="2,4", OMP_THREAD_LIMIT=limit),
                patch("rotkey.subprocess.run", side_effect=responses) as run,
            ):
                result = calibrate_openfhe(16)
                self.assertEqual(result.threads, threads)
                self.assertIsNone(run.call_args.kwargs["env"])
                self.assertEqual(result.estimate(plan(16, range(1, 7))).rss_bytes, expected)

    def test_large_thread_count_bounds_calibration(self):
        responses = [
            batch_response(size, rss, slots=64) for size, rss in ((120, 80), (220, 140), (None, 980))
        ]
        with (
            patch.dict(os.environ, OMP_THREAD_LIMIT="64"),
            patch("rotkey.subprocess.run", side_effect=responses),
        ):
            result = calibrate_openfhe(64, threads=32)
        self.assertEqual(result.rss_samples[-1], (16, 980))
        estimate = result.estimate(plan(64, range(1, 18)))
        self.assertIsNone(estimate.rss_bytes)
        self.assertEqual(estimate.serialized_bytes, 1720)

    def test_unavailable_measurements_still_estimate_serialized_size(self):
        responses = [batch_response(120, None), batch_response(220, 0)]
        with patch("rotkey.subprocess.run", side_effect=responses):
            calibration = calibrate_openfhe(16, threads=4)
        estimate = calibration.estimate(plan(16, range(1, 6)))
        self.assertIsNone(estimate.rss_bytes)
        self.assertEqual(estimate.serialized_bytes, 520)

    def test_invalid_worker_output(self):
        for response in (
            subprocess.CompletedProcess([], 0, "invalid", ""),
            batch_response(120, "invalid"),
            batch_response(120, 140),
            batch_response(220, 140, ring_dimension=32768),
        ):
            with self.subTest(response=response), patch(
                "rotkey.subprocess.run", side_effect=[batch_response(120, 80), response]
            ):
                with self.assertRaises(RuntimeError):
                    calibrate_openfhe(16, threads=1)

    def test_worker_failure_passes_actionable_message(self):
        response = subprocess.CompletedProcess([], 1, "", "install OpenFHE Python bindings\n")
        with patch("rotkey.subprocess.run", return_value=response):
            with self.assertRaisesRegex(RuntimeError, "install OpenFHE Python bindings"):
                calibrate_openfhe(16)

    def test_cli_adds_memory_estimates_and_parameters(self):
        arguments = [
            "rotkey", "--slots", "16", "--depth", "2", "--openfhe", "--threads", "4", "--json", "1", "2"
        ]
        calibration = replace(CALIBRATION, threads=4, additional_rss_bytes=None)
        with patch("sys.argv", arguments), redirect_stdout(io.StringIO()) as output:
            with patch("rotkey.__main__.calibrate_openfhe", return_value=calibration) as calibrate:
                main()

        calibrate.assert_called_once_with(16, depth=2, threads=4)
        result = json.loads(output.getvalue())
        self.assertEqual(result["keys"], [1, 2])
        self.assertEqual(
            result["memory"],
            {
                "backend": "openfhe",
                "parameters": {
                    "slots": 16, "depth": 2, "scale_bits": 50, "ring_dimension": 16384, "threads": 4,
                },
                "serialized_bytes": 220,
                "rss_bytes": None,
            },
        )


@unittest.skipUnless(os.environ.get("ROTKEY_TEST_OPENFHE") == "1", "OpenFHE smoke tests are opt-in")
class OpenFHESmokeTests(unittest.TestCase):
    def test_runs_native_calibration_and_reuses_samples(self):
        calibration = calibrate_openfhe(16)
        single = calibration.estimate(plan(16, [1]))
        pair = calibration.estimate(plan(16, [1, 2]))

        self.assertGreaterEqual(calibration.ring_dimension, 32)
        self.assertGreater(single.serialized_bytes, 0)
        self.assertGreater(pair.serialized_bytes, single.serialized_bytes)
        for estimate in (single, pair):
            if estimate.rss_bytes is not None:
                self.assertGreater(estimate.rss_bytes, 0)

    def test_two_slots_use_one_sample(self):
        calibration = calibrate_openfhe(2)
        self.assertIsNone(calibration.additional_serialized_bytes)
        self.assertIsNone(calibration.additional_rss_bytes)
        self.assertGreater(calibration.estimate(plan(2, [-1, 1])).serialized_bytes, 0)
