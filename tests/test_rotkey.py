import json
import subprocess
import sys
import unittest
from dataclasses import FrozenInstanceError

from rotkey import plan


class PlanTests(unittest.TestCase):
    def test_wraps_offsets_and_keeps_original_order(self):
        offsets = (17, -17, 17, -24, 24, 16)
        result = plan(16, iter(offsets))

        self.assertEqual(result.slots, 16)
        self.assertIsNone(result.radix)
        self.assertEqual(result.offsets, offsets)
        self.assertEqual(result.paths, ((1,), (-1,), (1,), (8,), (8,), ()))
        self.assertEqual(result.keys, (-1, 1, 8))
        self.assertEqual(result.operations, 5)

    def test_decomposes_nonzero_digits_with_the_shift_sign(self):
        result = plan(32, [5, -10, 32, -16, 5], radix=3)

        self.assertEqual(result.radix, 3)
        self.assertEqual(result.paths, ((2, 3), (-1, -9), (), (1, 6, 9), (2, 3)))
        self.assertEqual(result.keys, (-9, -1, 1, 2, 3, 6, 9))
        self.assertEqual(result.operations, 9)

    def test_accepts_minimum_slots_and_a_radix_bigger_than_the_shift(self):
        result = plan(2, [-1, 2], radix=4)

        self.assertEqual(result.paths, ((1,), ()))
        self.assertEqual(result.keys, (1,))
        self.assertEqual(result.operations, 1)

    def test_identity_only_requires_no_keys_or_operations(self):
        result = plan(16, [0, -16, 32], radix=2)

        self.assertEqual(result.paths, ((), (), ()))
        self.assertEqual(result.keys, ())
        self.assertEqual(result.operations, 0)

    def test_result_is_frozen(self):
        result = plan(16, [1])

        with self.assertRaises(FrozenInstanceError):
            result.slots = 32

    def test_rejects_invalid_slot_counts(self):
        for slots in (-2, 0, 1, 3, 12):
            with self.subTest(slots=slots), self.assertRaises(ValueError):
                plan(slots, [1])

        for slots in (True, 16.0, "16", None):
            with self.subTest(slots=slots), self.assertRaises(TypeError):
                plan(slots, [1])

    def test_rejects_invalid_radices(self):
        for radix in (-2, 0, 1):
            with self.subTest(radix=radix), self.assertRaises(ValueError):
                plan(16, [1], radix=radix)

        for radix in (True, 2.0, "2"):
            with self.subTest(radix=radix), self.assertRaises(TypeError):
                plan(16, [1], radix=radix)

    def test_rejects_empty_and_noninteger_offsets(self):
        with self.assertRaises(ValueError):
            plan(16, iter(()))

        for offsets in ([1, True], [1, 2.0], "12", None):
            with self.subTest(offsets=offsets), self.assertRaises(TypeError):
                plan(16, offsets)

    def test_compositions_rotate_the_slot_vector_as_requested(self):
        for slots in (2, 4, 8, 16, 32, 64, 128, 256):
            vector = tuple(range(slots))
            offsets = range(-2 * slots, 2 * slots + 1)
            for base in (None, 2, 3, 4, 7, 8, 16):
                result = plan(slots, offsets, radix=base)
                for shift, steps in zip(offsets, result.paths, strict=True):
                    rotated = vector
                    for step in steps:
                        rotated = rotated[step:] + rotated[:step]
                    index = shift % slots
                    self.assertEqual(rotated, vector[index:] + vector[:index])

    def test_rotation_counts_for_381_offsets(self):
        offsets = [scale * i for scale in (1, -1, 128) for i in range(1, 128)]
        direct = plan(32768, offsets)
        binary = plan(32768, offsets, radix=2)

        self.assertEqual((len(direct.keys), direct.operations), (381, 381))
        self.assertEqual((len(binary.keys), binary.operations), (21, 1344))
        self.assertEqual(tuple(map(sum, binary.paths)), tuple(offsets))


class CommandTests(unittest.TestCase):
    def run_command(self, *arguments):
        return subprocess.run(
            [sys.executable, "-m", "rotkey", *arguments],
            capture_output=True,
            text=True,
        )

    def test_json_output(self):
        result = self.run_command("--slots", "16", "--radix", "2", "--json", "3", "-1", "0")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(
            json.loads(result.stdout),
            {
                "slots": 16,
                "radix": 2,
                "offsets": [3, -1, 0],
                "paths": [[1, 2], [-1], []],
                "keys": [-1, 1, 2],
                "operations": 3,
            },
        )

    def test_short_prefixes_still_select_slots_and_radix(self):
        result = self.run_command("--s", "16", "--r", "2", "--json", "3")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["paths"], [[1, 2]])

    def test_human_readable_output(self):
        result = self.run_command("--slots", "16", "3", "-1", "0")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Keys (2): -1, 3", result.stdout)
        self.assertIn("Operations: 2", result.stdout)
        self.assertIn("3: 3", result.stdout)
        self.assertIn("-1: -1", result.stdout)
        self.assertIn("0: identity", result.stdout)

    def test_bad_input_exits_with_usage_error(self):
        for arguments in (
            ("--slots", "3", "1"),
            ("--slots", "16", "--radix", "1", "1"),
            ("--slots", "16", "1.5"),
            ("--slots", "16", "--openfhe", "--threads", "0", "1"),
            ("--slots", "16"),
        ):
            with self.subTest(arguments=arguments):
                result = self.run_command(*arguments)

                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(result.stdout, "")
                self.assertIn("error:", result.stderr)

    def test_openfhe_settings_require_openfhe(self):
        for option, value in (
            ("--depth", "2"), ("--scale-bits", "50"), ("--ring-dimension", "16384"), ("--threads", "4")
        ):
            with self.subTest(option=option):
                result = self.run_command("--slots", "16", option, value, "1")
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn(f"{option} requires --openfhe", result.stderr)
