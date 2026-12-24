"""Run against the BUILT wheel (scripts/check.sh installs it); never against the source tree."""

import _thread
import array
import ctypes
import hashlib
import json
import sys
import threading
import time
import zlib
from collections.abc import Buffer, Callable
from pathlib import Path
from typing import Any, cast

import pytest
from dagnam_core import engine

CORPUS = Path(__file__).resolve().parent.parent / "corpus"


def _zeros(items: int) -> "array.array[int]":
    return array.array("i", [0]) * items


def _encode(texts: list[str], vocab: int, length: int) -> list[list[int]]:
    # Only the ids are written: the zeros are the caller's, and pad.
    out = _zeros(len(texts) * length)
    engine.encode_text_into(texts, vocab, length, out)
    return [out[row * length : (row + 1) * length].tolist() for row in range(len(texts))]


def _units(prefix: str, identities: list[str]) -> list[float]:
    out = array.array("d", [-1.0]) * len(identities)
    engine.assign_units_into(prefix, identities, out)
    return out.tolist()


def _ids(text: str, length: int) -> list[int]:
    return [zlib.crc32(token.encode()) % 19_999 + 1 for token in text.split()[:length]]


def _corpus(name: str) -> list[dict[str, Any]]:
    lines = (CORPUS / f"{name}.jsonl").read_text(encoding="utf-8").split("\n")
    return [json.loads(line) for line in lines if line]


def test_the_engine_reports_its_api() -> None:
    assert engine.ENGINE_API == 1


def test_the_corpus_is_reproduced_through_the_wheel() -> None:
    cases = [case for case in _corpus("engine_encode_text") if not case.get("python_only")]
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


def test_only_the_ids_are_written() -> None:
    # Full, short, empty and full rows: what is past a row's last token keeps what it held.
    texts = ["a b c d", "e", "", "f g h", "  ", "i j"]
    out = array.array("i", [7]) * (len(texts) * 3)
    engine.encode_text_into(texts, 20_000, 3, out)
    for row, text in enumerate(texts):
        ids = _ids(text, 3)
        assert out[3 * row : 3 * row + 3].tolist() == ids + [7] * (3 - len(ids)), text


@pytest.mark.parametrize(
    ("texts", "length"),
    [
        # One row of more ids than are held at once, then a short one.
        ([" ".join(f"w{i}" for i in range(2**18 + 100)), "a b"], 2**18 + 5),
        # Full rows whose ids pass what is held before their text passes a chunk.
        ([f"r{row} " + "w " * 999 for row in range(600)], 1000),
        # Texts that pass a chunk's bytes, none of them ASCII.
        ([f"\xe9{row} " * 30_000 for row in range(40)], 5),
    ],
    ids=["long-row", "many-ids", "many-bytes"],
)
def test_more_than_is_held_at_once_is_written_in_pieces(texts: list[str], length: int) -> None:
    out = array.array("i", [-1]) * (len(texts) * length)
    engine.encode_text_into(texts, 20_000, length, out)
    for row, text in enumerate(texts):
        ids = _ids(text, length)
        expected = array.array("i", ids + [-1] * (length - len(ids)))
        assert out[row * length : (row + 1) * length] == expected, row


def test_a_two_dimensional_buffer_is_filled_row_by_row() -> None:
    out = _zeros(6)
    engine.encode_text_into(["a", "a b"], 2, 3, memoryview(out).cast("B").cast("i", [2, 3]))
    assert out.tolist() == [1, 0, 0, 1, 1, 0]


def test_no_texts_and_a_length_of_0_write_nothing() -> None:
    engine.encode_text_into([], 20_000, 8, _zeros(0))
    engine.encode_text_into(["a b"], 20_000, 0, _zeros(0))
    # Rows of nothing: a shape of (0, 3).
    engine.encode_text_into([], 20_000, 3, cast("Buffer", ((ctypes.c_int32 * 3) * 0)()))


def test_a_vocab_is_checked_with_no_texts_too() -> None:
    with pytest.raises(ValueError, match="vocab"):
        engine.encode_text_into([], 1, 8, _zeros(0))


