//! The one integration-test binary of the engine: corpus cases and properties.
// Test binary: failing loudly is the point, and clippy.toml does not cover helper functions.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::indexing_slicing
)]

use std::time::{Duration, Instant};

mod assign_units;
mod encode_text;
// The 1 GiB heap cap of the hygiene tests: one file, so there is one cap to keep right.
#[path = "../../hygiene/tests/guard/mod.rs"]
pub mod guard;

#[global_allocator]
static ALLOCATOR: guard::Capped = guard::Capped;

#[test]
fn the_engine_api_version_is_one() {
    assert_eq!(dagnam_engine::engine_api(), 1);
}

/// The quickest of three runs.
fn quickest(mut run: impl FnMut()) -> Duration {
    (0..3)
        .map(|_| {
            let start = Instant::now();
            run();
            start.elapsed()
        })
        .min()
        .unwrap()
}

/// Fails unless the time `timed` reports grows with its size, at 1x, 2x and 4x of `small`.
fn assert_linear(small: usize, timed: impl Fn(usize) -> Duration) {
    let once = timed(small);
    // Twice the room a linear run needs; a quadratic one takes 16 times as long at 4x. A loaded
    // machine can spoil one attempt, not three.
    let linear = (0..3).any(|_| timed(2 * small) < once * 4 && timed(4 * small) < once * 8);
    assert!(linear, "1x took {once:?}, and 2x or 4x grew faster");
}
