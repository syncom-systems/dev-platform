//! A Node.js addon: the Rust digest, called from JavaScript.
use napi_derive::napi;

/// The SHA-256 of `text`, in hex.
#[napi]
pub fn sha256_hex(text: String) -> String {
    digest::named("", text.as_bytes()).sha256
}
