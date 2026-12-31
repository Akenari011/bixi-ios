#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-$ROOT/out}"
mkdir -p "$OUT_DIR"

aarch64-linux-gnu-gcc -O2 -Wall -Wextra -static \
  -o "$OUT_DIR/bixi-f2fs-probe-arm64" \
  "$ROOT/tools/bixi_f2fs_probe.c"
aarch64-linux-gnu-strip "$OUT_DIR/bixi-f2fs-probe-arm64"
ls -lh "$OUT_DIR/bixi-f2fs-probe-arm64"
sha256sum "$OUT_DIR/bixi-f2fs-probe-arm64"
