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

# $-anchored: "BenchmarkGlamourProse" alone also matches *ProseGrowth
# (a ~minute-per-op bench) — that collision timed out CI at 1800s.
GO_SINGLE = ("BenchmarkGlamourProse$|BenchmarkGlamourFenceFull$|"
             "BenchmarkGlamourList2000$|BenchmarkGlamourMixed$|"
             "BenchmarkGoldmarkParseWalkProse$|BenchmarkChromaHighlightFenceOnce$")
GO_GROWTH = "BenchmarkGlamourFenceGrowth|BenchmarkGlamourProseGrowth"


def clean_env():
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    env["CGO_ENABLED"] = "0"
    env["GOEXPERIMENT"] = "greenteagc"
    return env


def go_bench_series(cfg, profile):
    series = []
    env = clean_env()
    count = 5  # both profiles meet min_reps_ok=5; profile differs in benchtime/sample-size
    runs = [(GO_SINGLE, "5x" if profile == "full" else "3x", count, cfg),
            (GO_GROWTH, "1x", 1, {**cfg, "min_reps_ok": 1})]
    for pattern, benchtime, cnt, run_cfg in runs:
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
                        "testing.B", unit, values, run_cfg,
                        notes={"benchtime": benchtime, "package": ".",
                               "single_shot_workload": cnt == 1}))
                else:
                    series.append(benchlib.series(
                        "B", "markdown-go", name, "full_render", metric,
                        "testing.B", unit, [], {**cfg, "min_reps_ok": 1},
                        failure={"reason": "metric_unavailable_in_bench_output"},
                        notes={"benchtime": benchtime, "package": "."}))
    return series


RUST_BENCH_IDS = [
    "prose_parse_only", "prose_e2e", "fence_parse_highlight", "fence_e2e",
    "list_e2e", "mixed_e2e", "fence_growth_full_rerender",
    "fence_growth_incremental", "prose_growth_full_rerender",
]


def rust_bench_series(cfg, profile):
    series = []
    env = clean_env()
    # Fresh output dir: never harvest stale estimates from previous runs (M13).
    crit_dir = os.path.join(RUST_DIR, "target", "criterion")
    subprocess.run(["rm", "-rf", crit_dir], capture_output=True)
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

    for bench_id in sorted(RUST_BENCH_IDS):
        sample_path = os.path.join(crit_dir, bench_id, "new", "sample.json")
        est_path = os.path.join(crit_dir, bench_id, "new", "estimates.json")
        notes = {"sample_size_requested": int(sample_size),
                 "instrument_detail": "criterion per-sample times / iters from sample.json"}
        if os.path.exists(est_path):
            try:
                with open(est_path) as f:
                    est = json.load(f)
                if est.get("median", {}).get("point_estimate") is not None:
                    notes["criterion_median_ms"] = est["median"]["point_estimate"] * 1000.0
                if est.get("mean", {}).get("point_estimate") is not None:
                    notes["criterion_mean_ms"] = est["mean"]["point_estimate"] * 1000.0
            except Exception:
                pass
        if not os.path.exists(sample_path):
            series.append(benchlib.series(
                "B", "markdown-rust", bench_id, "full_render", "wall_time_ms",
                "criterion", "ms", [], {**cfg, "min_reps_ok": 1},
                failure={"reason": "criterion_samples_missing"}, notes=notes))
            continue
        with open(sample_path) as f:
            sample = json.load(f)
        times = sample.get("times") or []
        iters = sample.get("iters") or []
        # criterion sample.json `times` are NANOSECONDS per sample batch;
        # per-iteration ms = t / iters / 1e6. For iter_custom growth benches
        # iters=1 per sample so this is whole-growth time — correct.
        # Criterion already rejects outliers internally (tukey), so our
        # IQR invalidation is disabled for this instrument (flags kept).
        values = [t / i / 1e6 for t, i in zip(times, iters) if i and i > 0]
        crit_cfg = {**cfg, "outlier_invalid_fraction": 1.0}
        series.append(benchlib.series(
            "B", "markdown-rust", bench_id, "full_render", "wall_time_ms",
            "criterion", "ms", values, crit_cfg, notes=notes))
    return series


