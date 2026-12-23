"""Write the reference corpus of the dataset engine's ``encode_text``.

``corpus/engine_encode_text.jsonl`` holds texts and the token ids plain Python gives them. The
``reference`` function below is the rule; the Rust crate and the built wheel are tested against
the file it writes.

    python scripts/gen_engine_corpus.py          # write the file
    python scripts/gen_engine_corpus.py --check  # fail unless the file is what this writes

One case per line: ``{"name", "texts", "vocab", "length", "ids"}``. A case marked
``"python_only": true`` holds a lone surrogate, which no UTF-8 binding can read: ``ids`` is what
Python answers, ``null`` where Python raises.
"""

from __future__ import annotations

import json
import random
import sys
import zlib
from pathlib import Path

CORPUS = Path(__file__).resolve().parent.parent / "corpus/engine_encode_text.jsonl"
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


def cases() -> list[dict[str, object]]:
    """Every case, in the order the file holds them."""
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


def main(argv: list[str]) -> int:
    # `json.dumps` writes ASCII, so no line holds a Unicode line break or a raw surrogate.
    text = "".join(json.dumps(line) + "\n" for line in cases()).encode("ascii")
    if argv == ["--check"]:
        if CORPUS.read_bytes() != text:
            print(f"{CORPUS} is not what this script writes", file=sys.stderr)
            return 1
        return 0
    if argv:
        print(__doc__, file=sys.stderr)
        return 2
    CORPUS.write_bytes(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
