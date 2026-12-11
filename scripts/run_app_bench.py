#!/usr/bin/env python3
"""Track A: full-application benchmarks, upstream vs fork.

Workloads (no LLM ever involved):
  - process startup/output commands (--version, --help, dirs, models)
    measured wall+CPU+peak-RSS in one wait4, ABBA-interleaved, each
    binary in its OWN isolated HOME/project (never shared state)
  - server readiness x2 per binary ABBA (/v1/health, process-group idle
    RSS, shutdown time — only recorded when the server actually ran)
  - TUI first frame over a pty at a fixed 80x24 winsize (full only)
  - the Crush trees' own Go benchmarks (rendering hot paths), run
    read-only inside each checkout, interleaved per spec across trees,
    with bench-source hashes recorded per tree

Missing/failed probes become missing_measurement/bench_failure series,
never zeros, and never abort the whole run.
"""
import argparse
import fcntl
import os
import pty
import select
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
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


def isolated_env(tmp, proj_data):
    return {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": tmp,
        "XDG_CONFIG_HOME": tmp,
        "XDG_DATA_HOME": tmp,
        "XDG_CACHE_HOME": tmp,
        "CRUSH_DISABLE_PROVIDER_AUTO_UPDATE": "1",
        "CRUSH_DISABLE_METRICS": "1",
        "CRUSH_CLIENT_SERVER": "0",
        "CRUSH_GLOBAL_CONFIG": os.path.join(tmp, "global-config"),
        "CRUSH_GLOBAL_DATA": os.path.join(tmp, "global-data"),
        "CRUSH_DATA_DIR": proj_data,
        "TERM": "xterm-256color",
        "NO_COLOR": "1",
        "LANG": "C.UTF-8",
    }


def binary_info(path):
    info = {"path": path}
    if path and os.path.exists(path):
        info["sha256"] = benchlib.sha256_file(path)
        info["size_bytes"] = os.path.getsize(path)
        m = benchlib.run_text(["go", "version", "-m", path])
        info["go_version_m_sha256"] = benchlib.sha256_bytes(m.encode())
    return info


class LabelDirs:
    """One isolated HOME/project per binary label. Never shared."""

    def __init__(self):
        self._tds = {}

    def get(self, label):
        if label not in self._tds:
            td = tempfile.TemporaryDirectory(prefix=f"crush-bench-{label}-")
            proj = os.path.join(td.name, "proj")
            os.makedirs(proj)
            self._tds[label] = {
                "root": td.name,
                "proj": proj,
                "env": isolated_env(td.name, os.path.join(td.name, "proj-data")),
                "td": td,
            }
        return self._tds[label]

    def cleanup(self):
        for v in self._tds.values():
            v["td"].cleanup()
        self._tds.clear()


def measure_abba_2label(per_label, reps, warmup):
    """per_label: {label: (argv, env, cwd)}. ABBA-interleaved by rep pair."""
    labels = list(per_label)
    vals = {l: [] for l in labels}
    failures = {}
    for label in labels:
        argv, env, cwd = per_label[label]
        r = benchlib.measure_process(argv, env=env, cwd=cwd, warmup=warmup, reps=1)
        if r["failure"]:
            failures[label] = r["failure"]
    pair = 0
    while any(len(vals[l]) < reps and l not in failures for l in labels) and pair < reps + 2:
        order = labels if pair % 2 == 0 else list(reversed(labels))
        for label in order:
            if len(vals[label]) >= reps or label in failures:
                continue
            argv, env, cwd = per_label[label]
            r = benchlib.measure_process(argv, env=env, cwd=cwd, warmup=0, reps=1)
            if r["failure"]:
                failures[label] = r["failure"]
                continue
            vals[label].extend(r["reps"])
        pair += 1
    return vals, failures


