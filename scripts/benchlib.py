#!/usr/bin/env python3
"""Shared benchmarking primitives: environment capture, statistics,
process measurement (wall/CPU/peak-RSS from one wait4), result records.

Stdlib only. No third-party dependencies by design.
"""
import hashlib
import json
import math
import os
import platform
import statistics
import subprocess
import sys
import time
import uuid

SCHEMA_VERSION = 1
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def run_text(argv, env=None, timeout=60):
    try:
        e = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
        if env:
            e.update(env)
        r = subprocess.run(argv, capture_output=True, text=True,
                           timeout=timeout, env=e)
        return r.stdout.strip()
    except Exception as exc:  # tool missing etc. -> recorded, never fatal
        return f"unavailable: {exc}"


def git_info(path):
    import re as _re
    if not path or not os.path.isdir(os.path.join(path, ".git")):
        return {"path": path, "sha": None, "ref": None}
    sha = run_text(["git", "-C", path, "rev-parse", "HEAD"])
    ref = run_text(["git", "-C", path, "rev-parse", "--abbrev-ref", "HEAD"])
    first = ref.splitlines()[0] if ref else ""
    return {"path": path,
            "sha": sha if _re.fullmatch(r"[0-9a-f]{40}", sha or "") else None,
            "ref": first if first and " " not in first and len(first) < 200 else None}


def cpu_model():
    parts = []
    try:
        with open("/proc/cpuinfo") as f:
            for line in f:
                low = line.lower()
                if low.startswith(("model name", "hardware", "cpu part", "cpu implementer")):
                    v = line.split(":", 1)[1].strip()
                    if v and v not in parts:
                        parts.append(v)
    except OSError:
        pass
    return " ".join(parts) if parts else platform.machine()


def kernel_release():
    out = run_text(["uname", "-r"])
    return out.splitlines()[0] if out and not out.startswith("unavailable") else platform.release()


def env_key(machine):
    """Environment identity for valid comparisons. Cross-key ratios are invalid."""
    return (
        machine.get("runner_label"),
        machine.get("arch"),
        machine.get("cpu_model"),
        machine.get("kernel"),
        machine.get("image_os"),
        machine.get("runner_os"),
    )


def total_ram_bytes():
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def runner_label():
    if os.environ.get("GITHUB_ACTIONS") == "true":
        # Runner class, not the instance name (which changes per job).
        return f"{os.environ.get('RUNNER_OS', 'Linux')}-{platform.machine()}"
    if sys.platform == "android" or os.path.exists("/data/data/com.termux"):
        return "termux-android"
    return platform.system().lower()


def collect_envelope(kind, config, upstream_dir=None, fork_dir=None):
    go_v = run_text(["go", "version"])
    rustc_v = run_text(["rustc", "--version"])
    cargo_v = run_text(["cargo", "--version"])
    return {
        "schema_version": SCHEMA_VERSION,
        "run_id": str(uuid.uuid4()),
        "kind": kind,
        "started_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "git": {
            "bench_repo": git_info(ROOT),
            "upstream": git_info(upstream_dir),
            "fork": git_info(fork_dir),
        },
        "machine": {
            "runner_label": runner_label(),
            "runner_os": os.environ.get("RUNNER_OS", platform.system()),
            "image_os": os.environ.get("ImageOS"),
            "os": platform.system(),
            "kernel": kernel_release(),
            "arch": platform.machine(),
            "cpu_model": cpu_model(),
            "cpu_cores": os.cpu_count(),
            "ram_bytes": total_ram_bytes(),
        },
        "toolchain": {
            "go_version": go_v,
            "rustc_version": rustc_v,
            "cargo_version": cargo_v,
            "python_version": platform.python_version(),
            "cgo_enabled": os.environ.get("CGO_ENABLED"),
            "goexperiment": os.environ.get("GOEXPERIMENT"),
        },
        "config": config,
    }


def quantile(sorted_vals, q):
    """Linear-interpolation quantile (type 7), matching benchstat/criterion reporting."""
    n = len(sorted_vals)
    if n == 0:
        return None
    if n == 1:
        return sorted_vals[0]
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(lo + 1, n - 1)
    frac = pos - lo
    return sorted_vals[lo] * (1 - frac) + sorted_vals[hi] * frac


