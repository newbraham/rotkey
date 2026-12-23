from collections import Counter
from types import SimpleNamespace
from weakref import WeakSet

from examples.measure_queries import evaluate
from rotkey import estimate_ckks, plan
from rotkey.memory import estimate_memory


def budget(slots, keys, *, depth=2):
    return estimate_ckks(plan(slots, range(keys + 1)), depth=depth, threads=1).rss_bytes


def counts_vector(joint):
    return (
        len(joint.keys),
        *(value for stage in joint.stages for value in (len(stage.steps), len(stage.offsets))),
    )


def dominates(left, right):
    return all(a <= b for a, b in zip(left, right, strict=True))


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


def verify_memory_matches_trace(selected):
    trace = Trace()
    pair = SimpleNamespace(publicKey=None, secretKey=None)
    tables = [dict.fromkeys(stage.offsets) for stage in selected.stages]
    evaluate(trace, pair, selected.stages, tables, SimpleNamespace(tolist=list))
    if trace.live:
        raise AssertionError(f"{len(trace.live)} ciphertexts still live after evaluation")

    def size(counts):
        limbs = sum((selected.estimate.depth + 2 - level) * n for level, n in counts.items())
        return 16 * selected.estimate.ring_dimension * limbs

    def check_peak(estimate, calls):
        peak = max(calls, key=size)
        expected = size(peak), max(c.total() for c in calls), tuple(sorted(peak.items()))
        actual = estimate.peak_bytes, estimate.peak_live, estimate.peak_by_level
        if actual != expected:
            raise AssertionError(f"Estimated peak {actual} differs from trace {expected}")

    usage = estimate_memory(selected)
    for stage, calls in zip(usage.stages, trace.stages, strict=True):
        check_peak(stage, calls)
    check_peak(usage, [call for calls in trace.stages for call in calls])
    return usage
