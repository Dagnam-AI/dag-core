use std::hint::black_box;
use std::sync::mpsc;
use std::time::Duration;

use dagnam_engine::{
    EngineError, Run, check_encode_text, crc32, encode_text, is_py_space, pack_ids, token_ids,
};
use serde::Deserialize;

use super::{assert_linear, quickest};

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
        let mut out = vec![0; texts.len() * case.length];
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
fn token_ids_are_the_ids_of_a_row_without_its_padding() {
    let mut out = [-1; 5];
    encode_text(&[" a b\u{3000}c "], 20_000, 5, &mut out).unwrap();
    let ids: Vec<i32> = token_ids(" a b\u{3000}c ", 20_000).unwrap().collect();
    assert_eq!(ids, out[..3]);
    // What is past the last token is the caller's.
    assert_eq!(out[3..], [-1, -1]);
    assert!(matches!(token_ids("a", 1), Err(EngineError::Vocab)));
}

/// What [`packed`] gives: `out`, and the runs of every call.
type Packed = (Vec<i32>, Vec<Vec<Run>>);

/// `texts` placed by [`pack_ids`] into an `out` of -1. On a thread of its own, so that a loop
/// that never ends fails the test instead of hanging it. (The test binary's exit ends it.)
fn packed(texts: &'static [&'static str], length: usize, room: usize) -> Packed {
    let (sender, receiver) = mpsc::channel();
    std::thread::spawn(move || sender.send(pack(texts, length, room)));
    receiver
        .recv_timeout(Duration::from_secs(10))
        .expect("pack_ids did not finish")
}

fn pack(texts: &[&str], length: usize, room: usize) -> Packed {
    let mut out = vec![-1; texts.len() * length];
    let mut rows = texts.iter().enumerate().map(|(row, text)| {
        let ids = token_ids(text, 20_000).unwrap();
        (row * length, ids.take(length))
    });
    let (mut open, mut runs, mut calls) = (None, Vec::new(), Vec::new());
    let mut ids = Vec::new();
    loop {
        let more = pack_ids(&mut rows, &mut open, room, &mut ids, &mut runs);
        assert!(ids.len() <= room.max(1));
        let mut rest = ids.as_slice();
        for run in &runs {
            let (part, after) = rest.split_at(run.len);
            out[run.at..run.at + run.len].copy_from_slice(part);
            rest = after;
        }
        calls.push(runs.clone());
        if !more {
            return (out, calls);
        }
    }
}

#[test]
fn packed_ids_land_where_encode_text_writes_them_whatever_the_room() {
    const TEXTS: &[&str] = &["a b c d e", "", "f", "g h i", "j k l", "  "];
    let mut expected = [-1; 18];
    encode_text(TEXTS, 20_000, 3, &mut expected).unwrap();
    for room in [0, 1, 2, 3, 4, 7, 100] {
        assert_eq!(packed(TEXTS, 3, room).0, expected, "room {room}");
    }
}

#[test]
fn full_neighbouring_rows_are_one_run_and_others_are_one_each() {
    let (_, calls) = packed(&["a b", "c d", "e", "", "f g"], 2, 100);
    let run = |at, len| Run { at, len };
    assert_eq!(calls, [vec![run(0, 5), run(8, 2)]]);
    // A row the room cuts goes on where it stopped.
    let (_, calls) = packed(&["a b c"], 3, 2);
    assert_eq!(calls, [vec![run(0, 2)], vec![run(2, 1)]]);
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

#[test]
fn time_is_linear_in_the_text() {
    assert_linear(100_000, |tokens| {
        let text = "token ".repeat(tokens);
        let mut out = vec![0; tokens];
        quickest(|| {
            encode_text(&[&text], 20_000, tokens, &mut out).unwrap();
            black_box(&out);
        })
    });
}
