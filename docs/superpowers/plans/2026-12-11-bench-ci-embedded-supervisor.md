# Bench CI: Embedded Supervisor Comparison Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Update `bench-full` CI so the fork is built exactly like its release artifact (Linux embedded Rust supervisor via the fork's own `task build:embedded`) and server probes compare three implementations in one job — upstream Go server, fork Go server (`CRUSH_SUPERVISOR=go`), fork embedded Rust server (default) — while `bench-full` becomes Track-A-only (Track B experiments stay in `bench-pr`).

**Architecture:** Fork build logic lives in the fork (`Taskfile.yaml` `supervisor:build`/`build:embedded` tasks from PR #105, head `97a3b4e23`); crush-bench only invokes it conditionally and records provenance. `run_app_bench.py` gains a pure `build_server_specs()` producing probe specs `(label, binary_path, env_extra, dirs_label)`; warmup extraction spawn for the Rust label is discarded before measured reps. No changes to upstream/fork source trees (embed staging file is gitignored and removed after build).

**Tech Stack:** GitHub Actions (pinned action SHAs), Taskfile (`task` binary via arduino/setup-task v2.0.0), Go 1.27.4, Rust 1.99.1 (existing pin), Python 3 stdlib only.

**Spec:** Approved design in conversation 2026-12-11 (embedded build mirroring fork `release.yml`, three-way probes, Track B stays in `bench-pr`). No separate spec file exists — the user instructed "don't write docs" for this repo; this plan file is the exception explicitly requested on 2026-12-11.

## Global Constraints

- Identical build treatment: same Go flags for both trees (`-trimpath -buildvcs=false -ldflags="-s -w -buildid= -X ...Version=<short-sha>"`, `CGO_ENABLED=0`, `GOEXPERIMENT=greenteagc`); the *only* fork-specific addition is `-tags=embedsupervisor` via the fork's own task.
- Never modify either Crush checkout: generated embed file `internal/supervisorbin/crush-supervisor_linux_<arch>` is gitignored in the fork and removed by the workflow after the build; final `git status --porcelain` assertion must still pass for both trees.
- Missing measurements are typed statuses (`missing_measurement`/`bench_failure`), never zero values, never `ok`.
- Comparisons only within same job/matrix cell; env identity per `benchlib.env_key`.
- No new documentation files in the repo (user instruction); code comments only.
- Semantic commits, one per task.

## Review Focus

- **Fork binary silently built without embed** (task skips cargo on unexpected GOOS/GOARCH, or `dist/` missing so `cp` is skipped): a person would expect the fork-rust probe to fail loudly, not record Go-server numbers under a Rust label. Pinned by Task 4's dispatch assertion (fork-rust series must be `ok` with supervisor provenance in envelope).
- **`CRUSH_SUPERVISOR_BIN` leaking into probe env** would override embedded resolution (fork `supervisor.go:85` env wins over embed): probe env must assert its absence. Pinned by Task 1 test.
- **First-spawn extraction contaminating rep 1**: extraction is hash-cached under `XDG_CACHE_HOME`; without a discarded warmup spawn, rep 1 measures file extraction, not server readiness. Pinned by Task 1 notes (`warmup_extraction_spawn: true`, `failed_reps` counted).
- **`CRUSH_SUPERVISOR=go` probe accidentally inheriting a rust selection** from job env: env_extra must set it explicitly per spec. Pinned by Task 1 test on spec contents.
- **Historical series continuity**: historical server rows use component `crush-fork`; renaming breaks trends in `report.py`/`compare.py`. Go-mode keeps component name `crush-fork`; only the new Rust rows get `crush-fork-rust`. Pinned by Task 1 test.

---

### Task 1: Three-way server probes in `run_app_bench.py`

**Files:**
- Modify: `scripts/run_app_bench.py` (`server_probe`, `server_series`, `main` args/config)
- Test: `scripts/test_benchlib.py`

**Interfaces:**
- Consumes: `benchlib.series(...)`, `LabelDirs.get(label)`, `server_probe(binary, dirs_label, env_extra=None) -> {ready_ms, idle_rss_kib, shutdown_ms}`
- Produces:
  - `build_server_specs(upstream_bin: str, fork_bin: str, fork_server_mode: str) -> list[ServerSpec]` where `ServerSpec` is a dict `{label, component, binary, env_extra}`; specs are exactly:
    - `{"label": "upstream", "component": "crush-upstream", "binary": upstream_bin, "env_extra": {}}`
    - `{"label": "fork", "component": "crush-fork", "binary": fork_bin, "env_extra": {"CRUSH_SUPERVISOR": "go"}}`
    - plus, only when `fork_server_mode == "embedded"`: `{"label": "fork-rust", "component": "crush-fork-rust", "binary": fork_bin, "env_extra": {}}`
  - `server_series(specs, dirs, cfg, warmup_labels: set[str])` — ABBA pairs over specs (pair 0 in order, pair 1 reversed), 2 reps/spec; for labels in `warmup_labels`, one discarded `server_probe` runs before measured reps.
  - CLI: `--fork-server-mode {embedded,go}` (default `go`), `--supervisor-bin PATH` (optional; hashed into envelope config as {sha256, size_bytes}).
  - When mode is `go`: one extra series `crush-fork-rust/server_readiness/wall_time_ms` with `status=missing_measurement`, failure reason `supervisor_not_embedded`.

- [ ] **Step 1: Write the failing test**

Append to `scripts/test_benchlib.py` (importing `run_app_bench`):

```python
def test_server_specs_embedded():
    import run_app_bench as rab
    specs = rab.build_server_specs("/b/up", "/b/fk", "embedded")
    labels = [s["label"] for s in specs]
    assert labels == ["upstream", "fork", "fork-rust"]
    assert specs[1]["env_extra"] == {"CRUSH_SUPERVISOR": "go"}
    assert specs[1]["component"] == "crush-fork"       # history continuity
    assert specs[2]["component"] == "crush-fork-rust"
    assert all("CRUSH_SUPERVISOR_BIN" not in s["env_extra"] for s in specs)


def test_server_specs_go_mode():
    import run_app_bench as rab
    specs = rab.build_server_specs("/b/up", "/b/fk", "go")
    assert [s["label"] for s in specs] == ["upstream", "fork"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python3 scripts/test_benchlib.py`
Expected: FAIL (`build_server_specs` does not exist)

- [ ] **Step 3: Implement**

In `scripts/run_app_bench.py`:
- Add `build_server_specs(upstream_bin, fork_bin, fork_server_mode)` exactly per Interfaces above.
- Change `server_probe(binary, dirs_label)` → `server_probe(binary, dirs_label, env_extra=None)`; merge env_extra into probe env *after* `isolated_env`, and explicitly pop `CRUSH_SUPERVISOR_BIN` from the merged env (embedded resolution must not be overridden; see `supervisor.go:85` in fork).
- Rewrite `server_series(binaries, dirs, cfg)` → `server_series(specs, dirs, cfg)`: values keyed by spec label; `dirs.get(spec["label"])` per spec (fork-go and fork-rust get *separate* LabelDirs so extraction caches don't share); before pair 0, for each spec whose `env_extra` lacks `CRUSH_SUPERVISOR=go` and whose label is `fork-rust`, run one discarded `server_probe` (warmup extraction). Series component names from spec. Notes per series: `{"probe_reps": 2, "failed_reps": n, "execution_order": [...], "server_mode": label}`.
- In `main()`: add args above; build specs via `build_server_specs`; if mode is `go`, append the single `missing_measurement` fork-rust readiness series described in Interfaces; record in envelope `config`: `fork_server_mode`, `fork_supervisor` (hash info from `--supervisor-bin` via existing `binary_info`, or `None`).

- [ ] **Step 4: Run test to verify it passes**

Run: `python3 scripts/test_benchlib.py && python3 -m py_compile scripts/run_app_bench.py && python3 scripts/run_app_bench.py --help`
Expected: tests ok; help shows new flags

- [ ] **Step 5: Commit**

```bash
git add scripts/run_app_bench.py scripts/test_benchlib.py
git commit -m "feat(app-bench): three-way server probes (upstream, fork-go, fork-rust)"
```

### Task 2: Embedded fork build in `bench-full.yml`

**Files:**
- Modify: `.github/workflows/bench-full.yml` (build step, setup-task step, rust-cache workspaces, build-info recording)
- Modify: `scripts/run_app_bench.py` (only if Task 1 CLI wiring needs the `--supervisor-bin` hash path — already in Task 1 interfaces; no further change expected)

**Interfaces:**
- Consumes: fork checkout at `$GITHUB_WORKSPACE/fork` (may or may not contain `build:embedded` task / `supervisor/Cargo.toml`), `results/crush-upstream` from existing build step.
- Produces: `results/crush-fork` (embedded when available), `results/fork-supervisor` (staged supervisor binary copy, for hashing), workflow outputs/env `FORK_SERVER_MODE=embedded|go` consumed by Task 4's dispatch args in the same job (`--fork-server-mode $FORK_SERVER_MODE --supervisor-bin results/fork-supervisor` when embedded).

- [ ] **Step 1: Write the failing check**

Local dry-run script (no CI yet): in a scratch copy semantics check —
Run: `grep -q 'build:embedded:' fork/Taskfile.yaml` against `~/projects/crush-bench/.src/fork` (pre-merge: absent) and against PR head via `git -C ~/.local/share/opencode/worktree/047cf3/rust-supervisor show origin/feat/rust-supervisor-p0-p1:Taskfile.yaml | grep -q 'build:embedded:'` (present).
Expected: absent locally, present on PR head — confirms the conditional needed.

- [ ] **Step 2: Implement workflow changes**

In `.github/workflows/bench-full.yml`:
- Add setup-task step pinned: `arduino/setup-task@b91d5d2c96a56797b48ac1e0e89220bf64044611` (v2.0.0).
- Replace the fork half of "Build both binaries" with:

```yaml
      - name: Build fork (embedded supervisor when available)
        env:
          FK_SHA: ${{ needs.resolve.outputs.fork_sha }}
        run: |
          if [ -f "$GITHUB_WORKSPACE/fork/supervisor/Cargo.toml" ] && grep -q '^  build:embedded:' "$GITHUB_WORKSPACE/fork/Taskfile.yaml"; then
            (cd "$GITHUB_WORKSPACE/fork" && task build:embedded VERSION=${FK_SHA:0:12})
            cp "$GITHUB_WORKSPACE/fork/crush" "$GITHUB_WORKSPACE/results/crush-fork"
            cp "$GITHUB_WORKSPACE/fork/dist/crush-supervisor" "$GITHUB_WORKSPACE/results/fork-supervisor"
            rm -f "$GITHUB_WORKSPACE/fork/internal/supervisorbin/crush-supervisor_linux_"*
            echo "FORK_SERVER_MODE=embedded" >> "$GITHUB_ENV"
          else
            VERSION=${FK_SHA:0:12} bash bench/scripts/build_app.sh "$GITHUB_WORKSPACE/fork" "$GITHUB_WORKSPACE/results/crush-fork"
            echo "FORK_SERVER_MODE=go" >> "$GITHUB_ENV"
          fi
          ls -lh "$GITHUB_WORKSPACE/results"/crush-*
```

(Upstream build line stays as-is above it. Note: `task` env `GOFLAGS=-tags=embedsupervisor` overrides job `GOFLAGS=-mod=readonly`; harmless because Go defaults to `-mod=readonly` — see Global Constraints. Do not "fix" by exporting GOFLAGS into the task step.)

- Rust-cache step: `workspaces:` becomes multi-line `bench/experiments/render/rust` + `fork/supervisor`.
- Application benchmarks step gains: `--fork-server-mode ${{ env.FORK_SERVER_MODE }}` and, when embedded, `--supervisor-bin "$GITHUB_WORKSPACE/results/fork-supervisor"` (build the flag conditionally in shell to keep YAML simple).

- [ ] **Step 3: Verify YAML + shell syntax**

Run: `python3 -c "import yaml; yaml.safe_load(open('.github/workflows/bench-full.yml'))"` and `bash -n` on extracted run blocks if edited by hand.
Expected: parses clean.

- [ ] **Step 4: Commit**

```bash
git add .github/workflows/bench-full.yml
git commit -m "ci(bench-full): build fork via task build:embedded when available"
```

### Task 3: Drop Track B from `bench-full` (keep in `bench-pr`)

**Files:**
- Modify: `.github/workflows/bench-full.yml` (remove Equivalence gate + Component benchmarks steps)

**Interfaces:**
- Consumes: nothing new.
- Produces: `bench-full` = Track A only; `upstream-tracking` (calls bench-full) therefore also Track-A-only — intended per design. `bench-pr.yml` unchanged (equivalence + components remain the experiment gate).

- [ ] **Step 1: Remove steps**

Delete the "Equivalence gate (Go vs Rust renderer output)" and "Component benchmarks (Go vs Rust markdown)" steps from the bench job. Keep dashboard regeneration (reads whatever history exists).

- [ ] **Step 2: Verify**

Run: YAML parse (Task 2 Step 3 command) + `grep -n 'run_components\|equivalence.py' .github/workflows/bench-full.yml` → no matches; same grep on `bench-pr.yml` → matches remain.
Expected: full has none, PR workflow untouched.

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/bench-full.yml
git commit -m "ci(bench-full): Track A only; experiments stay in bench-pr"
```

### Task 4: Verification dispatch against PR head (pre-merge)

**Files:** none (CI execution + artifact inspection)

**Interfaces:**
- Consumes: Tasks 1–3 on `main` of crush-bench; fork PR head `97a3b4e239193cd09454624c9b0672ec0ad0b4ff`.
- Produces: evidence that embedded fork probes pass pre-merge.

- [ ] **Step 1: Push and dispatch**

```bash
git push origin main
gh workflow run bench-full.yml --repo dunecache/crush-bench --ref main \
  -f upstream_ref=main -f fork_ref=97a3b4e239193cd09454624c9b0672ec0ad0b4ff -f commit_history=false
```

- [ ] **Step 2: Watch to completion**

Run: `gh run watch <id> --repo dunecache/crush-bench --exit-status`
Expected: success, both arch jobs green (first run may take longer: cold cargo build of the supervisor).

- [ ] **Step 3: Assert on artifacts**

Download artifacts; assert with a small Python check:
- `app-full-<arch>.json` envelope `config.fork_server_mode == "embedded"` and `config.fork_supervisor.sha256` present.
- Series `crush-fork-rust/server_readiness` and `crush-fork/server_readiness` both `status == "ok"`.
- `crush-upstream` startup series unchanged in shape (no new non-ok statuses beyond known flakes).
Expected: all assertions pass. If fork-rust is `bench_failure` with supervisor-not-found, the embed did not take effect — stop, diagnose build step logs (`task build:embedded` output), do not commit history from this dispatch.

- [ ] **Step 4: Post-merge follow-up (no code change)**

After PR #105 merges, dispatch once with defaults (`fork_ref=main`, `commit_history=true`) and confirm history commits and fork-rust stays ok. Record run IDs in the commit/notes of that dispatch only — no workflow change.

- [ ] **Step 5: Commit (only if verification required fixes)**

```bash
git add -A
git commit -m "fix(ci): <what verification caught>"
git push origin main
```
