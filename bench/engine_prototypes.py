"""What `bench_engine.py` times: the plain-Python fixes under test, the inputs and the cases.

A candidate is measured against the faster of the reference's code and its fix here, never against
the old code alone. Inputs come from fixed seeds and the text in this file. Importing this module
imports `dagnam` from whatever `sys.path` gives first, so `bench_engine.py` imports it only after
putting `--reference` there.
"""

import dataclasses
import hashlib
import json
import operator
import os
import random
import sys
import zlib
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import polars as pl
from dagnam.audit import derive, normalize, redact, scan, structure
from dagnam.audit.readers import read_traces
from dagnam.audit.readers.text_rows import parse_line
from dagnam.audit.thresholds import MAX_SEQ_LENGTH
from dagnam.data import _polars_utils, assign, cache, sources
from dagnam.data.dataset import DagnamDataset
from dagnam.data.loaders.text_lm import build_lm_sequences
from dagnam_contracts import hygiene

try:
    from dagnam_core import engine
except ImportError:
    engine = None

# Contract 0.7 falls back to Python without a word, so a run records which one it timed.
BACKEND = getattr(hygiene, "backend", lambda: "python")()
MEMO_CAP = 65_536  # a hostile vocabulary cannot grow the memo past this
L1_ID = "11111111-1111-4111-8111-111111111111"
L2_ID = "9f0c2b6e-3d57-4a1a-8f2e-6b1d4c7a9e05"
LENGTH, VOCAB, WORDS_PER_TEXT, DISTINCT_WORDS = 200, 20_000, 230, 600_000
CLASS_NAMES = [f"c{i}" for i in range(100)]
LABELS = ["billing", "refund", "shipping", "account", "other"]
PROSE = (
    "The assistant answers questions about the account politely, keeps replies short, and "
    "asks a clarifying question when the request is ambiguous. It never guesses a figure. "
)


# --- the fixes under test


def tokenize_rowwise(texts: Sequence[object], maxlen: int, num_words: int) -> np.ndarray:
    """`tokenize_text` with a row's ids built as a list and written in one slice assignment."""
    vocab = max(2, num_words)
    result = np.zeros((len(texts), maxlen), dtype=np.int32)
    crc32 = zlib.crc32
    for row, text in enumerate(texts):
        ids = [crc32(t.encode("utf-8")) % (vocab - 1) + 1 for t in str(text).split()[:maxlen]]
        result[row, : len(ids)] = ids
    return result


def tokenize_memo(texts: Sequence[object], maxlen: int, num_words: int) -> np.ndarray:
    """`tokenize_rowwise` with the ids of the first `MEMO_CAP` distinct tokens remembered."""
    vocab = max(2, num_words)
    result = np.zeros((len(texts), maxlen), dtype=np.int32)
    crc32 = zlib.crc32
    memo: dict[str, int] = {}
    for row, text in enumerate(texts):
        ids: list[int] = []
        for token in str(text).split()[:maxlen]:
            number = memo.get(token)
            if number is None:
                number = crc32(token.encode("utf-8")) % (vocab - 1) + 1
                if len(memo) < MEMO_CAP:
                    memo[token] = number
            ids.append(number)
        result[row, : len(ids)] = ids
    return result


def units_joined(seed: int, dataset_id: str, identities: Sequence[str]) -> np.ndarray:
    """`assign.unit` for every identity: one pass over the digests, then one numpy read."""
    prefix = f"{seed}\x1f{dataset_id}\x1f"
    raw = bytearray()
    for identity in identities:
        raw += hashlib.sha256(f"{prefix}{identity}".encode()).digest()
    return np.frombuffer(raw, dtype=">u8")[::4] / 2.0**64


def assign_joined(source: Any, dataset: Any, identities: Sequence[str], declared: Any) -> Any:
    """`sources._assign` over `units_joined`, for a dataset with no splits of its own.

    ponytail: the random-shares path only, which is all command L2 reaches; a command over
    declared or rule splits would also need `sources._assign`'s other paths and `_rule_rows`.
    """
    split = source.split
    assert not declared and split.shares is not None
    assigned: dict[str, list[int]] = {name: [] for name in source.parts}
    for row, u in enumerate(units_joined(split.seed, source.dataset_id, identities).tolist()):
        where = assign.part(u, split.shares)
        if where in assigned:
            assigned[where].append(row)
    return assigned


