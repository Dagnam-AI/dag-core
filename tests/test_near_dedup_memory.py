"""What `near_duplicates` costs in memory through Python, in a process of its own for each case.

The peak resident set of the process is the figure a caller pays: it holds the Rust work and the
Python result together. A process is started per case because a peak cannot be reset.
"""

import dataclasses
import subprocess
import sys
from typing import Any

import pytest
from dagnam_core import hygiene

_PROBE = """
import sys
from dagnam_core import hygiene

if sys.platform == "win32":
    # The peak working set (`PeakWorkingSetSize`), the Windows counterpart of the peak resident set.
    import ctypes
    from ctypes import wintypes

    class Counters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.K32GetProcessMemoryInfo.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD
    ]
    kernel32.K32GetProcessMemoryInfo.restype = wintypes.BOOL

    def peak():
        counters = Counters()
        counters.cb = ctypes.sizeof(Counters)
        if not kernel32.K32GetProcessMemoryInfo(
            kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb
        ):
            raise ctypes.WinError()
        return counters.PeakWorkingSetSize
elif sys.platform == "linux":
    # Not `ru_maxrss`: Linux keeps it across exec, so a child would start at the peak of the
    # test process that spawned it, and growth under that peak would read as nothing.
    def peak():
        with open("/proc/self/status") as status:
            return next(int(line.split()[1]) * 1024 for line in status if line.startswith("VmHWM:"))
else:
    import resource

    def peak():
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes on macOS

{setup}
before = peak()
{call}
print(before, peak())
"""


def _peaks(setup: str, call: str) -> tuple[int, int]:
    code = _PROBE.format(setup=setup, call=call)
    # Both numbers come from the child itself, so the bound on their difference does not depend
    # on how large the interpreter's own working set is on the platform.
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout
    before, after = out.split()
    return int(before), int(after)


def test_a_refused_count_costs_no_copy_of_the_list() -> None:
    # 10 million items is 80 MB of pointers; collecting them before the count is read would
    # raise the peak by that much. Items that are not `str` show the count is read first.
    before, after = _peaks(
        "texts = [None] * 10_000_000",
        "try:\n    hygiene.near_duplicates(texts, 0.9)\n"
        "except hygiene.NearDedupLimitError:\n    pass",
    )
    assert after - before < 16 * 1024 * 1024


def test_a_count_past_the_most_is_refused_before_the_items_are_read() -> None:
    not_texts: list[Any] = [1] * (hygiene.MAX_TEXTS + 1)
    with pytest.raises(hygiene.NearDedupLimitError, match="MAX_TEXTS"):
        hygiene.near_duplicates(not_texts, 0.9)


def test_the_pairs_of_identical_texts_share_their_numbers() -> None:
    # More texts than CPython has cached ints (up to 256), which would look shared anyway.
    duplicates, pairs = hygiene.near_duplicates(["a b c d"] * 400, 0.9)
    assert len(pairs) == 79_800
    firsts = {id(pair[0]) for pair in pairs}
    assert len(firsts) == 399  # one int per text index, however many pairs it is in
    assert len({id(pair[2]) for pair in pairs}) == 1
    assert {id(pair[1]) for pair in pairs} <= {id(pair[0]) for pair in pairs} | {
        id(i) for i in duplicates
    }
    assert duplicates == list(range(1, 400))


def test_three_thousand_identical_texts_stay_near_the_size_of_their_result() -> None:
    # 4,498,500 pairs. Each is one tuple of three shared objects and its slot in the list, and the
    # size of that tuple is the running interpreter's (`sys.getsizeof` counts its GC header and
    # object header, so the free-threaded build's is larger). Measured growth per pair against
    # that budget (`sys.getsizeof((0, 0, 0.0)) + 8`, in bytes), macOS arm64: CPython 3.12 and 3.13
    # 74.8 against 72 (x1.04), 3.14 90.6 against 80 (x1.13), 3.14t 98.6 against 80 (x1.23): the
    # allocator rounds each tuple up to its size class. The factor leaves 15% or more above the
    # honest value on all of them with the fixed allowance, and the 2.5 times a pair that the
    # binding cost before the objects were shared would still fail by far.
    pairs = 4_498_500
    per_pair = sys.getsizeof((0, 0, 0.0)) + 8
    before, after = _peaks(
        "texts = ['a b c d'] * 3000",
        "hygiene.near_duplicates(texts, 0.9)",
    )
    assert after - before < per_pair * 1.35 * pairs + 32 * 1024 * 1024


@dataclasses.dataclass(frozen=True, slots=True)
class _Pair:
    """The shape of the object a caller makes of a pair: three slots."""

    kept: int
    duplicate: int
    similarity: float


_PAIR_IN_THE_PROBE = """
import dataclasses

@dataclasses.dataclass(frozen=True, slots=True)
class Pair:
    kept: int
    duplicate: int
    similarity: float

texts = ['a b c d'] * 3000
"""


def test_pairs_built_by_the_caller_cost_no_tuple_beside_them() -> None:
    # The same 4,498,500 pairs, each handed to `pair`. A pair is then the caller's object and its
    # slot in the list; a 3-tuple kept beside it (72 bytes or more) would exceed this budget.
    # The factor is wider than the tuples' above: free-threaded 3.14 on an x86_64 macOS runner grew
    # 97 bytes a pair against getsizeof + 8 = 64 (x1.52). A kept tuple would make it about 170.
    pairs = 4_498_500
    per_pair = sys.getsizeof(_Pair(0, 0, 0.0)) + 8
    before, after = _peaks(_PAIR_IN_THE_PROBE, "hygiene.near_duplicates(texts, 0.9, pair=Pair)")
    assert after - before < per_pair * 1.7 * pairs + 32 * 1024 * 1024