def footprint_series(cfg, go_noop, rust_bin, reps):
    series = []
    for label, argv in (("markdown-go", [go_noop]),
                        ("markdown-rust", [rust_bin, "noop"])):
        if not argv[0] or not os.path.exists(argv[0]):
            series.append(benchlib.series(
                "B", label, "noop_footprint", "binary", "peak_rss_kib",
                "wait4_rusage", "KiB", [], {**cfg, "min_reps_ok": 1},
                failure={"reason": "binary_not_built"}))
            continue
        r = benchlib.measure_process(argv, warmup=1, reps=reps)
        fail = None
        if r["failure"] is not None:
            fail = {"reason": "process_failed_or_timeout", "detail": str(r["failure"])}
        partial = len(r["reps"]) < reps
        for metric, key, unit in (("wall_time_ms", "wall_ms", "ms"),
                                  ("peak_rss_kib", "peak_rss_kib", "KiB")):
            values = [rep[key] for rep in r["reps"]]
            series.append(benchlib.series(
                "B", label, "noop_footprint", "binary", metric,
                "wait4_rusage", unit, values, cfg, failure=fail,
                notes={"size_bytes": os.path.getsize(argv[0]),
                       "sha256": benchlib.sha256_file(argv[0]),
                       "partial_reps": partial}))
    return series


def build_noops():
    env = clean_env()
    go_out, rust_bin = None, None
    try:
        go_out = os.path.join(ROOT, "build", "noop-go")
        os.makedirs(os.path.dirname(go_out), exist_ok=True)
        subprocess.run(["go", "build", "-o", go_out, "./cmd/noop"],
                       cwd=GO_DIR, env=env, check=True,
                       capture_output=True, text=True)
    except Exception as exc:
        print(f"go noop build failed: {exc}", file=sys.stderr)
    try:
        subprocess.run(["cargo", "build", "--release", "--bin", "render"],
                       cwd=RUST_DIR, env=env, check=True,
                       capture_output=True, text=True)
        rust_bin = os.path.join(RUST_DIR, "target", "release", "render")
    except Exception as exc:
        print(f"rust render build failed: {exc}", file=sys.stderr)
    return go_out, rust_bin


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    ap.add_argument("--profile", choices=["light", "full"], default="light")
    ap.add_argument("--equivalence-result", default=None,
                    help="equivalence result JSON; if any verdict is not ok, timing is refused")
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

    if args.equivalence_result:
        with open(args.equivalence_result) as f:
            eq_doc = json.load(f)
        bad = [x for x in eq_doc["series"] if x["status"] != "ok"]
        config["equivalence_gate"] = "failed" if bad else "passed"
        envelope["config"] = config
        if bad:
            all_series = [benchlib.series(
                "B", "markdown", "component_suite", "full_render",
                "wall_time_ms", "testing.B", "ms", [],
                {**cfg, "min_reps_ok": 1},
                failure={"reason": "equivalence_gate_failed_timing_refused",
                         "failed_verdicts": [x["scenario_id"] for x in bad]})]
            path = benchlib.write_result(envelope, all_series, args.out)
            print(f"wrote {path}: equivalence gate failed, timing refused")
            return

    all_series = []
    if not args.skip_go:
        all_series += go_bench_series(cfg, args.profile)
    if not args.skip_rust:
        all_series += rust_bench_series(cfg, args.profile)
    go_noop, rust_bin = build_noops()
    all_series += footprint_series(cfg, go_noop, rust_bin,
                                   reps=5 if args.profile == "light" else 7)

    path = benchlib.write_result(envelope, all_series, args.out)
    ok = sum(1 for s in all_series if s["status"] == "ok")
    print(f"wrote {path}: {len(all_series)} series, {ok} ok")


if __name__ == "__main__":
    main()