def test_a_native_ctypes_buffer_is_accepted() -> None:
    # Its format names this machine's byte order, and it gives no strides.
    ids = (ctypes.c_int32 * 1)()
    engine.encode_text_into(["a"], 20_000, 1, cast("Buffer", ids))
    assert ids[0] == zlib.crc32(b"a") % 19_999 + 1
    units = (ctypes.c_double * 1)()
    engine.assign_units_into("p", ["a"], cast("Buffer", units))
    assert units[0] == _units("p", ["a"])[0]


def test_a_buffer_in_the_other_byte_order_is_a_type_error() -> None:
    other = "__ctype_be__" if sys.byteorder == "little" else "__ctype_le__"
    ids = (getattr(ctypes.c_int32, other) * 1)()
    with pytest.raises(TypeError, match="native byte order"):
        engine.encode_text_into(["a"], 20_000, 1, cast("Buffer", ids))
    units = (getattr(ctypes.c_double, other) * 1)()
    with pytest.raises(TypeError, match="native byte order"):
        engine.assign_units_into("p", ["a"], cast("Buffer", units))
    assert ids[0] == 0 and units[0] == 0.0


def test_no_utf8_copy_stays_in_the_callers_strings() -> None:
    # Built here: a literal may already hold one.
    texts = ["".join(["\xe9 ", "x"]) * 100 for _ in range(3)]
    prefix = "".join(["\u732b", "p"])
    held = [sys.getsizeof(text) for text in [*texts, prefix]]
    engine.encode_text_into(texts, 20_000, 4, _zeros(12))
    engine.assign_units_into(prefix, texts, array.array("d", [0.0]) * 3)
    assert [sys.getsizeof(text) for text in [*texts, prefix]] == held


def _during_a_long_call(meddle: Callable[[list[str], "array.array[int]"], None]) -> None:
    """Run `meddle(texts, out)` on another thread once the first ids are in, during the call."""
    texts = ["a" * 2000] * (50 * 4096)
    out = _zeros(len(texts))
    done = threading.Event()
    ran: list[bool] = []

    def wait() -> None:
        while not done.is_set():
            if out[0]:
                meddle(texts, out)
                ran.append(not done.is_set())
                return
            time.sleep(0.001)

    thread = threading.Thread(target=wait)
    thread.start()
    try:
        # `out` itself: a `memoryview` of it made here would lock it for the whole call.
        engine.encode_text_into(texts, 20_000, 1, out)
    finally:
        done.set()
        thread.join()
    assert ran == [True], "too short to tell"
    assert out.count(zlib.crc32(b"a" * 2000) % 19_999 + 1) == 50 * 4096


def test_the_texts_may_be_cleared_during_the_call() -> None:
    _during_a_long_call(lambda texts, _: texts.clear())


def test_out_cannot_be_resized_during_the_call() -> None:
    def resize(_: list[str], out: "array.array[int]") -> None:
        with pytest.raises(BufferError):
            out.append(0)

    _during_a_long_call(resize)


@pytest.mark.parametrize("first", [["a"] * 4096, ["a" * 2**20]], ids=["rows", "bytes"])
def test_a_chunk_ends_at_its_rows_or_bytes_of_text(first: list[str]) -> None:
    # The next chunk cannot be read, so what is written by then is the first chunk.
    out = _zeros(len(first) + 1)
    with pytest.raises(UnicodeEncodeError):
        engine.encode_text_into([*first, "\ud800"], 20_000, 1, out)
    assert out[len(first) - 1] != 0


def test_a_buffer_that_is_not_aligned_is_a_type_error_and_is_not_written() -> None:
    # A `bytearray` starts aligned, so one byte in is not.
    raw = bytearray(9)
    with pytest.raises(TypeError, match="int32"):
        engine.encode_text_into(["a"], 20_000, 2, memoryview(raw)[1:].cast("i"))
    with pytest.raises(TypeError, match="float64"):
        engine.assign_units_into("p", ["a"], memoryview(raw)[1:].cast("d"))
    assert raw == bytearray(9)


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