def summarize(values, flags):
    """values: raw reps (floats). flags: {raw_index: [reasons]} outliers."""
    if not values:
        return None
    sv = sorted(values)
    mean = statistics.fmean(values)
    return {
        "n": len(values),
        "median": statistics.median(values),
        "mean": mean,
        "p95": quantile(sv, 0.95),
        "min": sv[0],
        "max": sv[-1],
        "stdev": statistics.stdev(values) if len(values) > 1 else 0.0,
        "cv": (statistics.stdev(values) / mean) if len(values) > 1 and mean else None,
        "raw_values": values,
        "flagged_outliers": [
            {"index": i, "value": v, "reasons": flags.get(i, [])}
            for i, v in enumerate(values) if i in flags
        ],
        "quantile_method": "type7_linear",
    }


def flag_outliers(values, iqr_factor=1.5):
    """Flag (never delete) values outside median +/- factor*IQR."""
    if len(values) < 4:
        return {}
    sv = sorted(values)
    q1, q3 = quantile(sv, 0.25), quantile(sv, 0.75)
    iqr = q3 - q1
    if iqr == 0:
        return {}
    med = statistics.median(values)
    lo, hi = med - iqr_factor * iqr, med + iqr_factor * iqr
    return {i: ["outside_median_pm_1.5iqr"]
            for i, v in enumerate(values) if v < lo or v > hi}


def status_for(values, cfg, exit_ok=True):
    """Map raw reps + run outcome to the failure taxonomy. Never zero-fill."""
    if not exit_ok:
        return "bench_failure"
    if not values:
        return "missing_measurement"
    if len(values) < int(cfg.get("min_reps_ok", 5)):
        return "missing_measurement"  # reason=insufficient_reps attached by caller
    flags = flag_outliers(values, float(cfg.get("outlier_flag_iqr_factor", 1.5)))
    if len(values) >= 10 and len(flags) / len(values) > float(cfg.get("outlier_invalid_fraction", 0.10)):
        return "invalid_run"
    return "ok"


def measure_process(argv, env=None, cwd=None, warmup=2, reps=7, timeout_s=120):
    """Run argv warmup+reps times; per-rep {wall_ms, cpu_ms, peak_rss_kib,
    exit_code} from wait4 rusage of the child alone.

    Spawns via posix_spawn (no Python fork: on Android a fork of the large
    parent measurably inflates child wall/CPU). Non-zero exit in ANY rep
    (warmup or timed) is a failure of the whole series — a crashing binary
    must never be recorded as a fast success. Child stdout/stderr -> DEVNULL.
    """
    full_env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    if env:
        full_env.update(env)

    def one():
        devnull = os.open(os.devnull, os.O_WRONLY)
        actions = [
            (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0),
            (os.POSIX_SPAWN_DUP2, devnull, 1),
            (os.POSIX_SPAWN_DUP2, devnull, 2),
        ]
        start = time.perf_counter()
        try:
            try:
                pid = os.posix_spawn(argv[0], argv, full_env, file_actions=actions, setsid=True)
            except TypeError:
                pid = os.posix_spawn(argv[0], argv, full_env, file_actions=actions)
        except OSError:
            try:
                os.close(devnull)
            except OSError:
                pass
            return {"spawn_error": True, "exit_code": 127}
        try:
            os.close(devnull)
        except OSError:
            pass
        # cwd for posix_spawn: chdir via env-independent path is unsupported in
        # older Pythons; emulate by spawning `sh -c 'cd ...'` only when needed.
        deadline = start + timeout_s
        while True:
            done_pid, status, ru = os.wait4(pid, os.WNOHANG)
            if done_pid == pid:
                break
            if time.perf_counter() > deadline:
                try:
                    os.killpg(pid, 9)
                except OSError:
                    try:
                        os.kill(pid, 9)
                    except OSError:
                        pass
                _, status, ru = os.wait4(pid, 0)
                return {"timeout": True, "exit_code": -9}
            time.sleep(0.001)
        wall_ms = (time.perf_counter() - start) * 1000.0
        return {
            "wall_ms": wall_ms,
            "cpu_ms": (ru.ru_utime + ru.ru_stime) * 1000.0,
            "peak_rss_kib": ru.ru_maxrss,
            "exit_code": os.waitstatus_to_exitcode(status),
        }

    def run_one():
        if cwd or not hasattr(os, "POSIX_SPAWN_OPEN"):
            return one_cwd(argv, full_env, cwd or os.getcwd(), timeout_s)
        return one()

    def one_cwd(argv, env, cwd, timeout_s):
        start = time.perf_counter()
        pid = os.fork()
        if pid == 0:
            try:
                devnull = os.open(os.devnull, os.O_WRONLY)
                os.dup2(devnull, 1)
                os.dup2(devnull, 2)
                os.close(devnull)
                os.chdir(cwd)
            except OSError:
                os._exit(127)
            try:
                os.execve(argv[0], argv, env)
            except OSError:
                os._exit(127)
        deadline = start + timeout_s
        while True:
            done_pid, status, ru = os.wait4(pid, os.WNOHANG)
            if done_pid == pid:
                break
            if time.perf_counter() > deadline:
                try:
                    os.kill(pid, 9)
                except OSError:
                    pass
                _, status, ru = os.wait4(pid, 0)
                return {"timeout": True, "exit_code": -9}
            time.sleep(0.001)
        return {
            "wall_ms": (time.perf_counter() - start) * 1000.0,
            "cpu_ms": (ru.ru_utime + ru.ru_stime) * 1000.0,
            "peak_rss_kib": ru.ru_maxrss,
            "exit_code": os.waitstatus_to_exitcode(status),
        }

    for _ in range(warmup):
        r = run_one()
        if r.get("timeout") or r.get("spawn_error") or r.get("exit_code") != 0:
            return {"failure": r, "reps": []}
    out = []
    for _ in range(reps):
        r = run_one()
        if r.get("timeout") or r.get("spawn_error") or r.get("exit_code") != 0:
            return {"failure": r, "reps": out}
        out.append(r)
    return {"failure": None, "reps": out}


