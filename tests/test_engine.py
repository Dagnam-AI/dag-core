"""Run against the BUILT wheel (scripts/check.sh installs it); never against the source tree."""

import _thread
import array
import json
import threading
import time
import zlib
from collections.abc import Buffer
from pathlib import Path
from typing import Any, cast

import pytest
from dagnam_core import engine

CORPUS = Path(__file__).resolve().parent.parent / "corpus" / "engine_encode_text.jsonl"


def _zeros(items: int) -> "array.array[int]":
    return array.array("i", [0]) * items


def _encode(texts: list[str], vocab: int, length: int) -> list[list[int]]:
    # Not zeros: every item, padding included, has to be written.
    out = array.array("i", [-1]) * (len(texts) * length)
    engine.encode_text_into(texts, vocab, length, out)
    return [out[row * length : (row + 1) * length].tolist() for row in range(len(texts))]


def _corpus() -> list[dict[str, Any]]:
    lines = CORPUS.read_text(encoding="utf-8").split("\n")
    return [json.loads(line) for line in lines if line]


def test_the_engine_reports_its_api() -> None:
    assert engine.ENGINE_API == 1


def test_the_corpus_is_reproduced_through_the_wheel() -> None:
    cases = [case for case in _corpus() if not case.get("python_only")]
    assert len(cases) == 1054
    for case in cases:
        assert _encode(case["texts"], case["vocab"], case["length"]) == case["ids"], case["name"]


def test_every_separator_of_str_split_splits_and_nothing_else_does() -> None:
    # A surrogate is no separator, and no UTF-8 binding can be handed one.
    chars = [chr(code) for code in range(0x110000) if not 0xD800 <= code < 0xE000]
    out = _zeros(2 * len(chars))
    engine.encode_text_into([f"a{char}b" for char in chars], 20_000, 2, out)
    # A second token means the character split the text.
    split = [char for char, second in zip(chars, out[1::2], strict=True) if second]
    assert split == [char for char in chars if char.isspace()]
    assert len(split) == 29


@pytest.mark.parametrize("length", [2, 3])
def test_a_lone_surrogate_is_an_encode_error_that_holds_no_text(length: int) -> None:
    # Python answers this one at length 2 and raises at 3 (the corpus's `python_only` lines);
    # the binding reads the whole text as UTF-8, so it raises at both, and the caller falls back.
    with pytest.raises(UnicodeEncodeError) as caught:
        engine.encode_text_into(["a b \ud800"], 20_000, length, _zeros(length))
    assert caught.value.object == ""


def test_rows_past_one_chunk_land_in_their_own_places() -> None:
    texts = [f"w{row}" for row in range(2 * 4096 + 3)]
    expected = [[zlib.crc32(text.encode()) % 19_999 + 1, 0] for text in texts]
    assert _encode(texts, 20_000, 2) == expected


def test_a_two_dimensional_buffer_is_filled_row_by_row() -> None:
    out = _zeros(6)
    engine.encode_text_into(["a", "a b"], 2, 3, memoryview(out).cast("B").cast("i", [2, 3]))
    assert out.tolist() == [1, 0, 0, 1, 1, 0]


def test_no_texts_and_a_length_of_0_write_nothing() -> None:
    engine.encode_text_into([], 20_000, 8, _zeros(0))
    engine.encode_text_into(["a b"], 20_000, 0, _zeros(0))


@pytest.mark.parametrize(
    "out",
    [
        memoryview(bytes(16)).cast("i"),  # read-only
        array.array("q", [0, 0]),  # 8-byte items
        array.array("I", [0] * 4),  # unsigned
        array.array("f", [0.0] * 4),
        bytearray(16),
        memoryview(array.array("i", [0] * 8))[::2],  # strided
        cast("Buffer", [0, 0, 0, 0]),  # no buffer at all
    ],
    ids=["read-only", "int64", "uint32", "float32", "bytes", "strided", "list"],
)
def test_a_wrong_buffer_is_a_type_error(out: Buffer) -> None:
    with pytest.raises(TypeError, match="writable, C-contiguous int32"):
        engine.encode_text_into(["a b"], 20_000, 4, out)


@pytest.mark.parametrize(
    ("vocab", "length", "size"),
    [(20_000, 4, 3), (20_000, 4, 5), (1, 4, 4), (-1, 4, 4), (2**31 + 1, 4, 4), (2**32 + 5, 4, 4)],
)
def test_a_wrong_size_or_vocab_is_a_value_error_and_nothing_is_written(
    vocab: int, length: int, size: int
) -> None:
    out = array.array("i", [7]) * size
    with pytest.raises(ValueError):
        engine.encode_text_into(["a b"], vocab, length, out)
    assert out.tolist() == [7] * size


def test_rows_times_length_that_overflows_is_a_value_error() -> None:
    with pytest.raises(ValueError):
        engine.encode_text_into(["a", "b"], 20_000, 2**63, _zeros(0))


@pytest.mark.parametrize("texts", ["ab", [1, 2], [b"a", b"b"]], ids=["str", "ints", "bytes"])
def test_texts_that_are_not_a_sequence_of_str_are_a_type_error(texts: object) -> None:
    with pytest.raises(TypeError):
        engine.encode_text_into(cast("list[str]", texts), 20_000, 1, _zeros(2))


def test_the_gil_is_released_while_a_chunk_is_computed() -> None:
    # One chunk of long tokens: nearly all of the call is the computing. As in the hygiene
    # tests, a stamp strictly inside the middle half of the call needs a released GIL.
    texts = ["a" * 4_000_000] * 16
    out = _zeros(len(texts))
    stamps: list[float] = []
    stop = threading.Event()

    def spin() -> None:
        n = 0
        while not stop.is_set():
            n += 1
            if n % 1000 == 0:
                stamps.append(time.perf_counter())

    thread = threading.Thread(target=spin)
    thread.start()
    try:
        time.sleep(0.01)  # let the spinner settle into its loop
        first = time.perf_counter()
        engine.encode_text_into(texts, 20_000, 1, out)
        last = time.perf_counter()
    finally:
        stop.set()
        thread.join()
    quarter = (last - first) / 4
    assert last - first > 0.02, "too short to tell"
    assert any(first + quarter < stamp < last - quarter for stamp in stamps), "the GIL was held"


def test_an_interrupt_is_seen_between_chunks() -> None:
    texts = ["a" * 2000] * (50 * 4096)
    out = _zeros(len(texts))
    done = threading.Event()

    def interrupt() -> None:
        while not done.is_set():
            if out[0]:  # the first chunk is in
                _thread.interrupt_main()
                return
            time.sleep(0.001)

    thread = threading.Thread(target=interrupt)
    thread.start()
    with pytest.raises(KeyboardInterrupt):
        try:
            engine.encode_text_into(texts, 20_000, 1, out)
        finally:
            done.set()
            thread.join()
    assert out[-1] == 0