def startup_series(binaries, dirs, cfg, reps, warmup):
    series = []
    for cmd_name, args in STARTUP_COMMANDS:
        per_label = {}
        for label, path in binaries.items():
            d = dirs.get(label)
            per_label[label] = ([path] + args, d["env"], d["proj"])
        vals, failures = measure_abba_2label(per_label, reps, warmup)
        for label in binaries:
            rs, fail = vals.get(label, []), failures.get(label)
            for metric, key, unit in (
                    ("wall_time_ms", "wall_ms", "ms"),
                    ("cpu_time_ms", "cpu_ms", "ms"),
                    ("peak_rss_kib", "peak_rss_kib", "KiB")):
                failure = None
                if fail is not None:
                    failure = {"reason": "process_failed_or_timeout", "detail": str(fail)}
                series.append(benchlib.series(
                    "A", f"crush-{label}", f"startup_{cmd_name}", "process",
                    metric, "wait4_rusage", unit, [r[key] for r in rs], cfg,
                    failure=failure))
    return series


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def group_rss_kib(pgid):
    """Sum VmRSS of all processes in the process group (KiB)."""
    total = 0
    try:
        for name in os.listdir("/proc"):
            if not name.isdigit():
                continue
            try:
                with open(f"/proc/{name}/stat") as f:
                    parts = f.read().rsplit(") ", 1)[-1].split()
                # fields after comm: state ppid pgrp ...
                if int(parts[2]) != pgid:
                    continue
                with open(f"/proc/{name}/status") as f:
                    for line in f:
                        if line.startswith("VmRSS:"):
                            total += int(line.split()[1])
                            break
            except (OSError, ValueError, IndexError):
                continue
    except OSError:
        pass
    return total or None


def server_probe(binary, dirs_label, env_extra=None):
    """One server lifecycle probe. Returns dict with ready_ms / idle_rss_kib /
    shutdown_ms (each None when not observed) — callers must not fabricate."""
    res = {"ready_ms": None, "idle_rss_kib": None, "shutdown_ms": None}
    td_root = dirs_label["root"]
    # fresh data subdir per probe so reps don't share DB state
    probe_td = tempfile.mkdtemp(prefix="srv-", dir=td_root)
    proj = os.path.join(probe_td, "proj")
    os.makedirs(proj)
    port = free_port()
    env = {**dirs_label["env"], "CRUSH_PROFILE": "1",
           "CRUSH_DATA_DIR": os.path.join(probe_td, "data")}
    if env_extra:
        env.update(env_extra)
    # Embedded resolution must not be overridden by an inherited binary path
    # (fork supervisor.go: CRUSH_SUPERVISOR_BIN wins over embed).
    env.pop("CRUSH_SUPERVISOR_BIN", None)
    argv = [binary, "--data-dir", probe_td, "--cwd", proj,
            "server", "--host", f"http://127.0.0.1:{port}"]
    start = time.perf_counter()
    err_path = os.path.join(probe_td, "server-stderr.log")
    errf = open(err_path, "wb")
    proc = subprocess.Popen(argv, env=env, stdout=subprocess.DEVNULL,
                            stderr=errf, start_new_session=True)
    try:
        deadline = start + 60
        while time.perf_counter() < deadline:
            if proc.poll() is not None:
                break
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/v1/health", timeout=2) as resp:
                    if resp.status == 200:
                        res["ready_ms"] = (time.perf_counter() - start) * 1000
                        break
            except Exception:
                time.sleep(0.02)
        if res["ready_ms"] is not None and proc.poll() is None:
            time.sleep(2)
            res["idle_rss_kib"] = group_rss_kib(os.getpgid(proc.pid))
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
            res["shutdown_ms"] = (time.perf_counter() - t0) * 1000
        elif proc.poll() is None:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
    finally:
        if proc.poll() is None:
            proc.kill()
    try:
        errf.flush()
        errf.close()
    except Exception:
        pass
    try:
        with open(err_path, errors="replace") as f:
            data = f.read()
        if data.strip():
            res["stderr_tail"] = data[-1500:]
    except OSError:
        pass
    if res["ready_ms"] is None:
        res["exit_code"] = proc.poll()
    return res


