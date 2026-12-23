"""Engine benchmark: `dagnam`'s Python loops, their plain-Python fixes and the compiled engine.

Run with the Python of an environment that has `dagnam` installed (and the built `dagnam_core`
wheel, once there is an engine to time):

    python bench/bench_engine.py --reference <path to a dag-lib checkout>

A case times `current` (the reference's own code), its fixes and `dagnam_core.engine` over the same
input, after checking that all of them agree. A command (L1, L2: `load_sources`; S1, S2:
`scan_export`) is timed whole. `--screen` gives, per candidate, the most a port could save in its
command; it can only drop a candidate, never admit one. The fixes, the inputs and the cases are in
`engine_prototypes.py`. `--scale` shrinks every input (smoke runs only).
"""

import argparse
import dataclasses
import gc
import importlib
import importlib.metadata
import itertools
import json
import os
import platform
import re
import resource
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any
from unittest import mock

CASES = ("D1", "D2", "D3", "D4 factorize", "D4 encode", "D5", "D6")
CASES += ("A1 S2", "A2 S1", "A2 S2", "A3 S1", "A3 S2", "A4 S2")
COMMANDS = ("L1", "L2", "S1", "S2")
NEVER_PORTED = ("D5", "A2", "A4")  # one C call over bulk data: a port would have to repeat it

proto: Any = None  # `engine_prototypes`, imported once --reference is on `sys.path`


def best_of(repeat: int, run: Callable[..., object], setup: Callable[[], tuple] = tuple) -> float:
    """Best wall time of `run(*setup())`; `setup`, the caches and the collector stay outside it."""
    best = float("inf")
    for _ in range(repeat):
        proto.clear_caches()
        args = setup()
        gc.collect()
        gc.freeze()  # what is already held (inputs, precomputed results) is not traversed again
        started = time.perf_counter()
        out = run(*args)
        best = min(best, time.perf_counter() - started)
        gc.unfreeze()
        del out, args
    return best


def time_case(key: str, case: Any, repeat: int) -> dict[str, Any]:
    """Check that every callable agrees with `current`, then time each."""
    callables = {"current": case.current, **case.fixes}
    if case.rust:
        callables["rust"] = case.rust
    proto.clear_caches()
    want = case.current(case.fresh(case.data))
    for name, call in callables.items():
        proto.clear_caches()
        if name != "current" and not case.same(want, call(case.fresh(case.data))):
            sys.exit(f"{key}: {name} disagrees with current")
    del want
    times = {
        name: best_of(repeat, call, lambda: (case.fresh(case.data),))
        for name, call in callables.items()
    }
    fixes = {name: times[name] for name in case.fixes}
    fix = min(fixes, key=fixes.__getitem__) if fixes else None
    return {
        "current": times["current"],
        "fixes": fixes,
        "fix_name": fix,
        "fix": fixes.get(fix),
        "rust": times.get("rust"),
        "python": min([times["current"], *fixes.values()]),
    }


def print_case(key: str, row: dict[str, Any]) -> None:
    fix = f"{row['fix']:.4f} {row['fix_name']}" if row["fix_name"] else "none"
    over = f"{row['current'] / row['fix']:.2f}x" if row["fix_name"] else "-"
    rust, ratio, saved = "missing", "-", "-"
    if row["rust"] is not None:
        rust, ratio = f"{row['rust']:.4f}", f"{row['python'] / row['rust']:.2f}x"
        saved = f"{row['python'] - row['rust']:.4f}"
    print(f"{key:<14}{row['current']:>10.4f}  {fix:<32}{over:>8}{rust:>10}{ratio:>8}{saved:>10}")
    for name, seconds in row["fixes"].items():
        if name != row["fix_name"]:
            print(f"{'':<26}{seconds:.4f} {name}")


