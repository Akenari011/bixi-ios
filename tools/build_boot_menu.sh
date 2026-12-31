#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
OUT_DIR="${1:-${ROOT_DIR}/out}"
mkdir -p "${OUT_DIR}"

OBJ="${OUT_DIR}/bixi_boot_menu.obj"
EFI="${OUT_DIR}/BixiBootMenu.efi"

echo "[1/2] Compiling freestanding AArch64 UEFI BixiBootMenu.efi..."
clang --target=aarch64-unknown-windows \
    -ffreestanding -fno-builtin -fno-stack-protector -fshort-wchar \
    -mgeneral-regs-only -O2 -Wall -Wextra -Werror \
    -c "${ROOT_DIR}/tools/bixi_boot_menu.c" -o "${OBJ}"

lld-link /subsystem:efi_application /entry:efi_main /nodefaultlib \
    /base:0xA0800000 /out:"${EFI}" "${OBJ}"

rm -f "${OBJ}"

echo "[2/2] Verifying AArch64 PE/COFF header..."
python3 - "${EFI}" <<'PY'
import struct, sys
p = sys.argv[1]
d = open(p, "rb").read()
assert d[:2] == b"MZ", "bad MZ"
pe = struct.unpack_from("<I", d, 0x3C)[0]
assert d[pe:pe+4] == b"PE\x00\x00", "bad PE"
mach = struct.unpack_from("<H", d, pe+4)[0]
opt = struct.unpack_from("<H", d, pe+24)[0]
sub = struct.unpack_from("<H", d, pe+24+68)[0]
assert mach == 0xAA64 and opt == 0x20B and sub == 10, (hex(mach), hex(opt), sub)
print(f"  [PASS] Verified AArch64 UEFI PE/COFF: {p} ({len(d)} bytes)")
PY
sha256sum "${EFI}"
