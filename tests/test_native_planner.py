import os
import random
import unittest
from contextlib import contextmanager

from rotkey import PlanningWork, estimate_ckks, optimize, plan
from rotkey import _native
from rotkey._search import _shortest
from rotkey.cost import optimize_cost
from rotkey.hoist import optimize_hoisted
from rotkey.joint import _connect, optimize_joint
from rotkey.levels import ChainModel, default_circuit, schedule_levels
from rotkey.precision import optimize_precision
from rotkey.timing import PlanningTiming, StageTiming, TimeProfile


_KEEP = object()


@contextmanager
def planner_env(mode: str, lib_path=_KEEP):
    previous_mode = os.environ.get("ROTKEY_PLANNER")
    previous_lib = os.environ.get("ROTKEY_PLANNER_LIB")
    try:
        os.environ["ROTKEY_PLANNER"] = mode
        if lib_path is None:
            os.environ.pop("ROTKEY_PLANNER_LIB", None)
        elif lib_path is not _KEEP:
            os.environ["ROTKEY_PLANNER_LIB"] = lib_path
        yield
    finally:
        if previous_mode is None:
            os.environ.pop("ROTKEY_PLANNER", None)
        else:
            os.environ["ROTKEY_PLANNER"] = previous_mode
        if previous_lib is None:
            os.environ.pop("ROTKEY_PLANNER_LIB", None)
        else:
            os.environ["ROTKEY_PLANNER_LIB"] = previous_lib


def _require_native(test: unittest.TestCase) -> None:
    mode = os.environ.get("ROTKEY_PLANNER", "auto").strip().lower()
    if mode == "native":
        _native._load_library()
        return
    with planner_env("auto"):
        if _native._load_library() is None:
            test.skipTest("native planner library is not available")


class NativePlannerModeTests(unittest.TestCase):
    def test_python_mode_ignores_bogus_library_path(self):
        with planner_env("python", "/nonexistent/librotkey_planner.so"):
            work = PlanningWork()
            stage = _connect(8, (1, 3), (1, 2), 2, work)
            self.assertIsNotNone(stage)
            self.assertEqual(stage.steps, ((1, 0, 1), (3, 1, 2)))
            self.assertGreater(work.tree_edges, 0)

            work2 = PlanningWork()
            paths = _shortest(8, {1: 2, 3: 1}, (1, 2), work=work2)
            self.assertEqual(paths, {1: (1,), 3: (2, 1)})
            self.assertGreater(work2.bfs_edges, 0)

    def test_native_mode_raises_on_missing_library(self):
        with planner_env("native", "/nonexistent/librotkey_planner.so"):
            with self.assertRaises(RuntimeError):
                _connect(8, (1,), (1,), 0, PlanningWork())
            with self.assertRaises(RuntimeError):
                _shortest(8, {1: 1}, (1,), work=PlanningWork())

    def test_invalid_mode_raises_value_error(self):
        with planner_env("invalid-mode"):
            with self.assertRaises(ValueError):
                _connect(8, (1,), (1,), 0, PlanningWork())


