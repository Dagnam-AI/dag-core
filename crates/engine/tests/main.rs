//! The one integration-test binary of the engine: corpus cases and properties.
// Test binary: failing loudly is the point, and clippy.toml does not cover helper functions.
#![allow(
    clippy::unwrap_used,
    clippy::expect_used,
    clippy::panic,
    clippy::indexing_slicing
)]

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
