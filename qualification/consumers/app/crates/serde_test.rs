//! Locked crates, built without Cargo.
use serde::{Deserialize, Serialize};

#[derive(Serialize, Deserialize, Debug, PartialEq)]
struct Point {
    x: i32,
    y: i32,
}

#[test]
fn round_trip() {
    let p = Point { x: 1, y: 2 };
    let s = serde_json::to_string(&p).unwrap();
    assert_eq!(serde_json::from_str::<Point>(&s).unwrap(), p);
    assert!(unsafe { libc::getpid() } > 0);
    assert!(std::env::var_os("CARGO").is_none());
}