def build_server_specs(upstream_bin, fork_bin, fork_server_mode):
    """Probe specs for the three-way server comparison.

    The fork-go spec keeps component name `crush-fork` for continuity with
    committed history; fork-rust is additive. `env_extra` never contains
    CRUSH_SUPERVISOR_BIN (embedded resolution must win in fork code).
    """
    specs = [
        {"label": "upstream", "component": "crush-upstream",
         "binary": upstream_bin, "env_extra": {}},
        {"label": "fork", "component": "crush-fork",
         "binary": fork_bin, "env_extra": {"CRUSH_SUPERVISOR": "go"}},
    ]
    if fork_server_mode == "embedded":
        specs.append(
            {"label": "fork-rust", "component": "crush-fork-rust",
             "binary": fork_bin, "env_extra": {}})
    return specs


def server_series(specs, dirs, cfg):
    """2 reps per spec, ABBA order (pair 0 in order, pair 1 reversed).
    Series only from reps where the server actually became ready (C2 fix);
    other reps counted in failure notes. The fork-rust spec gets one
    discarded warmup spawn so measured reps are warm w.r.t. embedded
    supervisor extraction (hash-cached under the label's XDG_CACHE_HOME)."""
    values = {s["label"]: {"ready": [], "rss": [], "shutdown": [], "failed_reps": 0}
              for s in specs}
    by_label = {s["label"]: s for s in specs}
    # Discarded extraction warmup for the embedded-Rust label.
    for s in specs:
        if s["label"] == "fork-rust":
            try:
                server_probe(s["binary"], dirs.get(s["label"]), s["env_extra"])
            except Exception:
                pass
    order_seq = []
    labels = [s["label"] for s in specs]
    for pair in range(2):
        seq = labels if pair == 0 else list(reversed(labels))
        for label in seq:
            order_seq.append(label)
            spec = by_label[label]
            try:
                r = server_probe(spec["binary"], dirs.get(label), spec["env_extra"])
            except Exception:
                values[label]["failed_reps"] += 1
                continue
            if r["ready_ms"] is None:
                values[label]["failed_reps"] += 1
                if r.get("stderr_tail"):
                    values[label]["stderr_tail"] = r["stderr_tail"][-500:]
                if r.get("exit_code") is not None:
                    values[label]["exit_code"] = r["exit_code"]
                continue
            values[label]["ready"].append(r["ready_ms"])
            if r["idle_rss_kib"] is not None:
                values[label]["rss"].append(r["idle_rss_kib"])
            if r["shutdown_ms"] is not None:
                values[label]["shutdown"].append(r["shutdown_ms"])
    probe_cfg = {**cfg, "min_reps_ok": 2}
    out = []
    for spec in specs:
        label = spec["label"]
        v = values[label]
        notes = {"probe_reps": 2, "failed_reps": v["failed_reps"],
                 "execution_order": order_seq, "server_mode": label,
                 "warmup_extraction_spawn": label == "fork-rust"}
        if v.get("stderr_tail"):
            notes["stderr_tail"] = v["stderr_tail"]
        if v.get("exit_code") is not None:
            notes["exit_code"] = v["exit_code"]
        out.append(benchlib.series(
            "A", spec["component"], "server_readiness", "process",
            "wall_time_ms", "http_poll", "ms", v["ready"], probe_cfg, notes=notes))
        out.append(benchlib.series(
            "A", spec["component"], "server_idle_rss", "process",
            "instant_rss_kib", "proc_status_VmRSS_group", "KiB", v["rss"],
            probe_cfg, notes=notes))
        out.append(benchlib.series(
            "A", spec["component"], "server_shutdown", "process",
            "wall_time_ms", "sigterm_to_exit", "ms", v["shutdown"],
            probe_cfg, notes=notes))
    return out