def _assert_the_gil_is_released(call: Callable[[], object]) -> None:
    """As in the hygiene tests: a stamp strictly inside the middle half of the call needs a
    released GIL."""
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
        call()
        last = time.perf_counter()
    finally:
        stop.set()
        thread.join()
    quarter = (last - first) / 4
    assert last - first > 0.02, "too short to tell"
    assert any(first + quarter < stamp < last - quarter for stamp in stamps), "the GIL was held"


def test_the_gil_is_released_while_a_chunk_is_computed() -> None:
    # A chunk for each long text: nearly all of the call is the computing.
    texts = ["a" * 4_000_000] * 16
    ids = _zeros(len(texts))
    _assert_the_gil_is_released(lambda: engine.encode_text_into(texts, 20_000, 1, ids))
    # Hashing is quicker than splitting, so these are longer.
    identities = ["a" * 16_000_000] * 16
    units = array.array("d", [0.0]) * len(identities)
    _assert_the_gil_is_released(lambda: engine.assign_units_into("p", identities, units))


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


def test_every_unit_is_that_of_the_corpus_to_the_last_bit() -> None:
    cases = _corpus("engine_assign_units")
    assert len(cases) == 1040
    by_prefix: dict[str, list[dict[str, Any]]] = {}
    for case in cases:
        by_prefix.setdefault(case["prefix"], []).append(case)
    for prefix, group in by_prefix.items():
        units = _units(prefix, [case["identity"] for case in group])
        assert [unit.hex() for unit in units] == [case["unit"] for case in group], prefix


def test_units_past_one_chunk_land_in_their_own_places() -> None:
    identities = [str(row) for row in range(2 * 4096 + 3)]
    expected = [
        int.from_bytes(hashlib.sha256(f"42\x1fd\x1f{row}".encode()).digest()[:8], "big") / 2**64
        for row in identities
    ]
    assert _units("42\x1fd\x1f", identities) == expected


def test_no_identities_write_nothing() -> None:
    assert _units("p", []) == []


def test_long_identities_that_are_not_ascii_land_in_their_own_places() -> None:
    identities = [f"{row}" + "\xe9" * 600_000 for row in range(5)]
    expected = [
        int.from_bytes(hashlib.sha256(f"p{identity}".encode()).digest()[:8], "big") / 2**64
        for identity in identities
    ]
    assert _units("p", identities) == expected


@pytest.mark.parametrize(("prefix", "identity"), [("p", "a\ud800"), ("p\ud800", "a")])
def test_a_lone_surrogate_in_a_unit_is_an_encode_error_with_no_text(
    prefix: str, identity: str
) -> None:
    with pytest.raises(UnicodeEncodeError) as caught:
        _units(prefix, [identity])
    assert caught.value.object == ""


@pytest.mark.parametrize(
    "out",
    [
        memoryview(bytes(8)).cast("d"),  # read-only
        array.array("f", [0.0] * 2),  # 4-byte items
        array.array("q", [0]),  # integers
        bytearray(8),
        memoryview(array.array("d", [0.0] * 4))[::2],  # strided
        cast("Buffer", [0.0]),  # no buffer at all
    ],
    ids=["read-only", "float32", "int64", "bytes", "strided", "list"],
)
def test_a_wrong_unit_buffer_is_a_type_error(out: Buffer) -> None:
    with pytest.raises(TypeError, match="writable, C-contiguous float64"):
        engine.assign_units_into("p", ["a"], out)


@pytest.mark.parametrize("size", [0, 1, 3])
def test_a_wrong_number_of_units_is_a_value_error_and_nothing_is_written(size: int) -> None:
    out = array.array("d", [7.0]) * size
    with pytest.raises(ValueError, match="len\\(identities\\)"):
        engine.assign_units_into("p", ["a", "b"], out)
    assert out.tolist() == [7.0] * size


@pytest.mark.parametrize(
    ("prefix", "identities"),
    [("p", "ab"), ("p", [1]), (1, ["a"]), (b"p", ["a"])],
    ids=["str-identities", "int-identity", "int-prefix", "bytes-prefix"],
)
def test_units_of_anything_but_str_are_a_type_error(prefix: object, identities: object) -> None:
    out = array.array("d", [0.0])
    with pytest.raises(TypeError):
        engine.assign_units_into(cast("str", prefix), cast("list[str]", identities), out)
