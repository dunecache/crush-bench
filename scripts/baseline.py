#!/usr/bin/env python3
"""Select the latest committed baseline result by envelope timestamp.

Usage: baseline.py <history_dir> <glob> <arch> <profile> <before_iso>
Prints the file path or empty string. Fresh-checkout mtimes are all
identical in CI, so mtime order is meaningless — envelope
started_at_utc is the only honest ordering.
"""
import glob
import json
import os
import sys


def main():
    hist_dir, pattern, arch, profile, before = sys.argv[1:6]
    candidates = []
    for path in glob.glob(os.path.join(hist_dir, pattern)):
        # Skip the file the current run just wrote (exact name pattern
        # without run-id suffix, e.g. app-full-amd64.json).
        if os.path.basename(path) == pattern.replace("*", "").strip("-"):
            continue
        try:
            with open(path) as f:
                doc = json.load(f)
        except Exception:
            continue
        env = doc.get("envelope", {})
        if (env.get("config") or {}).get("profile") != profile:
            continue
        mach = env.get("machine", {})
        if arch and arch not in (mach.get("arch"),):
            # arch labels: amd64->x86_64, arm64->aarch64 in uname terms
            ok = (arch == "amd64" and mach.get("arch") == "x86_64") or \
                 (arch == "arm64" and mach.get("arch") == "aarch64")
            if not ok:
                continue
        ts = env.get("started_at_utc", "")
        if before and ts >= before:
            continue
        candidates.append((ts, path))
    candidates.sort()
    print(candidates[-1][1] if candidates else "")


if __name__ == "__main__":
    main()
