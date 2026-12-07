//! ring's C and assembly, cross-compiled.

/// SHA-256 of `data` through ring.
pub fn digest(data: &[u8]) -> Vec<u8> {
    ring::digest::digest(&ring::digest::SHA256, data).as_ref().to_vec()
}
