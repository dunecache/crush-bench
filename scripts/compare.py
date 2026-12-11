#!/usr/bin/env python3
"""Compare two result JSONs (old baseline vs new), or paired Go/Rust
scenarios within one components file (--paired).

Validity rules (see docs in each result envelope):
  - ratios only within identical env_key (runner class, arch, cpu_model,
    kernel, image_os, runner_os)
  - series keys include instrument/unit/profile/bench-param: a testing.B
    median is never ratioed against a criterion estimate or a wait4 median
  - duplicate keys in one file are an error, never silently overwritten
  - equivalence_verdict series are verdicts, not numeric measurements
Amadahl projections are labelled PROJECTION and use speedup = old/new.
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchlib  # noqa: E402


def bench_param(s):
    n = s.get("notes") or {}
    if "benchtime" in n:
        return f"benchtime={n['benchtime']}"
    if "sample_size_requested" in n:
        return f"sample_size={n['sample_size_requested']}"
    return ""


def series_key(s, profile):
    return (s["track"], s["component"], s["scenario_id"], s["stage"],
            s["metric_kind"], s["instrument"], s["unit"], profile,
            bench_param(s))


def index(doc):
    prof = (doc["envelope"].get("config") or {}).get("profile", "")
    out, dups = {}, set()
    for s in doc["series"]:
        k = series_key(s, prof)
        if k in out:
            dups.add(k)
        out[k] = s
    return out, dups


def load(path):
    with open(path) as f:
        return json.load(f)


def amdahl(f, speedup):
    """Projected e2e speedup given component fraction f and component speedup."""
    if not (0 < f <= 1) or speedup <= 0:
        return None
    return 1.0 / ((1 - f) + f / speedup)


def compare(old_doc, new_doc, cfg):
    rows = []
    old, old_dups = index(old_doc)
    new, new_dups = index(new_doc)
    same_env = benchlib.env_key(old_doc["envelope"]["machine"]) == \
        benchlib.env_key(new_doc["envelope"]["machine"])
    for key in sorted(set(old) & set(new)):
        o, n = old[key], new[key]
        if key in old_dups or key in new_dups:
            rows.append({"key": key, "verdict": "INVALID_DUPLICATE_KEY",
                         "reason": "duplicate series key in input file(s)"})
            continue
        if key[4] == "equivalence_verdict":
            rows.append({"key": key, "verdict": "SKIP",
                         "reason": "equivalence verdict is not a numeric measurement"})
            continue
        if o["status"] != "ok" or n["status"] != "ok":
            rows.append({"key": key, "verdict": "SKIP",
                         "reason": f"old={o['status']} new={n['status']}"})
            continue
        if not same_env:
            rows.append({"key": key, "verdict": "INVALID_COMPARISON",
                         "reason": "environment identity differs (runner/arch/cpu/kernel/image)"})
            continue
        om, nm = o["stats"]["median"], n["stats"]["median"]
        if om in (None, 0):
            rows.append({"key": key, "verdict": "SKIP", "reason": "old_median_zero_or_missing"})
            continue
        ratio = nm / om
        verdict = "OK"
        metric = key[4]
        if metric == "peak_rss_kib":
            if ratio >= cfg["peak_rss_ratio_warn"] and (nm - om) * 1024 >= cfg["peak_rss_abs_warn_bytes"]:
                verdict = "WARN_RSS"
        else:
            warn = cfg["process_wall_ratio_warn"] if metric == "wall_time_ms" else cfg.get("microbench_ratio_warn", 1.03)
            fail = cfg["process_wall_ratio_fail"] if metric == "wall_time_ms" else cfg.get("microbench_ratio_fail", 1.10)
            if ratio >= fail:
                verdict = "FAIL_REGRESSION"
            elif ratio >= warn:
                verdict = "WARN_REGRESSION"
        rows.append({"key": key, "verdict": verdict, "old_median": om,
                     "new_median": nm, "ratio": ratio, "unit": o["unit"],
                     "delta_pct": (ratio - 1) * 100})
    return rows, set(old) - set(new), set(new) - set(old), same_env


def paired_rows(doc, scenario_map, amdahl_f=None):
    idx, _ = index(doc)
    by_scenario = {}
    for k, s in idx.items():
        by_scenario.setdefault((s["component"], s["scenario_id"], s["metric_kind"]), s)
    rows = []
    for pair in scenario_map["pairs"]:
        metric = pair["metric"]
        go = by_scenario.get(("markdown-go", pair["go"], metric))
        rust = by_scenario.get(("markdown-rust", pair["rust"], metric))
        if not go or not rust or go["status"] != "ok" or rust["status"] != "ok":
            rows.append({"pair": pair, "verdict": "SKIP",
                         "reason": f"go={go['status'] if go else 'absent'} rust={rust['status'] if rust else 'absent'}"})
            continue
        gm, rm = go["stats"]["median"], rust["stats"]["median"]
        speedup = gm / rm if rm else None
        row = {"pair": pair, "verdict": "OK", "go_median": gm,
               "rust_median": rm, "speedup": speedup}
        if amdahl_f is not None and speedup:
            row["amdahl_e2e_speedup"] = amdahl(amdahl_f, speedup)
        rows.append(row)
    return rows


def render_markdown(rows, only_old, only_new, same_env):
    lines = [f"Same-environment comparison: {'YES' if same_env else 'NO — ratios INVALID'}", "",
             "| Track | Component | Scenario | Metric | Instrument | Old median | New median | Ratio | Δ% | Verdict |",
             "|---|---|---|---|---|---:|---:|---:|---:|---|"]
    for r in rows:
        k = r["key"]
        if "ratio" in r:
            lines.append(
                f"| {k[0]} | {k[1]} | {k[2]} | {k[4]} | {k[5]} | {r['old_median']:.4g} | "
                f"{r['new_median']:.4g} | {r['ratio']:.3f} | {r['delta_pct']:+.1f}% | {r['verdict']} |")
        else:
            lines.append(f"| {k[0]} | {k[1]} | {k[2]} | {k[4]} | {k[5]} | — | — | — | — | {r['verdict']}: {r.get('reason','')} |")
    if only_old:
        lines.append(f"\nOnly in old ({len(only_old)}): " + ", ".join(
            f"{k[1]}/{k[2]}/{k[4]}/{k[5]}" for k in sorted(only_old)[:20]))
    if only_new:
        lines.append(f"Only in new ({len(only_new)}): " + ", ".join(
            f"{k[1]}/{k[2]}/{k[4]}/{k[5]}" for k in sorted(only_new)[:20]))
    return "\n".join(lines)


def render_paired(rows, amdahl_f):
    lines = ["Paired Go ↔ Rust scenarios (cross-instrument: testing.B vs criterion; "
             "ratios are same-file, same-machine)", "",
             "| Pair | Boundary | Go median | Rust median | Speedup (go/rust) | Verdict |",
             "|---|---|---:|---:|---:|---|"]
    for r in rows:
        p = r["pair"]
        if r["verdict"] == "OK":
            extra = ""
            if amdahl_f is not None and r.get("amdahl_e2e_speedup"):
                extra = f" | Amdahl e2e (f={amdahl_f}): {r['amdahl_e2e_speedup']:.3f}x PROJECTION"
            lines.append(f"| {p['go']} ↔ {p['rust']} | {p['boundary']} | {r['go_median']:.4g} | "
                         f"{r['rust_median']:.4g} | {r['speedup']:.2f}x | OK{extra} |")
        else:
            lines.append(f"| {p['go']} ↔ {p['rust']} | {p['boundary']} | — | — | — | SKIP: {r['reason']} |")
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("old", nargs="?")
    ap.add_argument("new", nargs="?")
    ap.add_argument("--paired", default=None,
                    help="scenario-map.json path; compare Go/Rust pairs within the file given as `old`")
    ap.add_argument("--gate", action="store_true")
    ap.add_argument("--amdahl-f", type=float, default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    if args.amdahl_f is not None and not (0 < args.amdahl_f <= 1):
        print(f"error: --amdahl-f must be in (0, 1], got {args.amdahl_f}", file=sys.stderr)
        return 2

    cfg = benchlib.load_regression_cfg()
    if args.paired:
        if not args.old:
            print("error: --paired needs a result file", file=sys.stderr)
            return 2
        with open(args.paired) as f:
            smap = json.load(f)
        rows = paired_rows(load(args.old), smap, args.amdahl_f)
        text = render_paired(rows, args.amdahl_f)
    else:
        if not args.old or not args.new:
            print("error: need old and new result files (or --paired)", file=sys.stderr)
            return 2
        old_doc, new_doc = load(args.old), load(args.new)
        rows, only_old, only_new, same_env = compare(old_doc, new_doc, cfg)
        text = render_markdown(rows, only_old, only_new, same_env)
        if args.amdahl_f is not None:
            proj = []
            for r in rows:
                k = r["key"]
                if k[0] != "B" or k[4] != "wall_time_ms" or "ratio" not in r:
                    continue
                speedup = 1.0 / r["ratio"] if r["ratio"] else None
                s_e2e = amdahl(args.amdahl_f, speedup) if speedup else None
                if s_e2e:
                    proj.append(f"- {k[1]}/{k[2]}: component speedup {speedup:.3f}x -> projected "
                                f"e2e speedup {s_e2e:.3f}x at f={args.amdahl_f} (PROJECTION, not measured end-to-end)")
            if proj:
                text += "\n\nAmdahl projections (Track B wall_time only; not measured):\n" + "\n".join(proj)

    if args.out:
        with open(args.out, "w") as f:
            f.write(text + "\n")
    print(text)
    if args.gate and any(r["verdict"] in ("FAIL_REGRESSION", "INVALID_DUPLICATE_KEY") for r in rows):
        print("GATE: FAIL", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
