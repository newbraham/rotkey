"""Optional ctypes loader for the native C++17 planner kernels."""

import ctypes
import ctypes.util
import math
import os
from pathlib import Path


UNAVAILABLE = object()

_ABI_VERSION = 1
_STATUS_OK = 0
_STATUS_NOT_FOUND = 1
_STATUS_INVALID_ARG = 2
_STATUS_OUT_OF_MEMORY = 3
_STATUS_OVERFLOW = 4

_UINT64_MAX = (1 << 64) - 1
_INT64_MIN = -(1 << 63)
_INT64_MAX = (1 << 63) - 1

_CONNECT_MAX_EDGES = 250_000
_SHORTEST_MAX_EDGES = 1_000_000
_SHORTEST_MAX_STEPS = 1_000_000

_LIB_NAMES = (
    "librotkey_planner.so",
    "librotkey_planner.dylib",
    "rotkey_planner.dll",
    "librotkey_planner.dll",
)

_CACHE: dict[tuple[str, str | None], ctypes.CDLL | None] = {}


class _ConnectStep(ctypes.Structure):
    _fields_ = [
        ("child", ctypes.c_uint64),
        ("parent", ctypes.c_uint64),
        ("key", ctypes.c_int64),
    ]


class _ConnectResult(ctypes.Structure):
    _fields_ = [
        ("status", ctypes.c_int),
        ("tree_edges", ctypes.c_uint64),
        ("tree_visits", ctypes.c_uint64),
        ("step_count", ctypes.c_size_t),
        ("steps", ctypes.POINTER(_ConnectStep)),
    ]


class _ShortestResult(ctypes.Structure):
    _fields_ = [
        ("status", ctypes.c_int),
        ("bfs_edges", ctypes.c_uint64),
        ("target_count", ctypes.c_size_t),
        ("path_offsets", ctypes.POINTER(ctypes.c_size_t)),
        ("total_steps", ctypes.c_size_t),
        ("path_steps", ctypes.POINTER(ctypes.c_int64)),
    ]


def _configure_library(lib: ctypes.CDLL) -> ctypes.CDLL:
    lib.rotkey_planner_abi_version.argtypes = []
    lib.rotkey_planner_abi_version.restype = ctypes.c_uint32

    lib.rotkey_planner_connect.argtypes = [
        ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_int64),
        ctypes.c_size_t,
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.POINTER(_ConnectResult),
    ]
    lib.rotkey_planner_connect.restype = ctypes.c_int

    lib.rotkey_planner_connect_free.argtypes = [ctypes.POINTER(_ConnectResult)]
    lib.rotkey_planner_connect_free.restype = None

    lib.rotkey_planner_shortest.argtypes = [
        ctypes.c_uint64,
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.POINTER(ctypes.c_uint64),
        ctypes.c_size_t,
        ctypes.POINTER(ctypes.c_int64),
        ctypes.c_size_t,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.c_uint64,
        ctypes.POINTER(_ShortestResult),
    ]
    lib.rotkey_planner_shortest.restype = ctypes.c_int

    lib.rotkey_planner_shortest_free.argtypes = [ctypes.POINTER(_ShortestResult)]
    lib.rotkey_planner_shortest_free.restype = None
    return lib


def _candidate_paths(lib_path: str | None) -> list[str]:
    if lib_path:
        return [lib_path]
    package_dir = Path(__file__).resolve().parent
    candidates = [str(package_dir / name) for name in _LIB_NAMES]
    found = ctypes.util.find_library("rotkey_planner")
    if found:
        candidates.append(found)
    return candidates


def _load_library() -> ctypes.CDLL | None:
    mode = os.environ.get("ROTKEY_PLANNER", "auto").strip().lower()
    if mode not in ("auto", "python", "native"):
        raise ValueError(f"unsupported ROTKEY_PLANNER mode: {mode!r}")
    if mode == "python":
        return None

    lib_path = os.environ.get("ROTKEY_PLANNER_LIB") or None
    cache_key = (mode, lib_path)
    if cache_key in _CACHE:
        return _CACHE[cache_key]

    last_error: Exception | None = None
    for candidate in _candidate_paths(lib_path):
        try:
            lib = _configure_library(ctypes.CDLL(candidate))
            version = int(lib.rotkey_planner_abi_version())
        except OSError as exc:
            last_error = exc
            continue
        except AttributeError as exc:
            last_error = exc
            continue
        if version != _ABI_VERSION:
            last_error = RuntimeError(
                f"rotkey_planner ABI mismatch: expected {_ABI_VERSION}, got {version}"
            )
            continue
        _CACHE[cache_key] = lib
        return lib

    if mode == "native":
        detail = f": {last_error}" if last_error is not None else ""
        raise RuntimeError(f"native planner library unavailable{detail}")
    _CACHE[cache_key] = None
    return None


