from collections.abc import Buffer, Sequence

__all__ = ["ENGINE_API", "assign_units_into", "encode_text_into"]

ENGINE_API: int
"""The engine's binding contract version, bumped whenever a binding changes meaning."""

def encode_text_into(texts: Sequence[str], vocab: int, length: int, out: Buffer) -> None:
    """Fill `out` with the hash-token ids of `texts`, `length` per text.

    `out` is a writable, C-contiguous int32 buffer of `len(texts) * length` items in native byte
    order (a numpy array of shape `(len(texts), length)` is one), zeroed by the caller. Only the
    ids are written, each at the start of its text's row: an item past a row's last token is not
    touched, so the zeros pad and pages that hold only padding stay untouched. A token is a run of
    characters that are not `str.split()` separators, its id is
    `crc32(utf-8 token) % (vocab - 1) + 1`, and at most `length` are taken per text. `vocab` is 2
    to 2**31.

    `TypeError` for texts that are not a sequence of `str` (a bare `str` is refused) and for a
    wrong buffer; `ValueError` for a wrong size or `vocab`; `OverflowError` for a negative
    `length`, or a `length` or `vocab` that 64 bits do not hold; `MemoryError` if there is no room
    to work in; `UnicodeEncodeError`, with an empty `object`, for a text that is not UTF-8 (a lone
    surrogate). After either of the last two, `out` may be partly written and must not be used.

    The texts are read a chunk at a time (at most 4,096, and about 1 MiB of text or one longer
    text), and at most 262,144 ids are held, however long a row is. A text that is not ASCII is
    encoded for its chunk only: no copy stays in the `str`. The GIL is released while a chunk is
    tokenised, and a Ctrl+C is seen between chunks (`out` is then partly written).
    """

def assign_units_into(prefix: str, identities: Sequence[str], out: Buffer) -> None:
    """Fill `out` with each identity's fixed number in `[0, 1]`, in order.

    `out` is a writable, C-contiguous float64 buffer of `len(identities)` items in native byte
    order, and every item is written. The number is the first 8 bytes of the SHA-256 of
    `prefix + identity` (UTF-8) as a big-endian integer, divided by `2**64` and rounded as
    Python's `int / int` rounds it.

    `TypeError` for a `prefix` that is not a `str`, identities that are not a sequence of `str` (a
    bare `str` is refused) and a wrong buffer; `ValueError` for a wrong size; `MemoryError` if
    there is no room to work in; `UnicodeEncodeError`, with an empty `object`, for a prefix or
    identity that is not UTF-8 (a lone surrogate). After either of the last two, `out` may be
    partly written and must not be used. The chunks, the copies, the GIL and Ctrl+C are as in
    `encode_text_into`.
    """