def pad_numpy(sequences: Sequence[Sequence[int]], maxlen: int, num_words: int) -> np.ndarray:
    """`_pad_sequences` with each row cut, masked and assigned by numpy."""
    result = np.zeros((len(sequences), maxlen), dtype=np.int32)
    for row, sequence in enumerate(sequences):
        ids = np.asarray(sequence[:maxlen])
        # An id at or past num_words is 0, one too large for 64 bits included, as today.
        result[row, : ids.size] = np.where(ids < num_words, ids, 0)
    return result


def checksum_file_digest(path: Path) -> str:
    """`compute_file_checksum` through `hashlib.file_digest`."""
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def over_budget_bounded(row: dict[str, Any], budget: int) -> bool:
    """`_row_tokens(row) > budget`, without estimating a row whose byte bound already fits.

    The estimate is never above the UTF-8 bytes of the NFC form of a text, and NFC grows UTF-8 by
    at most 3 times. The system message is estimated (the estimate is cached, and every row of a
    workload repeats it); any other message is bounded by its bytes.
    """
    messages: list[dict[str, str]] = row["messages"]
    default = 0 if messages[0]["role"] == "system" else derive._DEFAULT_SYSTEM_TOKENS
    most = default
    for index, message in enumerate(messages):
        text = message["content"]
        if index == 0 and message["role"] == "system":
            size = structure.student_tokens(text)
        elif text.isascii():
            size = len(text)
        else:
            size = 3 * len(text.encode("utf-8", "surrogatepass"))
        most += derive._MESSAGE_TOKENS + size
    if most <= budget:
        return False
    full = default + sum(
        derive._MESSAGE_TOKENS + structure.student_tokens(m["content"]) for m in messages
    )
    return full > budget


# --- inputs


