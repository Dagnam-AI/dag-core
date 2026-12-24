//! `assign_units` on an arbitrary prefix, identities and size: it returns, refuses exactly a
//! wrong size, and each number is that of `prefix + identity`, in `[0, 1]`.
#![no_main]

use dagnam_engine::{EngineError, assign_units};
use libfuzzer_sys::fuzz_target;

/// The most identities one input holds.
const MOST_IDENTITIES: usize = 256;

fuzz_target!(|data: &[u8]| {
    let Some((&extra, rest)) = data.split_first() else {
        return;
    };
    let joined = String::from_utf8_lossy(rest);
    let mut lines = joined.split('\n');
    let prefix = lines.next().unwrap_or_default();
    let identities: Vec<&str> = lines.take(MOST_IDENTITIES).collect();
    // Most inputs have the right size; the rest are short or long by a few.
    let size = match extra {
        0..=3 => identities.len().saturating_sub(usize::from(extra) + 1),
        4..=7 => identities.len() + usize::from(extra) - 3,
        _ => identities.len(),
    };
    let mut out = vec![-1.0; size];
    let result = assign_units(prefix, &identities, &mut out);
    if size != identities.len() {
        assert_eq!(result, Err(EngineError::Identities));
        assert!(out.iter().all(|&unit| unit == -1.0), "a refused call wrote");
        return;
    }
    assert_eq!(result, Ok(()));
    // The prefix is hashed once and reused: the same as hashing each whole message.
    let messages: Vec<String> = identities
        .iter()
        .map(|id| format!("{prefix}{id}"))
        .collect();
    let messages: Vec<&str> = messages.iter().map(String::as_str).collect();
    let mut whole = vec![-1.0; messages.len()];
    assert_eq!(assign_units("", &messages, &mut whole), Ok(()));
    assert_eq!(out, whole);
    assert!(out.iter().all(|unit| (0.0..=1.0).contains(unit)));
});