class Replay:
    """The lookup a candidate is swapped for: its results, precomputed, handed out in call order."""

    def __init__(self, results: list[Any]) -> None:
        self.results = results
        self.reset()

    def reset(self) -> None:
        self.next = iter(self.results).__next__

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self.next()


def recorder(real: Callable[..., Any], log: list[tuple[Any, ...]]) -> Callable[..., Any]:
    def record(*args: Any, **kwargs: Any) -> Any:
        result = real(*args, **kwargs)
        log.append((args, kwargs, result))
        return result

    return record


@contextmanager
def patched(patches: list[tuple[Any, str, Any]]) -> Iterator[None]:
    with ExitStack() as stack:
        for owner, name, value in patches:
            stack.enter_context(mock.patch.object(owner, name, value))
        yield


def screen_entries(rows: dict[str, Any]) -> list[tuple[Any, ...]]:
    """`(candidate, command, fix to install, names to swap, called per row)`."""
    derive, sources, utils = proto.derive, proto.sources, proto._polars_utils

    def d1_fix() -> list[tuple[Any, str, Any]]:
        return [(utils, "tokenize_text", getattr(proto, rows["D1"]["fix_name"]))]  # the faster one

    def d2_fix() -> list[tuple[Any, str, Any]]:
        return [(sources, "_assign", proto.assign_joined)]

    def a1_fix() -> list[tuple[Any, str, Any]]:
        budget = derive.TOKEN_BUDGET["chat-messages"]

        def stand_in(row: dict[str, Any]) -> int:  # `> budget` of it is the fix's own answer
            return budget + 1 if proto.over_budget_bounded(row, budget) else 0

        return [(derive, "_row_tokens", stand_in)]

    redaction = [(derive, "redact_records"), (derive, "redact_built_row")]
    entries = [
        ("D1", "L1", d1_fix, [(utils, "tokenize_text")], False),
        ("D2", "L2", d2_fix, [(proto, "units_joined")], False),
        ("D4", "L1", list, [(utils, "encode_label_series")], False),
    ]
    for scan in ("S1", "S2"):
        entries.append(("A1", scan, a1_fix, [(proto.structure, "estimate")], True))
        entries.append(("A3", scan, list, redaction, True))
    return entries


def screen_one(
    bench: Any, command: str, install: list, swap: list, per_row: bool, args: argparse.Namespace
) -> dict[str, float]:
    """The command with the fix installed, with the candidate replayed, and the candidate alone."""
    run, outcome = bench.command(command)
    proto.clear_caches()
    want = outcome(run())
    logs: list[list[Any]] = [[] for _ in swap]
    with patched(install):
        real = [getattr(owner, name) for owner, name in swap]
        recording = zip(swap, real, logs, strict=True)
        with patched([(o, n, recorder(call, log)) for (o, n), call, log in recording]):
            proto.clear_caches()
            if outcome(run()) != want:
                sys.exit(f"{command}: the installed fix changes the result")
        seconds = best_of(args.command_repeat, run)
        replays = [Replay([result for _, _, result in log]) for log in logs]

        def reset() -> tuple[()]:
            for replay in replays:
                replay.reset()
            return ()

        with patched([(o, n, r) for (o, n), r in zip(swap, replays, strict=True)]):
            proto.clear_caches()
            reset()
            if outcome(run()) != want:
                sys.exit(f"{command}: the replayed results change the result")
            swapped = best_of(args.command_repeat, run, reset)

    def lookups() -> None:
        for replay, log in zip(replays, logs, strict=True):
            for call_args, kwargs, _ in log:
                replay(*call_args, **kwargs)

    looked = best_of(args.repeat, lookups, reset)
    calls = sum(map(len, logs))
    if per_row:  # no call at all: nothing to port here, whatever the two runs' noise says
        cost = seconds - swapped + looked if calls else 0.0
    elif calls:  # called once: the function alone, on the command's own input
        cost = best_of(
            args.repeat,
            lambda: [f(*a, **k) for f, log in zip(real, logs, strict=True) for a, k, _ in log],
        )
    else:
        sys.exit(f"{command}: the swapped function is never called")
    return {"command": seconds, "swapped": swapped, "lookups": looked, "cost": cost, "calls": calls}


