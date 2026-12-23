//! Hash tokenising: the id of every token of every text of a column.
//!
//! The reference is `scripts/gen_engine_corpus.py`: a token is a run of characters `str.split()`
//! does not split on, and its id is `crc32(utf-8 token) % (vocab - 1) + 1`, so 0 is padding.

use crate::EngineError;

/// The largest vocabulary: every id of one up to this size fits an `i32`.
const MAX_VOCAB: u32 = 1 << 31;

/// The CRC-32 of each byte value (IEEE polynomial, reflected), computed when the crate is built.
const CRC_TABLE: [u32; 256] = {
    let mut table = [0; 256];
    let mut rest: &mut [u32] = &mut table;
    let mut byte: u32 = 0;
    while let Some((entry, tail)) = rest.split_first_mut() {
        let mut crc = byte;
        let mut bit = 0;
        while bit < 8 {
            crc = (crc >> 1) ^ (0xEDB8_8320 * (crc & 1));
            bit += 1;
        }
        *entry = crc;
        rest = tail;
        byte += 1;
    }
    table
};

/// The CRC-32 of `bytes`, as `zlib.crc32` computes it.
#[must_use]
pub fn crc32(bytes: &[u8]) -> u32 {
    !bytes.iter().fold(u32::MAX, |crc, &byte| {
        let [low, ..] = crc.to_le_bytes();
        // A `u8` is always inside the table.
        let entry = CRC_TABLE.get(usize::from(low ^ byte)).copied();
        entry.unwrap_or_default() ^ (crc >> 8)
    })
}

/// Whether `c` is one of the 29 characters `str.split()` splits on. The list is written out, so
/// it follows no Unicode version; a test compares it with the running interpreter's.
#[must_use]
pub const fn is_py_space(c: char) -> bool {
    matches!(
        c,
        '\t'..='\r'
            | '\u{1c}'..=' '
            | '\u{85}'
            | '\u{a0}'
            | '\u{1680}'
            | '\u{2000}'..='\u{200a}'
            | '\u{2028}'
            | '\u{2029}'
            | '\u{202f}'
            | '\u{205f}'
            | '\u{3000}'
    )
}

/// The checks of [`encode_text`], for a caller that hands it one chunk of rows at a time and
/// must refuse the whole call before it writes anything.
///
/// # Errors
///
/// [`EngineError::Vocab`] unless `vocab` is from 2 to 2**31; [`EngineError::Size`] unless
/// `out_len` is `rows * length`.
pub fn check_encode_text(
    rows: usize,
    vocab: u32,
    length: usize,
    out_len: usize,
) -> Result<(), EngineError> {
    if !(2..=MAX_VOCAB).contains(&vocab) {
        return Err(EngineError::Vocab);
    }
    if rows.checked_mul(length) != Some(out_len) {
        return Err(EngineError::Size);
    }
    Ok(())
}

/// The ids of the tokens of `text`, in order: what [`encode_text`] writes into a row, for a
/// caller that places them itself.
///
/// # Errors
///
/// [`EngineError::Vocab`] unless `vocab` is from 2 to 2**31.
pub fn token_ids(text: &str, vocab: u32) -> Result<impl Iterator<Item = i32> + '_, EngineError> {
    if !(2..=MAX_VOCAB).contains(&vocab) {
        return Err(EngineError::Vocab);
    }
    Ok(ids_of(text, vocab))
}

/// [`token_ids`] of a `vocab` already checked.
fn ids_of(text: &str, vocab: u32) -> impl Iterator<Item = i32> + '_ {
    let tokens = text.split(is_py_space).filter(|token| !token.is_empty());
    // At most `vocab - 1`, which is below 2**31: the sign bit is never set.
    tokens.map(move |token| (crc32(token.as_bytes()) % (vocab - 1) + 1).cast_signed())
}

/// Writes into `out`, `length` items per text, the ids of each text's first `length` tokens.
/// `out` is zeroed by the caller: an item past a row's last token is not touched, so 0 pads.
///
/// The bindings do not call this: they use [`token_ids`] and [`pack_ids`], so as to hold no
/// padding. It is the reference those are checked against (the crate's tests, the fuzz target);
/// the wheel's own tests check the path that ships.
///
/// # Errors
///
/// As [`check_encode_text`]; `out` is then untouched.
pub fn encode_text(
    texts: &[&str],
    vocab: u32,
    length: usize,
    out: &mut [i32],
) -> Result<(), EngineError> {
    check_encode_text(texts.len(), vocab, length, out.len())?;
    // A `length` of 0 leaves `out` empty, and a chunk size of 0 is not allowed.
    for (text, row) in texts.iter().zip(out.chunks_exact_mut(length.max(1))) {
        for (item, id) in row.iter_mut().zip(ids_of(text, vocab)) {
            *item = id;
        }
    }
    Ok(())
}

/// A stretch of packed ids: `len` of them, which go to `at..at + len` of `out`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Run {
    /// The index in `out` of the first.
    pub at: usize,
    /// How many.
    pub len: usize,
}

/// Packs the ids of `rows` (each with the place of its first item in `out`) one after another
/// into `ids`, at most `room` of them, so that a caller holds no padding and never a whole long
/// row; `runs` says where they go, full neighbouring rows as one run. `open` keeps the row that
/// did not end, from one call to the next. `false` once every row is packed.
pub fn pack_ids<I: Iterator<Item = i32>>(
    rows: &mut impl Iterator<Item = (usize, I)>,
    open: &mut Option<(usize, I)>,
    room: usize,
    ids: &mut Vec<i32>,
    runs: &mut Vec<Run>,
) -> bool {
    ids.clear();
    runs.clear();
    // No room at all would never end.
    let room = room.max(1);
    while ids.len() < room {
        let Some((at, row)) = open else {
            *open = rows.next();
            if open.is_none() {
                return false;
            }
            continue;
        };
        let wanted = room - ids.len();
        let had = ids.len();
        row.by_ref().take(wanted).for_each(|id| ids.push(id));
        let len = ids.len() - had;
        match runs.last_mut() {
            Some(run) if run.at + run.len == *at => run.len += len,
            _ if len > 0 => runs.push(Run { at: *at, len }),
            _ => {}
        }
        *at += len;
        if len < wanted {
            *open = None;
        }
    }
    true
}
