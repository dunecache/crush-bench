#!/usr/bin/env python3
"""Compare two result JSONs (old baseline vs new).

Comparisons are only valid within the same runner label + arch.
Cross-environment pairs are reported as INVALID_COMPARISON, never
silently ratioed. Gate mode exits 1 on hard-fail thresholds from
config/regression.json (effect size first; these are medians over
>=min_reps_ok reps or the series is skipped with a note).
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchlib  # noqa: E402


def series_key(s):
    return (s["track"], s["component"], s["scenario_id"], s["stage"],
            s["metric_kind"])


def load(path):
    with open(path) as f:
        return json.load(f)


def env_label(doc):
    m = doc["envelope"]["machine"]
    return m.get("runner_label"), m.get("arch")


def compare(old_doc, new_doc, cfg):
    rows = []
    old = {series_key(s): s for s in old_doc["series"]}
    new = {series_key(s): s for s in new_doc["series"]}
    same_env = env_label(old_doc) == env_label(new_doc)
    for key in sorted(set(old) & set(new)):
        o, n = old[key], new[key]
        if o["status"] != "ok" or n["status"] != "ok":
            rows.append({"key": key, "verdict": "SKIP",
                         "reason": f"old={o['status']} new={n['status']}"})
            continue
        if not same_env:
            rows.append({"key": key, "verdict": "INVALID_COMPARISON",
                         "reason": f"env {env_label(old_doc)} vs {env_label(new_doc)}"})
            continue
        om = o["stats"]["median"]
        nm = n["stats"]["median"]
        if om in (None, 0):
            rows.append({"key": key, "verdict": "SKIP", "reason": "old_median_zero_or_missing"})
            continue
        ratio = nm / om
        verdict = "OK"
        metric = key[4]
        warn = cfg["process_wall_ratio_warn"] if metric == "wall_time_ms" else cfg.get("microbench_ratio_warn", 1.03)
        fail = cfg["process_wall_ratio_fail"] if metric == "wall_time_ms" else cfg.get("microbench_ratio_fail", 1.10)
        if metric == "peak_rss_kib":
            warn = cfg["peak_rss_ratio_warn"]
            if ratio >= warn and (nm - om) * 1024 >= cfg["peak_rss_abs_warn_bytes"]:
                verdict = "WARN_RSS"
        elif ratio >= fail:
            verdict = "FAIL_REGRESSION"
        elif ratio >= warn:
            verdict = "WARN_REGRESSION"
        rows.append({"key": key, "verdict": verdict, "old_median": om,
                     "new_median": nm, "ratio": ratio, "unit": o["unit"],
                     "delta_pct": (ratio - 1) * 100})
    only_old = set(old) - set(new)
    only_new = set(new) - set(old)
    return rows, only_old, only_new, same_env


def amdahl(f, s_comp):
    if f <= 0 or s_comp <= 0:
        return None
    return 1.0 / ((1 - f) + f / s_comp)


def render_markdown(rows, only_old, only_new, same_env):
    lines = []
    lines.append(f"Same-environment comparison: {'YES' if same_env else 'NO — ratios INVALID'}")
    lines.append("")
    lines.append("| Track | Component | Scenario | Metric | Old median | New median | Ratio | Δ% | Verdict |")
    lines.append("|---|---|---|---|---:|---:|---:|---:|---|")
    for r in rows:
        k = r["key"]
        if "ratio" in r:
            lines.append(
                f"| {k[0]} | {k[1]} | {k[2]} | {k[4]} | {r['old_median']:.4g} | "
                f"{r['new_median']:.4g} | {r['ratio']:.3f} | {r['delta_pct']:+.1f}% | {r['verdict']} |")
        else:
            lines.append(f"| {k[0]} | {k[1]} | {k[2]} | {k[4]} | — | — | — | — | {r['verdict']}: {r.get('reason','')} |")
    if only_old:
        lines.append(f"\nOnly in old ({len(only_old)}): " + ", ".join(
            f"{k[1]}/{k[2]}/{k[4]}" for k in sorted(only_old)[:20]))
    if only_new:
        lines.append(f"Only in new ({len(only_new)}): " + ", ".join(
            f"{k[1]}/{k[2]}/{k[4]}" for k in sorted(only_new)[:20]))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("old")
    ap.add_argument("new")
    ap.add_argument("--gate", action="store_true",
                    help="exit 1 on FAIL_REGRESSION rows")
    ap.add_argument("--amdahl-f", type=float, default=None,
                    help="component fraction f for an Amdahl projection on wall_time_ms rows")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    cfg = benchlib.load_regression_cfg()
    old_doc, new_doc = load(args.old), load(args.new)
    rows, only_old, only_new, same_env = compare(old_doc, new_doc, cfg)
    text = render_markdown(rows, only_old, only_new, same_env)

    if args.amdahl_f is not None:
        walls = [r for r in rows if r["key"][4] == "wall_time_ms" and "ratio" in r]
        proj = []
        for r in walls:
            s_e2e = amdahl(args.amdahl_f, r["ratio"])
            if s_e2e:
                proj.append(f"- {r['key'][1]}/{r['key'][2]}: component ratio "
                            f"{r['ratio']:.3f} -> projected e2e speedup {s_e2e:.3f}x "
                            f"at f={args.amdahl_f} (PROJECTION, not measured end-to-end)")
        if proj:
            text += "\n\nAmdahl projections (not measured):\n" + "\n".join(proj)

    if args.out:
        with open(args.out, "w") as f:
            f.write(text + "\n")
    print(text)
    if args.gate and any(r["verdict"] == "FAIL_REGRESSION" for r in rows):
        print("GATE: FAIL", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