def screen(
    bench: Any, rows: dict[str, Any], want: Callable[[str], bool], args: argparse.Namespace
) -> list[dict[str, Any]]:
    """Keep a candidate only if its fixed Python costs 1 s, or 10% of its command."""

    def case_row(key: str) -> dict[str, Any]:
        if key not in rows:
            rows[key] = time_case(key, bench.case(key), args.repeat)
            print_case(key, rows[key])
        return rows[key]

    out: list[dict[str, Any]] = []
    for name, command, install, swap, per_row in screen_entries(rows):
        if not (want(name) or want(command)):
            continue
        if name == "D1":
            case_row("D1")  # which prototype is faster decides what is installed
        found = screen_one(bench, command, install(), swap, per_row, args)
        if per_row:
            reference = found["cost"]
        else:
            keys = [key for key in CASES if key.split()[0] == name]
            reference = max(case_row(key)["fix"] or case_row(key)["current"] for key in keys)
        out.append({"candidate": name, "where": command, "reference": reference, **found})
    for name in ("D3", "D6"):  # no command in reach: the 1 second half alone
        if want(name):
            row = case_row(name)
            reference = row["fix"] or row["current"]
            out.append({"candidate": name, "where": "no command", "reference": reference})

    print("\nscreen (it can only drop a candidate)")
    kept: dict[str, bool] = defaultdict(bool)
    for row in out:
        second = row["reference"] >= 1.0
        tenth = "command" in row and row["cost"] >= 0.1 * row["command"]
        kept[row["candidate"]] |= second or tenth
        print(f"{row['candidate']} {row['where']}: on reference input {row['reference']:.4f} s")
        if "command" in row:
            print(
                f"    command {row['command']:.4f}, swapped {row['swapped']:.4f},"
                f" lookups {row['lookups']:.4f}, calls {row['calls']},"
                f" cost in command {row['cost']:.4f} ({row['cost'] / row['command']:.1%})"
            )
        print(f"    1 s: {'yes' if second else 'no'}, 10%: {'yes' if tenth else 'no'}")
    for name, keep in kept.items():
        print(f"{name}: {'not dropped by the screen' if keep else 'dropped by the screen'}")
    for name in filter(want, NEVER_PORTED):
        print(f"{name}: never port")
    return out


def stages(bench: Any, command: str) -> dict[str, float]:
    """One scan with the scan's own functions timed; a stage's time leaves out the stages in it."""
    derive, scan = proto.derive, proto.scan
    readers = importlib.import_module("dagnam.audit.readers").READERS
    totals: dict[str, float] = defaultdict(float)
    inside: list[float] = []

    def timed(label: str, call: Callable[..., Any]) -> Callable[..., Any]:
        def run(*args: Any, **kwargs: Any) -> Any:
            inside.append(0.0)
            started = time.perf_counter()
            try:
                return call(*args, **kwargs)
            finally:
                spent = time.perf_counter() - started
                totals[label] += spent - inside.pop()
                if inside:
                    inside[-1] += spent

        return run

    reads = itertools.count(1)
    read_traces, factory = scan.read_traces, readers["jsonl"]

    def read(*args: Any, **kwargs: Any) -> Any:
        records, stats = read_traces(*args, **kwargs)
        return iter(timed(f"read {next(reads)}", records.__next__), None), stats

    def reader(column_map: Any) -> Any:
        real = factory(column_map)
        return dataclasses.replace(real, to_record=timed("record", real.to_record))

    estimate = "_over_budget" if hasattr(derive, "_over_budget") else "_row_tokens"
    wrapped = [
        (scan, "read_traces", read),
        (scan, "discover_workloads", timed("discover", scan.discover_workloads)),
        (scan, "derive_workloads", timed("derive", scan.derive_workloads)),
        (derive, "redact_records", timed("first redaction pass", derive.redact_records)),
        (derive, "redact_built_row", timed("second redaction pass", derive.redact_built_row)),
        (derive, estimate, timed("estimate", getattr(derive, estimate))),
        (derive, "canonical_row_hash", timed("hash", derive.canonical_row_hash)),
    ]
    run, _ = bench.command(command)
    with patched(wrapped), mock.patch.dict(readers, {"jsonl": reader}):
        proto.clear_caches()
        started = time.perf_counter()
        run()
        whole = time.perf_counter() - started
    totals["rest"] = whole - sum(totals.values())
    print(f"\nstages of {command}: {whole:.4f} s with the timers in")
    for label, spent in totals.items():
        print(f"    {label:<24}{spent:>10.4f}{spent / whole:>8.1%}")
    return dict(totals)


