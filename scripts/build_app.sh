#!/usr/bin/env bash
# Build a Crush binary from an external checkout, read-only w.r.t. the tree.
# Usage: scripts/build_app.sh <src_dir> <out_binary>
# Env: GOFLAGS_EXTRA, BUILD_TAGS (space separated, optional)
set -euo pipefail

SRC="${1:?src_dir required}"
OUT="${2:?out_binary required}"
mkdir -p "$(dirname "$OUT")"

export CGO_ENABLED=0
export GOEXPERIMENT=greenteagc
export GOFLAGS="-mod=readonly ${GOFLAGS_EXTRA:-}"

TAGS_ARG=()
if [ -n "${BUILD_TAGS:-}" ]; then
  TAGS_ARG=(-tags "$BUILD_TAGS")
fi

# Build into a temp path then move, so a failed build never leaves a
# stale binary at OUT that a later step could mistake for this run's.
VERSION="${VERSION:-}"
LDFLAGS="-s -w -buildid="
if [ -n "$VERSION" ]; then
  LDFLAGS="$LDFLAGS -X github.com/charmbracelet/crush/internal/version.Version=$VERSION"
fi

TMP_OUT="$(mktemp)"
trap 'rm -f "$TMP_OUT"' EXIT

(cd "$SRC" && env -u LD_PRELOAD go build "${TAGS_ARG[@]}" \
  -trimpath -buildvcs=false -ldflags="$LDFLAGS" -o "$TMP_OUT" .)

mv "$TMP_OUT" "$OUT"
trap - EXIT

echo "built $OUT"
env -u LD_PRELOAD go version -m "$OUT" | head -20
