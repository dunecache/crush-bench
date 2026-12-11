#!/usr/bin/env python3
"""Clone/fetch/checkout the external Crush trees per config/refs.json.
Never modifies the trees beyond checkout. Usage: update_src.py [upstream|fork|all]"""
import json
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sh(argv, cwd=None):
    env = {k: v for k, v in os.environ.items() if k != "LD_PRELOAD"}
    r = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"{' '.join(argv)} failed: {r.stderr[-500:]}")
    return r.stdout.strip()


def ensure(name, cfg):
    dest = os.path.join(ROOT, ".src", name)
    url, ref = cfg["repo"], cfg["ref"]
    if not os.path.isdir(os.path.join(dest, ".git")):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        sh(["git", "clone", "--filter=blob:none", url, dest])
    sh(["git", "-C", dest, "fetch", "--depth", "1", "origin", ref])
    # ref may be a branch name (ls-remote tip) or a full SHA.
    sha = sh(["git", "-C", dest, "rev-parse", "FETCH_HEAD"])
    sh(["git", "-C", dest, "checkout", "-q", "--detach", sha])
    print(f"{name}: {ref} -> {sha}")
    return sha


def main():
    with open(os.path.join(ROOT, "config", "refs.json")) as f:
        refs = json.load(f)
    which = sys.argv[1] if len(sys.argv) > 1 else "all"
    for name in ("upstream", "fork"):
        if which in ("all", name):
            ensure(name, refs[name])


if __name__ == "__main__":
    main()