class NativePlannerDifferentialTests(unittest.TestCase):
    def setUp(self):
        _require_native(self)

    def _assert_connect_equal(self, slots, offsets, keys, spare):
        with planner_env("python"):
            py_work = PlanningWork()
            py_stage = _connect(slots, offsets, keys, spare, py_work)
        with planner_env("native"):
            native_work = PlanningWork()
            native_stage = _connect(slots, offsets, keys, spare, native_work)
        self.assertEqual(native_stage, py_stage)
        self.assertEqual(native_work, py_work)

    def _assert_shortest_equal(self, slots, weights, keys, limit=float("inf")):
        with planner_env("python"):
            py_work = PlanningWork()
            py_paths = _shortest(slots, weights, keys, limit, work=py_work)
        with planner_env("native"):
            native_work = PlanningWork()
            native_paths = _shortest(slots, weights, keys, limit, work=native_work)
        self.assertEqual(native_paths, py_paths)
        self.assertEqual(native_work, py_work)

    def test_directed_edge_cases(self):
        # Empty / identity
        self._assert_connect_equal(8, (0,), (1,), 0)
        self._assert_connect_equal(8, (), (1, 2), 0)
        self._assert_shortest_equal(8, {}, (1, 2))

        # Negative keys and INT64_MIN
        self._assert_connect_equal(16, (15, 7), (-(1 << 63), -1, 8), 2)
        self._assert_shortest_equal(16, {15: 2, 7: 3, -1: 1}, (-(1 << 63), -1, 8))

        # Tight limit and infeasible
        self._assert_connect_equal(16, (1, 5, 9), (1, 2, 4), 0)
        self._assert_connect_equal(16, (1, 5, 9), (1, 4), 0)
        self._assert_shortest_equal(16, {1: 3, 5: 2, 10: 1}, (1, 4), limit=7)
        self._assert_shortest_equal(16, {1: 3, 5: 2, 10: 1}, (1, 4), limit=6)
        self._assert_shortest_equal(16, {3: 1}, (2, 4))

        # Sparse large period (slots > 131072)
        slots = 1 << 20
        offsets = (13, 13 + (1 << 19), (1 << 20) - 7)
        keys = (13, 1 << 19, -7)
        self._assert_connect_equal(slots, offsets, keys, 3)
        self._assert_shortest_equal(slots, {13: 2, 13 + (1 << 19): 1, -7: 4}, keys)

    def test_random_differential(self):
        rng = random.Random(20260401)
        for _ in range(220):
            power = rng.choice((2, 3, 4, 5, 6, 7, 8, 18))
            slots = 1 << power
            if slots <= 256:
                offsets = tuple(sorted(rng.sample(range(slots), k=rng.randint(1, min(8, slots)))))
                keys = tuple(rng.sample(range(-slots // 2, slots // 2 + 1), k=rng.randint(1, min(6, slots))))
                spare = rng.randint(0, 6)
                weights = {o: rng.randint(1, 5) for o in offsets if o != 0}
                limit = rng.choice((float("inf"), rng.randint(1, 25)))
            else:
                keys = tuple(rng.choice((-1, 1)) * rng.randint(1, 64) for _ in range(rng.randint(2, 4)))
                offsets = tuple(sorted({sum(rng.choices(keys, k=rng.randint(1, 3))) % slots for _ in range(4)}))
                spare = rng.randint(0, 4)
                weights = {o: rng.randint(1, 4) for o in offsets if o != 0}
                limit = rng.choice((float("inf"), rng.randint(1, 20)))

            self._assert_connect_equal(slots, offsets, keys, spare)
            self._assert_shortest_equal(slots, weights, keys, limit)

    def test_end_to_end_planners(self):
        budget = 64 * 1024 * 1024
        stages = [[(0, 1), (0, 3), (1, 2)]]
        timing = PlanningTiming(fixed_ms=1.0, edge_ms=0.1, layout_ms=0.5, layout_edge_ms=0.05)
        profile = TimeProfile(
            environment="test",
            slots=8,
            ring_dimension=1 << 14,
            depth=2,
            scale_bits=50,
            threads=1,
            prefix=timing,
            joint=timing,
            setup_base_ms=10.0,
            key_ms=5.0,
            mask_ms=1.0,
            mask_edge_ms=0.1,
            query_base_ms=2.0,
            stages=(StageTiming(rotation_ms=1.0, mask_product_ms=0.2, addition_ms=0.05),),
        )

        with planner_env("python"):
            py_opt_work = PlanningWork()
            py_opt = optimize(16, (1, 3, 5, 7), memory_budget=budget, threads=1, work=py_opt_work)
            py_joint_work = PlanningWork()
            py_joint = optimize_joint(8, (2, 2), stages, memory_budget=budget, threads=1, work=py_joint_work)
            py_cost = optimize_cost(8, (2, 2), stages, profile=profile, queries=8, memory_budget=budget)

        with planner_env("native"):
            native_opt_work = PlanningWork()
            native_opt = optimize(16, (1, 3, 5, 7), memory_budget=budget, threads=1, work=native_opt_work)
            native_joint_work = PlanningWork()
            native_joint = optimize_joint(8, (2, 2), stages, memory_budget=budget, threads=1, work=native_joint_work)
            native_cost = optimize_cost(8, (2, 2), stages, profile=profile, queries=8, memory_budget=budget)

        self.assertEqual(native_opt, py_opt)
        self.assertEqual(native_opt_work, py_opt_work)
        self.assertEqual(native_joint, py_joint)
        self.assertEqual(native_joint_work, py_joint_work)
        self.assertEqual(native_cost.selected, py_cost.selected)
        self.assertEqual(native_cost.frontier, py_cost.frontier)

        # 2D 3x3 stencil and 3-stage level-weighted parity for hoist & precision.
        stride, slots = 16, 256
        edges_3x3 = [[(0, (r * stride + c) % slots) for r in (-1, 0, 1) for c in (-1, 0, 1)]]
        cap4 = estimate_ckks(plan(slots, range(1, 5)), depth=2, threads=1).rss_bytes
        ms_stages = [
            [(0, 5), (0, 11)],
            [(0, 1), (0, 2)],
            [(0, 1), (0, 2), (0, 3), (0, 4), (0, 5), (0, 6), (0, 8), (0, 10)],
        ]
        cap2 = estimate_ckks(plan(32, range(1, 3)), depth=5, threads=1).rss_bytes
        sched = schedule_levels(ChainModel(depth=5, scale_bits=50), default_circuit(3))

        with planner_env("python"):
            py_h3 = optimize_hoisted(slots, (stride, stride), edges_3x3, layouts=[range(slots)], memory_budget=cap4, queries=10, threads=1)
            py_hms = optimize_hoisted(32, (1, 32), ms_stages, layouts=[range(32)], depth=5, memory_budget=cap2, queries=20, threads=1, schedule=sched)
            py_p3 = optimize_precision(slots, (stride, stride), edges_3x3, layouts=[range(slots)], memory_budget=cap4, max_error=1e-6, scale_bits=50, queries=10, threads=1)
            py_pms = optimize_precision(32, (1, 32), ms_stages, layouts=[range(32)], memory_budget=cap2, max_error=1e-4, depth=5, scale_range=(45, 50), queries=20, threads=1)

        with planner_env("native"):
            na_h3 = optimize_hoisted(slots, (stride, stride), edges_3x3, layouts=[range(slots)], memory_budget=cap4, queries=10, threads=1)
            na_hms = optimize_hoisted(32, (1, 32), ms_stages, layouts=[range(32)], depth=5, memory_budget=cap2, queries=20, threads=1, schedule=sched)
            na_p3 = optimize_precision(slots, (stride, stride), edges_3x3, layouts=[range(slots)], memory_budget=cap4, max_error=1e-6, scale_bits=50, queries=10, threads=1)
            na_pms = optimize_precision(32, (1, 32), ms_stages, layouts=[range(32)], memory_budget=cap2, max_error=1e-4, depth=5, scale_range=(45, 50), queries=20, threads=1)

        self.assertEqual(na_h3, py_h3)
        self.assertEqual(na_hms, py_hms)
        self.assertEqual(na_p3.selected, py_p3.selected)
        self.assertEqual(na_p3.frontier, py_p3.frontier)
        self.assertEqual(na_pms.selected, py_pms.selected)
        self.assertEqual(na_pms.frontier, py_pms.frontier)


if __name__ == "__main__":
    unittest.main()
