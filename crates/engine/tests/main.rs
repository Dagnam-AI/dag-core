//! The one integration-test binary of the engine.

#[test]
fn the_engine_api_version_is_one() {
    assert_eq!(dagnam_engine::engine_api(), 1);
}
