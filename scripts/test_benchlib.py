#!/usr/bin/env python3
"""Unit tests for benchlib statistics/parsers. Run: python3 scripts/test_benchlib.py"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchlib  # noqa: E402


def test_quantile():
    v = [1.0, 2.0, 3.0, 4.0]
    assert benchlib.quantile(v, 0.5) == 2.5
    assert abs(benchlib.quantile(v, 0.95) - 3.85) < 1e-9
    assert benchlib.quantile([7.0], 0.95) == 7.0


def test_outlier_flagging_preserves_values():
    vals = [10.0, 11.0, 12.0] * 3 + [1000.0]
    flags = benchlib.flag_outliers(vals)
    assert 9 in flags, flags  # flagged, but caller keeps raw value
    s = benchlib.summarize(vals, flags)
    assert s["n"] == 10 and s["raw_values"] == vals
    assert s["median"] == 11.0


def test_status_taxonomy():
    cfg = {"min_reps_ok": 3, "outlier_invalid_fraction": 0.10}
    assert benchlib.status_for([1, 2, 3], cfg) == "ok"
    assert benchlib.status_for([1, 2], cfg) == "missing_measurement"
    assert benchlib.status_for([], cfg) == "missing_measurement"
    assert benchlib.status_for([1, 2, 3], cfg, exit_ok=False) == "bench_failure"
    hot = [10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 17.0, 18.0, 19.0,
           10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0, 1000.0, 1000.0, 1000.0]  # 15% flagged -> invalid
    assert benchlib.status_for(hot, {**cfg, "min_reps_ok": 3}) == "invalid_run"


def test_go_bench_parse():
    text = """goos: linux
BenchmarkFoo-8\t     100\t  1234 ns/op\t  512 B/op\t  3 allocs/op
BenchmarkBar/baz=1-4  10  99 ns/op
ok pkg 1s
"""
    parsed = benchlib.parse_go_bench_output(text)
    assert parsed["BenchmarkFoo"][0]["ns_per_op"] == 1234
    assert parsed["BenchmarkFoo"][0]["b_per_op"] == 512
    assert parsed["BenchmarkBar/baz=1"][0]["b_per_op"] is None


def test_series_never_zero_fills():
    cfg = {"min_reps_ok": 3}
    rec = benchlib.series("A", "c", "s", "process", "wall_time_ms",
                          "wait4_rusage", "ms", [], cfg,
                          failure={"reason": "boom"})
    assert rec["stats"] is None
    assert rec["status"] == "bench_failure"
    assert rec["raw_values"] == []


if __name__ == "__main__":
    test_quantile()
    test_outlier_flagging_preserves_values()
    test_status_taxonomy()
    test_go_bench_parse()
    test_series_never_zero_fills()
    print("benchlib tests ok")
