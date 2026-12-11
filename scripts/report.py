#!/usr/bin/env python3
"""Static HTML dashboard from results/history/*.json. Stdlib only.

Every number on the page comes from a history file on disk; if a series
has no ok measurements it is listed under coverage gaps, not plotted
as zero.
"""
import glob
import html
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchlib  # noqa: E402

CSS = """
body{font-family:system-ui,sans-serif;margin:2rem;background:#0d1117;color:#e6edf3}
h1,h2{color:#58a6ff} table{border-collapse:collapse;margin:1rem 0}
th,td{border:1px solid #30363d;padding:.35rem .6rem;text-align:right}
th{background:#161b22} td:first-child,th:first-child{text-align:left}
.FAIL_REGRESSION{color:#f85149;font-weight:bold} .WARN_REGRESSION,.WARN_RSS{color:#d29922}
.OK{color:#3fb950} .SKIP,.INVALID_COMPARISON{color:#8b949e}
code{background:#161b22;padding:.1rem .3rem} .gap{color:#d29922}
"""


def load_history():
    docs = []
    for path in sorted(glob.glob(os.path.join(benchlib.ROOT, "results", "history", "*.json"))):
        try:
            with open(path) as f:
                docs.append((path, json.load(f)))
        except Exception as exc:
            print(f"warning: skipping {path}: {exc}", file=sys.stderr)
    return docs


def sparkline(values, w=240, h=48):
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    if hi == lo:
        hi = lo + 1
    pts = []
    for i, v in enumerate(values):
        x = i * w / (len(values) - 1)
        y = h - (v - lo) / (hi - lo) * (h - 4) - 2
        pts.append(f"{x:.1f},{y:.1f}")
    return (f'<svg width="{w}" height="{h}">'
            f'<polyline fill="none" stroke="#58a6ff" points="{" ".join(pts)}"/></svg>')


def main(out_path=None):
    docs = load_history()
    out_path = out_path or os.path.join(benchlib.ROOT, "dashboard", "index.html")

    # group ok series by (runner,arch,track,component,scenario,metric)
    groups = {}
    gaps = []
    verdicts = []
    for path, doc in docs:
        env = doc["envelope"]
        mach = (env["machine"].get("runner_label"), env["machine"].get("arch"))
        prof = (env.get("config") or {}).get("profile", "")
        for s in doc["series"]:
            key = (mach, prof, s["track"], s["component"], s["scenario_id"],
                   s["metric_kind"], s["instrument"])
            if s["metric_kind"] == "equivalence_verdict":
                verdicts.append((env["started_at_utc"], s["scenario_id"], s["status"]))
                continue
            if s["status"] == "ok" and s.get("stats"):
                groups.setdefault(key, []).append(
                    (env["started_at_utc"], s["stats"]["median"], s["unit"], path))
            else:
                gaps.append((mach, prof, s["track"], s["component"], s["scenario_id"],
                             s["metric_kind"], s["status"]))

    p_parts = ["<!doctype html><title>Crush performance dashboard</title>",
               f"<style>{CSS}</style>",
               "<h1>Crush performance dashboard</h1>"]
    p_parts.append(f"<p>{len(docs)} history file(s). "
                   "Every value below is read from results/history/*.json at generation time. "
                   "Cross-runner/arch comparisons are never pooled.</p>")

    for mach in sorted({k[0] for k in groups}, key=str):
        p_parts.append(f"<h2>Runner {html.escape(str(mach))}</h2>")
        p_parts.append("<table><tr><th>Profile</th><th>Track</th><th>Component</th><th>Scenario</th>"
                       "<th>Metric</th><th>Instrument</th><th>Latest median</th><th>files</th><th>Trend</th></tr>")
        for key in sorted(k for k in groups if k[0] == mach):
            _, prof, track, comp, scen, metric, instr = key
            rows = sorted(groups[key])
            latest = rows[-1]
            p_parts.append(
                f"<tr><td>{html.escape(prof)}</td><td>{html.escape(track)}</td><td>{html.escape(comp)}</td>"
                f"<td>{html.escape(scen)}</td><td>{html.escape(metric)}</td><td>{html.escape(instr)}</td>"
                f"<td>{latest[1]:.4g} {html.escape(latest[2])}</td><td>{len(rows)}</td>"
                f"<td>{sparkline([r[1] for r in rows])}</td></tr>")
        p_parts.append("</table>")

    if verdicts:
        p_parts.append("<h2>Equivalence verdicts (not numeric measurements)</h2><ul>")
        for ts, scen, st in sorted(verdicts):
            p_parts.append(f"<li>{html.escape(ts)} {html.escape(scen)}: {html.escape(st)}</li>")
        p_parts.append("</ul>")

    if gaps:
        p_parts.append("<h2>Coverage gaps (never plotted as zero)</h2><ul>")
        seen = set()
        for g in gaps:
            if g in seen:
                continue
            seen.add(g)
            p_parts.append(f'<li class="gap">{html.escape(str(g))}</li>')
        p_parts.append("</ul>")

    p_parts.append("<h2>Provenance</h2><ul>")
    for path, doc in sorted(docs):
        env = doc["envelope"]
        u = env["git"].get("upstream", {}).get("sha")
        f = env["git"].get("fork", {}).get("sha")
        p_parts.append(
            f"<li><code>{html.escape(os.path.basename(path))}</code> "
            f"{html.escape(env['started_at_utc'])} kind={html.escape(env['kind'])} "
            f"upstream={html.escape(str(u)[:12])} fork={html.escape(str(f)[:12])}</li>")
    p_parts.append("</ul>")

    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w") as f:
        f.write("\n".join(p_parts) + "\n")
    print(f"wrote {out_path} from {len(docs)} history file(s)")


if __name__ == "__main__":
    main(*sys.argv[1:])
