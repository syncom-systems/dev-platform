//! The overlay's crate has the changed source, and the original crate does not.

#[test]
fn only_the_overlay_subtracts() {
    assert_eq!(demo::add(5, 2), 7);
    assert_eq!(subtracts::add(5, 2), 3);
}
