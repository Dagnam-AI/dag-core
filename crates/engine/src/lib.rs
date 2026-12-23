//! The dataset engine: loops over a whole column of a dataset. No I/O and no Python.
//!
//! One module per function; each writes into a buffer its caller allocated, so a caller can hand
//! in one chunk of rows at a time.
#![forbid(unsafe_code)]

mod assign_units;
mod encode_text;

pub use assign_units::{assign_units, unit_fraction};
pub use encode_text::{
    Run, check_encode_text, crc32, encode_text, is_py_space, pack_ids, token_ids,
};

/// Why a call was refused. No variant and no message holds input.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum EngineError {
    /// `out` does not hold `len(texts) * length` items (or that product does not fit a `usize`).
    Size,
    /// `vocab` is not from 2 to 2**31.
    Vocab,
    /// `out` does not hold one item per identity.
    Identities,
}

impl std::fmt::Display for EngineError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(match self {
            Self::Size => "out must hold len(texts) * length items",
            Self::Vocab => "vocab must be from 2 to 2**31",
            Self::Identities => "out must hold len(identities) items",
        })
    }
}

impl std::error::Error for EngineError {}

/// The binding contract version of the engine, bumped whenever a binding changes meaning.
/// The Python module exports it as `ENGINE_API`.
#[must_use]
pub const fn engine_api() -> u32 {
    1
}