def tui_first_frame(binary, dirs_label, cfg):
    """Spawn TUI on an 80x24 pty; time to first >=1KiB of output.
    n=1 probe; missing when no frame arrives (never fabricated)."""
    td = tempfile.mkdtemp(prefix="tui-", dir=dirs_label["root"])
    proj = os.path.join(td, "proj")
    os.makedirs(proj)
    env = {**dirs_label["env"], "CRUSH_DATA_DIR": os.path.join(td, "data")}
    master, slave = pty.openpty()
    winsz = struct.pack("HHHH", 24, 80, 0, 0)
    fcntl.ioctl(slave, termios.TIOCSWINSZ, winsz)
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
            if got >= 512 and first_ms is None:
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
    return benchlib.series(
        "A", "crush", "tui_first_frame", "process", "wall_time_ms",
        "pty_first_output", "ms",
        [first_ms] if first_ms is not None else [], {**cfg, "min_reps_ok": 1},
        failure=fail, notes={"winsize": "80x24", "threshold_bytes": 512})


def crush_go_bench_one(tree, label, spec, cfg, profile):
    count = 5 if profile == "full" else 5
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    env["CGO_ENABLED"] = "0"
    env["GOEXPERIMENT"] = "greenteagc"
    env["CRUSH_DISABLE_PROVIDER_AUTO_UPDATE"] = "1"
    env["CRUSH_DISABLE_METRICS"] = "1"
    argv = ["go", "test", "-run", "^$", "-bench", spec["bench"],
            "-benchtime", spec["benchtime"], "-benchmem",
            f"-count={count}", spec["package"]]
    # bench-source hash (workload integrity across trees)
    bench_sha = None
    pkg_dir = os.path.join(tree, spec["package"].lstrip("./"))
    try:
        for fn in sorted(os.listdir(pkg_dir)):
            if not fn.endswith(".go"):
                continue
            path = os.path.join(pkg_dir, fn)
            with open(path, errors="ignore") as f:
                if f"func {spec['bench']}(" in f.read():
                    bench_sha = benchlib.sha256_file(path)
                    break
    except OSError:
        pass
    notes_base = {"package": spec["package"], "benchtime": spec["benchtime"],
                  "bench_file_sha256": bench_sha}
    try:
        r = subprocess.run(argv, cwd=tree, env=env, capture_output=True,
                           text=True, timeout=900)
        text = r.stdout + r.stderr
    except Exception as exc:
        return [benchlib.series(
            "A", f"crush-{label}", spec["bench"], "rendering",
            "wall_time_ms", "testing.B", "ms", [], {**cfg, "min_reps_ok": 1},
            failure={"reason": f"runner_error: {exc}"}, notes=notes_base)]
    if r.returncode != 0:
        return [benchlib.series(
            "A", f"crush-{label}", spec["bench"], "rendering",
            "wall_time_ms", "testing.B", "ms", [], {**cfg, "min_reps_ok": 1},
            failure={"reason": "bench_not_found_or_failed",
                     "exit_code": r.returncode,
                     "log_sha256": benchlib.sha256_bytes(text.encode())},
            notes=notes_base)]
    parsed = benchlib.parse_go_bench_output(text)
    matched = {k: v for k, v in parsed.items()
               if k == spec["bench"] or k.startswith(spec["bench"] + "/")}
    if not matched:
        return [benchlib.series(
            "A", f"crush-{label}", spec["bench"], "rendering",
            "wall_time_ms", "testing.B", "ms", [], {**cfg, "min_reps_ok": 1},
            failure={"reason": "bench_not_found_in_tree"}, notes=notes_base)]
    out = []
    for name, entries in matched.items():
        for metric, key, conv, unit in (
                ("wall_time_ms", "ns_per_op", 1e-6, "ms"),
                ("alloc_bytes_per_op", "b_per_op", 1.0, "B"),
                ("allocs_per_op", "allocs_per_op", 1.0, "count")):
            values = [e[key] * conv for e in entries if e[key] is not None]
            notes = {**notes_base, "bench_name": name}
            if not values:
                out.append(benchlib.series(
                    "A", f"crush-{label}", name, "rendering", metric,
                    "testing.B", unit, [], {**cfg, "min_reps_ok": 1},
                    failure={"reason": "metric_unavailable_in_bench_output"},
                    notes=notes))
                continue
            out.append(benchlib.series(
                "A", f"crush-{label}", name, "rendering", metric,
                "testing.B", unit, values, cfg, notes=notes))
    return out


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
    ap.add_argument("--fork-server-mode", choices=["embedded", "go"], default="go",
                    help="embedded: fork binary carries the Rust supervisor; "
                         "go: plain fork build (fork-rust probes recorded missing)")
    ap.add_argument("--supervisor-bin", default=None,
                    help="path to staged crush-supervisor binary (hashed into envelope)")
    args = ap.parse_args()

    cfg = benchlib.load_regression_cfg()
    reps = args.reps or (5 if args.profile == "light" else 7)
    binaries = {"upstream": args.upstream_bin, "fork": args.fork_bin}
    trees = {"upstream": args.upstream_dir, "fork": args.fork_dir}

    config = {
        "profile": args.profile,
        "reps": reps,
        "warmup": args.warmup,
        "gomaxprocs": os.environ.get("GOMAXPROCS", "runner_default"),
        "cgo_enabled": "0",
        "goexperiment": "greenteagc",
        "binaries": {k: binary_info(v) for k, v in binaries.items()},
        "fork_server_mode": args.fork_server_mode,
        "fork_supervisor": binary_info(args.supervisor_bin) if args.supervisor_bin else None,
        "env_scrubbed": ["LD_PRELOAD", "provider auto-update disabled",
                         "metrics disabled", "client_server=0",
                         "per-label isolated HOME/XDG/proj dirs"],
    }
    envelope = benchlib.collect_envelope(
        "app", config, upstream_dir=args.upstream_dir, fork_dir=args.fork_dir)

    dirs = LabelDirs()
    all_series = []
    try:
        all_series += startup_series(binaries, dirs, cfg, reps, args.warmup)
        specs = build_server_specs(args.upstream_bin, args.fork_bin,
                                   args.fork_server_mode)
        try:
            all_series += server_series(specs, dirs, cfg)
        except Exception as exc:
            for spec in specs:
                all_series.append(benchlib.series(
                    "A", spec["component"], "server_readiness", "process",
                    "wall_time_ms", "http_poll", "ms", [],
                    {**cfg, "min_reps_ok": 1},
                    failure={"reason": f"probe_error: {exc}"}))
        if args.fork_server_mode != "embedded":
            all_series.append(benchlib.series(
                "A", "crush-fork-rust", "server_readiness", "process",
                "wall_time_ms", "http_poll", "ms", [],
                {**cfg, "min_reps_ok": 1},
                failure={"reason": "supervisor_not_embedded"},
                notes={"fork_server_mode": args.fork_server_mode}))
        if args.profile == "full":
            for label, path in binaries.items():
                try:
                    rec = tui_first_frame(path, dirs.get(label), cfg)
                    rec["component"] = f"crush-{label}"
                    all_series.append(rec)
                except Exception as exc:
                    all_series.append(benchlib.series(
                        "A", f"crush-{label}", "tui_first_frame", "process",
                        "wall_time_ms", "pty_first_output", "ms", [],
                        {**cfg, "min_reps_ok": 1},
                        failure={"reason": f"probe_error: {exc}"}))
        # Interleave tree benches per spec (alternate starting tree per spec).
        labels = ["upstream", "fork"]
        for i, spec in enumerate(CRUSH_BENCHES):
            order = labels if i % 2 == 0 else list(reversed(labels))
            for label in order:
                all_series += crush_go_bench_one(
                    trees[label], label, spec, cfg, args.profile)
    finally:
        dirs.cleanup()

    path = benchlib.write_result(envelope, all_series, args.out)
    ok = sum(1 for s in all_series if s["status"] == "ok")
    print(f"wrote {path}: {len(all_series)} series, {ok} ok")


if __name__ == "__main__":
    main()
