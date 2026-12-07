//! ring (C and assembly), tokio and rustls from the lock.
use ring::digest;

#[test]
fn sha256() {
    let d = digest::digest(&digest::SHA256, b"abc");
    let hex: String = d.as_ref().iter().map(|b| format!("{b:02x}")).collect();
    assert_eq!(hex, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    assert!(!rustls::DEFAULT_VERSIONS.is_empty());
}

#[tokio::test]
async fn runtime() {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    assert!(listener.local_addr().unwrap().port() > 0);
}