def peak_bytes() -> int:
    if sys.platform == "darwin":
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes there
    # Linux: ru_maxrss carries the parent's peak across exec; VmHWM is this program's, in KiB.
    status = Path("/proc/self/status").read_text(encoding="ascii")
    return int(re.search(r"VmHWM:\s+(\d+)", status)[1]) * 1024


def memory_child(bench: Any, key: str, name: str) -> int:
    case = bench.case(key)
    call = {"current": case.current, "rust": case.rust, **case.fixes}[name]
    proto.clear_caches()  # building the input may have filled them
    gc.collect()
    before = peak_bytes()
    call(case.data)
    print(json.dumps([before / 1e6, peak_bytes() / 1e6]))
    return 0


def memory(bench: Any, key: str, args: argparse.Namespace) -> dict[str, Any]:
    """Each callable of a case in a fresh process of its own, and that process's peak."""
    case = bench.case(key)  # also writes the files the children read
    found: dict[str, Any] = {}
    for name in ["current", *case.fixes, "rust"]:
        if name == "rust" and not case.rust:
            print(f"{key:<14}{name:<24}missing")
            continue
        command = [sys.executable, __file__, "--reference", args.reference]
        command += ["--scale", str(args.scale), "--workdir", str(bench.work)]
        command += ["--child", f"{key}:{name}"]
        done = subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True)
        before, peak = json.loads(done.stdout.splitlines()[-1])
        found[name] = {"peak_mb": peak, "input_peak_mb": before}
        note = "  (hidden under the input's own peak)" if peak <= before else ""
        print(f"{key:<14}{name:<24}{peak:>9.1f} MB, input alone {before:.1f} MB{note}")
    return found


def checkout_sha(path: Path) -> str:
    if not (path / ".git").exists():
        return "not a git checkout (a plain export): take the sha from where it was made"
    git = ["git", "-C", str(path)]
    sha = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    dirty = subprocess.run(
        [*git, "status", "--porcelain", "--", "dagnam"], capture_output=True, text=True, check=True
    )
    return sha.stdout.strip() + (" with uncommitted changes" if dirty.stdout else "")


def load_average() -> str:
    return " ".join(f"{x:.2f}" for x in os.getloadavg())


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reference", required=True, help="path to a dag-lib checkout")
    parser.add_argument("--scale", type=float, default=1.0, help="size factor (smoke runs only)")
    parser.add_argument("--repeat", type=int, default=5, help="runs per callable; the best counts")
    parser.add_argument("--command-repeat", type=int, default=2, help="runs per whole command")
    parser.add_argument("--only", help="ids, such as D1,S2: cases, commands and their screens")
    parser.add_argument("--screen", action="store_true", help="what a port could save at most")
    parser.add_argument("--stages", action="store_true", help="where a scan's time goes")
    parser.add_argument("--memory", action="store_true", help="peak memory, a process per callable")
    parser.add_argument("--json", type=Path, help="write the results here")
    parser.add_argument("--baseline", type=Path, help="--json of an earlier run, to compare with")
    parser.add_argument("--child", help=argparse.SUPPRESS)
    parser.add_argument("--workdir", type=Path, help=argparse.SUPPRESS)
    return parser.parse_args()


