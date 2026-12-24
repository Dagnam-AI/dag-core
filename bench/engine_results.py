"""What `bench_engine.py` reports: the case rows, what a run was made of, and `--baseline`.

Imports nothing of `dagnam`, so it loads before `--reference` is on `sys.path`.
"""

import hashlib
import json
import os
import re
import resource
import subprocess
import sys
from pathlib import Path
from typing import Any

# What two runs must share for their ratio to mean the change in the source and nothing else.
SAME_IN_BOTH = ("scale", "repeat", "command_repeat", "python", "contracts", "backend")


def print_case(key: str, row: dict[str, Any]) -> None:
    fix = f"{row['fix']:.4f} {row['fix_name']}" if row["fix_name"] else "none"
    over = f"{row['current'] / row['fix']:.3f}x" if row["fix_name"] else "-"
    rust, ratio, saved = "missing", "-", "-"
    if row["rust"] is not None:
        rust, ratio = f"{row['rust']:.4f}", f"{row['python'] / row['rust']:.3f}x"
        saved = f"{row['python'] - row['rust']:.4f}"
    print(f"{key:<14}{row['current']:>10.4f}  {fix:<32}{over:>8}{rust:>10}{ratio:>8}{saved:>10}")
    for name, seconds in row["fixes"].items():
        if name != row["fix_name"]:
            print(f"{'':<26}{seconds:.4f} {name}")


def source_hash(reference: Path) -> str:
    """One digest of the `dagnam` source that was timed, which also names a plain export."""
    digest = hashlib.sha256()
    for path in sorted((reference / "dagnam").rglob("*.py"), key=Path.as_posix):
        digest.update(path.relative_to(reference).as_posix().encode() + b"\0")
        digest.update(path.read_bytes() + b"\0")
    return digest.hexdigest()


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


def peak_bytes() -> int:
    if sys.platform == "darwin":
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes there
    # Linux: ru_maxrss carries the parent's peak across exec; VmHWM is this program's, in KiB.
    status = Path("/proc/self/status").read_text(encoding="ascii")
    return int(re.search(r"VmHWM:\s+(\d+)", status)[1]) * 1024


def load_baseline(path: Path, now: dict[str, Any]) -> dict[str, Any]:
    """The earlier run, or an exit before anything is timed if it cannot be compared with."""
    base = json.loads(path.read_text(encoding="utf-8"))
    if base.get("source") == now["source"]:
        sys.exit("--baseline timed the same dagnam source as this run: every ratio would be 1.0")
    if differ := [key for key in SAME_IN_BOTH if base.get(key) != now[key]]:
        sys.exit(f"--baseline differs from this run in: {', '.join(differ)}")
    return base


def print_baseline(base: dict[str, Any], now: dict[str, Any], missing: dict[str, str]) -> None:
    """The earlier run's `current` over this run's. `missing`: case id to the fix's absent name."""
    print(f"\nbaseline current / this current (baseline source {base['source'][:12]})")
    ratios: dict[str, float] = {}
    for group in ("cases", "commands"):
        for key, value in now[group].items():
            if key not in base[group]:
                continue
            if name := missing.get(key.split()[0]):
                print(f"    {key:<14}no fix found (`{name}` missing)")
                continue
            old = base[group][key]
            ratios[key] = old["current"] / value["current"] if group == "cases" else old / value
            print(f"    {key:<14}{ratios[key]:.3f}x")
    if {"A1 short", "A1 S2"} <= ratios.keys():
        short, full = ratios["A1 short"], ratios["A1 S2"]
        holds = "yes" if short >= 1.3 and full >= 0.95 else "no"
        if now["scale"] != 1.0:
            holds = "not judged on a scaled run"
        print(
            f"    A1 as committed: {short:.3f}x on short, {full:.3f}x on S2; kept at 1.3x or more"
            f" on short and 0.95x or more on S2: {holds}"
        )