def _is_int(value: object) -> bool:
    return type(value) is int


def _valid_slots(slots: object) -> bool:
    return _is_int(slots) and 2 <= slots <= _UINT64_MAX and (slots & (slots - 1)) == 0


def connect_native(slots, offsets, keys, spare, work):
    lib = _load_library()
    if lib is None:
        return UNAVAILABLE
    if not _valid_slots(slots) or not (_is_int(spare) and 0 <= spare <= _UINT64_MAX):
        return UNAVAILABLE

    offsets_seq = tuple(offsets)
    keys_seq = tuple(keys)
    if any(not (_is_int(o) and 0 <= o < slots) for o in offsets_seq):
        return UNAVAILABLE
    if any(not (_is_int(k) and _INT64_MIN <= k <= _INT64_MAX) for k in keys_seq):
        return UNAVAILABLE

    offset_count = len(offsets_seq)
    key_count = len(keys_seq)
    c_offsets = (
        (ctypes.c_uint64 * offset_count)(*offsets_seq) if offset_count else None
    )
    c_keys = (ctypes.c_int64 * key_count)(*keys_seq) if key_count else None
    result = _ConnectResult()

    try:
        rc = lib.rotkey_planner_connect(
            slots,
            c_offsets,
            offset_count,
            c_keys,
            key_count,
            spare,
            _CONNECT_MAX_EDGES,
            ctypes.byref(result),
        )
        if rc in (_STATUS_INVALID_ARG, _STATUS_OUT_OF_MEMORY, _STATUS_OVERFLOW):
            return UNAVAILABLE
        if work is not None:
            work.tree_edges += int(result.tree_edges)
            work.tree_visits += int(result.tree_visits)
        if rc == _STATUS_NOT_FOUND:
            return None
        if rc != _STATUS_OK:
            return UNAVAILABLE
        return tuple(
            (int(result.steps[i].child), int(result.steps[i].parent), int(result.steps[i].key))
            for i in range(result.step_count)
        )
    finally:
        lib.rotkey_planner_connect_free(ctypes.byref(result))


def shortest_native(slots, weights, keys, limit, work):
    lib = _load_library()
    if lib is None:
        return UNAVAILABLE
    if not _valid_slots(slots):
        return UNAVAILABLE

    if limit == math.inf:
        has_limit = 0
        limit_u64 = 0
    elif _is_int(limit) and 0 <= limit <= _UINT64_MAX:
        has_limit = 1
        limit_u64 = limit
    else:
        return UNAVAILABLE

    shifts = list(weights.keys())
    raw_weights = list(weights.values())
    if any(not _is_int(s) for s in shifts):
        return UNAVAILABLE
    if any(not (_is_int(w) and 0 <= w <= _UINT64_MAX) for w in raw_weights):
        return UNAVAILABLE

    targets = [s % slots for s in shifts]
    if len(set(targets)) != len(targets):
        return UNAVAILABLE

    keys_seq = tuple(keys)
    if any(not (_is_int(k) and _INT64_MIN <= k <= _INT64_MAX) for k in keys_seq):
        return UNAVAILABLE

    target_count = len(targets)
    key_count = len(keys_seq)
    c_targets = (ctypes.c_uint64 * target_count)(*targets) if target_count else None
    c_weights = (ctypes.c_uint64 * target_count)(*raw_weights) if target_count else None
    c_keys = (ctypes.c_int64 * key_count)(*keys_seq) if key_count else None
    result = _ShortestResult()

    try:
        rc = lib.rotkey_planner_shortest(
            slots,
            c_targets,
            c_weights,
            target_count,
            c_keys,
            key_count,
            has_limit,
            limit_u64,
            _SHORTEST_MAX_EDGES,
            _SHORTEST_MAX_STEPS,
            ctypes.byref(result),
        )
        if rc in (_STATUS_INVALID_ARG, _STATUS_OUT_OF_MEMORY, _STATUS_OVERFLOW):
            return UNAVAILABLE
        if work is not None:
            work.bfs_edges += int(result.bfs_edges)
        if rc == _STATUS_NOT_FOUND:
            return None
        if rc != _STATUS_OK:
            return UNAVAILABLE
        paths = {}
        for i, shift in enumerate(shifts):
            start = int(result.path_offsets[i])
            end = int(result.path_offsets[i + 1])
            paths[shift] = tuple(int(result.path_steps[j]) for j in range(start, end))
        return paths
    finally:
        lib.rotkey_planner_shortest_free(ctypes.byref(result))
