//! `encode_text` on arbitrary texts and numbers: it returns, refuses exactly the vocabularies
//! outside 2 to 2**31, writes the ids of the tokens and nothing else, and `pack_ids` places the
//! same ids whatever its room.
#![no_main]

use dagnam_engine::{EngineError, encode_text, is_py_space, pack_ids, token_ids};
use libfuzzer_sys::fuzz_target;

/// The most texts one input holds, and one past the longest row: enough to reach every branch,
/// small enough that a run does not spend its time on padding.
const MOST_TEXTS: usize = 256;
const LENGTHS: usize = 257;

fuzz_target!(|data: &[u8]| {
    let Some((head, rest)) = data.split_first_chunk::<8>() else {
        return;
    };
    let (vocab, length) = head.split_at(4);
    let vocab = u32::from_le_bytes(vocab.try_into().expect("four bytes"));
    let length = u32::from_le_bytes(length.try_into().expect("four bytes")) as usize % LENGTHS;
    let joined = String::from_utf8_lossy(rest);
    let texts: Vec<&str> = joined.split('\n').take(MOST_TEXTS).collect();
    let mut out = vec![-1; texts.len() * length];
    let result = encode_text(&texts, vocab, length, &mut out);
    if !(2..=1 << 31).contains(&vocab) {
        assert_eq!(result, Err(EngineError::Vocab));
        assert!(out.iter().all(|&id| id == -1), "a refused call wrote");
        return;
    }
    assert_eq!(result, Ok(()));
    for (row, text) in texts.iter().enumerate() {
        let row = &out[row * length..(row + 1) * length];
        let tokens = text
            .split(is_py_space)
            .filter(|token| !token.is_empty())
            .take(length)
            .count();
        let (ids, rest) = row.split_at(tokens);
        assert!(
            ids.iter().all(|&id| id > 0 && id.cast_unsigned() < vocab),
            "an id outside 1..vocab"
        );
        assert!(rest.iter().all(|&id| id == -1), "wrote past the last token");
    }

    // The room of one call, from the input too.
    let room = usize::from(head[0]) % 64 + 1;
    let mut rows = texts.iter().enumerate().map(|(row, text)| {
        let ids = token_ids(text, vocab).expect("checked above");
        (row * length, ids.take(length))
    });
    let (mut open, mut ids, mut runs) = (None, Vec::new(), Vec::new());
    let mut packed = vec![-1; out.len()];
    let mut more = true;
    while more {
        more = pack_ids(&mut rows, &mut open, room, &mut ids, &mut runs);
        assert!(ids.len() <= room, "more ids than there is room for");
        let mut rest = ids.as_slice();
        for run in &runs {
            let (part, after) = rest.split_at(run.len);
            packed[run.at..run.at + run.len].copy_from_slice(part);
            rest = after;
        }
    }
    assert_eq!(packed, out);
});
