#!/usr/bin/env python3
"""apply_bixi_media_overlay.py — Adapt upstream libannibale-media.dylib sources for Xiaomi MIX Flip 2 (bixi).

Applies clean, idempotent, hardware-verified deltas onto a shallow checkout of
iola1999/hackios-xnu-userland so macOS CI can build a native arm64e libannibale-media.dylib
matching bixi's actual sensors:
  - Rear Wide:  OVX8000 (mode 19, 2560x1920@30 RAW10 C-PHY + 2560x480 PDAF, 16,184 B RWCTAB03, Sunny P24C128F EEPROM)
  - Front:      OV32B40 (mode 3,  3264x1836@30 RAW10 D-PHY, 9,788 B RWCTAB03)

Zero proprietary files or vendor register tables are included in this script.

License: MIT / APSL-2.0
"""

from __future__ import annotations

import argparse
from pathlib import Path


def patch_file(path: Path, replacements: list[tuple[str, str]], tag: str) -> None:
    text = path.read_text(encoding="utf-8")
    if tag in text:
        print(f"  [SKIP] {path.name} already patched ({tag})")
        return
    for old, new in replacements:
        count = text.count(old)
        if count != 1:
            raise SystemExit(
                f"ERROR: {path}: expected 1 match for anchor ({tag}), found {count}:\n{old[:200]!r}"
            )
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")
    print(f"  [OK]   {path.name} patched ({tag})")


