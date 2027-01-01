//! Prints the digest record of its first argument.
fn main() {
    let arg = std::env::args().nth(1).unwrap_or_default();
    println!("{}", digest::json(&digest::named(&arg, arg.as_bytes())));
}
