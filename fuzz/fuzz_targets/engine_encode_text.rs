//! `encode_text` on arbitrary texts and numbers: it returns, refuses exactly the vocabularies
//! outside 2 to 2**31, and writes every item: the ids of the tokens, then 0.
#![no_main]

use dagnam_engine::{EngineError, encode_text, is_py_space};
use libfuzzer_sys::fuzz_target;

/// The most texts one input holds, and one past the longest row: enough to reach every branch,
/// small enough that a run does not spend its time on zeros.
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
        let (ids, padding) = row.split_at(tokens);
        assert!(
            ids.iter().all(|&id| id > 0 && id.cast_unsigned() < vocab),
            "an id outside 1..vocab"
        );
        assert!(padding.iter().all(|&id| id == 0), "padding is not 0");
    }
});
