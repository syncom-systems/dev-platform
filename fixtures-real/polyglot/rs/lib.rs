//! A digest with ring (C and assembly through its build script) and serde.
use ring::digest;
use serde::Serialize;

/// The SHA-256 of a message, named.
#[derive(Serialize)]
pub struct Named {
    /// What was hashed.
    pub name: String,
    /// The digest, in hex.
    pub sha256: String,
}

/// Hashes `data` and names the result.
#[must_use]
pub fn named(name: &str, data: &[u8]) -> Named {
    let d = digest::digest(&digest::SHA256, data);
    Named {
        name: name.to_owned(),
        sha256: d.as_ref().iter().map(|b| format!("{b:02x}")).collect(),
    }
}

/// The record as JSON.
///
/// # Panics
/// Never: the record has only strings.
#[must_use]
pub fn json(n: &Named) -> String {
    serde_json::to_string(n).expect("strings serialize")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn abc() {
        let n = named("abc", b"abc");
        assert_eq!(
            n.sha256,
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        assert!(json(&n).contains("\"name\":\"abc\""));
    }
}
