#!/usr/bin/env python3
"""Public repository compliance gate for Akenari011/bixi-ios.

Verifies:
  1. Zero proprietary Apple / Qualcomm / Xiaomi binary files (.ipsw/.dmg/.aea/.kdk/.mbn/.fw/.efi/...)
  2. Zero credentials, tokens, or private keys
  3. Zero accidental commit of .work/ or out/ build artifacts
  4. Safety guard: BIXI_DISABLE_SLOT_WRITE stays enforced in apply_bixi_overlay.py
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

FORBIDDEN_EXTS = {
    ".ipsw", ".dmg", ".aea", ".kdk", ".xip", ".apfs",
    ".mbn", ".mdt", ".fw", ".bin", ".img", ".efi",
    ".obj", ".o", ".a", ".dylib", ".exe", ".sys", ".dll",
    ".pem", ".key", ".p12", ".pfx",
}

SECRET_PATTERNS = [
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"https://[^/\s:@]+:[^/\s@]+@github\.com"),
]

MAX_FILE_BYTES = 2 * 1024 * 1024


def list_public_files():
    out = subprocess.check_output(
        ["git", "-C", ROOT, "ls-files", "--cached", "--others", "--exclude-standard"],
        text=True,
    )
    return [line.strip() for line in out.splitlines() if line.strip()]


def main():
    files = list_public_files()
    errors = []
    for rel in files:
        if rel.startswith(".work/") or rel.startswith("out/"):
            errors.append(f"Build/work artifact tracked: {rel}")
            continue
        full = os.path.join(ROOT, rel)
        if not os.path.isfile(full):
            continue
        ext = os.path.splitext(rel)[1].lower()
        if ext in FORBIDDEN_EXTS:
            errors.append(f"Forbidden binary/secret extension: {rel}")
        size = os.path.getsize(full)
        if size > MAX_FILE_BYTES:
            errors.append(f"File exceeds 2 MiB public text limit ({size} B): {rel}")
        with open(full, "rb") as f:
            raw = f.read()
        if b"\x00" in raw[:4096]:
            errors.append(f"Unexpected binary file in public tree: {rel}")
            continue
        text = raw.decode("utf-8", errors="replace")
        for pat in SECRET_PATTERNS:
            if pat.search(text):
                errors.append(f"Potential secret matched in {rel}")

    overlay = os.path.join(ROOT, "tools/apply_bixi_overlay.py")
    if os.path.isfile(overlay):
        with open(overlay, "r", encoding="utf-8") as f:
            txt = f.read()
        if "BIXI_DISABLE_SLOT_WRITE" not in txt:
            errors.append("Safety guard BIXI_DISABLE_SLOT_WRITE missing in tools/apply_bixi_overlay.py")

    if errors:
        print("[FAIL] Public tree audit failed:")
        for e in errors:
            print("  -", e)
        sys.exit(1)

    print(f"[PASS] Verified {len(files)} public files: 0 proprietary binaries, 0 secrets, slot-write guard active.")


if __name__ == "__main__":
    main()
