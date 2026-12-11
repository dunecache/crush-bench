#!/usr/bin/env python3
"""Go-vs-Rust renderer output equivalence (Track B gate).

Tiers, weakest to strongest:
  raw_equal       byte-identical stdout
  text_equal      ANSI stripped, CRLF->LF, trailing ws trimmed per line
  collapsed_equal all whitespace collapsed — catches missing/duplicated
                  content while forgiving wrap/indent divergence (D1)

Verdict: collapsed_equal is the hard gate. text_equal=false with
collapsed_equal=true is pass-with-note D1 (wrap-only divergence).
Neither = equivalence_failure with the first differing line recorded.
Byte-identical ANSI across glamour/syntect themes is NOT required.
"""
import argparse
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import benchlib  # noqa: E402
import gen_fixtures  # noqa: E402

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)")


def strip_ansi(s):
    return ANSI_RE.sub("", s)


def normalize_text(s):
    s = strip_ansi(s).replace("\r\n", "\n")
    return "\n".join(line.rstrip() for line in s.split("\n")).strip("\n")


def normalize_collapsed(s):
    # Styling glyphs are not content (D1/D2): bullet choice (• vs -),
    # NBSP padding around inline code, punctuation spacing after padded
    # spans, and table border drawing characters (│ ─ etc).
    t = strip_ansi(s)
    t = t.replace("\u2022", "-")
    for ch in "\u2502\u2500\u250c\u2510\u2514\u2518\u251c\u2524\u252c\u2534\u253c":
        t = t.replace(ch, " ")
    t = t.replace("\xa0", " ")
    t = re.sub(r"\s+([.,;:!?])", r"\1", t)
    return " ".join(t.split())


def first_diff(a, b):
    al, bl = a.split("\n"), b.split("\n")
    for i, (x, y) in enumerate(zip(al, bl)):
        if x != y:
            return {"line": i, "go_stripped": x[:200], "rust_stripped": y[:200]}
    if len(al) != len(bl):
        return {"line": min(len(al), len(bl)),
                "go_stripped": "<extra>" if len(al) > len(bl) else "",
                "rust_stripped": "<extra>" if len(bl) > len(al) else ""}
    return None


def clean_env():
    return {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}


def run_renderer(argv, data, width=80, timeout=120):
    r = subprocess.run(argv + ["--width", str(width)], input=data,
                       capture_output=True, timeout=timeout, env=clean_env())
    if r.returncode != 0:
        raise RuntimeError(f"{argv[0]} exited {r.returncode}: "
                           f"{r.stderr[:400]!r}")
    return r.stdout.decode(errors="replace")


def build_go_render():
    out = os.path.join(benchlib.ROOT, "build", "render-go")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    env["CGO_ENABLED"] = "0"
    subprocess.run(["go", "build", "-o", out, "./cmd/render"],
                   cwd=os.path.join(benchlib.ROOT, "experiments", "render", "go"),
                   env=env, check=True, capture_output=True, text=True)
    return out


def build_rust_render():
    crate = os.path.join(benchlib.ROOT, "experiments", "render", "rust")
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    subprocess.run(["cargo", "build", "--release", "--bin", "render"],
                   cwd=crate, env=env, check=True, capture_output=True, text=True)
    return os.path.join(crate, "target", "release", "render")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--go-bin", default=None)
    ap.add_argument("--rust-bin", default=None)
    ap.add_argument("--width", type=int, default=80)
    ap.add_argument("--widths", default=None,
                    help="comma list, overrides --width (default: 80 and bench width 120)")
    args = ap.parse_args()

    cfg = benchlib.load_regression_cfg()
    fixtures = gen_fixtures.generate()
    widths = [int(w) for w in args.widths.split(",")] if args.widths else [args.width, 120]
    widths = sorted(set(widths))
    cfg0 = benchlib.load_regression_cfg()
    try:
        go_bin = args.go_bin or build_go_render()
        rust_bin = args.rust_bin or build_rust_render()
    except Exception as exc:
        envelope = benchlib.collect_envelope("equivalence", {"widths": widths})
        all_series = [benchlib.series(
            "B", "markdown", f"equivalence_{name}_w{widths[0]}", "equivalence",
            "equivalence_verdict", "substring_tiers", "verdict", [],
            {**cfg0, "min_reps_ok": 1},
            failure={"reason": f"renderer_build_failed: {exc}"})
            for name in fixtures]
        out_path = args.out or os.path.join(benchlib.ROOT, "results", "history", f"equivalence-{envelope['started_at_utc'].replace(':', '')}.json")
        benchlib.write_result(envelope, all_series, out_path)
        print(f"renderer build failed, wrote {out_path}: {exc}", file=sys.stderr)
        return 1

    config = {
        "widths": widths,
        "go_bin_sha256": benchlib.sha256_file(go_bin),
        "rust_bin_sha256": benchlib.sha256_file(rust_bin),
        "fixtures": {k: {"bytes": v["bytes"],
                         "sha256": benchlib.sha256_file(v["path"])}
                     for k, v in fixtures.items()},
        "extensions_note": "go=glamour(dark, goldmark default+GFM via glamour) "
                           "rust=pulldown-cmark(options default in renderer)",
    }
    envelope = benchlib.collect_envelope("equivalence", config)
    all_series = []
    for width in widths:
     for name, info in fixtures.items():
        with open(info["path"], "rb") as f:
            data = f.read()
        try:
            go_out = run_renderer([go_bin], data, width)
            rust_out = run_renderer([rust_bin], data, width)
        except Exception as exc:
            all_series.append(benchlib.series(
                "B", "markdown", f"equivalence_{name}_w{width}", "equivalence",
                "equivalence_verdict", "substring_tiers", "verdict", [],
                {**cfg, "min_reps_ok": 1},
                failure={"reason": f"renderer_failed: {exc}"}))
            continue
        tiers = {
            "raw_equal": go_out == rust_out,
            "text_equal": normalize_text(go_out) == normalize_text(rust_out),
            "collapsed_equal": normalize_collapsed(go_out) == normalize_collapsed(rust_out),
        }
        notes = {"tiers": tiers}
        if tiers["collapsed_equal"]:
            status_vals = [1.0]
            if not tiers["text_equal"]:
                notes["divergence"] = "D1_wrap_or_whitespace_only"
        else:
            status_vals = []
            notes["divergence"] = "content_mismatch"
            notes["first_diff"] = first_diff(normalize_text(go_out),
                                             normalize_text(rust_out))
        rec = benchlib.series(
            "B", "markdown", f"equivalence_{name}_w{width}", "equivalence",
            "equivalence_verdict", "substring_tiers", "verdict",
            status_vals, {**cfg, "min_reps_ok": 1}, notes=notes)
        if not tiers["collapsed_equal"]:
            rec["status"] = "equivalence_failure"
            rec["stats"] = None
        all_series.append(rec)
        print(f"{name}: {tiers} -> {rec['status']}")

    out = args.out or os.path.join(
        benchlib.ROOT, "results", "history",
        f"equivalence-{envelope['started_at_utc'].replace(':', '')}.json")
    benchlib.write_result(envelope, all_series, out)
    print(f"wrote {out}")
    failed = [s for s in all_series if s["status"] != "ok"]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
