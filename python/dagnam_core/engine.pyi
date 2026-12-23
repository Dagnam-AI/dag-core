from collections.abc import Buffer, Sequence

__all__ = ["ENGINE_API", "encode_text_into"]

ENGINE_API: int
"""The engine's binding contract version, bumped whenever a binding changes meaning."""

def encode_text_into(texts: Sequence[str], vocab: int, length: int, out: Buffer) -> None:
    """Fill `out` with the hash-token ids of `texts`, `length` per text.

    `out` is a writable, C-contiguous int32 buffer of `len(texts) * length` items (a numpy array
    of shape `(len(texts), length)` is one). Every item is written: a token is a run of characters
    that are not `str.split()` separators, its id is `crc32(utf-8 token) % (vocab - 1) + 1`, at
    most `length` are taken per text, and 0 pads the rest. `vocab` is 2 to 2**31.

    `TypeError` for texts that are not a sequence of `str` (a bare `str` is refused) and for a
    wrong buffer; `ValueError` for a wrong size or `vocab` (a negative `length` is an
    `OverflowError`); `UnicodeEncodeError`, with an empty `object`, for a text that is not UTF-8
    (a lone surrogate), in which case `out` may be partly written and must not be used.

    The rows are computed 4,096 at a time: the GIL is released while a chunk is computed, and a
    Ctrl+C is seen between chunks (`out` is then partly written).
    """