def filler(head: str, size: int) -> str:
    return (head + PROSE * (size // len(PROSE) + 1))[:size]


def zipf_cdf(size: int) -> np.ndarray:
    weights = np.cumsum(1.0 / np.arange(1, size + 1))
    return weights / weights[-1]


def texts(n: int) -> list[str]:
    """The D1 and L1 texts: Zipf-like words, one text in ten non-ASCII, nothing to quote."""
    rng = np.random.default_rng(1)
    cdf = zipf_cdf(DISTINCT_WORDS)
    seen = np.zeros(DISTINCT_WORDS, dtype=bool)
    out: list[str] = []
    for i in range(n):
        draws = np.searchsorted(cdf, rng.random(WORDS_PER_TEXT))
        seen[draws] = True
        prefix = "é" if i % 10 == 0 else "w"
        # Each word is formatted as drawn: a vocabulary list would raise the memory peak of the
        # input above that of the code under test.
        out.append(" ".join(f"{prefix}{j:x}" for j in draws.tolist()))
    print(f"texts: {n} of {WORDS_PER_TEXT} words, {int(seen.sum())} distinct word ranks")
    return out


def write_export(path: Path, name: str, calls: int) -> None:
    """S1: labelled 400-character prompts. S2: long system prompt and turns, JSON replies.

    `short` is S2 with a 600-character user turn, so that a row's byte bound fits the token budget.
    Every row holds an email address and a phone number: the redactor's slower path.
    """
    system = filler("", 3072)
    start = datetime(2026, 1, 1, tzinfo=UTC)
    with open(path, "w", encoding="utf-8") as out:
        for i in range(calls):
            who = f"Ticket {i}: mail user{i}@example.com or call 415-555-{i % 10000:04d}. "
            if name == "S1":
                messages = [{"role": "user", "content": filler(who, 400)}]
                response = LABELS[i % len(LABELS)]
            else:
                messages = [
                    {"role": "system", "content": system},
                    {"role": "user", "content": filler(who, 600 if name == "short" else 1536)},
                ]
                # Free text inside one JSON member: a scan derives no rows for bare free text.
                reply = filler(f"I have checked order {i}. ", 300 - len('{"reply": ""}'))
                response = json.dumps({"reply": reply})
            row = {
                "trace_id": f"t{i}",
                "ts": (start + timedelta(seconds=i * (2_500_000 // calls))).isoformat(),
                "model": "gpt-5.5",
                "messages": messages,
                "response": response,
                "prompt_tokens": sum(len(m["content"]) for m in messages) // 4,
                "completion_tokens": len(response) // 4 + 1,
                "cost_usd": 10_000 / calls,  # a spend that makes the workload worth auditing
            }
            out.write(json.dumps(row) + "\n")


# --- cases and commands


@dataclasses.dataclass
class Case:
    data: Any
    current: Callable[[Any], Any]
    fixes: dict[str, Callable[[Any], Any]] = dataclasses.field(default_factory=dict)
    rust: Callable[[Any], Any] | None = None
    same: Callable[[Any, Any], bool] = operator.eq
    fresh: Callable[[Any], Any] = lambda data: data  # for a callable that changes its input


def same_arrays(a: Any, b: Any) -> bool:
    if isinstance(a, tuple):
        return len(a) == len(b) and all(map(same_arrays, a, b))
    return a.dtype == b.dtype and np.array_equal(a, b)


def clear_caches() -> None:
    """Empty the per-process caches, so that every run starts as a new scan does.

    The token tables stay loaded: they are read once per process, like an import.
    """
    for cached in (normalize.normalize_template, redact._system, structure.student_tokens):
        cached.cache_clear()


def check_over(over: Callable[[dict[str, Any], int], bool], budget: int) -> None:
    """Exit unless `over` and its fix give both answers: S2 and `short` rows all answer `False`."""
    system = {"role": "system", "content": "You answer briefly."}
    answer = {"role": "assistant", "content": "ok"}

    def row(text: str, head: tuple = (system,)) -> dict[str, Any]:
        return {"messages": [*head, {"role": "user", "content": text}, answer]}

    # The third row's byte bound is over the budget and its estimate, at most its bytes, is under.
    rows = [row("hello"), row("word " * 4000), row("中文测试" * 125), row("word " * 4000, ())]
    want = [False, True, False, True]
    for name, call in (("current", over), ("over_budget_bounded", over_budget_bounded)):
        if (found := [call(r, budget) for r in rows]) != want:
            sys.exit(f"A1: {name} answers {found} on the fixed rows, not {want}")


class Bench:
    def __init__(self, work: Path, scale: float) -> None:
        self.work, self.scale = work, scale
        self.built: dict[str, Case] = {}
        self.commands: dict[str, tuple[Callable[[], Any], Callable[[Any], Any]]] = {}

    def scaled(self, n: int) -> int:
        return max(1, round(n * self.scale))

    def export(self, name: str) -> Path:
        path = self.work / f"{name}.jsonl"
        if not path.exists():
            # A scan audits no workload of under 1,000 calls, whatever the scale.
            write_export(path, name, max(1_000, self.scaled(20_000)))
        return path

    def case(self, key: str) -> Case:
        if key not in self.built:
            name, _, variant = key.partition(" ")
            build = getattr(self, f"case_{name.lower()}")
            self.built[key] = build(variant) if variant else build()
        return self.built[key]

    def case_d1(self) -> Case:
        encode = getattr(engine, "encode_text_into", None)

        def rust(items: list[str]) -> np.ndarray:
            out = np.zeros((len(items), LENGTH), dtype=np.int32)
            encode([str(t) for t in items], VOCAB, LENGTH, out)
            return out

        return Case(
            texts(self.scaled(50_000)),
            lambda items: _polars_utils.tokenize_text(items, LENGTH, VOCAB),
            {
                "tokenize_rowwise": lambda items: tokenize_rowwise(items, LENGTH, VOCAB),
                "tokenize_memo": lambda items: tokenize_memo(items, LENGTH, VOCAB),
            },
            rust if encode else None,
            same_arrays,
            # A binding leaves a UTF-8 copy inside each non-ASCII str it reads: new strings per run.
            fresh=lambda items: [t.encode().decode() for t in items],
        )

    def case_d2(self) -> Case:
        assign_units = getattr(engine, "assign_units_into", None)

        def current(ids: list[str]) -> Any:
            if hasattr(assign, "units"):  # a checkout that already holds the fix (--baseline)
                return assign.units(42, L2_ID, ids)
            return [assign.unit(42, L2_ID, identity) for identity in ids]

        def rust(ids: list[str]) -> np.ndarray:
            out = np.zeros(len(ids), dtype=np.float64)
            assign_units(f"42\x1f{L2_ID}\x1f", ids, out)
            return out

        return Case(
            [str(i) for i in range(self.scaled(1_000_000))],
            current,
            {"units_joined": lambda ids: units_joined(42, L2_ID, ids)},
            rust if assign_units else None,
            lambda a, b: np.array_equal(np.asarray(a), np.asarray(b)),
        )

    def case_d3(self) -> Case:
        rng = np.random.default_rng(3)
        rows = [
            rng.integers(0, 30_000, size=rng.integers(50, 401)).tolist()
            for _ in range(self.scaled(50_000))
        ]
        return Case(
            rows,
            lambda seqs: DagnamDataset._pad_sequences(seqs, LENGTH, VOCAB),
            {"pad_numpy": lambda seqs: pad_numpy(seqs, LENGTH, VOCAB)},
            same=same_arrays,
        )

    def case_d4(self, which: str) -> Case:
        draws = np.random.default_rng(4).integers(0, len(CLASS_NAMES), self.scaled(1_000_000))
        calls = {
            "factorize": _polars_utils.factorize,
            "encode": lambda s: _polars_utils.encode_label_series(s, CLASS_NAMES),
        }
        return Case(pl.Series(CLASS_NAMES)[draws], calls[which], same=same_arrays)

    def case_d5(self) -> Case:
        path = self.work / "d5.bin"
        if not path.exists():
            block = random.Random(5).randbytes(1 << 20)
            with open(path, "wb") as out:
                for _ in range(self.scaled(1024)):
                    out.write(block)
        return Case(
            path, cache.compute_file_checksum, {"checksum_file_digest": checksum_file_digest}
        )

    def case_d6(self) -> Case:
        rng = np.random.default_rng(6)
        cdf = zipf_cdf(100_000)
        count = self.scaled(2_000_000)
        chunks = (
            " ".join(f"w{j:x}" for j in np.searchsorted(cdf, rng.random(n)).tolist())
            for n in (min(10_000, count - at) for at in range(0, count, 10_000))
        )
        return Case(
            " ".join(chunks),
            lambda text: build_lm_sequences(text, seq_len=128, vocab_size=VOCAB),
            same=same_arrays,
        )

    def records(self, export: str) -> list[Any]:
        return list(read_traces(self.export(export), source="jsonl")[0])

    def built_rows(self, export: str) -> tuple[list[Any], list[dict[str, Any]]]:
        """The records of an export and their training rows before the second redaction pass."""
        records = self.records(export)
        build = derive._BUILDERS["labeled-example" if export == "S1" else "chat-messages"]
        clean = (redact.redact_records([r])[0][0] for r in records)
        return records, [build(r, MAX_SEQ_LENGTH)[0] for r in clean]

    def case_a1(self, export: str) -> Case:
        budget = derive.TOKEN_BUDGET["chat-messages"]
        rows = [redact.redact_built_row(row)[0] for row in self.built_rows(export)[1]]
        helper = getattr(derive, "_over_budget", None)  # the fix, in a checkout that holds it
        over = helper or (lambda row, limit: derive._row_tokens(row) > limit)
        check_over(over, budget)
        return Case(
            rows,
            lambda items: [over(row, budget) for row in items],
            {"over_budget_bounded": lambda items: [over_budget_bounded(r, budget) for r in items]},
        )

    def case_a2(self, export: str) -> Case:
        lines = self.export(export).read_text(encoding="utf-8").splitlines()
        return Case(lines, lambda items: [parse_line(line) for line in items])

    def case_a3(self, export: str) -> Case:
        def both(data: tuple[list[Any], list[dict[str, Any]]]) -> Any:
            records, rows = data
            first = [redact.redact_records([r]) for r in records]
            return first, [redact.redact_built_row(r) for r in rows]

        return Case(self.built_rows(export), both)

    def case_a4(self, export: str) -> Case:
        systems = list(dict.fromkeys(r.system for r in self.records(export) if r.system))
        return Case(systems, lambda items: [normalize.normalize_template(s) for s in items])

    def command(self, name: str) -> tuple[Callable[[], Any], Callable[[Any], Any]]:
        """`(the timed call, what of its result two runs must agree on)`."""
        if name not in self.commands:
            self.commands[name] = (
                self.scanning(name) if name.startswith("S") else self.loading(name)
            )
        return self.commands[name]

    def scanning(self, name: str) -> tuple[Callable[[], Any], Callable[[Any], Any]]:
        path = self.export(name)

        def scanned(result: Any) -> Any:
            if not result.datasets:
                sys.exit(f"{name}: the scan derived no rows, so it would time the wrong work")
            return {w: (d.rows, d.split, d.stats) for w, d in result.datasets.items()}

        return lambda: scan.scan_export(path, source="jsonl"), scanned

    def loading(self, name: str) -> tuple[Callable[[], Any], Callable[[Any], Any]]:
        if name == "L1":
            items = texts(self.scaled(50_000))
            lines = (f"{text},{CLASS_NAMES[i % 100]}" for i, text in enumerate(items))
            params = {"sequence_length": LENGTH, "vocab_size": VOCAB}
            tokenize = {"kind": "tokenize", "params": params}
            plan = self.plan(L1_ID, "x,label", lines, tokenize, "label", "class_index")
        else:
            rng = random.Random(2)
            lines = (f"{rng.random():.6f}" for _ in range(self.scaled(1_000_000)))
            identity = {"kind": "identity", "params": {}}
            plan = self.plan(L2_ID, "x", lines, identity, "x", "numeric")

        def pooled(pool: Any) -> Any:
            return [(s.parts, *(a.tobytes() for a in s.arrays)) for s in pool._sources]

        return lambda: sources.load_sources(plan), pooled

    def plan(
        self,
        dataset_id: str,
        header: str,
        lines: Iterator[str],
        transform: dict[str, Any],
        target: str,
        target_kind: str,
    ) -> dict[str, Any]:
        """A one-table data plan, with its CSV and sidecar in the server mode layout."""
        meta = self.work / "meta"
        root = meta / dataset_id
        root.mkdir(parents=True, exist_ok=True)
        with open(root / "data.csv", "w", encoding="utf-8") as out:
            out.write(header + "\n")
            out.writelines(line + "\n" for line in lines)
        sidecar = {
            "id": dataset_id,
            "name": f"ds-{dataset_id[:4]}",
            "format": "csv",
            "dataset_type": "tabular",
            "num_samples": 0,
            "num_classes": 0,
            "root": str(root),
            "files": [{"path": "data.csv", "bytes": 1, "sha256": None}],
        }
        (meta / f"{dataset_id}.meta.json").write_text(json.dumps(sidecar), encoding="utf-8")
        os.environ.update(DAGNAM_INTERNAL="1", DAGNAM_META_DIR=str(meta))
        target_field = {"column": target, "transform": {"kind": target_kind, "params": {}}}
        source = {
            "position": 0,
            "stream": "main",
            "dataset_id": dataset_id,
            "version": None,
            "roles": ["training", "validation", "testing"],
            "split": {"method": "random", "shares": {"train": 0.8, "val": 0.1, "test": 0.1}},
            "binding": {
                "fields": {
                    "input": {"column": "x", "transform": transform},
                    "target": target_field,
                },
                "label_map": {},
            },
        }
        return {"plan": 1, "seed": 42, "sources": [source]}
