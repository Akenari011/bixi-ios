#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-${ROOT_DIR}/out}"
mkdir -p "${OUT_DIR}"

echo "[1/2] Building static ARM64 bixi-f2fs-probe-arm64..."
aarch64-linux-gnu-gcc -O2 -Wall -Wextra -Werror -static \
    -o "${OUT_DIR}/bixi-f2fs-probe-arm64" \
    "${ROOT_DIR}/tools/bixi_f2fs_probe.c"
aarch64-linux-gnu-strip "${OUT_DIR}/bixi-f2fs-probe-arm64"

echo "[2/2] Building static ARM64 bixi-gpt-carve-arm64..."
aarch64-linux-gnu-gcc -O2 -Wall -Wextra -Werror -static \
    -o "${OUT_DIR}/bixi-gpt-carve-arm64" \
    "${ROOT_DIR}/tools/bixi_gpt_carve.c"
aarch64-linux-gnu-strip "${OUT_DIR}/bixi-gpt-carve-arm64"

ls -lh "${OUT_DIR}/bixi-f2fs-probe-arm64" "${OUT_DIR}/bixi-gpt-carve-arm64"
sha256sum "${OUT_DIR}/bixi-f2fs-probe-arm64" "${OUT_DIR}/bixi-gpt-carve-arm64"
