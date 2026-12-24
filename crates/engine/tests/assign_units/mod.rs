use std::hint::black_box;

use dagnam_engine::{EngineError, assign_units, unit_fraction};
use serde::Deserialize;

use super::{assert_linear, quickest};

/// The lines `corpus/engine_assign_units.jsonl` holds.
const CASES: usize = 1040;

/// One line of the corpus.
#[derive(Deserialize)]
struct Case {
    prefix: String,
    identity: String,
    unit: String,
}

/// `value` as Python's `float.hex` writes it, for 0 and for normal positive numbers.
fn hex(value: f64) -> String {
    if value == 0.0 {
        return "0x0.0p+0".to_owned();
    }
    let bits = value.to_bits();
    let exponent = i64::try_from(bits >> 52).unwrap() - 1023;
    format!("0x1.{:013x}p{exponent:+}", bits & ((1 << 52) - 1))
}

#[test]
fn every_corpus_case_is_reproduced_to_the_last_bit() {
    let path = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../corpus/engine_assign_units.jsonl"
    );
    let file = std::fs::read_to_string(path).unwrap();
    assert_eq!(file.lines().count(), CASES);
    for line in file.lines() {
        let case: Case = serde_json::from_str(line).unwrap();
        let mut out = [-1.0];
        assign_units(&case.prefix, &[&case.identity], &mut out).unwrap();
        assert_eq!(hex(out[0]), case.unit, "{line}");
    }
}

#[test]
fn a_batch_is_answered_in_order_like_its_rows_alone() {
    let identities = ["0", "1", "", "0"];
    let mut together = [-1.0; 4];
    assign_units("seed\u{1f}", &identities, &mut together).unwrap();
    for (identity, unit) in identities.iter().zip(together) {
        let mut alone = [-1.0];
        assign_units("seed\u{1f}", &[identity], &mut alone).unwrap();
        assert_eq!(unit.to_bits(), alone[0].to_bits(), "{identity:?}");
    }
}

#[test]
fn a_wrong_size_is_refused_and_nothing_is_written() {
    for size in [0, 1, 3] {
        let mut out = vec![7.0; size];
        assert_eq!(
            assign_units("p", &["a", "b"], &mut out),
            Err(EngineError::Identities)
        );
        assert_eq!(out, vec![7.0; size]);
    }
    assert_eq!(assign_units("p", &[], &mut []), Ok(()));
    assert_eq!(
        EngineError::Identities.to_string(),
        "out must hold len(identities) items"
    );
}

#[test]
fn the_fraction_is_rounded_once_and_to_even_as_python_rounds_it() {
    // The expected values are `float.hex(word / 2**64)` in Python.
    for (word, expected) in [
        (0, "0x0.0p+0"),
        (1, "0x1.0000000000000p-64"),
        (1 << 63, "0x1.0000000000000p-1"),
        // Half way between two floats: down to the even one, up to the even one, and above.
        ((1 << 63) + (1 << 10), "0x1.0000000000000p-1"),
        ((1 << 63) + (3 << 10), "0x1.0000000000002p-1"),
        ((1 << 63) + (1 << 10) + 1, "0x1.0000000000001p-1"),
        (u64::MAX, "0x1.0000000000000p+0"),
    ] {
        assert_eq!(hex(unit_fraction(word)), expected, "{word:#x}");
    }
}

#[test]
fn time_is_linear_in_the_rows() {
    assert_linear(20_000, |rows| {
        let identities = vec!["path/to/a/file.png"; rows];
        let mut out = vec![0.0; rows];
        quickest(|| {
            assign_units("42\u{1f}dataset\u{1f}", &identities, &mut out).unwrap();
            black_box(&out);
        })
    });
}