def apply_bixi_media_overlay(userland_dir: Path) -> None:
    svc = userland_dir / "userland" / "src" / "services"

    # 1. annibale_camera.h: align profile byte constants to bixi OVX8000 mode 19 (16184 B) & OV32B40 mode 3 (9788 B)
    patch_file(
        svc / "annibale_camera.h",
        [
            (
                "#define ANNIBALE_CAMERA_FRONT_PROFILE_BYTES 6440u",
                "/* bixi-media-overlay: OV32B40 mode 3 = 9788 B, OVX8000 mode 19 = 16184 B, cap 32768 B */\n"
                "#define ANNIBALE_CAMERA_FRONT_PROFILE_BYTES 9788u\n"
                "#define ANNIBALE_CAMERA_MAX_PROFILE_BYTES   32768u",
            ),
            (
                "#define ANNIBALE_CAMERA_BACK_PROFILE_BYTES 16136u",
                "#define ANNIBALE_CAMERA_BACK_PROFILE_BYTES 16184u",
            ),
        ],
        "bixi-media-overlay:",
    )

    # 2. camera_device_native.inc: bixi profile filenames, mode numbers (19 wide / 3 front), and bounded flexible size
    patch_file(
        svc / "camera_device_native.inc",
        [
            (
                '#define CAMERA_FRONT_PROFILE "/annibale/fw/camera-ov20b-front-mode4.tab"\n'
                '#define CAMERA_BACK_PROFILE "/annibale/fw/camera-ovx8000-wide-mode24.tab"',
                '/* bixi-media-native-overlay */\n'
                '#define CAMERA_FRONT_PROFILE "/annibale/fw/camera-ov32b40-front-mode3.tab"\n'
                '#define CAMERA_BACK_PROFILE "/annibale/fw/camera-ovx8000-wide-mode19.tab"',
            ),
            (
                "\tstruct {\n"
                "\t\tstruct annibale_camera_command command;\n"
                "\t\tuint8_t bytes[ANNIBALE_CAMERA_BACK_PROFILE_BYTES];\n"
                "\t} packet = { .command = { .command = ANNIBALE_CAMERA_PROFILE } };",
                "\tstruct {\n"
                "\t\tstruct annibale_camera_command command;\n"
                "\t\tuint8_t bytes[ANNIBALE_CAMERA_MAX_PROFILE_BYTES];\n"
                "\t} packet = { .command = { .command = ANNIBALE_CAMERA_PROFILE } };",
            ),
            (
                "\tuint32_t profile_bytes = sensor == 1 ? ANNIBALE_CAMERA_BACK_PROFILE_BYTES : ANNIBALE_CAMERA_FRONT_PROFILE_BYTES;\n"
                "\tuint32_t mode = sensor == 1 ? 24u : 4u;\n"
                "\tuint32_t capability = sensor == 1 ? ANNIBALE_CAM_INFO_FLAG_BACK_MODE24 : ANNIBALE_CAM_INFO_FLAG_FRONT_MODE4;\n"
                "\tpacket.command.bytes = profile_bytes;\n"
                "\tsource = open(sensor == 1 ? CAMERA_BACK_PROFILE : CAMERA_FRONT_PROFILE, O_RDONLY);\n"
                "\tif (source < 0) {\n"
                "\t\treturn -1;\n"
                "\t}\n"
                "\tif (fstat(source, &st) != 0) {\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif (st.st_size != profile_bytes) {\n"
                "\t\terrno = EINVAL;\n"
                "\t\tgoto fail;\n"
                "\t}",
                "\tuint32_t mode = sensor == 1 ? 19u : 3u;\n"
                "\tuint32_t capability = sensor == 1 ? ANNIBALE_CAM_INFO_FLAG_BACK_MODE24 : ANNIBALE_CAM_INFO_FLAG_FRONT_MODE4;\n"
                "\tsource = open(sensor == 1 ? CAMERA_BACK_PROFILE : CAMERA_FRONT_PROFILE, O_RDONLY);\n"
                "\tif (source < 0) {\n"
                "\t\treturn -1;\n"
                "\t}\n"
                "\tif (fstat(source, &st) != 0) {\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif (st.st_size < (off_t)sizeof(struct annibale_camera_profile) ||\n"
                "\t    st.st_size > (off_t)ANNIBALE_CAMERA_MAX_PROFILE_BYTES) {\n"
                "\t\terrno = EINVAL;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tuint32_t profile_bytes = (uint32_t)st.st_size;\n"
                "\tpacket.command.bytes = profile_bytes;",
            ),
        ],
        "bixi-media-native-overlay",
    )

    # 3. camera_device_worker.inc: tuning filename for front OV32B40 and PDAF alloc for wide mode 19
    patch_file(
        svc / "camera_device_worker.inc",
        [
            (
                '\tstatic const char *const names[] = { NULL, "ovx8000", "ov20b40" };',
                '\t/* bixi-media-worker-overlay */\n'
                '\tstatic const char *const names[] = { NULL, "ovx8000", "ov32b40" };',
            ),
            (
                "\tsize_t pd_alloc = (profile.sensor == 1u && profile.mode == 24u) ? PDAF_MAX_BYTES : 0u;",
                "\tsize_t pd_alloc = (profile.sensor == 1u && profile.mode == 19u) ? PDAF_MAX_BYTES : 0u;",
            ),
        ],
        "bixi-media-worker-overlay",
    )

    # 4. camera_pdaf.inc: support Sunny P24C128F EEPROM (vendor 0x01, V-GainMap/DCC at 0x139a/0x1554/0x1714) as well as AAC (0x10)
    patch_file(
        svc / "camera_pdaf.inc",
        [
            (
                "\tif (buf[0x0001u] != 0x10u) {\n"
                "\t\treturn false;\n"
                "\t}",
                "\t/* bixi-media-pdaf-overlay: support Sunny (0x01) and AAC (0x10) OVX8000 EEPROMs */\n"
                "\tuint8_t vendor = buf[0x0001u];\n"
                "\tif (vendor == 0x00u || vendor == 0xffu) {\n"
                "\t\treturn false;\n"
                "\t}\n"
                "\tbool sunny = (vendor != 0x10u);\n"
                "\tuint32_t off_gt = sunny ? 0x139au : 0x1399u;\n"
                "\tuint32_t off_gb = sunny ? 0x1554u : 0x1553u;\n"
                "\tuint32_t off_dv = sunny ? 0x1714u : 0x1713u;\n"
                "\tif (len < off_dv + PDAF_DCC_COUNT * 2u) {\n"
                "\t\treturn false;\n"
                "\t}",
            ),
            (
                "\t\tcal->gain_t[i] = pdaf_u16_be(buf + 0x1399u + i * 2u);\n"
                "\t\tcal->gain_b[i] = pdaf_u16_be(buf + 0x1553u + i * 2u);",
                "\t\tcal->gain_t[i] = pdaf_u16_be(buf + off_gt + i * 2u);\n"
                "\t\tcal->gain_b[i] = pdaf_u16_be(buf + off_gb + i * 2u);",
            ),
            (
                "\t\tint16_t dv = (int16_t)pdaf_u16_be(buf + 0x1713u + i * 2u);",
                "\t\tint16_t dv = (int16_t)pdaf_u16_be(buf + off_dv + i * 2u);",
            ),
        ],
        "bixi-media-pdaf-overlay:",
    )

    # 5. camera_device.c: align OV32B40 front pixel pitch (0.700 um)
    patch_file(
        svc / "camera_device.c",
        [
            (
                '\t{ 2, "Front Camera", "com.apple.avfoundation.avcapturedevice.built-in_video:1", 77.3, 0.702 },',
                '\t/* bixi-media-device-overlay: OV32B40 0.70 um pixel pitch */\n'
                '\t{ 2, "Front Camera", "com.apple.avfoundation.avcapturedevice.built-in_video:1", 78.0, 0.700 },',
            ),
        ],
        "bixi-media-device-overlay:",
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Apply bixi camera overlay to hackios-xnu-userland")
    ap.add_argument("--userland-dir", type=Path, required=True)
    args = ap.parse_args()
    print(f"=== Applying bixi media overlay to {args.userland_dir} ===")
    apply_bixi_media_overlay(args.userland_dir)


if __name__ == "__main__":
    main()
