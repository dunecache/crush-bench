//! CLI: render markdown stdin -> stdout (equivalence harness + footprint probe).
//! `noop` arg: exit immediately after linking the same deps a real binary carries.

use std::io::{self, Read, Write};

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "noop") {
        println!("noop");
        return;
    }
    let mut width = 80usize;
    let mut i = 1;
    while i < args.len() {
        if args[i] == "--width" {
            if let Some(v) = args.get(i + 1) {
                width = v.parse().unwrap_or(80);
            }
            i += 2;
        } else {
            i += 1;
        }
    }
    let mut input = String::new();
    io::stdin().read_to_string(&mut input).expect("read stdin");
    let ss = syntect::parsing::SyntaxSet::load_defaults_newlines();
    let ts = syntect::highlighting::ThemeSet::load_defaults();
    let out = render_bench_rust::render_e2e(&ss, &ts.themes["base16-ocean.dark"], &input, width);
    io::stdout().write_all(out.as_bytes()).expect("write stdout");
}
