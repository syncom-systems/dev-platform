//! What `dp_rust_compile_facts` writes about real compiles.

use std::collections::BTreeSet;

/// The lines of one kind, each split into its fields (no field here holds a space or an escape).
fn facts(variable: &str, kind: &str) -> Vec<Vec<String>> {
    let path = std::env::var(variable).expect("set by the build");
    let text = std::fs::read_to_string(path).expect("the facts");
    text.lines()
        .map(|line| {
            line.split(' ')
                .map(|f| f.trim_matches('"').to_string())
                .collect::<Vec<_>>()
        })
        .filter(|fields| fields[0] == kind)
        .collect()
}

#[test]
fn the_crate_is_compiled_for_the_host_as_a_tool_and_for_the_platform() {
    let compiles: Vec<_> = facts("DEMO", "action")
        .into_iter()
        .filter(|a| a[6] == "Rustc")
        .collect();
    let configurations: BTreeSet<_> = compiles.iter().map(|a| a[3].clone()).collect();
    assert_eq!(configurations.len(), 3, "{compiles:?}");
    assert_eq!(
        compiles.iter().filter(|a| a[4] == "exec").count(),
        1,
        "{compiles:?}"
    );
    assert!(
        compiles
            .iter()
            .all(|a| a[2] == "@@//rs:demo" && a[5] == "demo"),
        "{compiles:?}"
    );
    let argv = facts("DEMO", "argv");
    let optimized: BTreeSet<_> = argv
        .iter()
        .filter(|a| a[3] == "--codegen=opt-level=3")
        .map(|a| a[1].clone())
        .collect();
    assert!(
        compiles
            .iter()
            .any(|a| a[4] == "target" && optimized.contains(&a[1])),
        "no compile for the platform: {optimized:?}"
    );
}

#[test]
fn a_compile_has_its_command_line_and_its_inputs() {
    for compile in facts("DEMO", "action") {
        let of = |kind: &str| -> Vec<Vec<String>> {
            facts("DEMO", kind)
                .into_iter()
                .filter(|f| f[1] == compile[1])
                .collect()
        };
        let argv = of("argv");
        assert!(argv.iter().any(|a| a[3] == "--crate-name=demo"), "{argv:?}");
        assert!(argv.iter().any(|a| a[3] == "rs/src/lib.rs"), "{argv:?}");
        let inputs = of("input");
        assert!(
            inputs.iter().any(|i| i[2] == "rs/src/lib.rs"
                && i[3] == "source"
                && i[4] == "@@//rs:src/lib.rs"),
            "{inputs:?}"
        );
    }
}

#[test]
fn an_action_that_reads_the_sources_is_listed() {
    let readers: BTreeSet<_> = facts("DEMO", "reader")
        .iter()
        .map(|r| (r[1].clone(), r[4].clone()))
        .collect();
    assert!(
        readers.contains(&("@@//facts:reader".to_string(), "Genrule".to_string())),
        "{readers:?}"
    );
    assert!(
        readers.contains(&("@@//rs:demo".to_string(), "Rustc".to_string())),
        "{readers:?}"
    );
}

#[test]
fn a_crate_behind_either_kind_of_dictionary_is_found() {
    for variable in ["ALIASED", "KEYED"] {
        let argv = facts(variable, "argv");
        assert!(
            argv.iter().any(|a| a[3] == "--cfg=seeded"),
            "{variable}: {argv:?}"
        );
        let compiled: BTreeSet<_> = facts(variable, "action")
            .iter()
            .map(|a| a[5].clone())
            .collect();
        assert_eq!(
            compiled,
            BTreeSet::from(["subtracts".to_string()]),
            "{variable}"
        );
    }
}
