#!/usr/bin/env python3
"""Track A: full-application benchmarks, upstream vs fork.

Workloads (no LLM ever involved):
  - process startup/output commands (--version, --help, dirs, models)
    measured wall+CPU+peak-RSS in one wait4, ABBA-interleaved pair order
  - server readiness (time to /v1/health 200, idle RSS, shutdown time)
  - TUI first frame over a pty (full profile only, best-effort)
  - the Crush trees' own Go benchmarks (rendering hot paths), run
    read-only inside each checkout

Missing/failed probes become missing_measurement/bench_failure series,
never zeros, and never abort the whole run.
"""
import argparse
import json
import os
import pty
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchlib  # noqa: E402

ROOT = benchlib.ROOT

STARTUP_COMMANDS = [
    ("version", ["--version"]),
    ("help", ["--help"]),
    ("dirs", ["dirs"]),
    ("models", ["models"]),
]

CRUSH_BENCHES = [
    {"package": "./internal/ui/chat/",
     "bench": "BenchmarkColdRenderLargeMessage", "benchtime": "1x"},
    {"package": "./internal/ui/chat/",
     "bench": "BenchmarkStreamingThinkingSteadyState", "benchtime": "3x"},
    {"package": "./internal/ui/chat/",
     "bench": "BenchmarkFindBoundaryAfter", "benchtime": "3x"},
    {"package": "./internal/ui/model/",
     "bench": "BenchmarkDrawIdle", "benchtime": "3x"},
    {"package": "./internal/ui/model/",
     "bench": "BenchmarkDrawStreaming", "benchtime": "3x"},
    {"package": "./internal/ui/model/",
     "bench": "BenchmarkThemeSwitchDraw", "benchtime": "3x"},
]


def isolated_env(tmp):
    env = {
        "HOME": tmp,
        "XDG_CONFIG_HOME": tmp,
        "XDG_DATA_HOME": tmp,
        "XDG_CACHE_HOME": tmp,
        "CRUSH_DISABLE_PROVIDER_AUTO_UPDATE": "1",
        "CRUSH_DISABLE_METRICS": "1",
        "CRUSH_CLIENT_SERVER": "0",
        "CRUSH_GLOBAL_CONFIG": os.path.join(tmp, "global-config"),
        "CRUSH_GLOBAL_DATA": os.path.join(tmp, "global-data"),
        "CRUSH_DATA_DIR": os.path.join(tmp, "proj-data"),
        "TERM": "xterm-256color",
        "NO_COLOR": "1",
    }
    return env


def binary_info(path):
    info = {"path": path}
    if path and os.path.exists(path):
        info["sha256"] = benchlib.sha256_file(path)
        info["size_bytes"] = os.path.getsize(path)
        m = benchlib.run_text(["go", "version", "-m", path])
        info["go_version_m_sha256"] = benchlib.sha256_bytes(m.encode())
    return info


def measure_abba(label_a, argv_a, label_b, argv_b, env, cwd, reps, warmup):
    """Interleave A/B per rep (ABBA order flips each pair) to cancel drift."""
    vals = {label_a: [], label_b: []}
    failures = {}
    for label, argv in ((label_a, argv_a), (label_b, argv_b)):
        r = benchlib.measure_process(argv, env=env, cwd=cwd, warmup=warmup, reps=1)
        if r["failure"]:
            failures[label] = r["failure"]
    pair = 0
    while sum(len(v) for v in vals.values()) < reps * 2 and pair < reps + 2:
        order = [(label_a, argv_a), (label_b, argv_b)] if pair % 2 == 0 \
            else [(label_b, argv_b), (label_a, argv_a)]
        for label, argv in order:
            if len(vals[label]) >= reps or label in failures:
                continue
            r = benchlib.measure_process(argv, env=env, cwd=cwd, warmup=0, reps=1)
            if r["failure"]:
                failures[label] = r["failure"]
                continue
            vals[label].extend(r["reps"])
        pair += 1
    return vals, failures