def series(track, component, scenario_id, stage, metric_kind, instrument,
           unit, values, cfg, notes=None, failure=None):
    """Build one result series record. Non-ok series carry null stats."""
    flags = flag_outliers(values, float(cfg.get("outlier_flag_iqr_factor", 1.5))) if values else {}
    st = status_for(values, cfg, exit_ok=failure is None)
    rec = {
        "track": track,
        "component": component,
        "scenario_id": scenario_id,
        "stage": stage,
        "metric_kind": metric_kind,
        "instrument": instrument,
        "unit": unit,
        "status": st,
        "stats": summarize(values, flags) if st in ("ok", "invalid_run") else None,
        "raw_values": values,
    }
    if st == "missing_measurement" and values:
        failure = {"reason": "insufficient_reps", "n": len(values)}
    if failure:
        rec["failure"] = failure
    if notes:
        rec["notes"] = notes
    return rec


def write_result(envelope, series_list, path):
    doc = {"envelope": envelope, "series": series_list}
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(doc, f, indent=1, sort_keys=True)
        f.write("\n")
    return path


def load_regression_cfg():
    path = os.path.join(ROOT, "config", "regression.json")
    with open(path) as f:
        return json.load(f)


def parse_go_bench_output(text):
    """Parse `go test -bench` lines into {bench_name: [(ns_per_op, b_per_op, allocs_per_op)]}.
    Strips the -N GOMAXPROCS suffix from names."""
    results = {}
    for line in text.splitlines():
        parts = line.split()
        if not parts or not parts[0].startswith("Benchmark"):
            continue
        name = parts[0]
        if "-" in name:
            name = name.rsplit("-", 1)[0]
        try:
            # layout: Name-<procs>  count  ns/op-value  unit  [B/op-val B/op] [allocs/op-val allocs/op]
            it = iter(range(1, len(parts)))
            ns = float(parts[2])
            entry = {"ns_per_op": ns, "b_per_op": None, "allocs_per_op": None}
            for i in range(3, len(parts)):
                if parts[i].endswith("B/op"):
                    entry["b_per_op"] = float(parts[i - 1])
                elif parts[i].endswith("allocs/op"):
                    entry["allocs_per_op"] = float(parts[i - 1])
            results.setdefault(name, []).append(entry)
        except (IndexError, ValueError):
            continue
    return results
