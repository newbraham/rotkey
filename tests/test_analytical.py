import io
import json
import os
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import FrozenInstanceError, replace
from unittest.mock import patch

from rotkey import CKKSEstimate, estimate_ckks, plan
from rotkey.__main__ import main


class AnalyticalTests(unittest.TestCase):
    def test_coefficients_and_rss_for_serial_and_parallel_batches(self):
        for count, threads, coefficients, rss in (
            (0, 4, 0, 0),
            (1, 1, 3_145_728, 5_242_880),
            (1, 4, 3_145_728, 6_311_936),
            (3, 2, 9_437_184, 14_110_720),
        ):
            with (
                self.subTest(count=count, threads=threads),
                patch.dict(os.environ, OMP_THREAD_LIMIT=""),
            ):
                result = estimate_ckks(plan(16, [0, 16, *range(1, count + 1)]), threads=threads)
                self.assertEqual(
                    result,
                    CKKSEstimate(coefficients, rss, 16384, threads, 4, 2, 2, 2, 50),
                )
        with self.assertRaises(FrozenInstanceError):
            result.coefficient_bytes = 0

    def test_rss_growth_for_deep_chains(self):
        for depth, scale_bits, threads, count, rss in (
            (22, 42, 1, 2, 221_904_896),
            (22, 42, 1, 6, 599_392_256),
            (16, 46, 2, 1, 111_300_608),
        ):
            with (
                self.subTest(depth=depth, scale_bits=scale_bits, threads=threads, count=count),
                patch.dict(os.environ, OMP_THREAD_LIMIT=""),
            ):
                result = estimate_ckks(
                    plan(16, range(1, count + 1)), depth=depth, scale_bits=scale_bits, threads=threads
                )
                self.assertEqual(result.rss_bytes, rss)

    def test_rss_growth_for_shallow_chains_and_small_batches(self):
        for depth, threads, count, rss in (
            (0, 1, 1, 1_376_256),
            (0, 4, 1, 1_409_024),
            (0, 8, 2, 2_805_760),
            (0, 8, 3, 4_251_648),
            (2, 3, 2, 11_096_064),
            (2, 6, 2, 11_227_136),
        ):
            with (
                self.subTest(depth=depth, threads=threads, count=count),
                patch.dict(os.environ, OMP_THREAD_LIMIT=""),
            ):
                result = estimate_ckks(plan(16, range(1, count + 1)), depth=depth, threads=threads)
                self.assertEqual(result.rss_bytes, rss)

    def test_counts_distinct_keys_instead_of_rotations(self):
        direct = estimate_ckks(plan(16, [1, 2, 3, -1, 3, 16]), threads=1)
        binary = estimate_ckks(plan(16, [1, 2, 3, -1, 3, 16], radix=2), threads=1)
        self.assertEqual(direct.coefficient_bytes, 12_582_912)
        self.assertEqual(binary.coefficient_bytes, 9_437_184)

    def test_limb_and_ring_boundaries(self):
        for depth, scale_bits, ring, q_limbs, p_limbs, digits in (
            (0, 59, 8192, 2, 2, 1),
            (1, 14, 8192, 3, 2, 2),
            (1, 17, 8192, 3, 2, 2),
            (1, 18, 16384, 3, 2, 2),
            (3, 47, 16384, 5, 3, 2),
            (4, 59, 32768, 6, 3, 3),
            (5, 59, 32768, 7, 4, 3),
            (15, 50, 65536, 17, 6, 3),
            (26, 59, 131072, 28, 10, 3),
        ):
            with self.subTest(depth=depth, scale_bits=scale_bits):
                result = estimate_ckks(plan(16, [1]), depth=depth, scale_bits=scale_bits, threads=1)
                self.assertEqual(
                    (result.ring_dimension, result.q_limbs, result.p_limbs, result.digits),
                    (ring, q_limbs, p_limbs, digits),
                )

    def test_p_limb_boundaries_match_openfhe_1_6_1(self):
        for depth, scale_bits, ring, p_limbs in (
            (1, 56, 16384, 3),
            (2, 56, 16384, 2),
            (3, 28, 16384, 3),
            (4, 56, 32768, 2),
            (6, 28, 16384, 3),
            (44, 28, 131072, 8),
        ):
            with self.subTest(depth=depth, scale_bits=scale_bits):
                result = estimate_ckks(plan(16, [1]), depth=depth, scale_bits=scale_bits, threads=1)
                self.assertEqual((result.ring_dimension, result.p_limbs), (ring, p_limbs))

    def test_explicit_ring_and_thread_limit(self):
        with patch.dict(os.environ, OMP_NUM_THREADS="4,2", OMP_THREAD_LIMIT="2"):
            result = estimate_ckks(plan(16384, [1]), ring_dimension=32768)
        self.assertEqual(result.ring_dimension, 32768)
        self.assertEqual(result.threads, 2)

    def test_invalid_settings(self):
        for settings, error in (
            ({"depth": -1}, ValueError),
            ({"depth": True}, TypeError),
            ({"depth": 10**100}, ValueError),
            ({"depth": 11, "scale_bits": 14}, ValueError),
            ({"depth": 65, "scale_bits": 38, "ring_dimension": 2**30}, ValueError),
            ({"depth": 57, "scale_bits": 44}, ValueError),
            ({"scale_bits": 13}, ValueError),
            ({"scale_bits": 60}, ValueError),
            ({"scale_bits": 50.0}, TypeError),
            ({"ring_dimension": False}, TypeError),
            ({"ring_dimension": 49152}, ValueError),
            ({"ring_dimension": 8192}, ValueError),
            ({"ring_dimension": 2**31}, ValueError),
            ({"threads": 0}, ValueError),
            ({"threads": True}, TypeError),
        ):
            with self.subTest(settings=settings), self.assertRaises(error):
                estimate_ckks(plan(16, [1]), **settings)

        with self.assertRaisesRegex(ValueError, "automatically selected ring dimension"):
            estimate_ckks(plan(16384, [1]))
        with self.assertRaises(ValueError):
            estimate_ckks(replace(plan(16, [1]), slots=3))


