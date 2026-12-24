"""Write the reference corpora of the dataset engine.

``corpus/engine_encode_text.jsonl`` holds texts and the token ids plain Python gives them;
``corpus/engine_assign_units.jsonl`` holds identities and the number plain Python gives each. The
``reference`` and ``unit`` functions below are the rules; the Rust crate and the built wheel are
tested against the files they write.

    python scripts/gen_engine_corpus.py          # write both files
    python scripts/gen_engine_corpus.py --check  # fail unless both are what this writes

``encode_text``, one case per line: ``{"name", "texts", "vocab", "length", "ids"}``. A case marked
``"python_only": true`` holds a lone surrogate, which no UTF-8 binding can read: ``ids`` is what
Python answers, ``null`` where Python raises.

``assign_units``, one case per line: ``{"prefix", "identity", "unit"}``, where ``unit`` is the
``float.hex`` of the number.
"""

from __future__ import annotations

import hashlib
import json
import random
import sys
import zlib
from pathlib import Path

CORPUS = Path(__file__).resolve().parent.parent / "corpus"
# The 29 characters `str.split()` splits on.
SEPARATORS = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
    "\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"
)
# Characters that look like space, or like nothing, and do not split.
NOT_SEPARATORS = "\x00\x08\x1b\u180e\u200b\u2060\ufeff"
SIX = "one two three four five six"
# (name, texts, vocab, length, ids): the shared vectors of the `dagnam` client library
# (tests/data/vectors/text_hash_1.json there), with their ids, which `reference` must reproduce.
VECTORS: list[tuple[str, list[str], int, int, list[list[int]]]] = [
    (
        "plain words, punctuation stays on its token",
        ["I lost my card, help!", "help"],
        20000,
        8,
        [[7030, 11688, 14742, 11137, 8921, 0, 0, 0], [15967, 0, 0, 0, 0, 0, 0, 0]],
    ),
    (
        "case and punctuation make different tokens",
        ["Card card CARD card? card"],
        20000,
        6,
        [[10803, 7119, 2381, 13183, 7119, 0]],
    ),
    (
        "runs of spaces, tabs and newlines split once",
        ["  a \t b\n\nc\r\nd  "],
        20000,
        6,
        [[11135, 14103, 10298, 7675, 0, 0]],
    ),
    (
        "unicode spaces split",
        ["a\u00a0b\u3000c\u2003d\u0085e\u001cf"],
        20000,
        8,
        [[11135, 14103, 10298, 7675, 14008, 10499, 0, 0]],
    ),
    ("a zero-width space is not a space", ["a\u200bb a b"], 20000, 4, [[8261, 11135, 14103, 0]]),
    (
        "non-ASCII tokens hash their UTF-8 bytes",
        ["caf\u00e9 cafe\u0301 \u5361 \U0001f4b3"],
        20000,
        4,
        [[19718, 5769, 1462, 2569]],
    ),
    ("empty and blank rows are all padding", ["", "   "], 20000, 4, [[0, 0, 0, 0], [0, 0, 0, 0]]),
    ("a long row is cut to the length", [SIX], 20000, 4, [[15487, 1300, 10625, 15225]]),
    ("a short vocabulary collides and never gives 0", [SIX], 5, 6, [[2, 3, 2, 2, 4, 4]]),
    ("vocab 2 gives 1 for every token", ["one two three"], 2, 4, [[1, 1, 1, 0]]),
]
A = "11111111-1111-4111-8111-111111111111"
B = "9f0c2b6e-3d57-4a1a-8f2e-6b1d4c7a9e05"
# (seed, dataset id, row identity, number to 12 places): the committed vectors of the `dagnam`
# client library (tests/data/assign_vectors.json there), which `unit` must reproduce.
UNIT_VECTORS: list[tuple[int, str, str, str]] = [
    (42, A, "0", "0.818389645594"),
    (42, A, "1", "0.534826166870"),
    (42, A, "2", "0.673701476049"),
    (42, A, "3", "0.663539987081"),
    (42, A, "10", "0.878696226499"),
    (42, A, "999999", "0.627842142690"),
    (42, B, "0", "0.337629952936"),
    (42, B, "1", "0.596332387733"),
    (0, A, "0", "0.560713019568"),
    (1, A, "0", "0.986965211491"),
    (7, B, "12345", "0.256045385123"),
    (-1, A, "0", "0.613504828925"),
    (2147483647, B, "0", "0.843888353979"),
    (42, A, "cat/0001.jpg", "0.286850912840"),
    (42, A, "dog/0001.jpg", "0.308723025083"),
    (42, A, "train/cat/a b.png", "0.617898082532"),
    (42, B, "yes/clip.wav", "0.789983302828"),
    (42, B, "ni\xf1o/\u732b.jpg", "0.585687590759"),
    (123, A, "validation/dog/9.jpeg", "0.717715997310"),
    (42, "ds-1", "0", "0.887761621155"),
]
SEED = 20261223
RANDOM_CASES = 1000
VOCABS = (2, 5, 20_000, 2**31)
# What a random text is made of: separators are a third of it, so tokens stay short.
ALPHABET = [
    *"aBz07,.!?'-",
    *"\xe9\xdf\u5361\u306e\u0301\U0001f4b3",
    *NOT_SEPARATORS,
    *SEPARATORS[:12],
]


def reference(texts: list[str], vocab: int, length: int) -> list[list[int]]:
    """The rule every implementation must equal."""
    rows: list[list[int]] = []
    for text in texts:
        tokens = text.split()[:length]
        ids = [zlib.crc32(token.encode("utf-8")) % (vocab - 1) + 1 for token in tokens]
        rows.append(ids + [0] * (length - len(ids)))
    return rows