def startup_series(binaries, cfg, reps, warmup):
    series = []
    with tempfile.TemporaryDirectory(prefix="crush-bench-app-") as td:
        proj = os.path.join(td, "proj")
        os.makedirs(proj)
        env = isolated_env(td)
        for cmd_name, args in STARTUP_COMMANDS:
            argv = {label: [path] + args for label, path in binaries.items()}
            per_label = {}
            vals, failures = measure_abba(
                "upstream", argv["upstream"], "fork", argv["fork"],
                env=env, cwd=proj, reps=reps, warmup=warmup)
            for label in ("upstream", "fork"):
                per_label[label] = (vals.get(label, []), failures.get(label))
            for label, (rs, fail) in per_label.items():
                scenario = f"startup_{cmd_name}"
                for metric, key, unit in (
                        ("wall_time_ms", "wall_ms", "ms"),
                        ("cpu_time_ms", "cpu_ms", "ms"),
                        ("peak_rss_kib", "peak_rss_kib", "KiB")):
                    values = [r[key] for r in rs]
                    failure = None
                    if fail is not None:
                        failure = {"reason": "process_failed_or_timeout",
                                   "detail": str(fail)}
                    series.append(benchlib.series(
                        "A", f"crush-{label}", scenario, "process",
                        metric, "wait4_rusage", unit, values, cfg,
                        failure=failure))
    return series


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def server_readiness(binary, label, cfg):
    """Spawn `crush server`, poll /v1/health, sample idle RSS, time shutdown."""
    out = []
    with tempfile.TemporaryDirectory(prefix="crush-bench-srv-") as td:
        proj = os.path.join(td, "proj")
        os.makedirs(proj)
        port = free_port()
        env = {**isolated_env(td), "CRUSH_PROFILE": "1"}
        argv = [binary, "--data-dir", td, "--cwd", proj,
                "server", "--host", f"http://127.0.0.1:{port}"]
        start = time.perf_counter()
        proc = subprocess.Popen(argv, env={**os.environ, **env},
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                start_new_session=True)
        ready_ms = None
        try:
            deadline = start + 60
            while time.perf_counter() < deadline:
                if proc.poll() is not None:
                    break
                try:
                    with urllib.request.urlopen(
                            f"http://127.0.0.1:{port}/v1/health",
                            timeout=2) as resp:
                        if resp.status == 200:
                            ready_ms = (time.perf_counter() - start) * 1000
                            break
                except Exception:
                    time.sleep(0.1)
            idle_rss = None
            if ready_ms is not None:
                time.sleep(2)
                try:
                    with open(f"/proc/{proc.pid}/status") as f:
                        for line in f:
                            if line.startswith("VmRSS:"):
                                idle_rss = int(line.split()[1])  # KiB
                except OSError:
                    pass
            t0 = time.perf_counter()
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                proc.wait(timeout=15)
            except Exception:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()
            shutdown_ms = (time.perf_counter() - t0) * 1000
        finally:
            if proc.poll() is None:
                proc.kill()
        fail = None if ready_ms is not None else {
            "reason": "health_endpoint_never_200",
            "exit_code": proc.returncode}
        out.append(benchlib.series(
            "A", f"crush-{label}", "server_readiness", "process",
            "wall_time_ms", "http_poll", "ms",
            [ready_ms] if ready_ms is not None else [], cfg, failure=fail,
            notes={"single_probe": True}))
        if idle_rss is not None:
            out.append(benchlib.series(
                "A", f"crush-{label}", "server_idle_rss", "process",
                "peak_rss_kib", "proc_status_VmRSS", "KiB", [idle_rss], cfg,
                notes={"single_probe": True}))
        out.append(benchlib.series(
            "A", f"crush-{label}", "server_shutdown", "process",
            "wall_time_ms", "sigterm_to_exit", "ms", [shutdown_ms], cfg,
            notes={"single_probe": True}))
    return out


def tui_first_frame(binary, label, cfg):
    """Best-effort: spawn the TUI on a pty, time to first output >= 1 KiB.
    Status is missing_measurement when no usable frame arrives — the TUI's
    onboarding/provider flow can legitimately block a frame."""
    with tempfile.TemporaryDirectory(prefix="crush-bench-tui-") as td:
        proj = os.path.join(td, "proj")
        os.makedirs(proj)
        env = {**os.environ, **isolated_env(td)}
        env.pop("LD_PRELOAD", None)
        master, slave = pty.openpty()
        start = time.perf_counter()
        proc = subprocess.Popen(
            [binary, "--data-dir", td, "--cwd", proj],
            stdin=slave, stdout=slave, stderr=slave, env=env,
            start_new_session=True, close_fds=True)
        os.close(slave)
        got = 0
        first_ms = None
        try:
            deadline = start + 20
            while time.perf_counter() < deadline:
                r, _, _ = select.select([master], [], [], 0.25)
                if not r:
                    if proc.poll() is not None:
                        break
                    continue
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                got += len(chunk)
                if got >= 1024 and first_ms is None:
                    first_ms = (time.perf_counter() - start) * 1000
                    break
        finally:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.wait(timeout=5)
            except Exception:
                pass
            os.close(master)
        fail = None if first_ms is not None else {
            "reason": "no_frame_within_timeout", "bytes_received": got}
        return [benchlib.series(
            "A", f"crush-{label}", "tui_first_frame", "process",
            "wall_time_ms", "pty_first_output", "ms",
            [first_ms] if first_ms is not None else [], cfg, failure=fail)]