def run(work: Path, args: argparse.Namespace, reference: Path) -> int:
    bench = proto.Bench(work, args.scale)
    if not Path(proto.scan.__file__).resolve().is_relative_to(reference):
        sys.exit(f"dagnam was imported from {proto.scan.__file__}, not from --reference")
    if args.child:
        return memory_child(bench, *args.child.split(":"))
    proto.structure.estimate("load the token tables before anything is timed")

    only = set(args.only.split(",")) if args.only else None
    if only and (unknown := only - {key.split()[0] for key in (*CASES, *COMMANDS)}):
        sys.exit(f"--only: unknown id(s) {sorted(unknown)}")

    def want(key: str) -> bool:
        return only is None or key.split()[0] in only

    result: dict[str, Any] = {
        "reference": checkout_sha(reference),
        "python": platform.python_version(),
        "contracts": importlib.metadata.version("dagnam-contracts"),
        "engine": getattr(proto.engine, "ENGINE_API", None),
        "scale": args.scale,
        "load": [load_average()],
        "cases": {},
        "commands": {},
    }
    print(f"load average at start: {result['load'][0]}")
    print(f"reference: {reference} at {result['reference']}")
    print(f"python {result['python']}, dagnam-contracts {result['contracts']}")
    print(f"dagnam_core.engine: {'missing' if proto.engine is None else proto.engine.__file__}")

    print(f"\nbest of {args.repeat}, scale {args.scale}, seconds")
    print(
        f"{'case':<14}{'current':>10}  {'best python fix':<32}{'cur/fix':>8}"
        f"{'rust':>10}{'py/rust':>8}{'saved':>10}"
    )
    for key in filter(want, CASES):
        result["cases"][key] = time_case(key, bench.case(key), args.repeat)
        print_case(key, result["cases"][key])

    for name in filter(want, COMMANDS):
        call, outcome = bench.command(name)
        proto.clear_caches()
        outcome(call())  # a scan that derives nothing stops the benchmark here
        result["commands"][name] = best_of(args.command_repeat, call)
        print(f"command {name}: {result['commands'][name]:.4f} s (best of {args.command_repeat})")

    if args.screen:
        result["screen"] = screen(bench, result["cases"], want, args)
    if args.stages:
        result["stages"] = {n: stages(bench, n) for n in ("S1", "S2") if want(n)}
    if args.memory:
        print("\npeak resident memory of a fresh process")
        result["memory"] = {key: memory(bench, key, args) for key in filter(want, CASES)}

    if args.baseline:
        base = json.loads(args.baseline.read_text(encoding="utf-8"))
        if base["scale"] != args.scale:
            sys.exit(f"--baseline was run at scale {base['scale']}, this run at {args.scale}")
        print(f"\nbaseline current / this current (baseline reference: {base['reference']})")
        for key, row in result["cases"].items():
            if key in base["cases"]:
                print(f"    {key:<14}{base['cases'][key]['current'] / row['current']:.2f}x")
        for key, seconds in result["commands"].items():
            if key in base["commands"]:
                print(f"    {key:<14}{base['commands'][key] / seconds:.2f}x")

    result["load"].append(load_average())
    print(f"load average at end: {result['load'][1]}")
    if args.json:
        args.json.write_text(json.dumps(result, indent=1), encoding="utf-8")
    return 0


def main() -> int:
    global proto
    args = parse_args()
    reference = Path(args.reference).resolve()
    sys.path.insert(0, str(reference))
    proto = importlib.import_module("engine_prototypes")
    if args.workdir:
        return run(args.workdir, args, reference)
    with tempfile.TemporaryDirectory() as work:
        return run(Path(work), args, reference)


if __name__ == "__main__":
    sys.exit(main())
