#!/usr/bin/env python3
"""Track B: Go-vs-Rust component experiment runner (markdown rendering).

Runs:
  - Go benchmarks in experiments/render/go (testing.B, benchmem)
  - Rust criterion benches in experiments/render/rust (estimates harvested)
  - noop footprint probes for both binaries (wait4 peak RSS + size)

Output equivalence is a separate gate (scripts/equivalence.py); timing a
renderer whose output diverges is reported, not hidden — run equivalence
first in CI pipelines.
"""
import argparse
import glob
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchlib  # noqa: E402
import gen_fixtures  # noqa: E402

ROOT = benchlib.ROOT
GO_DIR = os.path.join(ROOT, "experiments", "render", "go")
RUST_DIR = os.path.join(ROOT, "experiments", "render", "rust")

GO_SINGLE = ("BenchmarkGlamourProse|BenchmarkGlamourFenceFull|"
             "BenchmarkGlamourList2000|BenchmarkGlamourMixed|"
             "BenchmarkGoldmarkParseWalkProse|BenchmarkChromaHighlightFenceOnce")
GO_GROWTH = "BenchmarkGlamourFenceGrowth|BenchmarkGlamourProseGrowth"


def clean_env():
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    env["CGO_ENABLED"] = "0"
    return env


def go_bench_series(cfg, profile):
    series = []
    env = clean_env()
    count = 3 if profile == "light" else 5
    runs = [(GO_SINGLE, "5x" if profile == "full" else "3x", count),
            (GO_GROWTH, "1x", 1)]
    for pattern, benchtime, cnt in runs:
        argv = ["go", "test", "-run", "^$", "-bench", pattern,
                "-benchtime", benchtime, "-benchmem", f"-count={cnt}", "."]
        try:
            r = subprocess.run(argv, cwd=GO_DIR, env=env,
                               capture_output=True, text=True, timeout=1800)
            text = r.stdout + r.stderr
        except Exception as exc:
            series.append(benchlib.series(
                "B", "markdown-go", pattern, "full_render", "wall_time_ms",
                "testing.B", "ms", [], {**cfg, "min_reps_ok": 1},
                failure={"reason": f"runner_error: {exc}"}))
            continue
        if r.returncode != 0:
            series.append(benchlib.series(
                "B", "markdown-go", pattern, "full_render", "wall_time_ms",
                "testing.B", "ms", [], {**cfg, "min_reps_ok": 1},
                failure={"reason": "go_bench_failed", "exit_code": r.returncode,
                         "log_sha256": benchlib.sha256_bytes(text.encode())}))
            continue
        for name, entries in benchlib.parse_go_bench_output(text).items():
            for metric, key, conv, unit in (
                    ("wall_time_ms", "ns_per_op", 1e-6, "ms"),
                    ("alloc_bytes_per_op", "b_per_op", 1.0, "B"),
                    ("allocs_per_op", "allocs_per_op", 1.0, "count")):
                values = [e[key] * conv for e in entries if e[key] is not None]
                if values:
                    series.append(benchlib.series(
                        "B", "markdown-go", name, "full_render", metric,
                        "testing.B", unit, values, cfg,
                        notes={"benchtime": benchtime, "package": "."}))
    return series


def rust_bench_series(cfg, profile):
    series = []
    env = clean_env()
    sample_size = "20" if profile == "light" else "50"
    bench_time = "2" if profile == "light" else "5"
    argv = ["cargo", "bench", "--bench", "render", "--locked",
            "--", "--sample-size", sample_size,
            "--measurement-time", bench_time, "--warm-up-time", "1"]
    try:
        r = subprocess.run(argv, cwd=RUST_DIR, env=env,
                           capture_output=True, text=True, timeout=1800)
        if r.returncode != 0:
            return [benchlib.series(
                "B", "markdown-rust", "criterion_render", "full_render",
                "wall_time_ms", "criterion", "ms", [],
                {**cfg, "min_reps_ok": 1},
                failure={"reason": "cargo_bench_failed",
                         "exit_code": r.returncode,
                         "log_sha256": benchlib.sha256_bytes(
                             (r.stdout + r.stderr).encode())})]
    except Exception as exc:
        return [benchlib.series(
            "B", "markdown-rust", "criterion_render", "full_render",
            "wall_time_ms", "criterion", "ms", [], {**cfg, "min_reps_ok": 1},
            failure={"reason": f"runner_error: {exc}"})]

    estimates = glob.glob(os.path.join(
        RUST_DIR, "target", "criterion", "*", "new", "estimates.json"))
    for path in estimates:
        bench_id = path.split(os.sep)[-3]
        with open(path) as f:
            est = json.load(f)
        median_s = est.get("median", {}).get("point_estimate")
        mean_s = est.get("mean", {}).get("point_estimate")
        if median_s is None:
            continue
        # Criterion aggregates raw samples internally; we record its
        # median/mean point estimates as the series values (n = sample size
        # requested). Raw per-iteration samples are not exported by
        # criterion 0.5 estimates.json — noted in methodology.
        values = [median_s * 1000.0]
        sub_cfg = {**cfg, "min_reps_ok": 1}
        series.append(benchlib.series(
            "B", "markdown-rust", bench_id, "full_render", "wall_time_ms",
            "criterion", "ms", values, sub_cfg,
            notes={"criterion_median_ms": median_s * 1000.0,
                   "criterion_mean_ms": (mean_s * 1000.0 if mean_s else None),
                   "sample_size_requested": int(sample_size),
                   "raw_samples": "not_exported_by_criterion_estimates"}))
    return series


