use std::hint::black_box;
use std::time::{Duration, Instant};

use dagnam_engine::{EngineError, check_encode_text, crc32, encode_text, is_py_space};
use serde::Deserialize;

/// The lines `corpus/engine_encode_text.jsonl` holds, and how many of them only Python can read.
const CASES: usize = 1056;
const PYTHON_ONLY: usize = 2;

/// One line of the corpus.
#[derive(Deserialize)]
struct Case {
    name: String,
    texts: Vec<String>,
    vocab: u32,
    length: usize,
    ids: Vec<Vec<i32>>,
}

#[test]
fn every_corpus_case_is_reproduced() {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../corpus/engine_encode_text.jsonl"
    );
    let file = std::fs::read_to_string(path).unwrap();
    assert_eq!(file.lines().count(), CASES);
    // A lone surrogate is not a Rust string, so those lines are told apart before parsing. A
    // text cannot fake the marker: its quotes are escaped in JSON.
    let lines: Vec<&str> = file
        .lines()
        .filter(|line| !line.contains("\"python_only\": true"))
        .collect();
    assert_eq!(lines.len(), CASES - PYTHON_ONLY);
    for line in lines {
        let case: Case = serde_json::from_str(line).unwrap();
        let texts: Vec<&str> = case.texts.iter().map(String::as_str).collect();
        // Not zeros: every item, padding included, has to be written.
        let mut out = vec![-1; texts.len() * case.length];
        encode_text(&texts, case.vocab, case.length, &mut out).unwrap();
        assert_eq!(out, case.ids.concat(), "{}", case.name);
    }
}

#[test]
fn a_wrong_size_is_refused_and_nothing_is_written() {
    for size in [0, 3, 5] {
        let mut out = vec![7; size];
        assert_eq!(
            encode_text(&["a b", "c"], 100, 2, &mut out),
            Err(EngineError::Size)
        );
        assert_eq!(out, vec![7; size]);
    }
}

#[test]
fn rows_times_length_that_overflows_is_refused() {
    // Twice this wraps to 0, the length of the empty buffer.
    let length = usize::MAX / 2 + 1;
    assert_eq!(
        encode_text(&["a", "b"], 100, length, &mut []),
        Err(EngineError::Size)
    );
}

#[test]
fn the_vocabulary_is_from_2_to_2_to_the_31() {
    for vocab in [0, 1, (1 << 31) + 1, u32::MAX] {
        // Read before the size, which is wrong here too.
        assert_eq!(check_encode_text(1, vocab, 1, 0), Err(EngineError::Vocab));
        let mut out = [7];
        assert_eq!(
            encode_text(&["a"], vocab, 1, &mut out),
            Err(EngineError::Vocab)
        );
        assert_eq!(out, [7]);
    }
    for vocab in [2, 1 << 31] {
        assert_eq!(check_encode_text(3, vocab, 4, 12), Ok(()));
    }
}

#[test]
fn a_length_of_0_or_no_texts_writes_nothing() {
    assert_eq!(encode_text(&["a b"], 100, 0, &mut []), Ok(()));
    assert_eq!(encode_text(&[], 100, 8, &mut []), Ok(()));
}

#[test]
fn the_refusals_name_the_rule() {
    assert_eq!(
        EngineError::Size.to_string(),
        "out must hold len(texts) * length items"
    );
    assert_eq!(
        EngineError::Vocab.to_string(),
        "vocab must be from 2 to 2**31"
    );
}

#[test]
fn crc32_is_zlibs() {
    assert_eq!(crc32(b""), 0);
    assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
}

#[test]
fn there_are_29_separators_and_a_zero_width_space_is_not_one() {
    let found = ('\0'..=char::MAX).filter(|&c| is_py_space(c)).count();
    assert_eq!(found, 29);
    assert!(!is_py_space('\u{200b}'));
}

/// The quickest of three runs over one text of `tokens` tokens, all of them kept.
fn timed(tokens: usize) -> Duration {
    let text = "token ".repeat(tokens);
    let mut out = vec![0; tokens];
    (0..3)
        .map(|_| {
            let start = Instant::now();
            encode_text(&[&text], 20_000, tokens, &mut out).unwrap();
            black_box(&out);
            start.elapsed()
        })
        .min()
        .unwrap()
}

#[test]
fn time_is_linear_in_the_text() {
    const SMALL: usize = 100_000;
    let small = timed(SMALL);
    // Twice the room a linear run needs; a quadratic one takes 16 times as long at 4x. A loaded
    // machine can spoil one attempt, not three.
    let linear = (0..3).any(|_| timed(2 * SMALL) < small * 4 && timed(4 * SMALL) < small * 8);
    assert!(linear, "1x took {small:?}, and 2x or 4x grew faster");
}