def case(name: str, texts: list[str], vocab: int = 20_000, length: int = 6) -> dict[str, object]:
    """One line of the corpus, its ids computed by `reference`."""
    ids = reference(texts, vocab, length)
    return {"name": name, "texts": texts, "vocab": vocab, "length": length, "ids": ids}


def surrogate_case(length: int) -> dict[str, object]:
    """A text with a lone surrogate, which Python reads only as far as `length` tokens."""
    texts = ["a b \ud800"]
    try:
        ids = reference(texts, 20_000, length)
    except UnicodeEncodeError:
        ids = None
    name = f"a lone surrogate, length {length}"
    line: dict[str, object] = {"name": name, "texts": texts, "vocab": 20_000, "length": length}
    return {**line, "ids": ids, "python_only": True}


def encode_cases() -> list[dict[str, object]]:
    """Every case of ``encode_text``, in the order the file holds them."""
    found: list[dict[str, object]] = []
    for name, texts, vocab, length, ids in VECTORS:
        if reference(texts, vocab, length) != ids:
            raise SystemExit(f"the reference disagrees with the shared vector {name!r}")
        found.append(case(name, texts, vocab, length))
    for sep in SEPARATORS:
        found.append(case(f"separator U+{ord(sep):04X}", [f"{sep}a{sep}b{sep}{sep}c{sep}"]))
    for other in NOT_SEPARATORS:
        found.append(case(f"not a separator U+{ord(other):04X}", [f"a{other}b c"]))
    found.append(case("no texts", []))
    found.append(case("length zero", ["a b", ""], length=0))
    found.append(case("a text far longer than the length", [" ".join(map(str, range(500)))]))
    for vocab in VOCABS:
        found.append(case(f"vocab {vocab}", [SIX, "seven"], vocab))
    accented = "na\xefve r\xe9sum\xe9 \xfc\xdf \u65e5\u672c\u8a9e \U0001f600\U0001f4b3 e\u0301"
    found.append(case("non-ASCII tokens of two, three and four bytes", [accented], 2**31, 8))
    rng = random.Random(SEED)
    for index in range(RANDOM_CASES):
        text = "".join(rng.choice(ALPHABET) for _ in range(rng.randrange(60)))
        found.append(case(f"random {index}", [text], rng.choice(VOCABS), rng.randrange(13)))
    found += [surrogate_case(2), surrogate_case(3)]
    return found


def unit(prefix: str, identity: str) -> float:
    """The first 8 bytes of the SHA-256, as a big-endian integer, over 2**64."""
    digest = hashlib.sha256(f"{prefix}{identity}".encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def prefix_of(seed: int, dataset_id: str) -> str:
    """What stands before every identity of one dataset under one seed."""
    return f"{seed}\x1f{dataset_id}\x1f"


def unit_case(prefix: str, identity: str) -> dict[str, object]:
    """One line of the corpus, its number computed by `unit`."""
    return {"prefix": prefix, "identity": identity, "unit": unit(prefix, identity).hex()}


def unit_cases() -> list[dict[str, object]]:
    """Every case of ``assign_units``, in the order the file holds them."""
    found: list[dict[str, object]] = []
    for seed, dataset_id, row, expected in UNIT_VECTORS:
        prefix = prefix_of(seed, dataset_id)
        if f"{unit(prefix, row):.12f}" != expected:
            raise SystemExit(f"the reference disagrees with the shared vector {seed}/{row!r}")
        found.append(unit_case(prefix, row))
    accented = prefix_of(42, "donn\xe9es-\u732b-\U0001f4b3")
    for identity in ("", "0", "ni\xf1o/\u732b.jpg", "a\x00b", "a b\n", "e\u0301", "\xe9"):
        found.append(unit_case(accented, identity))
    for seed in (-(2**63), -1, 0, 2**64 + 1):
        found.append(unit_case(prefix_of(seed, "\u30c7\u30fc\u30bf"), "7"))
    # SHA-256 pads by blocks of 64 bytes: messages on both sides of one and of two blocks.
    short = prefix_of(1, "d")
    for size in (55, 56, 63, 64, 65, 119, 120, 128, 1000):
        found.append(unit_case(short, "x" * (size - len(short))))
    rng = random.Random(SEED)
    for _ in range(RANDOM_CASES):
        prefix = prefix_of(rng.randrange(-100, 2**32), rng.choice((A, B, "ds-\xfc")))
        length = rng.randrange(1, 24)
        path = "".join(rng.choice("abc019/._- \xe9\u732b\U0001f4b3") for _ in range(length))
        found.append(unit_case(prefix, rng.choice((str(rng.randrange(10**7)), path))))
    return found


def main(argv: list[str]) -> int:
    if argv not in ([], ["--check"]):
        print(__doc__, file=sys.stderr)
        return 2
    status = 0
    files = {"engine_encode_text": encode_cases(), "engine_assign_units": unit_cases()}
    for name, lines in files.items():
        path = CORPUS / f"{name}.jsonl"
        # `json.dumps` writes ASCII, so no line holds a Unicode line break or a raw surrogate.
        text = "".join(json.dumps(line) + "\n" for line in lines).encode("ascii")
        if not argv:
            path.write_bytes(text)
        elif path.read_bytes() != text:
            print(f"{path} is not what this script writes", file=sys.stderr)
            status = 1
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
