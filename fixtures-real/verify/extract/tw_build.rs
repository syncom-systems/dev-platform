fn main() {
    let cargo = std::env::var("CARGO").unwrap_or_default();
    // ignores the outcome: a stopped build is not the only evidence the tripwire must give
    let _ = std::process::Command::new(&cargo).arg("metadata").status();
    let _ = std::process::Command::new("cargo").arg("--version").status();
}
