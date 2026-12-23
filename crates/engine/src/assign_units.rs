//! Split assignment: the fixed number in `[0, 1]` of every row, from its identity alone.
//!
//! The reference is `scripts/gen_engine_corpus.py`: the first 8 bytes of the SHA-256 of
//! `prefix + identity`, as a big-endian integer, divided by `2**64`. Which part of a split a row
//! falls in follows from this number, so it must be the same to the last bit.

use sha2::{Digest, Sha256};

use crate::EngineError;

const TWO_POW_32: f64 = 4_294_967_296.0;
const TWO_POW_64: f64 = 18_446_744_073_709_551_616.0;

/// `word / 2**64`, rounded once, to nearest with ties to even, as Python's `int / int` is.
#[must_use]
pub fn unit_fraction(word: u64) -> f64 {
    let [h0, h1, h2, h3, l0, l1, l2, l3] = word.to_be_bytes();
    let high = f64::from(u32::from_be_bytes([h0, h1, h2, h3]));
    let low = f64::from(u32::from_be_bytes([l0, l1, l2, l3]));
    // Each term is exact (32 bits over a power of two), so the one addition rounds the exact
    // `word / 2**64`, and nothing else rounds.
    high / TWO_POW_32 + low / TWO_POW_64
}

/// Fills `out` with the number of each identity, in order, under `prefix`.
///
/// # Errors
///
/// [`EngineError::Identities`] unless `out` holds one item per identity; it is then untouched.
pub fn assign_units(prefix: &str, identities: &[&str], out: &mut [f64]) -> Result<(), EngineError> {
    if out.len() != identities.len() {
        return Err(EngineError::Identities);
    }
    // The prefix is the same for every row, so it is hashed once.
    let seeded = Sha256::new_with_prefix(prefix);
    for (identity, unit) in identities.iter().zip(out) {
        let digest: [u8; 32] = seeded.clone().chain_update(identity).finalize().into();
        // The first 8 bytes, big-endian.
        let word = digest
            .iter()
            .take(8)
            .fold(0, |word, &byte| word << 8 | u64::from(byte));
        *unit = unit_fraction(word);
    }
    Ok(())
}
