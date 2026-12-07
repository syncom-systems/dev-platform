//! A crate added after the first lock.
#[test]
fn formats() {
    assert_eq!(itoa::Buffer::new().format(42u32), "42");
}