class AnalyticalCommandTests(unittest.TestCase):
    def test_json_output_without_child_processes(self):
        argv = ["rotkey", "--slots", "16", "--analytical", "--threads", "4", "--json", "1"]
        output = io.StringIO()
        with (
            patch.object(sys, "argv", argv),
            patch.dict(os.environ, OMP_THREAD_LIMIT=""),
            patch("subprocess.Popen", side_effect=AssertionError("unexpected child process")),
            redirect_stdout(output),
        ):
            main()
        self.assertEqual(
            json.loads(output.getvalue())["memory"],
            {
                "backend": "analytical",
                "parameters": {
                    "slots": 16,
                    "depth": 2,
                    "scale_bits": 50,
                    "ring_dimension": 16384,
                    "threads": 4,
                    "q_limbs": 4,
                    "p_limbs": 2,
                    "digits": 2,
                },
                "coefficient_bytes": 3_145_728,
                "rss_bytes": 6_311_936,
            },
        )

    def test_text_labels_distinguish_analytical_estimates(self):
        argv = ["rotkey", "--slots", "16", "--analytical", "--threads", "1", "1"]
        output = io.StringIO()
        with patch.object(sys, "argv", argv), redirect_stdout(output):
            main()
        self.assertIn("Raw rotation-key coefficients: 3145728 bytes", output.getvalue())
        self.assertIn("Heuristic rotation-key RSS growth: 5242880 bytes", output.getvalue())

    def test_estimation_backends_are_mutually_exclusive(self):
        argv = ["rotkey", "--slots", "16", "--analytical", "--openfhe", "1"]
        with patch.object(sys, "argv", argv), redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                main()
        self.assertEqual(error.exception.code, 2)
