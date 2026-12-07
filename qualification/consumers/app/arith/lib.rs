//! A UniFFI component with procedural-macro bindings.

uniffi::setup_scaffolding!("arith");

/// The sum of `a` and `b`.
#[uniffi::export]
pub fn add(a: u64, b: u64) -> u64 {
    a + b
}

/// A greeting record.
#[derive(uniffi::Record)]
pub struct Greeting {
    /// Who is greeted.
    pub name: String,
    /// How many times.
    pub times: u32,
}

/// Renders a greeting.
#[uniffi::export]
pub fn greet(g: Greeting) -> String {
    format!("hello {}", g.name).repeat(g.times as usize)
}
