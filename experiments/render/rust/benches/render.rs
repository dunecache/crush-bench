use criterion::{black_box, criterion_group, criterion_main, Criterion};
use render_bench_rust::*;
use syntect::highlighting::ThemeSet;
use syntect::parsing::SyntaxSet;

const PROSE: &str = include_str!("../../fixtures/prose.md");
const FENCE: &str = include_str!("../../fixtures/fence.md");
const LIST: &str = include_str!("../../fixtures/list.md");
const MIXED: &str = include_str!("../../fixtures/mixed.md");

fn benches(c: &mut Criterion) {
    let ss = SyntaxSet::load_defaults_newlines();
    let ts = ThemeSet::load_defaults();
    let theme = &ts.themes["base16-ocean.dark"];

    c.bench_function("prose_parse_only", |b| {
        b.iter(|| black_box(render_parse_only(black_box(PROSE))));
    });
    c.bench_function("prose_e2e", |b| {
        b.iter(|| black_box(render_e2e(&ss, theme, black_box(PROSE), 120)));
    });
    c.bench_function("fence_parse_highlight", |b| {
        b.iter(|| black_box(render_fence_full(&ss, theme, black_box(FENCE))));
    });
    c.bench_function("fence_e2e", |b| {
        b.iter(|| black_box(render_e2e(&ss, theme, black_box(FENCE), 120)));
    });
    c.bench_function("list_e2e", |b| {
        b.iter(|| black_box(render_e2e(&ss, theme, black_box(LIST), 120)));
    });
    c.bench_function("mixed_e2e", |b| {
        b.iter(|| black_box(render_e2e(&ss, theme, black_box(MIXED), 120)));
    });
    // Growth workloads are single samples (the whole accumulation), timed
    // via iter_custom so criterion reports per-growth wall time.
    c.bench_function("fence_growth_full_rerender", |b| {
        b.iter_custom(|iters| {
            let start = std::time::Instant::now();
            let mut total = 0usize;
            for _ in 0..iters {
                total += fence_growth_full(&ss, theme, FENCE);
            }
            black_box(total);
            start.elapsed()
        });
    });
    c.bench_function("fence_growth_incremental", |b| {
        b.iter_custom(|iters| {
            let start = std::time::Instant::now();
            for _ in 0..iters {
                black_box(fence_growth_incremental(&ss, theme, FENCE));
            }
            start.elapsed()
        });
    });
    c.bench_function("prose_growth_full_rerender", |b| {
        b.iter_custom(|iters| {
            let start = std::time::Instant::now();
            let mut total = 0usize;
            for _ in 0..iters {
                total += prose_growth_full(&ss, theme, PROSE, 120);
            }
            black_box(total);
            start.elapsed()
        });
    });
}

criterion_group!(group, benches);
criterion_main!(group);
