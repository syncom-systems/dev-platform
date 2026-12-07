//! The platform's UniFFI binding generator (ADR 0029 decision 6): library mode from the compiled library's
//! metadata only. Built from the project's locked `uniffi_bindgen` without its `cargo-metadata` feature, so it
//! never runs Cargo.
//!
//! usage: uniffi_bindgen <kotlin|python|swift> <library> <out-dir> [<uniffi.toml>]

use uniffi_bindgen::bindings::{generate, GenerateOptions, TargetLanguage};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.len() < 3 || args.len() > 4 {
        eprintln!("usage: uniffi_bindgen <kotlin|python|swift> <library> <out-dir> [<uniffi.toml>]");
        std::process::exit(2);
    }
    let language = match args[0].as_str() {
        "kotlin" => TargetLanguage::Kotlin,
        "python" => TargetLanguage::Python,
        "swift" => TargetLanguage::Swift,
        other => {
            eprintln!("dev-platform uniffi_bindgen: unsupported language {other}");
            std::process::exit(2);
        }
    };
    let options = GenerateOptions {
        languages: vec![language],
        source: args[1].clone().into(),
        out_dir: args[2].clone().into(),
        config_override: args.get(3).map(|c| c.clone().into()),
        format: false,
        ..Default::default()
    };
    if let Err(e) = generate(options) {
        eprintln!("dev-platform uniffi_bindgen: {e:#}");
        std::process::exit(1);
    }
}
