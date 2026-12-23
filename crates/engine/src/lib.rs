//! The dataset engine: loops over a whole column of a dataset. No I/O and no Python.
#![forbid(unsafe_code)]

/// The binding contract version of the engine, bumped whenever a binding changes meaning.
/// The Python module exports it as `ENGINE_API`.
#[must_use]
pub const fn engine_api() -> u32 {
    1
}