def crush_go_benches(tree, label, cfg, profile):
    series = []
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    env.setdefault("CGO_ENABLED", "0")
    for spec in CRUSH_BENCHES:
        count = 3 if profile == "light" else 6
        argv = ["go", "test", "-run", "^$", "-bench", spec["bench"],
                "-benchtime", spec["benchtime"], "-benchmem",
                f"-count={count}", spec["package"]]
        try:
            r = subprocess.run(argv, cwd=tree, env=env, capture_output=True,
                               text=True, timeout=900)
            text = r.stdout + r.stderr
            if r.returncode != 0:
                series.append(benchlib.series(
                    "A", f"crush-{label}", spec["bench"], "rendering",
                    "wall_time_ms", "testing.B", "ms", [],
                    {**cfg, "min_reps_ok": 1},
                    failure={"reason": "bench_not_found_or_failed",
                             "exit_code": r.returncode,
                             "log_sha256": benchlib.sha256_bytes(text.encode())}))
                continue
        except Exception as exc:
            series.append(benchlib.series(
                "A", f"crush-{label}", spec["bench"], "rendering",
                "wall_time_ms", "testing.B", "ms", [],
                {**cfg, "min_reps_ok": 1},
                failure={"reason": f"runner_error: {exc}"}))
            continue
        parsed = benchlib.parse_go_bench_output(text)
        matched = {k: v for k, v in parsed.items() if spec["bench"] in k}
        if not matched:
            series.append(benchlib.series(
                "A", f"crush-{label}", spec["bench"], "rendering",
                "wall_time_ms", "testing.B", "ms", [],
                {**cfg, "min_reps_ok": 1},
                failure={"reason": "bench_not_found_in_tree"}))
            continue
        for name, entries in matched.items():
            for metric, key, conv, unit in (
                    ("wall_time_ms", "ns_per_op", 1e-6, "ms"),
                    ("alloc_bytes_per_op", "b_per_op", 1.0, "B"),
                    ("allocs_per_op", "allocs_per_op", 1.0, "count")):
                values = [e[key] * conv for e in entries if e[key] is not None]
                if not values:
                    continue
                sub_cfg = dict(cfg)
                sub_cfg["min_reps_ok"] = 1 if profile == "light" else cfg.get("min_reps_ok", 5)
                series.append(benchlib.series(
                    "A", f"crush-{label}", name, "rendering", metric,
                    "testing.B", unit, values, sub_cfg,
                    notes={"package": spec["package"],
                           "benchtime": spec["benchtime"]}))
    return series


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upstream-dir", required=True)
    ap.add_argument("--fork-dir", required=True)
    ap.add_argument("--upstream-bin", required=True)
    ap.add_argument("--fork-bin", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--profile", choices=["light", "full"], default="light")
    ap.add_argument("--reps", type=int, default=None)
    ap.add_argument("--warmup", type=int, default=2)
    args = ap.parse_args()

    cfg = benchlib.load_regression_cfg()
    reps = args.reps or (3 if args.profile == "light" else 7)
    binaries = {"upstream": args.upstream_bin, "fork": args.fork_bin}

    config = {
        "profile": args.profile,
        "reps": reps,
        "warmup": args.warmup,
        "gomaxprocs": os.environ.get("GOMAXPROCS", "runner_default"),
        "binaries": {k: binary_info(v) for k, v in binaries.items()},
        "env_scrubbed": ["LD_PRELOAD", "provider auto-update disabled",
                         "isolated HOME/XDG temp dirs"],
    }
    envelope = benchlib.collect_envelope(
        "app", config, upstream_dir=args.upstream_dir, fork_dir=args.fork_dir)

    all_series = []
    all_series += startup_series(binaries, cfg, reps, args.warmup)
    for label, path in binaries.items():
        all_series += server_readiness(path, label, {**cfg, "min_reps_ok": 1})
    if args.profile == "full":
        for label, path in binaries.items():
            all_series += tui_first_frame(path, label, {**cfg, "min_reps_ok": 1})
    all_series += crush_go_benches(args.upstream_dir, "upstream", cfg, args.profile)
    all_series += crush_go_benches(args.fork_dir, "fork", cfg, args.profile)

    path = benchlib.write_result(envelope, all_series, args.out)
    ok = sum(1 for s in all_series if s["status"] == "ok")
    print(f"wrote {path}: {len(all_series)} series, {ok} ok")


if __name__ == "__main__":
    main()