def footprint_series(cfg, go_noop, rust_bin, reps):
    series = []
    for label, argv in (("markdown-go", [go_noop]),
                        ("markdown-rust", [rust_bin, "noop"])):
        if not os.path.exists(argv[0]):
            series.append(benchlib.series(
                "B", label, "noop_footprint", "binary", "peak_rss_kib",
                "wait4_rusage", "KiB", [], {**cfg, "min_reps_ok": 1},
                failure={"reason": "binary_not_built"}))
            continue
        r = benchlib.measure_process(argv, warmup=1, reps=reps)
        for metric, key, unit in (("wall_time_ms", "wall_ms", "ms"),
                                  ("peak_rss_kib", "peak_rss_kib", "KiB")):
            values = [rep[key] for rep in r["reps"]]
            series.append(benchlib.series(
                "B", label, "noop_footprint", "binary", metric,
                "wait4_rusage", unit, values, cfg,
                notes={"size_bytes": os.path.getsize(argv[0]),
                       "sha256": benchlib.sha256_file(argv[0])}))
    return series


def build_noops():
    env = clean_env()
    go_out = os.path.join(ROOT, "build", "noop-go")
    os.makedirs(os.path.dirname(go_out), exist_ok=True)
    subprocess.run(["go", "build", "-o", go_out, "./cmd/noop"],
                   cwd=GO_DIR, env=env, check=True,
                   capture_output=True, text=True)
    subprocess.run(["cargo", "build", "--release", "--bin", "render"],
                   cwd=RUST_DIR, env=env, check=True,
                   capture_output=True, text=True)
    rust_bin = os.path.join(RUST_DIR, "target", "release", "render")
    return go_out, rust_bin


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--profile", choices=["light", "full"], default="light")
    ap.add_argument("--skip-rust", action="store_true")
    ap.add_argument("--skip-go", action="store_true")
    args = ap.parse_args()

    cfg = benchlib.load_regression_cfg()
    fixtures = gen_fixtures.generate()
    config = {
        "profile": args.profile,
        "fixtures": {k: {"bytes": v["bytes"],
                         "sha256": benchlib.sha256_file(v["path"])}
                     for k, v in fixtures.items()},
        "gomaxprocs": os.environ.get("GOMAXPROCS", "runner_default"),
    }
    envelope = benchlib.collect_envelope("component", config)

    all_series = []
    if not args.skip_go:
        all_series += go_bench_series(cfg, args.profile)
    if not args.skip_rust:
        all_series += rust_bench_series(cfg, args.profile)
    try:
        go_noop, rust_bin = build_noops()
        all_series += footprint_series(cfg, go_noop, rust_bin,
                                       reps=3 if args.profile == "light" else 7)
    except Exception as exc:
        all_series.append(benchlib.series(
            "B", "markdown", "noop_footprint", "binary", "peak_rss_kib",
            "wait4_rusage", "KiB", [], {**cfg, "min_reps_ok": 1},
            failure={"reason": f"noop_build_failed: {exc}"}))

    path = benchlib.write_result(envelope, all_series, args.out)
    ok = sum(1 for s in all_series if s["status"] == "ok")
    print(f"wrote {path}: {len(all_series)} series, {ok} ok")


if __name__ == "__main__":
    main()
