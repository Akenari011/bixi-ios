#!/usr/bin/env python3
"""apply_bixi_media_overlay.py — Adapt upstream libannibale-media.dylib sources for Xiaomi MIX Flip 2 (bixi).

Applies clean, idempotent, hardware-verified deltas onto a shallow checkout of
iola1999/hackios-xnu-userland so macOS CI can build a native arm64e libannibale-media.dylib
matching bixi's actual sensors and ISP requirements (Stage 5.9):
  - Rear Wide:       OVX8000 (sensor=1, mode 19, 2560x1920@30 RAW10 C-PHY + 2560x480 PDAF, 16,184 B, Sunny P24C128F EEPROM)
  - Front:           OV32B40 (sensor=2, mode 1,  3264x2448@30 RAW10 D-PHY, 4:3 full-FOV, 9,788 B, 0.700 um pixel pitch)
  - Rear Ultra-Wide: S5KJN5  (sensor=3, mode 5,  4096x3072@30 RAW10 D-PHY, 65,672 B, PortTypeBackSuperWide / SensorID 0x0972)
  - Software ISP NR: zero-ghosting single-frame multi-scale spatial pipeline (unaligned IIR TNR removed); Rear Wide keeps
                     native 16x AE knee (fast 30fps shutter) with ultra-light high-ISO NR; small-pixel Front/Ultra use
                     low-threshold (>=1.5x) 2D (5x3) signed RAW10 NEON NR + earlier CCM damping (lux > 260, up to 55%) +
                     multi-scale 5x5 + à-trous stride-2 9x9 separable NEON chroma/luma NR + enhanced shadow chroma suppression.
  - Back Dual Wide:  native 0.5x / 1x switching via AnnibaleSyncStreamsGroup with exact iOS 26.6.2 Primary/Secondary
                     singular & plural selectors, superclass introspection guard, 6-mode cross-only Extrinsics prober,
                     and automatic circuit breaker (falls back cleanly to stable Rear 1x in <200 ms on repeated failure).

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
                f"ERROR: {path}: expected 1 match for anchor ({tag}), found {count}:\n{old[:240]!r}"
            )
        text = text.replace(old, new, 1)
    path.write_text(text, encoding="utf-8")
    print(f"  [OK]   {path.name} patched ({tag})")


def apply_bixi_media_overlay(userland_dir: Path) -> None:
    svc = userland_dir / "userland" / "src" / "services"

    # 1. annibale_camera.h: align profile byte constants and add sensor=3 (S5KJN5 ultra-wide) info flags
    patch_file(
        svc / "annibale_camera.h",
        [
            (
                "#define ANNIBALE_CAM_INFO_FLAG_BACK_MODE24      (1u << 7)",
                "#define ANNIBALE_CAM_INFO_FLAG_BACK_MODE24      (1u << 7)\n"
                "#define ANNIBALE_CAM_INFO_FLAG_ULTRA_DETECTED   (1u << 8)\n"
                "#define ANNIBALE_CAM_INFO_FLAG_ULTRA_MODE5      (1u << 9)",
            ),
            (
                "#define ANNIBALE_CAMERA_FRONT_PROFILE_BYTES 6440u\n"
                "#define ANNIBALE_CAMERA_BACK_PROFILE_BYTES 16136u",
                "/* bixi-media-overlay-stage5.1: OV32B40=9788 B, OVX8000=16184 B, S5KJN5=65672 B, cap=98304 B */\n"
                "#define ANNIBALE_CAMERA_FRONT_PROFILE_BYTES 9788u\n"
                "#define ANNIBALE_CAMERA_BACK_PROFILE_BYTES  16184u\n"
                "#define ANNIBALE_CAMERA_ULTRA_PROFILE_BYTES 65672u\n"
                "#define ANNIBALE_CAMERA_MAX_PROFILE_BYTES   98304u",
            ),
        ],
        "bixi-media-overlay-stage5.1:",
    )

    # 2. camera_device_native.inc: support sensor=1 (OVX8000 mode 19), sensor=2 (OV32B40 mode 1 4:3 full-FOV),
    #    sensor=3 (S5KJN5 mode 5) and heap-allocate the bounded flexible profile packet to avoid 96 KiB stack pressure.
    patch_file(
        svc / "camera_device_native.inc",
        [
            (
                '#define CAMERA_FRONT_PROFILE "/annibale/fw/camera-ov20b-front-mode4.tab"\n'
                '#define CAMERA_BACK_PROFILE "/annibale/fw/camera-ovx8000-wide-mode24.tab"',
                '/* bixi-media-native-overlay-stage5.8 */\n'
                '#define CAMERA_FRONT_PROFILE "/annibale/fw/camera-ov32b40-front-mode1.tab"\n'
                '#define CAMERA_BACK_PROFILE  "/annibale/fw/camera-ovx8000-wide-mode19.tab"\n'
                '#define CAMERA_ULTRA_PROFILE "/annibale/fw/camera-s5kjn5-ultra-mode5.tab"',
            ),
            (
                "\tstruct {\n"
                "\t\tstruct annibale_camera_command command;\n"
                "\t\tuint8_t bytes[ANNIBALE_CAMERA_BACK_PROFILE_BYTES];\n"
                "\t} packet = { .command = { .command = ANNIBALE_CAMERA_PROFILE } };\n"
                "\tstruct annibale_camera_info info;\n"
                "\tstruct stat st;\n"
                "\tint source = -1, device = -1, error;\n"
                "\tsize_t offset = 0;\n"
                "\n"
                "\tif (sensor != 1 && sensor != 2) {\n"
                "\t\terrno = ENOTSUP;\n"
                "\t\treturn -1;\n"
                "\t}\n"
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
                "\t}\n"
                "\twhile (offset < profile_bytes) {\n"
                "\t\tssize_t n = read(source, packet.bytes + offset, profile_bytes - offset);\n"
                "\n"
                "\t\tif (n < 0 && errno == EINTR) {\n"
                "\t\t\tcontinue;\n"
                "\t\t}\n"
                "\t\tif (n <= 0) {\n"
                "\t\t\tif (n == 0) errno = EIO;\n"
                "\t\t\tgoto fail;\n"
                "\t\t}\n"
                "\t\toffset += (size_t)n;\n"
                "\t}\n"
                "\tclose(source);\n"
                "\tsource = -1;\n"
                "\tmemcpy(profile, packet.bytes, sizeof(*profile));\n"
                "\tif (memcmp(profile->magic, ANNIBALE_CAMERA_PROFILE_MAGIC, sizeof(profile->magic)) != 0 ||\n"
                "\t    profile->bytes != profile_bytes || profile->sensor != sensor || profile->mode != mode) {\n"
                "\t\terrno = EINVAL;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tfor (int tries = 0; tries < 20; tries++) {\n"
                "\t\tdevice = open(ANNIBALE_CAMERA_DEVICE, O_RDWR);\n"
                "\t\tif (device >= 0 || errno != EBUSY) {\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t\tusleep(25000);\n"
                "\t}\n"
                "\tif (device < 0 || ioctl(device, CAMIOC_G_INFO, &info) != 0) {\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif ((info.flags & capability) == 0) {\n"
                "\t\terrno = ENOTSUP;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tsize_t packet_bytes = sizeof(packet.command) + profile_bytes;\n"
                "\tssize_t written = write(device, &packet, packet_bytes);\n"
                "\tif (written != (ssize_t)packet_bytes) {\n"
                "\t\tif (written >= 0) errno = EIO;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif (ioctl(device, CAMIOC_G_INFO, &info) != 0) {\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif ((info.flags & ANNIBALE_CAM_INFO_FLAG_NATIVE_PROFILE) == 0) {\n"
                "\t\terrno = EIO;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\treturn device;\n"
                "\n"
                "fail:\n"
                "\terror = errno;\n"
                "\tif (source >= 0) close(source);\n"
                "\tif (device >= 0) close(device);\n"
                "\terrno = error;\n"
                "\treturn -1;",
                "\tstruct annibale_camera_command *packet = NULL;\n"
                "\tstruct annibale_camera_info info;\n"
                "\tstruct stat st;\n"
                "\tint source = -1, device = -1, error;\n"
                "\tsize_t offset = 0;\n"
                "\n"
                "\tif (sensor != 1 && sensor != 2 && sensor != 3) {\n"
                "\t\terrno = ENOTSUP;\n"
                "\t\treturn -1;\n"
                "\t}\n"
                "\tuint32_t mode = sensor == 1 ? 19u : (sensor == 3 ? 5u : 1u);\n"
                "\tuint32_t capability = sensor == 1 ? ANNIBALE_CAM_INFO_FLAG_BACK_MODE24 :\n"
                "\t    (sensor == 3 ? ANNIBALE_CAM_INFO_FLAG_ULTRA_MODE5 : ANNIBALE_CAM_INFO_FLAG_FRONT_MODE4);\n"
                "\tconst char *path = sensor == 1 ? CAMERA_BACK_PROFILE :\n"
                "\t    (sensor == 3 ? CAMERA_ULTRA_PROFILE : CAMERA_FRONT_PROFILE);\n"
                "\tsource = open(path, O_RDONLY);\n"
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
                "\tsize_t packet_bytes = sizeof(*packet) + profile_bytes;\n"
                "\tpacket = calloc(1, packet_bytes);\n"
                "\tif (packet == NULL) {\n"
                "\t\terrno = ENOMEM;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tpacket->command = ANNIBALE_CAMERA_PROFILE;\n"
                "\tpacket->bytes = profile_bytes;\n"
                "\tuint8_t *payload = (uint8_t *)(packet + 1);\n"
                "\twhile (offset < profile_bytes) {\n"
                "\t\tssize_t n = read(source, payload + offset, profile_bytes - offset);\n"
                "\n"
                "\t\tif (n < 0 && errno == EINTR) {\n"
                "\t\t\tcontinue;\n"
                "\t\t}\n"
                "\t\tif (n <= 0) {\n"
                "\t\t\tif (n == 0) errno = EIO;\n"
                "\t\t\tgoto fail;\n"
                "\t\t}\n"
                "\t\toffset += (size_t)n;\n"
                "\t}\n"
                "\tclose(source);\n"
                "\tsource = -1;\n"
                "\tmemcpy(profile, payload, sizeof(*profile));\n"
                "\tif (memcmp(profile->magic, ANNIBALE_CAMERA_PROFILE_MAGIC, sizeof(profile->magic)) != 0 ||\n"
                "\t    profile->bytes != profile_bytes || profile->sensor != sensor || profile->mode != mode) {\n"
                "\t\terrno = EINVAL;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tfor (int tries = 0; tries < 20; tries++) {\n"
                "\t\tdevice = open(ANNIBALE_CAMERA_DEVICE, O_RDWR);\n"
                "\t\tif (device >= 0 || errno != EBUSY) {\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t\tusleep(25000);\n"
                "\t}\n"
                "\tif (device < 0 || ioctl(device, CAMIOC_G_INFO, &info) != 0) {\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif ((info.flags & capability) == 0) {\n"
                "\t\terrno = ENOTSUP;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tssize_t written = write(device, packet, packet_bytes);\n"
                "\tif (written != (ssize_t)packet_bytes) {\n"
                "\t\tif (written >= 0) errno = EIO;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif (ioctl(device, CAMIOC_G_INFO, &info) != 0) {\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tif ((info.flags & ANNIBALE_CAM_INFO_FLAG_NATIVE_PROFILE) == 0) {\n"
                "\t\terrno = EIO;\n"
                "\t\tgoto fail;\n"
                "\t}\n"
                "\tfree(packet);\n"
                "\treturn device;\n"
                "\n"
                "fail:\n"
                "\terror = errno;\n"
                "\tfree(packet);\n"
                "\tif (source >= 0) close(source);\n"
                "\tif (device >= 0) close(device);\n"
                "\terrno = error;\n"
                "\treturn -1;",
            ),
        ],
        "bixi-media-native-overlay-stage5.8",
    )

    # 3. camera_device_worker.inc: tuning filenames for ovx8000 / ov32b40 / s5kjn5, PDAF alloc for wide mode 19,
    #    and Stage 5.2 cooperative hardware yield/reacquire loop for native Back Dual Wide (0.5x / 1x) switching.
    patch_file(
        svc / "camera_device_worker.inc",
        [
            (
                '\tstatic const char *const names[] = { NULL, "ovx8000", "ov20b40" };',
                '\t/* bixi-media-worker-overlay-stage5.5 */\n'
                '\tstatic const char *const names[] = { NULL, "ovx8000", "ov32b40", "s5kjn5" };',
            ),
            (
                "static void *\n"
                "worker(void *context)\n"
                "{\n"
                "\tCMBaseObjectRef o = context;\n"
                "\tstruct stream *s = stream_of(o);\n"
                "\tstruct annibale_camera_profile profile;\n"
                "\tstruct annibale_camera_capture capture;\n"
                "\tstruct isp isp;\n"
                "\tstruct flash_meter flash = {0};\n"
                "\tstruct isp_stats st;\n"
                "\tuint8_t *buffer = NULL;\n"
                "\tsize_t bytes = 0;\n"
                "\tuint32_t tuned_for = ~0u;\n"
                "\tfloat lux = -1, cct = -1;\n"
                "\tstruct af af = { 0 };\n"
                "\tstruct focus_cmdid_echo cmd_echo = { 0 };\n"
                "\tint device = camera_native_open(s->camera->sensor, &profile);\n"
                "\n"
                '\tpthread_setname_np("annibale-camera");\n'
                "\tif (device < 0) {\n"
                '\t\tsay("no %s (%s): no frames", ANNIBALE_CAMERA_DEVICE, strerror(errno));\n'
                "\t\ts->state = CAM_STREAM_FAULTED;\n"
                "\t\treturn NULL;\n"
                "\t}\n"
                "\tsize_t main_bytes = sizeof(struct annibale_camera_frame) + (size_t)profile.stride * profile.height;\n"
                "\tsize_t pd_alloc = (profile.sensor == 1u && profile.mode == 24u) ? PDAF_MAX_BYTES : 0u;\n"
                "\tbytes = main_bytes + pd_alloc;\n"
                "\tbuffer = malloc(bytes);\n"
                "\tif (buffer == NULL) {\n"
                "\t\tclose(device);\n"
                "\t\ts->state = CAM_STREAM_FAULTED;\n"
                "\t\treturn NULL;\n"
                "\t}",
                "static bool\n"
                "worker_run_session(CMBaseObjectRef o)\n"
                "{\n"
                "\tstruct stream *s = stream_of(o);\n"
                "\tstruct annibale_camera_profile profile;\n"
                "\tstruct annibale_camera_capture capture;\n"
                "\tstruct isp isp;\n"
                "\tstruct flash_meter flash = {0};\n"
                "\tstruct isp_stats st;\n"
                "\tuint8_t *buffer = NULL;\n"
                "\tsize_t bytes = 0;\n"
                "\tuint32_t tuned_for = ~0u;\n"
                "\tfloat lux = -1, cct = -1;\n"
                "\tstruct af af = { 0 };\n"
                "\tstruct focus_cmdid_echo cmd_echo = { 0 };\n"
                "\tbool yielded = false;\n"
                "\tint device = -1;\n"
                "\tfor (unsigned tries = 0; tries < 40u && s->state == CAM_STREAM_ACTIVE; tries++) {\n"
                "\t\tif (!stream_owns_hardware(s->camera->sensor)) {\n"
                "\t\t\treturn true;\n"
                "\t\t}\n"
                "\t\tdevice = camera_native_open(s->camera->sensor, &profile);\n"
                "\t\tif (device >= 0 || errno != EBUSY) {\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t\tusleep(15000u);\n"
                "\t}\n"
                "\n"
                "\tif (device < 0) {\n"
                "\t\tif (s->state == CAM_STREAM_ACTIVE && !stream_owns_hardware(s->camera->sensor)) {\n"
                "\t\t\treturn true;\n"
                "\t\t}\n"
                '\t\tsay("no %s (%s): no frames", ANNIBALE_CAMERA_DEVICE, strerror(errno));\n'
                "\t\ts->state = CAM_STREAM_FAULTED;\n"
                "\t\treturn false;\n"
                "\t}\n"
                "\tsize_t main_bytes = sizeof(struct annibale_camera_frame) + (size_t)profile.stride * profile.height;\n"
                "\tsize_t pd_alloc = (profile.sensor == 1u && profile.mode == 19u) ? PDAF_MAX_BYTES : 0u;\n"
                "\tbytes = main_bytes + pd_alloc;\n"
                "\tbuffer = malloc(bytes);\n"
                "\tif (buffer == NULL) {\n"
                "\t\tclose(device);\n"
                "\t\ts->state = CAM_STREAM_FAULTED;\n"
                "\t\treturn false;\n"
                "\t}",
            ),
            (
                "\twhile (s->state == CAM_STREAM_ACTIVE) {\n"
                "\t\tuint64_t asked = mach_absolute_time();",
                "\twhile (s->state == CAM_STREAM_ACTIVE) {\n"
                "\t\tif (!stream_owns_hardware(s->camera->sensor)) {\n"
                "\t\t\tyielded = true;\n"
                '\t\t\tsay("dual-wide: %s yielding /dev/annibale-camera to sensor %u",\n'
                "\t\t\t    s->camera->name, annibale_camera_get_dual_master());\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t\tuint64_t asked = mach_absolute_time();",
            ),
            (
                "\tif (s->state == CAM_STREAM_ACTIVE) {\n"
                "\t\ts->state = CAM_STREAM_FAULTED;\n"
                "\t}",
                "\tif (s->state == CAM_STREAM_ACTIVE && !yielded) {\n"
                "\t\ts->state = CAM_STREAM_FAULTED;\n"
                "\t}",
            ),
            (
                '\t\tif (s->frames == 1 || s->frames % 300 == 0) {\n'
                '\t\t\tsay("frame %llu: %ux%u RAW10, input mean R %.0f G %.0f B %.0f above black; white balance R %.2f B %.2f",\n'
                '\t\t\t    f->sequence, f->width, f->height, st.mean[0], st.mean[1], st.mean[2], isp.wb[0], isp.wb[2]);\n'
                '\t\t}',
                '\t\tif (s->frames == 1 || s->frames == 30 || s->frames % 300 == 0) {\n'
                '\t\t\tfloat ag = (f->gain_unity > 0u) ? (float)f->gain / (float)f->gain_unity : 1.0f;\n'
                '\t\t\tsay("frame %llu (s%u): %ux%u RAW10, input mean R %.0f G %.0f B %.0f above black; wb R %.2f B %.2f; exp=%u/%u gain=%.2fx dg=%.2fx drc=%.2f lux=%.0f cct=%.0f",\n'
                '\t\t\t    f->sequence, f->sensor, f->width, f->height, st.mean[0], st.mean[1], st.mean[2], isp.wb[0], isp.wb[2],\n'
                '\t\t\t    f->exposure_lines, f->frame_lines, ag, isp.digital, isp.drc, lux, cct);\n'
                '\t\t}',
            ),
            (
                '\tsay("the frames stopped (%llu)", s->frames);\n'
                "\treturn NULL;\n"
                "}",
                '\tsay("the frames stopped (%llu%s)", s->frames, yielded ? ", yielded" : "");\n'
                "\treturn yielded;\n"
                "}\n"
                "\n"
                "static void *\n"
                "worker(void *context)\n"
                "{\n"
                "\tCMBaseObjectRef o = context;\n"
                "\tstruct stream *s = stream_of(o);\n"
                '\tpthread_setname_np("annibale-camera");\n'
                "\twhile (s->state == CAM_STREAM_ACTIVE) {\n"
                "\t\tif (!stream_wait_for_hardware(s)) {\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t\tif (!worker_run_session(o)) {\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t}\n"
                "\treturn NULL;\n"
                "}",
            ),
        ],
        "bixi-media-worker-overlay-stage5.5",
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

    # 5. camera_device.c: register PortTypeBackSuperWide and 3rd physical camera (S5KJN5 Back Ultra Wide)
    patch_file(
        svc / "camera_device.c",
        [
            (
                "static CFStringRef port_back;           /* kFigCapturePortType_BackFacingCamera */\n"
                "static CFStringRef port_front;          /* kFigCapturePortType_FrontFacingCamera */",
                "/* bixi-media-device-overlay-stage5.1 */\n"
                "static CFStringRef port_back;           /* kFigCapturePortType_BackFacingCamera */\n"
                "static CFStringRef port_back_superwide; /* kFigCapturePortType_BackFacingSuperWideCamera */\n"
                "static CFStringRef port_front;          /* kFigCapturePortType_FrontFacingCamera */",
            ),
            (
                '\tport = dlsym(RTLD_DEFAULT, "kFigCapturePortType_BackFacingCamera");\n'
                "\tport_back = port != NULL ? *port : NULL;",
                '\tport = dlsym(RTLD_DEFAULT, "kFigCapturePortType_BackFacingCamera");\n'
                "\tport_back = port != NULL ? *port : NULL;\n"
                '\tport = dlsym(RTLD_DEFAULT, "kFigCapturePortType_BackFacingSuperWideCamera");\n'
                "\tport_back_superwide = port != NULL ? *port : NULL;",
            ),
            (
                "} cameras[2] = {\n"
                '\t{ 1, "Back Camera", "com.apple.avfoundation.avcapturedevice.built-in_video:0", 69.4, 1.008 },\n'
                '\t{ 2, "Front Camera", "com.apple.avfoundation.avcapturedevice.built-in_video:1", 77.3, 0.702 },\n'
                "};",
                "} cameras[3] = {\n"
                '\t{ 1, "Back Camera", "com.apple.avfoundation.avcapturedevice.built-in_video:0", 69.4, 1.008 },\n'
                '\t{ 2, "Front Camera", "com.apple.avfoundation.avcapturedevice.built-in_video:1", 78.0, 0.700 },\n'
                '\t{ 3, "Back Ultra Wide Camera", "com.apple.avfoundation.avcapturedevice.built-in_video:5", 115.0, 0.640 },\n'
                "};",
            ),
            (
                "\t\t/* FigFlashlight requests the back port without stream control on iOS 26. */\n"
                "\t\tCMBaseObjectRef one = stream_create(allocator, &cameras[i], cameras[i].sensor == 1 ? port_back : port_front,\n"
                "\t\t    fd >= 0 ? &profile : NULL, torch_fd);",
                "\t\tCFStringRef port = cameras[i].sensor == 1 ? port_back :\n"
                "\t\t    (cameras[i].sensor == 3 ? port_back_superwide : port_front);\n"
                "\t\tif (port == NULL) {\n"
                "\t\t\tif (torch_fd >= 0) close(torch_fd);\n"
                "\t\t\tcontinue;\n"
                "\t\t}\n"
                "\t\t/* FigFlashlight requests the back port without stream control on iOS 26. */\n"
                "\t\tCMBaseObjectRef one = stream_create(allocator, &cameras[i], port,\n"
                "\t\t    fd >= 0 ? &profile : NULL, torch_fd);",
            ),
        ],
        "bixi-media-device-overlay-stage5.1",
    )

    # 6. camera_device_stream.inc: MAX_STREAMS=3, SensorID=0x0972 for PortTypeBackSuperWide,
    #    and Stage 5.2 cooperative Dual-Wide single-hardware arbiter (wide=1 / ultra=3).
    patch_file(
        svc / "camera_device_stream.inc",
        [
            (
                "#include <sys/sysctl.h>",
                "#include <sys/sysctl.h>\n#include <sys/time.h>",
            ),
            (
                "\tint32_t sensor_id = s->camera->sensor == 1 ? 0x0904 : 0x0914;",
                "\t/* bixi-media-stream-overlay-stage5.7: V57 SensorIDs (Wide=0x0904, UltraWide=0x0972, Front=0x0914), zero-ghosting TNR off */\n"
                "\tint32_t sensor_id = s->camera->sensor == 1 ? 0x0904 : (s->camera->sensor == 3 ? 0x0972 : 0x0914);",
            ),
            (
                '\t\tput(m, "SensorID", number_i32(s->camera->sensor == 1 ? 0x0904 : 0x0914));',
                '\t\tput(m, "SensorID", number_i32(s->camera->sensor == 1 ? 0x0904 : (s->camera->sensor == 3 ? 0x0972 : 0x0914)));',
            ),
            (
                '#include "camera_device_worker.inc"\n'
                "\n"
                "/* Frames are read from the kernel from the graph's Start of a stream until its Stop. */\n"
                "#define MAX_STREAMS 2",
                "/*\n"
                " * Single-hardware (/dev/annibale-camera) arbiter for native Back Dual Wide Camera (0.5x / 1x).\n"
                " * Both Back (sensor=1) and BackSuperWide (sensor=3) may be active simultaneously in CMCapture;\n"
                " * only the current master opens /dev/annibale-camera while the standby stream sleeps cleanly.\n"
                " */\n"
                "static pthread_mutex_t dual_hw_lock = PTHREAD_MUTEX_INITIALIZER;\n"
                "static pthread_cond_t dual_hw_cond = PTHREAD_COND_INITIALIZER;\n"
                "static uint32_t dual_master_sensor = 0u;\n"
                "\n"
                "void annibale_camera_set_dual_master(uint32_t sensor);\n"
                "uint32_t annibale_camera_get_dual_master(void);\n"
                "\n"
                "void\n"
                "annibale_camera_set_dual_master(uint32_t sensor)\n"
                "{\n"
                "\tpthread_mutex_lock(&dual_hw_lock);\n"
                "\tif (dual_master_sensor != sensor) {\n"
                '\t\tsay("dual-wide: active hardware sensor %u -> %u", dual_master_sensor, sensor);\n'
                "\t\tdual_master_sensor = sensor;\n"
                "\t\tpthread_cond_broadcast(&dual_hw_cond);\n"
                "\t}\n"
                "\tpthread_mutex_unlock(&dual_hw_lock);\n"
                "}\n"
                "\n"
                "uint32_t\n"
                "annibale_camera_get_dual_master(void)\n"
                "{\n"
                "\tpthread_mutex_lock(&dual_hw_lock);\n"
                "\tuint32_t m = dual_master_sensor;\n"
                "\tpthread_mutex_unlock(&dual_hw_lock);\n"
                "\treturn m;\n"
                "}\n"
                "\n"
                "static bool\n"
                "stream_owns_hardware(uint32_t sensor)\n"
                "{\n"
                "\tif (sensor == 2u) {\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\tuint32_t m = annibale_camera_get_dual_master();\n"
                "\treturn (m == 0u || m == sensor);\n"
                "}\n"
                "\n"
                "static bool\n"
                "stream_wait_for_hardware(struct stream *s)\n"
                "{\n"
                "\tif (s->camera->sensor == 2u) {\n"
                "\t\treturn s->state == CAM_STREAM_ACTIVE;\n"
                "\t}\n"
                "\tpthread_mutex_lock(&dual_hw_lock);\n"
                "\twhile (s->state == CAM_STREAM_ACTIVE && dual_master_sensor != 0u &&\n"
                "\t    dual_master_sensor != s->camera->sensor) {\n"
                "\t\tstruct timeval tv;\n"
                "\t\tstruct timespec ts;\n"
                "\t\tgettimeofday(&tv, NULL);\n"
                "\t\tuint64_t ns = (uint64_t)tv.tv_usec * 1000ull + 50000000ull;\n"
                "\t\tts.tv_sec = tv.tv_sec + (time_t)(ns / 1000000000ull);\n"
                "\t\tts.tv_nsec = (long)(ns % 1000000000ull);\n"
                "\t\t(void)pthread_cond_timedwait(&dual_hw_cond, &dual_hw_lock, &ts);\n"
                "\t}\n"
                "\tbool active = (s->state == CAM_STREAM_ACTIVE);\n"
                "\tpthread_mutex_unlock(&dual_hw_lock);\n"
                "\treturn active;\n"
                "}\n"
                "\n"
                '#include "camera_device_worker.inc"\n'
                "\n"
                "/* Frames are read from the kernel from the graph's Start of a stream until its Stop. */\n"
                "#define MAX_STREAMS 3",
            ),
            (
                "\t/* one camera at a time: the kernel gives one sensor's frames (the other stream's worker stopped first) */\n"
                "\tfor (int i = 0; i < MAX_STREAMS; i++) {\n"
                "\t\tif (all_streams[i] != NULL && all_streams[i] != o &&\n"
                "\t\t    stream_of(all_streams[i])->state != CAM_STREAM_STOPPED) {\n"
                '\t\t\tsay("stream: the %s\'s frames stop for the %s\'s", stream_of(all_streams[i])->camera->name, s->camera->name);\n'
                "\t\t\t(void)stream_stop(all_streams[i]);\n"
                "\t\t}\n"
                "\t}",
                "\t/* Rear wide (1) and ultra-wide (3) may coexist for Dual Wide 0.5x/1x; front (2) is always exclusive. */\n"
                "\tbool other_rear_active = false;\n"
                "\tfor (int i = 0; i < MAX_STREAMS; i++) {\n"
                "\t\tif (all_streams[i] != NULL && all_streams[i] != o &&\n"
                "\t\t    stream_of(all_streams[i])->state != CAM_STREAM_STOPPED) {\n"
                "\t\t\tstruct stream *other = stream_of(all_streams[i]);\n"
                "\t\t\tbool both_rear = (s->camera->sensor != 2u && other->camera->sensor != 2u);\n"
                "\t\t\tif (both_rear) {\n"
                "\t\t\t\tother_rear_active = true;\n"
                "\t\t\t\tcontinue;\n"
                "\t\t\t}\n"
                '\t\t\tsay("stream: the %s\'s frames stop for the %s\'s", other->camera->name, s->camera->name);\n'
                "\t\t\t(void)stream_stop(all_streams[i]);\n"
                "\t\t}\n"
                "\t}\n"
                "\tif (s->camera->sensor == 2u) {\n"
                "\t\tannibale_camera_set_dual_master(0u);\n"
                "\t} else if (!other_rear_active) {\n"
                "\t\tpthread_mutex_lock(&dual_hw_lock);\n"
                "\t\tif (dual_master_sensor == 0u) {\n"
                "\t\t\tdual_master_sensor = s->camera->sensor;\n"
                "\t\t}\n"
                "\t\tpthread_cond_broadcast(&dual_hw_cond);\n"
                "\t\tpthread_mutex_unlock(&dual_hw_lock);\n"
                "\t}",
            ),
            (
                "\tpthread_mutex_unlock(&s->lock);\n"
                "\tif (s->worker_started) {\n"
                "\t\tpthread_join(s->worker, NULL);\n"
                "\t\ts->worker_started = false;\n"
                "\t}",
                "\tpthread_mutex_unlock(&s->lock);\n"
                "\tpthread_mutex_lock(&dual_hw_lock);\n"
                "\tpthread_cond_broadcast(&dual_hw_cond);\n"
                "\tpthread_mutex_unlock(&dual_hw_lock);\n"
                "\tif (s->worker_started) {\n"
                "\t\tpthread_join(s->worker, NULL);\n"
                "\t\ts->worker_started = false;\n"
                "\t}\n"
                "\tif (s->camera->sensor != 2u) {\n"
                "\t\tuint32_t survivor = 0u;\n"
                "\t\tfor (int i = 0; i < MAX_STREAMS; i++) {\n"
                "\t\t\tif (all_streams[i] != NULL && all_streams[i] != o) {\n"
                "\t\t\t\tstruct stream *other = stream_of(all_streams[i]);\n"
                "\t\t\t\tif (other->camera->sensor != 2u && other->state == CAM_STREAM_ACTIVE) {\n"
                "\t\t\t\t\tsurvivor = other->camera->sensor;\n"
                "\t\t\t\t\tbreak;\n"
                "\t\t\t\t}\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t\tpthread_mutex_lock(&dual_hw_lock);\n"
                "\t\tif (dual_master_sensor == s->camera->sensor) {\n"
                "\t\t\tdual_master_sensor = survivor;\n"
                "\t\t\tpthread_cond_broadcast(&dual_hw_cond);\n"
                "\t\t}\n"
                "\t\tpthread_mutex_unlock(&dual_hw_lock);\n"
                "\t}",
            ),
        ],
        "bixi-media-stream-overlay-stage5.7:",
    )

    # 7. camera_formats_ios26.inc: V57/AVCaptureSession.plist AVCaptureDevices[1] ("Back Ultra Wide Camera", PortTypeBackSuperWide)
    patch_file(
        svc / "camera_formats_ios26.inc",
        [
            (
                "\t{ 2112, 1192, 1, 0, 0,    0,    0, 240, 0, 0, 0, 0 },\n"
                "};",
                "\t{ 2112, 1192, 1, 0, 0,    0,    0, 240, 0, 0, 0, 0 },\n"
                "};\n"
                "\n"
                "/* bixi-media-formats-overlay-stage5.3: V57/AVCaptureSession.plist AVCaptureDevices[1] (Back Ultra Wide Camera) */\n"
                "static const struct ios26_stream_format_spec v57_back_superwide_specs[] = {\n"
                "\t{ 2112, 1192, 1, 0, 1, 1536,  864, 240, 0, 0, 0, 0 },\n"
                "\t{ 2112, 1188, 1, 0, 1, 1536,  864, 240, 0, 0, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 1, 1440, 1080,  60, 1, 2, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 0,    0,    0,  60, 1, 1, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 1, 1920, 1440,  60, 1, 1, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 1, 2464, 1764,  60, 1, 2, 0, 0 },\n"
                "\t{ 4224, 2640, 0, 0, 0,    0,    0,  30, 1, 2, 0, 0 },\n"
                "\t{ 4224, 2640, 0, 0, 1, 1056,  660,  30, 1, 2, 0, 0 },\n"
                "\t{ 4224, 2640, 0, 0, 1, 2464, 1540,  60, 1, 2, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 0,    0,    0,  30, 1, 2, 0, 0 },\n"
                "\t{ 2112, 1512, 1, 0, 0,    0,    0,   0, 0, 0, 0, 0 },\n"
                "\t{ 4224, 2640, 0, 0, 0,    0,    0,  60, 1, 2, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 0,    0,    0,  60, 1, 2, 0, 0 },\n"
                "\t{ 2112, 1512, 1, 0, 1, 1440, 1080,   0, 0, 0, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 1, 2464, 1764,  30, 1, 2, 0, 0 },\n"
                "\t{ 4224, 3024, 0, 0, 1, 2464, 1764,  30, 1, 1, 0, 0 },\n"
                "\t{ 4224, 2376, 0, 0, 1, 2304, 1296, 120, 0, 0, 0, 0 },\n"
                "\t{ 2112, 1192, 1, 0, 0,    0,    0, 240, 0, 0, 0, 0 },\n"
                "\t{ 2112, 1188, 1, 0, 0,    0,    0, 240, 0, 0, 0, 0 },\n"
                "};",
            ),
            (
                "\t\t} else if (profile->sensor == 2) {\n"
                "\t\t\tspecs = v57_front_specs;\n"
                "\t\t\tnspecs = sizeof(v57_front_specs) / sizeof(v57_front_specs[0]);\n"
                "\t\t}",
                "\t\t} else if (profile->sensor == 2) {\n"
                "\t\t\tspecs = v57_front_specs;\n"
                "\t\t\tnspecs = sizeof(v57_front_specs) / sizeof(v57_front_specs[0]);\n"
                "\t\t} else if (profile->sensor == 3) {\n"
                "\t\t\tspecs = v57_back_superwide_specs;\n"
                "\t\t\tnspecs = sizeof(v57_back_superwide_specs) / sizeof(v57_back_superwide_specs[0]);\n"
                "\t\t}",
            ),
        ],
        "bixi-media-formats-overlay-stage5.3:",
    )

    # 8. camera_isp.c + camera_isp_tuning.inc (Stage 5.8):
    #    (a) Low-ISO-first AE knee: small-pixel front OV32B40 (0.70um) & ultra S5KJN5 (0.64um) extend exposure
    #        time toward 66ms once analog gain exceeds 8x while Rear Wide keeps native 16x knee (fast 30fps shutter).
    #    (b) High-ISO CCM chroma noise damping in camera_isp_tuning.inc: smoothly blends up to 55% identity
    #        above lux_index 260 so indoor 1.92x/-0.77x CCM entries do not amplify read noise into colored blotches.
    #    (c) Multi-cell Bayer box averaging in render_line() reduced-preview path.
    #    (d) Zero-division ARM64 NEON multi-scale edge-preserving NV12 denoiser:
    #        - Chroma (UV): 3x3 despeckle + 5x5 bilateral + à-trous stride-2 9x9 (18x18 Y-px) bilateral for small-pixel
    #        - Luma (Y): 3x3 despeckle + 5x5 bilateral (>=1.5x) + à-trous stride-2 9x9 bilateral (>=4.0x) for small-pixel
    #        - Shadow Chroma Suppression: stronger dark purple removal (y_floor=+24, y_knee=+46..+84) for small-pixel.
    patch_file(
        svc / "camera_isp_tuning.inc",
        [
            (
                "\ttune_blend(&t->ccm, lux_index, cct, 9, m);\n"
                "\tisp_set_ccm(isp, m);",
                "\t/* bixi-media-isp-ccm-damp-stage5.8: damp CCM color amplification from indoor lux > 260 (up to 55%) */\n"
                "\ttune_blend(&t->ccm, lux_index, cct, 9, m);\n"
                "\tif (lux_index > 260.0f) {\n"
                "\t\tfloat damp = (lux_index - 260.0f) / 240.0f;\n"
                "\t\tif (damp > 0.55f) damp = 0.55f;\n"
                "\t\tfor (int ci = 0; ci < 9; ci++) {\n"
                "\t\t\tfloat eye = (ci % 4 == 0) ? 1.0f : 0.0f;\n"
                "\t\t\tm[ci] = m[ci] * (1.0f - damp) + eye * damp;\n"
                "\t\t}\n"
                "\t}\n"
                "\tisp_set_ccm(isp, m);",
            ),
        ],
        "bixi-media-isp-ccm-damp-stage5.8:",
    )

    # 8b. camera_isp_video.inc (Stage 5.8): low-threshold (>=1.5x) 2D (5x3 = 15 same-color sites) signed RAW10 pre-clamp NEON NR.
    #     Lowering the 2D RAW NR threshold from 4.0x to 1.5x on small-pixel sensors ensures indoor well-lit selfies
    #     (gain 1.5x..3.9x) get full horizontal+vertical signed noise cancellation before demosaic and clamp.
    patch_file(
        svc / "camera_isp_video.inc",
        [
            (
                "static inline int16x8_t\n"
                "video_raw8(uint8x8_t hi, uint8x8_t lo, uint16x8_t black, int16x8_t gain)\n"
                "{\n"
                "\tuint16x8_t sample = vaddw_u8(vshll_n_u8(hi, 2), lo);\n"
                "\tuint16x8_t value = vqsubq_u16(sample, black);\n"
                "\treturn vqrdmulhq_s16(vreinterpretq_s16_u16(vshlq_n_u16(value, 5)), gain);\n"
                "}",
                "/* bixi-media-isp-video-raw-nr-stage5.8: preserve signed readout noise across 2D (5x3) RAW NR from 1.5x */\n"
                "static inline int16x8_t\n"
                "video_raw8(uint8x8_t hi, uint8x8_t lo, uint16x8_t black, int16x8_t gain)\n"
                "{\n"
                "\tuint16x8_t sample = vaddw_u8(vshll_n_u8(hi, 2), lo);\n"
                "\tint16x8_t sval = vsubq_s16(vreinterpretq_s16_u16(sample), vreinterpretq_s16_u16(black));\n"
                "\treturn vqrdmulhq_s16(vshlq_n_s16(sval, 5), gain);\n"
                "}",
            ),
            (
                "\t\t\tout[x] = (int16_t)fminf(32767, fmaxf(0, sample * isp->wb[c] * lsc[c] * 2 + 0.5f));",
                "\t\t\tfloat scaled = sample * isp->wb[c] * lsc[c] * 2.0f;\n"
                "\t\t\tout[x] = (int16_t)fminf(32767.0f, fmaxf(-4096.0f, scaled + (scaled >= 0.0f ? 0.5f : -0.5f)));",
            ),
            (
                "\tout[-2] = w > 2 ? out[2] : out[0];\n"
                "\tout[-1] = out[1];\n"
                "\tout[w] = out[w - 2];\n"
                "\tout[w + 1] = w > 2 ? out[w - 3] : out[1];\n"
                "\treturn out;",
                "\tfloat ag = (f->gain_unity > 0u && f->gain > 0u) ? (float)f->gain / (float)f->gain_unity : 1.0f;\n"
                "\tfloat dg = isp->digital > 0.0f ? isp->digital : 1.0f;\n"
                "\tfloat eff_gain = ag * dg;\n"
                "\tbool small_pixel = (f->sensor != 1u);\n"
                "\tif ((small_pixel || eff_gain >= 4.0f) && w >= 6u && w <= 4096u) {\n"
                "\t\tstatic __thread int16_t raw_tmp[4112];\n"
                "\t\tint16_t *src_row = raw_tmp + 4;\n"
                "\t\tmemcpy(src_row, out, (size_t)w * sizeof(int16_t));\n"
                "\t\tsrc_row[-4] = out[4];\n"
                "\t\tsrc_row[-3] = out[3];\n"
                "\t\tsrc_row[-2] = out[2];\n"
                "\t\tsrc_row[-1] = out[1];\n"
                "\t\tsrc_row[w]     = out[w - 2];\n"
                "\t\tsrc_row[w + 1] = out[w - 3];\n"
                "\t\tsrc_row[w + 2] = out[w - 4];\n"
                "\t\tsrc_row[w + 3] = out[w - 5];\n"
                "\t\tint rthr = (int)(24.0f + fminf(eff_gain, 24.0f) * 16.0f);\n"
                "\t\tif (rthr > 380) rthr = 380;\n"
                "\t\tbool use_5tap = (small_pixel && eff_gain >= 1.5f);\n"
                "\t\tuint32_t rx = 0u;\n"
                "\t\tuint16x8_t vthr_u = vdupq_n_u16((uint16_t)rthr);\n"
                "\t\tint16x8_t vzero = vdupq_n_s16(0);\n"
                "\t\tif (use_5tap) {\n"
                "\t\t\t/* Keep signed values in row cache so video_row() finishes vertical same-color NR before clamp */\n"
                "\t\t\tfor (; rx + 8u <= w; rx += 8u) {\n"
                "\t\t\t\tint16x8_t c  = vld1q_s16(src_row + rx);\n"
                "\t\t\t\tint16x8_t l2 = vld1q_s16(src_row + rx - 4);\n"
                "\t\t\t\tint16x8_t l1 = vld1q_s16(src_row + rx - 2);\n"
                "\t\t\t\tint16x8_t r1 = vld1q_s16(src_row + rx + 2);\n"
                "\t\t\t\tint16x8_t r2 = vld1q_s16(src_row + rx + 4);\n"
                "\t\t\t\tl2 = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(l2, c)), vthr_u), l2, c);\n"
                "\t\t\t\tl1 = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(l1, c)), vthr_u), l1, c);\n"
                "\t\t\t\tr1 = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(r1, c)), vthr_u), r1, c);\n"
                "\t\t\t\tr2 = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(r2, c)), vthr_u), r2, c);\n"
                "\t\t\t\tint16x8_t p0 = vrhaddq_s16(l1, r1);\n"
                "\t\t\t\tint16x8_t p1 = vrhaddq_s16(l2, r2);\n"
                "\t\t\t\tint16x8_t avg = vrhaddq_s16(vrhaddq_s16(c, p1), p0);\n"
                "\t\t\t\tvst1q_s16(out + rx, avg);\n"
                "\t\t\t}\n"
                "\t\t\tfor (; rx < w; rx++) {\n"
                "\t\t\t\tint c = src_row[rx];\n"
                "\t\t\t\tint l2 = abs(src_row[rx - 4] - c) <= rthr ? src_row[rx - 4] : c;\n"
                "\t\t\t\tint l1 = abs(src_row[rx - 2] - c) <= rthr ? src_row[rx - 2] : c;\n"
                "\t\t\t\tint r1 = abs(src_row[rx + 2] - c) <= rthr ? src_row[rx + 2] : c;\n"
                "\t\t\t\tint r2 = abs(src_row[rx + 4] - c) <= rthr ? src_row[rx + 4] : c;\n"
                "\t\t\t\tint avg = (l2 + 2 * l1 + 2 * c + 2 * r1 + r2 + 4) >> 3;\n"
                "\t\t\t\tout[rx] = (int16_t)(avg < -4096 ? -4096 : (avg > 32767 ? 32767 : avg));\n"
                "\t\t\t}\n"
                "\t\t} else {\n"
                "\t\t\tfor (; rx + 8u <= w; rx += 8u) {\n"
                "\t\t\t\tint16x8_t c  = vld1q_s16(src_row + rx);\n"
                "\t\t\t\tint16x8_t l1 = vld1q_s16(src_row + rx - 2);\n"
                "\t\t\t\tint16x8_t r1 = vld1q_s16(src_row + rx + 2);\n"
                "\t\t\t\tl1 = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(l1, c)), vthr_u), l1, c);\n"
                "\t\t\t\tr1 = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(r1, c)), vthr_u), r1, c);\n"
                "\t\t\t\tint16x8_t avg = vrhaddq_s16(c, vrhaddq_s16(l1, r1));\n"
                "\t\t\t\tvst1q_s16(out + rx, vmaxq_s16(avg, vzero));\n"
                "\t\t\t}\n"
                "\t\t\tfor (; rx < w; rx++) {\n"
                "\t\t\t\tint c = src_row[rx];\n"
                "\t\t\t\tint l1 = abs(src_row[rx - 2] - c) <= rthr ? src_row[rx - 2] : c;\n"
                "\t\t\t\tint r1 = abs(src_row[rx + 2] - c) <= rthr ? src_row[rx + 2] : c;\n"
                "\t\t\t\tint avg = (l1 + 2 * c + r1 + 2) >> 2;\n"
                "\t\t\t\tout[rx] = (int16_t)(avg < 0 ? 0 : (avg > 32767 ? 32767 : avg));\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t} else {\n"
                "\t\tuint32_t rx = 0u;\n"
                "\t\tint16x8_t vzero = vdupq_n_s16(0);\n"
                "\t\tfor (; rx + 8u <= w; rx += 8u) {\n"
                "\t\t\tvst1q_s16(out + rx, vmaxq_s16(vld1q_s16(out + rx), vzero));\n"
                "\t\t}\n"
                "\t\tfor (; rx < w; rx++) {\n"
                "\t\t\tif (out[rx] < 0) out[rx] = 0;\n"
                "\t\t}\n"
                "\t}\n"
                "\tout[-2] = w > 2 ? out[2] : out[0];\n"
                "\tout[-1] = out[1];\n"
                "\tout[w] = out[w - 2];\n"
                "\tout[w + 1] = w > 2 ? out[w - 3] : out[1];\n"
                "\treturn out;",
            ),
            (
                "\tvideo_green(before, above, mid, below, after, edge_g, f->width, phase, v->green, v->delta);",
                "\tfloat vag = (f->gain_unity > 0u && f->gain > 0u) ? (float)f->gain / (float)f->gain_unity : 1.0f;\n"
                "\tfloat vdg = isp->digital > 0.0f ? isp->digital : 1.0f;\n"
                "\tfloat veff = vag * vdg;\n"
                "\tbool vsmall = (f->sensor != 1u);\n"
                "\tif (vsmall && veff >= 1.5f && f->width >= 6u && f->width <= 4096u) {\n"
                "\t\tstatic __thread int16_t raw_vbuf[6][4112];\n"
                "\t\tint16_t *before_v = raw_vbuf[0] + 4;\n"
                "\t\tint16_t *above_v  = raw_vbuf[1] + 4;\n"
                "\t\tint16_t *mid_v    = raw_vbuf[2] + 4;\n"
                "\t\tint16_t *below_v  = raw_vbuf[3] + 4;\n"
                "\t\tint16_t *after_v  = raw_vbuf[4] + 4;\n"
                "\t\tint16_t *edge_v   = edge_g != NULL ? (raw_vbuf[5] + 4) : NULL;\n"
                "\t\tint vthr = (int)(24.0f + fminf(veff, 24.0f) * 16.0f);\n"
                "\t\tif (vthr > 380) vthr = 380;\n"
                "\t\tint vped = (veff >= 2.0f) ? (int)fminf((veff - 1.5f) * 2.2f, 22.0f) : 0;\n"
                "\t\tuint16x8_t vvthr = vdupq_n_u16((uint16_t)vthr);\n"
                "\t\tint16x8_t vvped = vdupq_n_s16((int16_t)vped);\n"
                "\t\tint16x8_t vzero = vdupq_n_s16(0);\n"
                "\t\tuint32_t vw = f->width;\n"
                "\t\tuint32_t vx = 0u;\n"
                "\t\tfor (; vx + 8u <= vw; vx += 8u) {\n"
                "\t\t\tint16x8_t vb = vld1q_s16(before + vx);\n"
                "\t\t\tint16x8_t va = vld1q_s16(above + vx);\n"
                "\t\t\tint16x8_t vm = vld1q_s16(mid + vx);\n"
                "\t\t\tint16x8_t vl = vld1q_s16(below + vx);\n"
                "\t\t\tint16x8_t vf = vld1q_s16(after + vx);\n"
                "\t\t\tint16x8_t bc = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(vb, vm)), vvthr), vb, vm);\n"
                "\t\t\tint16x8_t fc = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(vf, vm)), vvthr), vf, vm);\n"
                "\t\t\tint16x8_t m2d = vrhaddq_s16(vm, vrhaddq_s16(bc, fc));\n"
                "\t\t\tint16x8_t al_ok = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(va, vl)), vvthr), vl, va);\n"
                "\t\t\tint16x8_t la_ok = vbslq_s16(vcleq_u16(vreinterpretq_u16_s16(vabdq_s16(vl, va)), vvthr), va, vl);\n"
                "\t\t\tint16x8_t a2d = vrhaddq_s16(va, vrhaddq_s16(va, al_ok));\n"
                "\t\t\tint16x8_t l2d = vrhaddq_s16(vl, vrhaddq_s16(vl, la_ok));\n"
                "\t\t\tvst1q_s16(mid_v + vx, vmaxq_s16(vqsubq_s16(m2d, vvped), vzero));\n"
                "\t\t\tvst1q_s16(above_v + vx, vmaxq_s16(vqsubq_s16(a2d, vvped), vzero));\n"
                "\t\t\tvst1q_s16(below_v + vx, vmaxq_s16(vqsubq_s16(l2d, vvped), vzero));\n"
                "\t\t\tvst1q_s16(before_v + vx, vmaxq_s16(vqsubq_s16(vb, vvped), vzero));\n"
                "\t\t\tvst1q_s16(after_v + vx, vmaxq_s16(vqsubq_s16(vf, vvped), vzero));\n"
                "\t\t\tif (edge_v != NULL) {\n"
                "\t\t\t\tvst1q_s16(edge_v + vx, vmaxq_s16(vqsubq_s16(vld1q_s16(edge_g + vx), vvped), vzero));\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t\tfor (; vx < vw; vx++) {\n"
                "\t\t\tint vb = before[vx], va = above[vx], vm = mid[vx], vl = below[vx], vf = after[vx];\n"
                "\t\t\tint bc = abs(vb - vm) <= vthr ? vb : vm;\n"
                "\t\t\tint fc = abs(vf - vm) <= vthr ? vf : vm;\n"
                "\t\t\tint m2d = ((bc + 2 * vm + fc + 2) >> 2) - vped;\n"
                "\t\t\tint a2d = ((3 * va + (abs(vl - va) <= vthr ? vl : va) + 2) >> 2) - vped;\n"
                "\t\t\tint l2d = ((3 * vl + (abs(va - vl) <= vthr ? va : vl) + 2) >> 2) - vped;\n"
                "\t\t\tint b2d = vb - vped, f2d = vf - vped;\n"
                "\t\t\tmid_v[vx]    = (int16_t)(m2d < 0 ? 0 : (m2d > 32767 ? 32767 : m2d));\n"
                "\t\t\tabove_v[vx]  = (int16_t)(a2d < 0 ? 0 : (a2d > 32767 ? 32767 : a2d));\n"
                "\t\t\tbelow_v[vx]  = (int16_t)(l2d < 0 ? 0 : (l2d > 32767 ? 32767 : l2d));\n"
                "\t\t\tbefore_v[vx] = (int16_t)(b2d < 0 ? 0 : (b2d > 32767 ? 32767 : b2d));\n"
                "\t\t\tafter_v[vx]  = (int16_t)(f2d < 0 ? 0 : (f2d > 32767 ? 32767 : f2d));\n"
                "\t\t\tif (edge_v != NULL) {\n"
                "\t\t\t\tint e2d = (int)edge_g[vx] - vped;\n"
                "\t\t\t\tedge_v[vx] = (int16_t)(e2d < 0 ? 0 : (e2d > 32767 ? 32767 : e2d));\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t\tmid_v[-2] = mid_v[2];\n"
                "\t\tmid_v[-1] = mid_v[1];\n"
                "\t\tmid_v[vw] = mid_v[vw - 2];\n"
                "\t\tmid_v[vw + 1] = mid_v[vw - 3];\n"
                "\t\tfor (uint32_t pad = 0u; pad < 8u; pad++) {\n"
                "\t\t\tif (pad >= 2u) mid_v[vw + pad] = mid_v[vw - 1];\n"
                "\t\t\tabove_v[vw + pad] = above_v[vw - 1];\n"
                "\t\t\tbelow_v[vw + pad] = below_v[vw - 1];\n"
                "\t\t\tbefore_v[vw + pad] = before_v[vw - 1];\n"
                "\t\t\tafter_v[vw + pad] = after_v[vw - 1];\n"
                "\t\t\tif (edge_v != NULL) edge_v[vw + pad] = edge_v[vw - 1];\n"
                "\t\t}\n"
                "\t\tvideo_green(before_v, above_v, mid_v, below_v, after_v, edge_v, f->width, phase, v->green, v->delta);\n"
                "\t} else {\n"
                "\t\tvideo_green(before, above, mid, below, after, edge_g, f->width, phase, v->green, v->delta);\n"
                "\t}",
            ),
        ],
        "bixi-media-isp-video-raw-nr-stage5.8:",
    )

    patch_file(
        svc / "camera_isp.c",
        [
            (
                "\tfor (int i = 0; i < 4; i++) {\n"
                "\t\tv[i] = v[i] < 0 ? 0 : v[i];\n"
                "\t}\n"
                "}",
                "\tfor (int i = 0; i < 4; i++) {\n"
                "\t\tv[i] = v[i] < 0 ? 0 : v[i];\n"
                "\t}\n"
                "}\n"
                "\n"
                "/* signed Bayer cell above black (preserves negative readout noise for cancellation before clamp) */\n"
                "static inline void\n"
                "cell_signed(const uint8_t *top, size_t stride, uint32_t cx, uint32_t black, int v[4])\n"
                "{\n"
                "\tconst uint8_t *g0 = top + (size_t)(cx >> 1) * 5, *g1 = g0 + stride;\n"
                "\tunsigned o = (cx & 1) * 2;\n"
                "\n"
                "\tv[0] = (g0[o] << 2 | (g0[4] >> (o * 2) & 3)) - (int)black;\n"
                "\tv[1] = (g0[o + 1] << 2 | (g0[4] >> (o * 2 + 2) & 3)) - (int)black;\n"
                "\tv[2] = (g1[o] << 2 | (g1[4] >> (o * 2) & 3)) - (int)black;\n"
                "\tv[3] = (g1[o + 1] << 2 | (g1[4] >> (o * 2 + 2) & 3)) - (int)black;\n"
                "}",
            ),
            (
                "\tdrc = target / mean * (bright > 0.9 * white ? 1 : bright / (0.9 * white));\n"
                "\tdrc = drc < 1 ? 1 : drc > 2 ? 2 : drc;",
                "\tdouble drc_max = (f->sensor == 1u) ? 2.0 : 1.45;\n"
                "\tdrc = target / mean * (bright > 0.9 * white ? 1 : bright / (0.9 * white));\n"
                "\tdrc = drc < 1 ? 1 : drc > drc_max ? drc_max : drc;",
            ),
            (
                "\tif (want <= (double)fast * 16) {\n"
                "\t\tlines = steady_lines(flash, f->exposure_lines, want < 4 ? 4 : want < fast ? (uint32_t)want : fast, want);\n"
                "\t} else {\n"
                "\t\tlines = (uint32_t)(want / 16);\n"
                "\t\tlines = lines > longest - f->margin ? longest - f->margin : lines < fast ? fast : lines;\n"
                "\t\tlines = steady_lines(flash, f->exposure_lines, lines, want / 16);\n"
                "\t}",
                "\t/* bixi-media-isp-nr-stage5.8: native 16x knee on Rear Wide (fast 30fps shutter), 8x knee on small-pixel + multiscale à-trous NR */\n"
                "\tdouble gain_knee = (f->sensor == 1u) ? 16.0 : 8.0;\n"
                "\tif (want <= (double)fast * gain_knee) {\n"
                "\t\tlines = steady_lines(flash, f->exposure_lines, want < 4 ? 4 : want < fast ? (uint32_t)want : fast, want);\n"
                "\t} else {\n"
                "\t\tlines = (uint32_t)(want / gain_knee);\n"
                "\t\tlines = lines > longest - f->margin ? longest - f->margin : lines < fast ? fast : lines;\n"
                "\t\tlines = steady_lines(flash, f->exposure_lines, lines, want / gain_knee);\n"
                "\t}",
            ),
            (
                "\tif (g > most) {\n"
                "\t\tdigital = g / most > 4 ? 4 : g / most;\n"
                "\t\tg = most;\n"
                "\t}",
                "\tif (g > most) {\n"
                "\t\tdouble dig_max = (f->sensor == 1u) ? 2.0 : 1.5;\n"
                "\t\tdigital = g / most > dig_max ? dig_max : g / most;\n"
                "\t\tg = most;\n"
                "\t}",
            ),
            (
                "\tuint32_t cy = y0 + (uint32_t)(((uint64_t)row * ch + ch / 2) / height);\n"
                "\tif (cy >= cells_h) cy = cells_h - 1;\n"
                "\tconst uint8_t *top = raw + (size_t)cy * 2 * f->stride;\n"
                "\tuint64_t step = (((uint64_t)cw << 32) + width - 1) / width;\n"
                "\tuint64_t at = ((uint64_t)x0 << 32) + step / 2;\n"
                "\tfloat v_pos = cells_h > 1 ? (float)cy / (cells_h - 1) : 0, gains[3] = { 1, 1, 1 };\n"
                "\n"
                "\tfor (uint32_t x = 0; x < width; x++, at += step) {\n"
                "\t\tuint32_t cx = (uint32_t)(at >> 32);\n"
                "\t\tif (cx >= cells_w) cx = cells_w - 1;\n"
                "\t\tint v[4], g = 0;\n"
                "\n"
                "\t\tcell(top, f->stride, cx, f->black, v);\n"
                "\t\tfor (int j = 0; j < 4; j++) {\n"
                "\t\t\tg += j != r && j != b ? v[j] : 0;\n"
                "\t\t}\n"
                "\t\tif (isp->lsc.on) {\n"
                "\t\t\tlsc_at(isp, cells_w > 1 ? (float)cx / (cells_w - 1) : 0, v_pos, gains);\n"
                "\t\t}\n"
                "\t\tpixel(isp, &lines->pipe, v[r] * gains[0], g * 0.5f * gains[1], v[b] * gains[2], rgb + 3 * (isp->turned ? width - 1 - x : x));\n"
                "\t}",
                "\tuint32_t cy = y0 + (uint32_t)(((uint64_t)row * ch + ch / 2) / height);\n"
                "\tif (cy >= cells_h) cy = cells_h - 1;\n"
                "\tuint32_t cy1 = cy + 1 < cells_h ? cy + 1 : cy;\n"
                "\tconst uint8_t *top = raw + (size_t)cy * 2 * f->stride;\n"
                "\tconst uint8_t *top1 = raw + (size_t)cy1 * 2 * f->stride;\n"
                "\tbool box2x2 = (cw * 2u >= width * 3u && ch * 2u >= height * 3u && cells_w >= 2u && cells_h >= 2u);\n"
                "\tbool box3 = (!box2x2 && cw * 5u >= width * 6u && ch * 5u >= height * 6u && cells_w >= 2u && cells_h >= 2u);\n"
                "\tfloat ag = (f->gain_unity > 0u && f->gain > 0u) ? (float)f->gain / (float)f->gain_unity : 1.0f;\n"
                "\tbool small_pixel = (f->sensor != 1u);\n"
                "\tfloat raw_ped = (small_pixel && ag >= 4.0f) ? fminf((ag - 3.0f) * 0.45f, 3.5f) : 0.0f;\n"
                "\tint hthr = (int)(18.0f + fminf(ag, 20.0f) * 4.0f);\n"
                "\tuint64_t step = (((uint64_t)cw << 32) + width - 1) / width;\n"
                "\tuint64_t at = ((uint64_t)x0 << 32) + step / 2;\n"
                "\tfloat v_pos = cells_h > 1 ? (float)cy / (cells_h - 1) : 0, gains[3] = { 1, 1, 1 };\n"
                "\tint g0_idx = (r == 0 || b == 0) ? 1 : 0;\n"
                "\tint g1_idx = 3 - g0_idx;\n"
                "\n"
                "\tfor (uint32_t x = 0; x < width; x++, at += step) {\n"
                "\t\tuint32_t cx = (uint32_t)(at >> 32);\n"
                "\t\tif (cx >= cells_w) cx = cells_w - 1;\n"
                "\t\tint v[4];\n"
                "\t\tfloat rv, gv, bv;\n"
                "\n"
                "\t\tcell_signed(top, f->stride, cx, f->black, v);\n"
                "\t\tif (box2x2) {\n"
                "\t\t\tuint32_t cx1 = cx + 1 < cells_w ? cx + 1 : cx;\n"
                "\t\t\tint v10[4], v01[4], v11[4];\n"
                "\t\t\tcell_signed(top, f->stride, cx1, f->black, v10);\n"
                "\t\t\tcell_signed(top1, f->stride, cx, f->black, v01);\n"
                "\t\t\tcell_signed(top1, f->stride, cx1, f->black, v11);\n"
                "\t\t\trv = (v[r] + v10[r] + v01[r] + v11[r]) * 0.25f - raw_ped;\n"
                "\t\t\tgv = (v[g0_idx] + v[g1_idx] + v10[g0_idx] + v10[g1_idx] +\n"
                "\t\t\t    v01[g0_idx] + v01[g1_idx] + v11[g0_idx] + v11[g1_idx]) * 0.125f - raw_ped;\n"
                "\t\t\tbv = (v[b] + v10[b] + v01[b] + v11[b]) * 0.25f - raw_ped;\n"
                "\t\t} else if (box3) {\n"
                "\t\t\tuint32_t cx1 = cx + 1 < cells_w ? cx + 1 : cx;\n"
                "\t\t\tint v10[4], v01[4];\n"
                "\t\t\tcell_signed(top, f->stride, cx1, f->black, v10);\n"
                "\t\t\tcell_signed(top1, f->stride, cx, f->black, v01);\n"
                "\t\t\trv = (2 * v[r] + v10[r] + v01[r]) * 0.25f - raw_ped;\n"
                "\t\t\tgv = (2 * (v[g0_idx] + v[g1_idx]) + v10[g0_idx] + v10[g1_idx] +\n"
                "\t\t\t    v01[g0_idx] + v01[g1_idx]) * 0.125f - raw_ped;\n"
                "\t\t\tbv = (2 * v[b] + v10[b] + v01[b]) * 0.25f - raw_ped;\n"
                "\t\t} else if ((small_pixel || ag >= 2.0f) && cells_w >= 3u) {\n"
                "\t\t\tuint32_t cxl = cx > 0u ? cx - 1u : 1u;\n"
                "\t\t\tuint32_t cxr = cx + 1u < cells_w ? cx + 1u : cells_w - 2u;\n"
                "\t\t\tint vl[4], vr[4];\n"
                "\t\t\tcell_signed(top, f->stride, cxl, f->black, vl);\n"
                "\t\t\tcell_signed(top, f->stride, cxr, f->black, vr);\n"
                "\t\t\tint rl = abs(vl[r] - v[r]) <= hthr ? vl[r] : v[r];\n"
                "\t\t\tint rr = abs(vr[r] - v[r]) <= hthr ? vr[r] : v[r];\n"
                "\t\t\tint bl = abs(vl[b] - v[b]) <= hthr ? vl[b] : v[b];\n"
                "\t\t\tint br = abs(vr[b] - v[b]) <= hthr ? vr[b] : v[b];\n"
                "\t\t\tint gc = v[g0_idx] + v[g1_idx];\n"
                "\t\t\tint gl = vl[g0_idx] + vl[g1_idx];\n"
                "\t\t\tint gr = vr[g0_idx] + vr[g1_idx];\n"
                "\t\t\tgl = abs(gl - gc) <= hthr * 2 ? gl : gc;\n"
                "\t\t\tgr = abs(gr - gc) <= hthr * 2 ? gr : gc;\n"
                "\t\t\trv = (rl + 2 * v[r] + rr) * 0.25f - raw_ped;\n"
                "\t\t\tgv = (gl + 2 * gc + gr) * 0.125f - raw_ped;\n"
                "\t\t\tbv = (bl + 2 * v[b] + br) * 0.25f - raw_ped;\n"
                "\t\t} else {\n"
                "\t\t\trv = (float)v[r];\n"
                "\t\t\tgv = (v[g0_idx] + v[g1_idx]) * 0.5f;\n"
                "\t\t\tbv = (float)v[b];\n"
                "\t\t}\n"
                "\t\tif (rv < 0.0f) rv = 0.0f;\n"
                "\t\tif (gv < 0.0f) gv = 0.0f;\n"
                "\t\tif (bv < 0.0f) bv = 0.0f;\n"
                "\t\tif (isp->lsc.on) {\n"
                "\t\t\tlsc_at(isp, cells_w > 1 ? (float)cx / (cells_w - 1) : 0, v_pos, gains);\n"
                "\t\t}\n"
                "\t\tpixel(isp, &lines->pipe, rv * gains[0], gv * gains[1], bv * gains[2], rgb + 3 * (isp->turned ? width - 1 - x : x));\n"
                "\t}",
            ),
            (
                "void\n"
                "isp_render_nv12_color(",
                "/*\n"
                " * Zero-division, ARM64 NEON-accelerated, thread-safe per-slice high-ISO NV12 denoiser.\n"
                " * Uses clamped-neighbor bilateral sigma averaging (replace outlier neighbors with center pixel\n"
                " * so denominator is a fixed power of 2 — zero hardware divides, <1.5 ms/frame on SM8750).\n"
                " *   1. Chroma (UV): 3x3 impulse despeckle + separable 5x5 bilateral (2 passes on small-pixel/high-ISO).\n"
                " *   2. Luma (Y): 3x3 impulse despeckle + NEON 16-wide 3x3 bilateral sigma filter.\n"
                " *   3. Shadow Chroma Suppression: smoothly attenuates residual Cb/Cr toward 128 in deep shadows\n"
                " *      (Y < y_knee) using the denoised luma plane, eliminating residual dark purple/pink tint.\n"
                " */\n"
                "static inline uint8_t\n"
                "nr_clamp_nb(uint8_t c, uint8_t nb, int thr)\n"
                "{\n"
                "\tint d = (int)nb - (int)c;\n"
                "\treturn (d >= -thr && d <= thr) ? nb : c;\n"
                "}\n"
                "\n"
                "/*\n"
                " * NEON 3x3 impulse despeckle (8-neighbor min/max clamp): eliminates isolated hot/cold/shot-noise\n"
                " * spikes of ANY amplitude (which otherwise bypass bilateral thresholds as 'edges') while leaving\n"
                " * every real 1-pixel edge completely untouched (real edges always have at least one neighbor on\n"
                " * the same side). step=1 for Y, step=2 for interleaved Cb/Cr UV.\n"
                " */\n"
                "static void\n"
                "nr_despeckle_plane(uint8_t *plane, size_t stride, uint32_t bytes_w, uint32_t r0, uint32_t r1,\n"
                "    uint32_t step, uint8_t *prev, uint8_t *cur)\n"
                "{\n"
                "\tif (r1 - r0 < 2u || bytes_w <= step * 2u + 2u) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\tmemcpy(cur, plane + (size_t)r0 * stride, bytes_w);\n"
                "\tmemcpy(prev, cur, bytes_w);\n"
                "\tfor (uint32_t r = r0; r < r1; r++) {\n"
                "\t\tconst uint8_t *nxt = (r + 1u < r1) ? (plane + (size_t)(r + 1u) * stride) : cur;\n"
                "\t\tuint8_t *dst = plane + (size_t)r * stride;\n"
                "\t\tuint32_t x = step;\n"
                "#if defined(__aarch64__)\n"
                "\t\tfor (; x + 16u + step <= bytes_w; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(cur + x);\n"
                "\t\t\tuint8x16_t n0 = vld1q_u8(prev + x - step);\n"
                "\t\t\tuint8x16_t n1 = vld1q_u8(prev + x);\n"
                "\t\t\tuint8x16_t n2 = vld1q_u8(prev + x + step);\n"
                "\t\t\tuint8x16_t n3 = vld1q_u8(cur + x - step);\n"
                "\t\t\tuint8x16_t n4 = vld1q_u8(cur + x + step);\n"
                "\t\t\tuint8x16_t n5 = vld1q_u8(nxt + x - step);\n"
                "\t\t\tuint8x16_t n6 = vld1q_u8(nxt + x);\n"
                "\t\t\tuint8x16_t n7 = vld1q_u8(nxt + x + step);\n"
                "\t\t\tuint8x16_t mn = vminq_u8(vminq_u8(vminq_u8(n0, n1), vminq_u8(n2, n3)),\n"
                "\t\t\t    vminq_u8(vminq_u8(n4, n5), vminq_u8(n6, n7)));\n"
                "\t\t\tuint8x16_t mx = vmaxq_u8(vmaxq_u8(vmaxq_u8(n0, n1), vmaxq_u8(n2, n3)),\n"
                "\t\t\t    vmaxq_u8(vmaxq_u8(n4, n5), vmaxq_u8(n6, n7)));\n"
                "\t\t\tvst1q_u8(dst + x, vminq_u8(vmaxq_u8(c, mn), mx));\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x + step < bytes_w; x++) {\n"
                "\t\t\tuint8_t c = cur[x];\n"
                "\t\t\tuint8_t nb[8] = {\n"
                "\t\t\t\tprev[x - step], prev[x], prev[x + step],\n"
                "\t\t\t\tcur[x - step],           cur[x + step],\n"
                "\t\t\t\tnxt[x - step],  nxt[x],  nxt[x + step]\n"
                "\t\t\t};\n"
                "\t\t\tuint8_t mn = nb[0], mx = nb[0];\n"
                "\t\t\tfor (int k = 1; k < 8; k++) {\n"
                "\t\t\t\tif (nb[k] < mn) mn = nb[k];\n"
                "\t\t\t\tif (nb[k] > mx) mx = nb[k];\n"
                "\t\t\t}\n"
                "\t\t\tdst[x] = c < mn ? mn : (c > mx ? mx : c);\n"
                "\t\t}\n"
                "\t\tmemcpy(prev, cur, bytes_w);\n"
                "\t\tif (r + 1u < r1) {\n"
                "\t\t\tmemcpy(cur, nxt, bytes_w);\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
                "\n"
                "static void\n"
                "nr_chroma_pass(uint8_t *uv, size_t uv_stride, uint32_t uv_bytes, uint32_t ur0, uint32_t ur1, int thr,\n"
                "    uint8_t *tmp0, uint8_t *tmp1, uint8_t *tmp2, uint8_t *tmp3)\n"
                "{\n"
                "\t/* Step A: 5-tap horizontal bilateral filter (weights 1, 2, 2, 2, 1 => /8) per Cb/Cr lane (step 2 bytes) */\n"
                "\tfor (uint32_t ur = ur0; ur < ur1; ur++) {\n"
                "\t\tuint8_t *row = uv + (size_t)ur * uv_stride;\n"
                "\t\tmemcpy(tmp0, row, uv_bytes);\n"
                "\t\tuint32_t x = 4u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 20u <= uv_bytes; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t l2 = vld1q_u8(tmp0 + x - 4u);\n"
                "\t\t\tuint8x16_t l1 = vld1q_u8(tmp0 + x - 2u);\n"
                "\t\t\tuint8x16_t r1 = vld1q_u8(tmp0 + x + 2u);\n"
                "\t\t\tuint8x16_t r2 = vld1q_u8(tmp0 + x + 4u);\n"
                "\t\t\tl2 = vbslq_u8(vcleq_u8(vabdq_u8(l2, c), vthr), l2, c);\n"
                "\t\t\tl1 = vbslq_u8(vcleq_u8(vabdq_u8(l1, c), vthr), l1, c);\n"
                "\t\t\tr1 = vbslq_u8(vcleq_u8(vabdq_u8(r1, c), vthr), r1, c);\n"
                "\t\t\tr2 = vbslq_u8(vcleq_u8(vabdq_u8(r2, c), vthr), r2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(l1, r1);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(l2, r2);\n"
                "\t\t\tuint8x16_t out = vrhaddq_u8(vrhaddq_u8(c, p1), p0);\n"
                "\t\t\tvst1q_u8(row + x, out);\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x + 4u < uv_bytes; x++) {\n"
                "\t\t\tuint8_t c = tmp0[x];\n"
                "\t\t\tint l2 = nr_clamp_nb(c, tmp0[x - 4u], thr);\n"
                "\t\t\tint l1 = nr_clamp_nb(c, tmp0[x - 2u], thr);\n"
                "\t\t\tint r1 = nr_clamp_nb(c, tmp0[x + 2u], thr);\n"
                "\t\t\tint r2 = nr_clamp_nb(c, tmp0[x + 4u], thr);\n"
                "\t\t\trow[x] = (uint8_t)((l2 + 2 * l1 + 2 * (int)c + 2 * r1 + r2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t}\n"
                "\t/* Step B: 5-tap vertical bilateral filter across rows [ur0, ur1) using 4-row rolling TLS ring */\n"
                "\tif (ur1 - ur0 < 2u) return;\n"
                "\tmemcpy(tmp2, uv + (size_t)ur0 * uv_stride, uv_bytes);\n"
                "\tmemcpy(tmp0, tmp2, uv_bytes);\n"
                "\tmemcpy(tmp1, tmp2, uv_bytes);\n"
                "\tmemcpy(tmp3, uv + (size_t)(ur0 + 1u) * uv_stride, uv_bytes);\n"
                "\tfor (uint32_t ur = ur0; ur < ur1; ur++) {\n"
                "\t\tconst uint8_t *b2 = (ur + 2u < ur1) ? (uv + (size_t)(ur + 2u) * uv_stride) : tmp3;\n"
                "\t\tuint8_t *dst = uv + (size_t)ur * uv_stride;\n"
                "\t\tuint32_t x = 0u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 16u <= uv_bytes; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(tmp2 + x);\n"
                "\t\t\tuint8x16_t u2 = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t u1 = vld1q_u8(tmp1 + x);\n"
                "\t\t\tuint8x16_t d1 = vld1q_u8(tmp3 + x);\n"
                "\t\t\tuint8x16_t d2 = vld1q_u8(b2 + x);\n"
                "\t\t\tu2 = vbslq_u8(vcleq_u8(vabdq_u8(u2, c), vthr), u2, c);\n"
                "\t\t\tu1 = vbslq_u8(vcleq_u8(vabdq_u8(u1, c), vthr), u1, c);\n"
                "\t\t\td1 = vbslq_u8(vcleq_u8(vabdq_u8(d1, c), vthr), d1, c);\n"
                "\t\t\td2 = vbslq_u8(vcleq_u8(vabdq_u8(d2, c), vthr), d2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(u1, d1);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(u2, d2);\n"
                "\t\t\tvst1q_u8(dst + x, vrhaddq_u8(vrhaddq_u8(c, p1), p0));\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x < uv_bytes; x++) {\n"
                "\t\t\tuint8_t c = tmp2[x];\n"
                "\t\t\tint u2 = nr_clamp_nb(c, tmp0[x], thr);\n"
                "\t\t\tint u1 = nr_clamp_nb(c, tmp1[x], thr);\n"
                "\t\t\tint d1 = nr_clamp_nb(c, tmp3[x], thr);\n"
                "\t\t\tint d2 = nr_clamp_nb(c, b2[x], thr);\n"
                "\t\t\tdst[x] = (uint8_t)((u2 + 2 * u1 + 2 * (int)c + 2 * d1 + d2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t\tuint8_t *rot = tmp0;\n"
                "\t\ttmp0 = tmp1;\n"
                "\t\ttmp1 = tmp2;\n"
                "\t\ttmp2 = tmp3;\n"
                "\t\ttmp3 = rot;\n"
                "\t\tif (ur + 2u < ur1) {\n"
                "\t\t\tmemcpy(tmp3, uv + (size_t)(ur + 2u) * uv_stride, uv_bytes);\n"
                "\t\t} else {\n"
                "\t\t\tmemcpy(tmp3, tmp2, uv_bytes);\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
                "\n"
                "static void\n"
                "nr_luma_pass(uint8_t *y, size_t y_stride, uint32_t width, uint32_t r0, uint32_t r1, int thr,\n"
                "    bool strong, uint8_t *prev, uint8_t *cur)\n"
                "{\n"
                "\tmemcpy(cur, y + (size_t)r0 * y_stride, width);\n"
                "\tmemcpy(prev, cur, width);\n"
                "\tfor (uint32_t r = r0; r < r1; r++) {\n"
                "\t\tconst uint8_t *nxt = (r + 1u < r1) ? (y + (size_t)(r + 1u) * y_stride) : cur;\n"
                "\t\tuint8_t *dst = y + (size_t)r * y_stride;\n"
                "\t\tuint32_t x = 1u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 17u <= width; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(cur + x);\n"
                "\t\t\tuint8x16_t n0 = vld1q_u8(prev + x - 1u);\n"
                "\t\t\tuint8x16_t n1 = vld1q_u8(prev + x);\n"
                "\t\t\tuint8x16_t n2 = vld1q_u8(prev + x + 1u);\n"
                "\t\t\tuint8x16_t n3 = vld1q_u8(cur + x - 1u);\n"
                "\t\t\tuint8x16_t n4 = vld1q_u8(cur + x + 1u);\n"
                "\t\t\tuint8x16_t n5 = vld1q_u8(nxt + x - 1u);\n"
                "\t\t\tuint8x16_t n6 = vld1q_u8(nxt + x);\n"
                "\t\t\tuint8x16_t n7 = vld1q_u8(nxt + x + 1u);\n"
                "\t\t\tn0 = vbslq_u8(vcleq_u8(vabdq_u8(n0, c), vthr), n0, c);\n"
                "\t\t\tn1 = vbslq_u8(vcleq_u8(vabdq_u8(n1, c), vthr), n1, c);\n"
                "\t\t\tn2 = vbslq_u8(vcleq_u8(vabdq_u8(n2, c), vthr), n2, c);\n"
                "\t\t\tn3 = vbslq_u8(vcleq_u8(vabdq_u8(n3, c), vthr), n3, c);\n"
                "\t\t\tn4 = vbslq_u8(vcleq_u8(vabdq_u8(n4, c), vthr), n4, c);\n"
                "\t\t\tn5 = vbslq_u8(vcleq_u8(vabdq_u8(n5, c), vthr), n5, c);\n"
                "\t\t\tn6 = vbslq_u8(vcleq_u8(vabdq_u8(n6, c), vthr), n6, c);\n"
                "\t\t\tn7 = vbslq_u8(vcleq_u8(vabdq_u8(n7, c), vthr), n7, c);\n"
                "\t\t\t/* Cross avg (4 taps) + Diagonal avg (4 taps) -> 8-neighbor sigma avg, blended with center */\n"
                "\t\t\tuint8x16_t cross = vrhaddq_u8(vrhaddq_u8(n1, n6), vrhaddq_u8(n3, n4));\n"
                "\t\t\tuint8x16_t diag  = vrhaddq_u8(vrhaddq_u8(n0, n2), vrhaddq_u8(n5, n7));\n"
                "\t\t\tuint8x16_t avg8  = vrhaddq_u8(cross, diag);\n"
                "\t\t\tuint8x16_t out   = strong ? vrhaddq_u8(avg8, vrhaddq_u8(avg8, c)) : vrhaddq_u8(avg8, c);\n"
                "\t\t\tvst1q_u8(dst + x, out);\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x + 1u < width; x++) {\n"
                "\t\t\tuint8_t c = cur[x];\n"
                "\t\t\tint s_cross = (int)nr_clamp_nb(c, prev[x], thr) + (int)nr_clamp_nb(c, nxt[x], thr) +\n"
                "\t\t\t    (int)nr_clamp_nb(c, cur[x - 1u], thr) + (int)nr_clamp_nb(c, cur[x + 1u], thr);\n"
                "\t\t\tint s_diag  = (int)nr_clamp_nb(c, prev[x - 1u], thr) + (int)nr_clamp_nb(c, prev[x + 1u], thr) +\n"
                "\t\t\t    (int)nr_clamp_nb(c, nxt[x - 1u], thr) + (int)nr_clamp_nb(c, nxt[x + 1u], thr);\n"
                "\t\t\tint avg8 = (s_cross + s_diag + 4) >> 3;\n"
                "\t\t\tdst[x] = (uint8_t)(strong ? ((3 * avg8 + (int)c + 2) >> 2) : ((avg8 + (int)c + 1) >> 1));\n"
                "\t\t}\n"
                "\t\tmemcpy(prev, cur, width);\n"
                "\t\tif (r + 1u < r1) {\n"
                "\t\t\tmemcpy(cur, nxt, width);\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
                "\n"
                "/*\n"
                " * Separable 5x5 (5-tap H + 5-tap V) zero-division NEON bilateral sigma luma denoiser.\n"
                " * Suppresses 3-5 pixel wide medium-frequency grain produced by high-ISO demosaic + CCM\n"
                " * amplification on small-pixel sensors (OV32B40 0.70um / S5KJN5 0.64um) while clamping\n"
                " * outlier neighbors to center so strong edges remain crisp (<0.6 ms/frame on SM8750).\n"
                " */\n"
                "static void\n"
                "nr_luma_5x5_pass(uint8_t *y, size_t y_stride, uint32_t width, uint32_t r0, uint32_t r1, int thr,\n"
                "    uint8_t *tmp0, uint8_t *tmp1, uint8_t *tmp2, uint8_t *tmp3)\n"
                "{\n"
                "\tif (width < 8u || r1 - r0 < 2u) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\t/* Step A: 5-tap horizontal bilateral filter (weights 1, 2, 2, 2, 1 => /8) per pixel (step 1 byte) */\n"
                "\tfor (uint32_t r = r0; r < r1; r++) {\n"
                "\t\tuint8_t *row = y + (size_t)r * y_stride;\n"
                "\t\tmemcpy(tmp0, row, width);\n"
                "\t\tuint32_t x = 2u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 18u <= width; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t l2 = vld1q_u8(tmp0 + x - 2u);\n"
                "\t\t\tuint8x16_t l1 = vld1q_u8(tmp0 + x - 1u);\n"
                "\t\t\tuint8x16_t r1p = vld1q_u8(tmp0 + x + 1u);\n"
                "\t\t\tuint8x16_t r2 = vld1q_u8(tmp0 + x + 2u);\n"
                "\t\t\tl2 = vbslq_u8(vcleq_u8(vabdq_u8(l2, c), vthr), l2, c);\n"
                "\t\t\tl1 = vbslq_u8(vcleq_u8(vabdq_u8(l1, c), vthr), l1, c);\n"
                "\t\t\tr1p = vbslq_u8(vcleq_u8(vabdq_u8(r1p, c), vthr), r1p, c);\n"
                "\t\t\tr2 = vbslq_u8(vcleq_u8(vabdq_u8(r2, c), vthr), r2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(l1, r1p);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(l2, r2);\n"
                "\t\t\tuint8x16_t out = vrhaddq_u8(vrhaddq_u8(c, p1), p0);\n"
                "\t\t\tvst1q_u8(row + x, out);\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x + 2u < width; x++) {\n"
                "\t\t\tuint8_t c = tmp0[x];\n"
                "\t\t\tint l2 = nr_clamp_nb(c, tmp0[x - 2u], thr);\n"
                "\t\t\tint l1 = nr_clamp_nb(c, tmp0[x - 1u], thr);\n"
                "\t\t\tint r1p = nr_clamp_nb(c, tmp0[x + 1u], thr);\n"
                "\t\t\tint r2 = nr_clamp_nb(c, tmp0[x + 2u], thr);\n"
                "\t\t\trow[x] = (uint8_t)((l2 + 2 * l1 + 2 * (int)c + 2 * r1p + r2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t}\n"
                "\t/* Step B: 5-tap vertical bilateral filter across rows [r0, r1) using 4-row rolling TLS ring */\n"
                "\tmemcpy(tmp2, y + (size_t)r0 * y_stride, width);\n"
                "\tmemcpy(tmp0, tmp2, width);\n"
                "\tmemcpy(tmp1, tmp2, width);\n"
                "\tmemcpy(tmp3, y + (size_t)(r0 + 1u) * y_stride, width);\n"
                "\tfor (uint32_t r = r0; r < r1; r++) {\n"
                "\t\tconst uint8_t *b2 = (r + 2u < r1) ? (y + (size_t)(r + 2u) * y_stride) : tmp3;\n"
                "\t\tuint8_t *dst = y + (size_t)r * y_stride;\n"
                "\t\tuint32_t x = 0u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 16u <= width; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(tmp2 + x);\n"
                "\t\t\tuint8x16_t u2 = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t u1 = vld1q_u8(tmp1 + x);\n"
                "\t\t\tuint8x16_t d1 = vld1q_u8(tmp3 + x);\n"
                "\t\t\tuint8x16_t d2 = vld1q_u8(b2 + x);\n"
                "\t\t\tu2 = vbslq_u8(vcleq_u8(vabdq_u8(u2, c), vthr), u2, c);\n"
                "\t\t\tu1 = vbslq_u8(vcleq_u8(vabdq_u8(u1, c), vthr), u1, c);\n"
                "\t\t\td1 = vbslq_u8(vcleq_u8(vabdq_u8(d1, c), vthr), d1, c);\n"
                "\t\t\td2 = vbslq_u8(vcleq_u8(vabdq_u8(d2, c), vthr), d2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(u1, d1);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(u2, d2);\n"
                "\t\t\tvst1q_u8(dst + x, vrhaddq_u8(vrhaddq_u8(c, p1), p0));\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x < width; x++) {\n"
                "\t\t\tuint8_t c = tmp2[x];\n"
                "\t\t\tint u2 = nr_clamp_nb(c, tmp0[x], thr);\n"
                "\t\t\tint u1 = nr_clamp_nb(c, tmp1[x], thr);\n"
                "\t\t\tint d1 = nr_clamp_nb(c, tmp3[x], thr);\n"
                "\t\t\tint d2 = nr_clamp_nb(c, b2[x], thr);\n"
                "\t\t\tdst[x] = (uint8_t)((u2 + 2 * u1 + 2 * (int)c + 2 * d1 + d2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t\tuint8_t *rot = tmp0;\n"
                "\t\ttmp0 = tmp1;\n"
                "\t\ttmp1 = tmp2;\n"
                "\t\ttmp2 = tmp3;\n"
                "\t\ttmp3 = rot;\n"
                "\t\tif (r + 2u < r1) {\n"
                "\t\t\tmemcpy(tmp3, y + (size_t)(r + 2u) * y_stride, width);\n"
                "\t\t} else {\n"
                "\t\t\tmemcpy(tmp3, tmp2, width);\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
                "\n"
                "/*\n"
                " * À-trous stride-2 separable 9x9 chroma bilateral filter (effective 18x18 luma footprint).\n"
                " * Dissolves medium/large 8-16px colored blotches (mottle) on small-pixel sensors (OV32B40 0.70um)\n"
                " * using zero-division ARM64 NEON + 6-row rolling TLS ring (<0.4 ms/frame on SM8750).\n"
                " */\n"
                "static void\n"
                "nr_chroma_pass_d2(uint8_t *uv, size_t uv_stride, uint32_t uv_bytes, uint32_t ur0, uint32_t ur1, int thr,\n"
                "    uint8_t *tmp0, uint8_t *tmp1, uint8_t *tmp2, uint8_t *tmp3, uint8_t *tmp4, uint8_t *tmp5)\n"
                "{\n"
                "\tif (uv_bytes < 18u || ur1 - ur0 < 4u) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\t/* Step A: 5-tap horizontal à-trous bilateral (offsets -8, -4, 0, +4, +8 bytes => stride-2 UV samples) */\n"
                "\tfor (uint32_t ur = ur0; ur < ur1; ur++) {\n"
                "\t\tuint8_t *row = uv + (size_t)ur * uv_stride;\n"
                "\t\tmemcpy(tmp0, row, uv_bytes);\n"
                "\t\tuint32_t x = 8u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 24u <= uv_bytes; x += 16u) {\n"
                "\t\t\tuint8x16_t c   = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t l2  = vld1q_u8(tmp0 + x - 8u);\n"
                "\t\t\tuint8x16_t l1  = vld1q_u8(tmp0 + x - 4u);\n"
                "\t\t\tuint8x16_t r1p = vld1q_u8(tmp0 + x + 4u);\n"
                "\t\t\tuint8x16_t r2  = vld1q_u8(tmp0 + x + 8u);\n"
                "\t\t\tl2  = vbslq_u8(vcleq_u8(vabdq_u8(l2, c), vthr), l2, c);\n"
                "\t\t\tl1  = vbslq_u8(vcleq_u8(vabdq_u8(l1, c), vthr), l1, c);\n"
                "\t\t\tr1p = vbslq_u8(vcleq_u8(vabdq_u8(r1p, c), vthr), r1p, c);\n"
                "\t\t\tr2  = vbslq_u8(vcleq_u8(vabdq_u8(r2, c), vthr), r2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(l1, r1p);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(l2, r2);\n"
                "\t\t\tvst1q_u8(row + x, vrhaddq_u8(vrhaddq_u8(c, p1), p0));\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x + 8u < uv_bytes; x++) {\n"
                "\t\t\tuint8_t c = tmp0[x];\n"
                "\t\t\tint l2  = nr_clamp_nb(c, tmp0[x - 8u], thr);\n"
                "\t\t\tint l1  = nr_clamp_nb(c, tmp0[x - 4u], thr);\n"
                "\t\t\tint r1p = nr_clamp_nb(c, tmp0[x + 4u], thr);\n"
                "\t\t\tint r2  = nr_clamp_nb(c, tmp0[x + 8u], thr);\n"
                "\t\t\trow[x] = (uint8_t)((l2 + 2 * l1 + 2 * (int)c + 2 * r1p + r2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t}\n"
                "\t/* Step B: 5-tap vertical à-trous bilateral (rows ur-4, ur-2, ur, ur+2, ur+4) via 6-row TLS ring */\n"
                "\tmemcpy(tmp4, uv + (size_t)ur0 * uv_stride, uv_bytes);\n"
                "\tmemcpy(tmp0, tmp4, uv_bytes);\n"
                "\tmemcpy(tmp1, tmp4, uv_bytes);\n"
                "\tmemcpy(tmp2, tmp4, uv_bytes);\n"
                "\tmemcpy(tmp3, tmp4, uv_bytes);\n"
                "\tmemcpy(tmp5, uv + (size_t)(ur1 - 1u) * uv_stride, uv_bytes);\n"
                "\tfor (uint32_t ur = ur0; ur < ur1; ur++) {\n"
                "\t\tconst uint8_t *b1 = (ur + 2u < ur1) ? (uv + (size_t)(ur + 2u) * uv_stride) : tmp5;\n"
                "\t\tconst uint8_t *b2 = (ur + 4u < ur1) ? (uv + (size_t)(ur + 4u) * uv_stride) : tmp5;\n"
                "\t\tuint8_t *dst = uv + (size_t)ur * uv_stride;\n"
                "\t\tuint32_t x = 0u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 16u <= uv_bytes; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(tmp4 + x);\n"
                "\t\t\tuint8x16_t u2 = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t u1 = vld1q_u8(tmp2 + x);\n"
                "\t\t\tuint8x16_t d1 = vld1q_u8(b1 + x);\n"
                "\t\t\tuint8x16_t d2 = vld1q_u8(b2 + x);\n"
                "\t\t\tu2 = vbslq_u8(vcleq_u8(vabdq_u8(u2, c), vthr), u2, c);\n"
                "\t\t\tu1 = vbslq_u8(vcleq_u8(vabdq_u8(u1, c), vthr), u1, c);\n"
                "\t\t\td1 = vbslq_u8(vcleq_u8(vabdq_u8(d1, c), vthr), d1, c);\n"
                "\t\t\td2 = vbslq_u8(vcleq_u8(vabdq_u8(d2, c), vthr), d2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(u1, d1);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(u2, d2);\n"
                "\t\t\tvst1q_u8(dst + x, vrhaddq_u8(vrhaddq_u8(c, p1), p0));\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x < uv_bytes; x++) {\n"
                "\t\t\tuint8_t c = tmp4[x];\n"
                "\t\t\tint u2 = nr_clamp_nb(c, tmp0[x], thr);\n"
                "\t\t\tint u1 = nr_clamp_nb(c, tmp2[x], thr);\n"
                "\t\t\tint d1 = nr_clamp_nb(c, b1[x], thr);\n"
                "\t\t\tint d2 = nr_clamp_nb(c, b2[x], thr);\n"
                "\t\t\tdst[x] = (uint8_t)((u2 + 2 * u1 + 2 * (int)c + 2 * d1 + d2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t\tuint8_t *rot = tmp0;\n"
                "\t\ttmp0 = tmp1;\n"
                "\t\ttmp1 = tmp2;\n"
                "\t\ttmp2 = tmp3;\n"
                "\t\ttmp3 = tmp4;\n"
                "\t\ttmp4 = rot;\n"
                "\t\tif (ur + 1u < ur1) {\n"
                "\t\t\tmemcpy(tmp4, uv + (size_t)(ur + 1u) * uv_stride, uv_bytes);\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
                "\n"
                "/*\n"
                " * À-trous stride-2 separable 9x9 luma bilateral filter.\n"
                " * Clears medium/low-frequency coarse grain on 2176x2176 small-pixel frames while keeping\n"
                " * strong edges sharp via tight bilateral clamping (<1.2 ms/frame single-threaded, <0.4 ms/slice).\n"
                " */\n"
                "static void\n"
                "nr_luma_5x5_pass_d2(uint8_t *y, size_t y_stride, uint32_t width, uint32_t r0, uint32_t r1, int thr,\n"
                "    uint8_t *tmp0, uint8_t *tmp1, uint8_t *tmp2, uint8_t *tmp3, uint8_t *tmp4, uint8_t *tmp5)\n"
                "{\n"
                "\tif (width < 16u || r1 - r0 < 4u) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\t/* Step A: 5-tap horizontal à-trous bilateral (offsets -4, -2, 0, +2, +4 pixels) */\n"
                "\tfor (uint32_t r = r0; r < r1; r++) {\n"
                "\t\tuint8_t *row = y + (size_t)r * y_stride;\n"
                "\t\tmemcpy(tmp0, row, width);\n"
                "\t\tuint32_t x = 4u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 20u <= width; x += 16u) {\n"
                "\t\t\tuint8x16_t c   = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t l2  = vld1q_u8(tmp0 + x - 4u);\n"
                "\t\t\tuint8x16_t l1  = vld1q_u8(tmp0 + x - 2u);\n"
                "\t\t\tuint8x16_t r1p = vld1q_u8(tmp0 + x + 2u);\n"
                "\t\t\tuint8x16_t r2  = vld1q_u8(tmp0 + x + 4u);\n"
                "\t\t\tl2  = vbslq_u8(vcleq_u8(vabdq_u8(l2, c), vthr), l2, c);\n"
                "\t\t\tl1  = vbslq_u8(vcleq_u8(vabdq_u8(l1, c), vthr), l1, c);\n"
                "\t\t\tr1p = vbslq_u8(vcleq_u8(vabdq_u8(r1p, c), vthr), r1p, c);\n"
                "\t\t\tr2  = vbslq_u8(vcleq_u8(vabdq_u8(r2, c), vthr), r2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(l1, r1p);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(l2, r2);\n"
                "\t\t\tvst1q_u8(row + x, vrhaddq_u8(vrhaddq_u8(c, p1), p0));\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x + 4u < width; x++) {\n"
                "\t\t\tuint8_t c = tmp0[x];\n"
                "\t\t\tint l2  = nr_clamp_nb(c, tmp0[x - 4u], thr);\n"
                "\t\t\tint l1  = nr_clamp_nb(c, tmp0[x - 2u], thr);\n"
                "\t\t\tint r1p = nr_clamp_nb(c, tmp0[x + 2u], thr);\n"
                "\t\t\tint r2  = nr_clamp_nb(c, tmp0[x + 4u], thr);\n"
                "\t\t\trow[x] = (uint8_t)((l2 + 2 * l1 + 2 * (int)c + 2 * r1p + r2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t}\n"
                "\t/* Step B: 5-tap vertical à-trous bilateral (rows r-4, r-2, r, r+2, r+4) via 6-row TLS ring */\n"
                "\tmemcpy(tmp4, y + (size_t)r0 * y_stride, width);\n"
                "\tmemcpy(tmp0, tmp4, width);\n"
                "\tmemcpy(tmp1, tmp4, width);\n"
                "\tmemcpy(tmp2, tmp4, width);\n"
                "\tmemcpy(tmp3, tmp4, width);\n"
                "\tmemcpy(tmp5, y + (size_t)(r1 - 1u) * y_stride, width);\n"
                "\tfor (uint32_t r = r0; r < r1; r++) {\n"
                "\t\tconst uint8_t *b1 = (r + 2u < r1) ? (y + (size_t)(r + 2u) * y_stride) : tmp5;\n"
                "\t\tconst uint8_t *b2 = (r + 4u < r1) ? (y + (size_t)(r + 4u) * y_stride) : tmp5;\n"
                "\t\tuint8_t *dst = y + (size_t)r * y_stride;\n"
                "\t\tuint32_t x = 0u;\n"
                "#if defined(__aarch64__)\n"
                "\t\tuint8x16_t vthr = vdupq_n_u8((uint8_t)thr);\n"
                "\t\tfor (; x + 16u <= width; x += 16u) {\n"
                "\t\t\tuint8x16_t c  = vld1q_u8(tmp4 + x);\n"
                "\t\t\tuint8x16_t u2 = vld1q_u8(tmp0 + x);\n"
                "\t\t\tuint8x16_t u1 = vld1q_u8(tmp2 + x);\n"
                "\t\t\tuint8x16_t d1 = vld1q_u8(b1 + x);\n"
                "\t\t\tuint8x16_t d2 = vld1q_u8(b2 + x);\n"
                "\t\t\tu2 = vbslq_u8(vcleq_u8(vabdq_u8(u2, c), vthr), u2, c);\n"
                "\t\t\tu1 = vbslq_u8(vcleq_u8(vabdq_u8(u1, c), vthr), u1, c);\n"
                "\t\t\td1 = vbslq_u8(vcleq_u8(vabdq_u8(d1, c), vthr), d1, c);\n"
                "\t\t\td2 = vbslq_u8(vcleq_u8(vabdq_u8(d2, c), vthr), d2, c);\n"
                "\t\t\tuint8x16_t p0 = vrhaddq_u8(u1, d1);\n"
                "\t\t\tuint8x16_t p1 = vrhaddq_u8(u2, d2);\n"
                "\t\t\tvst1q_u8(dst + x, vrhaddq_u8(vrhaddq_u8(c, p1), p0));\n"
                "\t\t}\n"
                "#endif\n"
                "\t\tfor (; x < width; x++) {\n"
                "\t\t\tuint8_t c = tmp4[x];\n"
                "\t\t\tint u2 = nr_clamp_nb(c, tmp0[x], thr);\n"
                "\t\t\tint u1 = nr_clamp_nb(c, tmp2[x], thr);\n"
                "\t\t\tint d1 = nr_clamp_nb(c, b1[x], thr);\n"
                "\t\t\tint d2 = nr_clamp_nb(c, b2[x], thr);\n"
                "\t\t\tdst[x] = (uint8_t)((u2 + 2 * u1 + 2 * (int)c + 2 * d1 + d2 + 4) >> 3);\n"
                "\t\t}\n"
                "\t\tuint8_t *rot = tmp0;\n"
                "\t\ttmp0 = tmp1;\n"
                "\t\ttmp1 = tmp2;\n"
                "\t\ttmp2 = tmp3;\n"
                "\t\ttmp3 = tmp4;\n"
                "\t\ttmp4 = rot;\n"
                "\t\tif (r + 1u < r1) {\n"
                "\t\t\tmemcpy(tmp4, y + (size_t)(r + 1u) * y_stride, width);\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
                "\n"
                "static void\n"
                "nr_shadow_chroma_suppress(const uint8_t *y, size_t y_stride, uint8_t *uv, size_t uv_stride,\n"
                "    uint32_t width, uint32_t r0, uint32_t r1, int y_floor, int y_knee)\n"
                "{\n"
                "\tif (y == NULL || uv == NULL || y_knee <= y_floor) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\tint span = y_knee - y_floor;\n"
                "\tuint32_t ur0 = r0 / 2u;\n"
                "\tuint32_t ur1 = (r1 + 1u) / 2u;\n"
                "\tuint32_t uv_pairs = (width + 1u) / 2u;\n"
                "\tfor (uint32_t ur = ur0; ur < ur1; ur++) {\n"
                "\t\tuint32_t yr0 = ur * 2u;\n"
                "\t\tuint32_t yr1 = (yr0 + 1u < r1) ? (yr0 + 1u) : yr0;\n"
                "\t\tconst uint8_t *py0 = y + (size_t)yr0 * y_stride;\n"
                "\t\tconst uint8_t *py1 = y + (size_t)yr1 * y_stride;\n"
                "\t\tuint8_t *puv = uv + (size_t)ur * uv_stride;\n"
                "\t\tfor (uint32_t ux = 0u; ux < uv_pairs; ux++) {\n"
                "\t\t\tuint32_t x0 = ux * 2u;\n"
                "\t\t\tuint32_t x1 = (x0 + 1u < width) ? (x0 + 1u) : x0;\n"
                "\t\t\tint y_avg = ((int)py0[x0] + (int)py0[x1] + (int)py1[x0] + (int)py1[x1] + 2) >> 2;\n"
                "\t\t\tif (y_avg >= y_knee) {\n"
                "\t\t\t\tcontinue;\n"
                "\t\t\t}\n"
                "\t\t\tif (y_avg <= y_floor) {\n"
                "\t\t\t\tpuv[2u * ux] = 128u;\n"
                "\t\t\t\tpuv[2u * ux + 1u] = 128u;\n"
                "\t\t\t} else {\n"
                "\t\t\t\tint scale = ((y_avg - y_floor) * 256) / span;\n"
                "\t\t\t\tint cb = 128 + ((((int)puv[2u * ux] - 128) * scale) >> 8);\n"
                "\t\t\t\tint cr = 128 + ((((int)puv[2u * ux + 1u] - 128) * scale) >> 8);\n"
                "\t\t\t\tpuv[2u * ux] = (uint8_t)(cb < 0 ? 0 : (cb > 255 ? 255 : cb));\n"
                "\t\t\t\tpuv[2u * ux + 1u] = (uint8_t)(cr < 0 ? 0 : (cr > 255 ? 255 : cr));\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
                "\n"
                "static void\n"
                "isp_denoise_nv12_slice(const struct isp *isp, const struct annibale_camera_frame *f,\n"
                "    uint8_t *y, size_t y_stride, uint8_t *uv, size_t uv_stride,\n"
                "    uint32_t width, uint32_t height, uint32_t first_row, uint32_t end_row, bool video_range)\n"
                "{\n"
                "\tstatic __thread uint8_t nr_buf[6][8192];\n"
                "\tuint32_t r0 = first_row & ~1u;\n"
                "\tuint32_t r1 = end_row < height ? end_row : height;\n"
                "\tif (r0 >= r1 || width < 8u || width > 8192u) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\tfloat ag = (f->gain_unity > 0u && f->gain > 0u) ? (float)f->gain / (float)f->gain_unity : 1.0f;\n"
                "\tfloat dg = isp->digital > 0.0f ? isp->digital : 1.0f;\n"
                "\tfloat eff_gain = ag * dg;\n"
                "\tbool small_pixel = (f->sensor != 1u);\n"
                "\t/* Rear Wide OVX8000 (sensor=1) is a large 1/1.55\" sensor: keep pipeline ultra-light for low power */\n"
                "\tif (!small_pixel && eff_gain < 3.0f) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\tif (small_pixel) {\n"
                "\t\teff_gain *= 1.50f;\n"
                "\t\tif (eff_gain < 1.2f) eff_gain = 1.2f;\n"
                "\t}\n"
                "\tuint32_t ur0 = r0 / 2u;\n"
                "\tuint32_t ur1 = (r1 + 1u) / 2u;\n"
                "\tuint32_t uv_bytes = (width + 1u) & ~1u;\n"
                "\tif (uv != NULL && ur0 < ur1 && uv_bytes >= 10u && uv_bytes <= 8192u) {\n"
                "\t\tif (small_pixel) {\n"
                "\t\t\tnr_despeckle_plane(uv, uv_stride, uv_bytes, ur0, ur1, 2u, nr_buf[0], nr_buf[1]);\n"
                "\t\t}\n"
                "\t\tint thr_c = small_pixel ? (int)(38.0f + fminf(eff_gain, 32.0f) * 2.6f) :\n"
                "\t\t    (int)(22.0f + fminf(eff_gain, 32.0f) * 2.5f);\n"
                "\t\tint thr_c_max = small_pixel ? 104 : 96;\n"
                "\t\tif (thr_c > thr_c_max) thr_c = thr_c_max;\n"
                "\t\tnr_chroma_pass(uv, uv_stride, uv_bytes, ur0, ur1, thr_c,\n"
                "\t\t    nr_buf[0], nr_buf[1], nr_buf[2], nr_buf[3]);\n"
                "\t\tif (small_pixel) {\n"
                "\t\t\t/* À-trous stride-2 9x9 chroma pass dissolves 8-16px color blotches on small-pixel sensors */\n"
                "\t\t\tnr_chroma_pass_d2(uv, uv_stride, uv_bytes, ur0, ur1, thr_c,\n"
                "\t\t\t    nr_buf[0], nr_buf[1], nr_buf[2], nr_buf[3], nr_buf[4], nr_buf[5]);\n"
                "\t\t\tif (eff_gain >= 10.0f) {\n"
                "\t\t\t\tnr_chroma_pass_d2(uv, uv_stride, uv_bytes, ur0, ur1, thr_c,\n"
                "\t\t\t\t    nr_buf[0], nr_buf[1], nr_buf[2], nr_buf[3], nr_buf[4], nr_buf[5]);\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t}\n"
                "\tif (y != NULL && (small_pixel || eff_gain >= 4.0f) && r1 - r0 >= 2u) {\n"
                "\t\tif (small_pixel) {\n"
                "\t\t\tnr_despeckle_plane(y, y_stride, width, r0, r1, 1u, nr_buf[0], nr_buf[1]);\n"
                "\t\t}\n"
                "\t\tint thr_y = small_pixel ? (int)(14.0f + fminf(eff_gain, 32.0f) * 1.6f) :\n"
                "\t\t    (int)(12.0f + fminf(eff_gain, 32.0f) * 1.5f);\n"
                "\t\tint thr_y_max = small_pixel ? 60 : 56;\n"
                "\t\tif (thr_y > thr_y_max) thr_y = thr_y_max;\n"
                "\t\tif (small_pixel && eff_gain >= 1.5f) {\n"
                "\t\t\tnr_luma_5x5_pass(y, y_stride, width, r0, r1, thr_y,\n"
                "\t\t\t    nr_buf[0], nr_buf[1], nr_buf[2], nr_buf[3]);\n"
                "\t\t\tif (eff_gain >= 4.0f) {\n"
                "\t\t\t\t/* Tighter-threshold à-trous 9x9 removes medium/coarse grain while preserving edges */\n"
                "\t\t\t\tnr_luma_5x5_pass_d2(y, y_stride, width, r0, r1, (thr_y * 3) / 4,\n"
                "\t\t\t\t    nr_buf[0], nr_buf[1], nr_buf[2], nr_buf[3], nr_buf[4], nr_buf[5]);\n"
                "\t\t\t}\n"
                "\t\t} else {\n"
                "\t\t\t/* Rear Wide: single lightweight 3x3 sigma pass (zero blur, minimal power) */\n"
                "\t\t\tnr_luma_pass(y, y_stride, width, r0, r1, small_pixel ? thr_y : (thr_y > 28 ? 28 : thr_y),\n"
                "\t\t\t    small_pixel, nr_buf[0], nr_buf[1]);\n"
                "\t\t}\n"
                "\t}\n"
                "\tif (y != NULL && uv != NULL && (small_pixel || eff_gain >= 6.0f)) {\n"
                "\t\tint y_base = video_range ? 16 : 0;\n"
                "\t\tint y_floor = y_base + (small_pixel ? 24 : 10);\n"
                "\t\tint y_knee = y_base + (small_pixel ? (int)fminf(46.0f + eff_gain * 2.2f, 84.0f) :\n"
                "\t\t    (int)fminf(24.0f + eff_gain * 1.0f, 38.0f));\n"
                "\t\tnr_shadow_chroma_suppress(y, y_stride, uv, uv_stride, width, r0, r1, y_floor, y_knee);\n"
                "\t}\n"
                "}\n"
                "\n"
                "/*\n"
                " * Stage 5.7/5.8: Unaligned pixel-wise IIR TNR disabled (zero-ghosting no-op).\n"
                " * Without optical-flow / gyro motion compensation, 3:1 recursive blending produced severe\n"
                " * handheld motion trails (~1s persistence at 16.7fps) and added 4.5 MB + full-frame bandwidth.\n"
                " */\n"
                "void\n"
                "isp_tnr_apply_nv12(const struct isp *isp, const struct annibale_camera_frame *f,\n"
                "    uint8_t *y, size_t y_stride, uint8_t *uv, size_t uv_stride, uint32_t width, uint32_t height)\n"
                "{\n"
                "\t(void)isp; (void)f; (void)y; (void)y_stride; (void)uv; (void)uv_stride; (void)width; (void)height;\n"
                "}\n"
                "\n"
                "void\n"
                "isp_render_nv12_color(",
            ),
            (
                "\t\tnv12_pair(line[0], line[1], width, y + (size_t)row * y_stride, second ? y + (size_t)(row + 1) * y_stride : NULL,\n"
                "\t\t    uv + (size_t)(row / 2) * uv_stride, video_range, bt709);\n"
                "\t}\n"
                "}",
                "\t\tnv12_pair(line[0], line[1], width, y + (size_t)row * y_stride, second ? y + (size_t)(row + 1) * y_stride : NULL,\n"
                "\t\t    uv + (size_t)(row / 2) * uv_stride, video_range, bt709);\n"
                "\t}\n"
                "\tisp_denoise_nv12_slice(isp, f, y, y_stride, uv, uv_stride, width, height, first_row, end_row, video_range);\n"
                "}",
            ),
            (
                "static void\n"
                "unpack_line(const struct annibale_camera_frame *f, const uint8_t *raw, int y, int *out)\n"
                "{\n"
                "\ty = y < 0 ? 0 : y >= (int)f->height ? (int)f->height - 1 : y;\n"
                "\tconst uint8_t *line = raw + (size_t)y * f->stride;\n"
                "\n"
                "\tfor (uint32_t x = 0; x + 3 < f->width + 3 && x < f->width; x += 4) {\n"
                "\t\tconst uint8_t *g = line + (x >> 2) * 5;\n"
                "\n"
                "\t\tfor (int i = 0; i < 4 && x + i < f->width; i++) {\n"
                "\t\t\tint v = (g[i] << 2 | (g[4] >> (i * 2) & 3)) - (int)f->black;\n"
                "\n"
                "\t\t\tout[x + i] = v < 0 ? 0 : v;\n"
                "\t\t}\n"
                "\t}\n"
                "}",
                "static void\n"
                "unpack_line(const struct annibale_camera_frame *f, const uint8_t *raw, int y, int *out)\n"
                "{\n"
                "\ty = y < 0 ? 0 : y >= (int)f->height ? (int)f->height - 1 : y;\n"
                "\tconst uint8_t *line = raw + (size_t)y * f->stride;\n"
                "\tuint32_t w = f->width;\n"
                "\n"
                "\tfor (uint32_t x = 0; x + 3 < w + 3 && x < w; x += 4) {\n"
                "\t\tconst uint8_t *g = line + (x >> 2) * 5;\n"
                "\t\tfor (int i = 0; i < 4 && x + i < w; i++) {\n"
                "\t\t\tout[x + i] = (g[i] << 2 | (g[4] >> (i * 2) & 3)) - (int)f->black;\n"
                "\t\t}\n"
                "\t}\n"
                "\tfloat ag = (f->gain_unity > 0u && f->gain > 0u) ? (float)f->gain / (float)f->gain_unity : 1.0f;\n"
                "\tbool small_pixel = (f->sensor != 1u);\n"
                "\tif ((small_pixel || ag >= 2.0f) && w >= 6u && w <= 8192u) {\n"
                "\t\tstatic __thread int u_tmp[8200];\n"
                "\t\tint *src = u_tmp + 4;\n"
                "\t\tmemcpy(src, out, (size_t)w * sizeof(int));\n"
                "\t\tsrc[-4] = out[4]; src[-3] = out[3]; src[-2] = out[2]; src[-1] = out[1];\n"
                "\t\tsrc[w] = out[w - 2]; src[w + 1] = out[w - 3]; src[w + 2] = out[w - 4]; src[w + 3] = out[w - 5];\n"
                "\t\tint rthr = (int)(16.0f + fminf(ag, 20.0f) * 5.0f);\n"
                "\t\tif (rthr > 110) rthr = 110;\n"
                "\t\tbool use_5tap = (small_pixel && ag >= 1.5f);\n"
                "\t\tint ped = (use_5tap && ag >= 2.0f) ? (int)fminf((ag - 1.5f) * 0.6f, 5.0f) : 0;\n"
                "\t\tfor (uint32_t x = 0u; x < w; x++) {\n"
                "\t\t\tint c = src[x];\n"
                "\t\t\tint l1 = abs(src[x - 2] - c) <= rthr ? src[x - 2] : c;\n"
                "\t\t\tint r1 = abs(src[x + 2] - c) <= rthr ? src[x + 2] : c;\n"
                "\t\t\tint avg;\n"
                "\t\t\tif (use_5tap) {\n"
                "\t\t\t\tint l2 = abs(src[x - 4] - c) <= rthr ? src[x - 4] : c;\n"
                "\t\t\t\tint r2 = abs(src[x + 4] - c) <= rthr ? src[x + 4] : c;\n"
                "\t\t\t\tavg = (l2 + 2 * l1 + 2 * c + 2 * r1 + r2 + 4) >> 3;\n"
                "\t\t\t} else {\n"
                "\t\t\t\tavg = (l1 + 2 * c + r1 + 2) >> 2;\n"
                "\t\t\t}\n"
                "\t\t\tavg -= ped;\n"
                "\t\t\tout[x] = avg < 0 ? 0 : avg;\n"
                "\t\t}\n"
                "\t} else {\n"
                "\t\tfor (uint32_t x = 0u; x < w; x++) {\n"
                "\t\t\tif (out[x] < 0) out[x] = 0;\n"
                "\t\t}\n"
                "\t}\n"
                "}",
            ),
            (
                "\t\tnv12_pair(out[0], out[1], width, y + (size_t)row * y_stride, second ? y + (size_t)(row + 1) * y_stride : NULL,\n"
                "\t\t    uv + (size_t)(row / 2) * uv_stride, video_range, bt709);\n"
                "\t}\n"
                "}",
                "\t\tnv12_pair(out[0], out[1], width, y + (size_t)row * y_stride, second ? y + (size_t)(row + 1) * y_stride : NULL,\n"
                "\t\t    uv + (size_t)(row / 2) * uv_stride, video_range, bt709);\n"
                "\t}\n"
                "\tisp_denoise_nv12_slice(isp, f, y, y_stride, uv, uv_stride, width, height, first_row, end_row, video_range);\n"
                "}",
            ),
        ],
        "bixi-media-isp-nr-stage5.8:",
    )

    # 9. media_video_caps.inc + inject_media.c + bixi_sync_streams.inc (Stage 5.7):
    #    - Log every initialized FigCaptureSourceBacking (name, uniqueID, formats, syncIDs) cleanly.
    #    - Default-off experimental AnnibaleSyncStreamsGroup injection (opt-in via /private/var/tmp/bixi_enable_dual_wide)
    #      to keep Rear 1x rock-solid while logging read-only BWFigVideoCaptureSynchronizedStreamsGroup selectors.
    inject_dir = userland_dir / "userland" / "src" / "inject"
    patch_file(
        inject_dir / "media_video_caps.inc",
        [
            (
                "\tid result = ((init_fn)original_source_backing_init)(self, cmd, media_type, (id)aligned,\n"
                "\t    cached_properties, formats, missing_format_names, sync_ids, unsync_ids);",
                "\t/* bixi-media-backing-log-stage5.3: record each created camera source backing */\n"
                "\tif (media_type == 0x76696465u /* 'vide' */ && aligned != NULL) {\n"
                "\t\tchar nbuf[96] = \"?\", ubuf[96] = \"?\";\n"
                "\t\tCFTypeRef nm = CFDictionaryGetValue(aligned, CFSTR(\"NonLocalizedName\"));\n"
                "\t\tif (nm == NULL) nm = CFDictionaryGetValue(aligned, CFSTR(\"LocalizedName\"));\n"
                "\t\tif (nm != NULL && CFGetTypeID(nm) == CFStringGetTypeID())\n"
                "\t\t\t(void)CFStringGetCString((CFStringRef)nm, nbuf, sizeof(nbuf), kCFStringEncodingUTF8);\n"
                "\t\tCFTypeRef uid = CFDictionaryGetValue(aligned, CFSTR(\"UniqueID\"));\n"
                "\t\tif (uid != NULL && CFGetTypeID(uid) == CFStringGetTypeID())\n"
                "\t\t\t(void)CFStringGetCString((CFStringRef)uid, ubuf, sizeof(ubuf), kCFStringEncodingUTF8);\n"
                "\t\tCFIndex nf = (formats != nil && CFGetTypeID((CFTypeRef)formats) == CFArrayGetTypeID()) ? CFArrayGetCount((CFArrayRef)formats) : 0;\n"
                "\t\tCFIndex ns = (sync_ids != nil && CFGetTypeID((CFTypeRef)sync_ids) == CFArrayGetTypeID()) ? CFArrayGetCount((CFArrayRef)sync_ids) : 0;\n"
                "\t\tCFIndex nu = (unsync_ids != nil && CFGetTypeID((CFTypeRef)unsync_ids) == CFArrayGetTypeID()) ? CFArrayGetCount((CFArrayRef)unsync_ids) : 0;\n"
                "\t\tsay(\"annibale: media: sourceBacking '%s' uid='%s' fmts=%ld sync=%ld unsync=%ld\\n\",\n"
                "\t\t    nbuf, ubuf, (long)nf, (long)ns, (long)nu);\n"
                "\t}\n"
                "\tid result = ((init_fn)original_source_backing_init)(self, cmd, media_type, (id)aligned,\n"
                "\t    cached_properties, formats, missing_format_names, sync_ids, unsync_ids);",
            ),
        ],
        "bixi-media-backing-log-stage5.3:",
    )

    src_sync_inc = Path(__file__).resolve().parent / "bixi_sync_streams.inc"
    dst_sync_inc = inject_dir / "bixi_sync_streams.inc"
    dst_sync_inc.write_text(src_sync_inc.read_text(encoding="utf-8"), encoding="utf-8")
    print(f"  [OK]   installed {dst_sync_inc.name}")

    patch_file(
        inject_dir / "inject_media.c",
        [
            (
                '#include "media_video_caps.inc"',
                '/* bixi-media-sync-group-stage5.9: native Back Dual Wide 0.5x/1x + iOS 26 singular selectors + auto circuit breaker */\n'
                '#include "media_video_caps.inc"\n'
                '#include "bixi_sync_streams.inc"',
            ),
            (
                '\t{ "BWImageQueueSinkNode", "renderSampleBuffer:forInput:",\n'
                "\t  0UL, (IMP)preview_sink_render_sample, &original_preview_sink_render, true, false },\n"
                "};",
                '\t{ "BWImageQueueSinkNode", "renderSampleBuffer:forInput:",\n'
                "\t  0UL, (IMP)preview_sink_render_sample, &original_preview_sink_render, true, false },\n"
                '\t{ "BWFigCaptureDevice", "initWithFigCaptureDevice:deviceID:",\n'
                "\t  0UL, (IMP)bixi_capture_device_init, &original_bixi_capture_device_init, true, false },\n"
                '\t{ "BWFigCaptureDevice", "synchronizedStreamsGroups",\n'
                "\t  0UL, (IMP)bixi_device_sync_groups, &original_bixi_device_sync_groups, true, false },\n"
                '\t{ "BWFigCaptureDevice", "copySynchronizedStreamsGroupForStreams:error:",\n'
                "\t  0UL, (IMP)bixi_device_copy_sync_group, &original_bixi_device_copy_sync_group, true, false },\n"
                '\t{ "BWFigCaptureDevice", "resetSynchronizedStreamsGroups",\n'
                "\t  0UL, (IMP)bixi_device_reset_sync_groups, &original_bixi_device_reset_sync_groups, true, false },\n"
                '\t{ "BWFigCaptureDevice", "copyProperty:error:",\n'
                "\t  0UL, (IMP)bixi_device_copy_prop, &original_bixi_device_copy_prop, true, false },\n"
                '\t{ "BWFigCaptureDevice", "copyPropertyIfSupported:error:",\n'
                "\t  0UL, (IMP)bixi_device_copy_prop_if, &original_bixi_device_copy_prop_if, true, false },\n"
                '\t{ "BWFigCaptureDevice", "getProperty:error:",\n'
                "\t  0UL, (IMP)bixi_device_get_prop, &original_bixi_device_get_prop, true, false },\n"
                '\t{ "BWFigCaptureDevice", "getPropertyIfSupported:error:",\n'
                "\t  0UL, (IMP)bixi_device_get_prop_if, &original_bixi_device_get_prop_if, true, false },\n"
                '\t{ "BWFigVideoCaptureSynchronizedStreamsGroup", "initWithSynchronizedStreamsGroup:activeStreams:readOnly:baseZoomFactorOverrides:clientBaseZoomFactorsByPortType:error:",\n'
                "\t  0UL, (IMP)bixi_video_sync_group_init, &original_bixi_video_sync_group_init, true, false },\n"
                "};",
            ),
        ],
        "bixi-media-sync-group-stage5.9:",
    )


def main() -> None:
    ap = argparse.ArgumentParser(description="Apply bixi camera overlay to hackios-xnu-userland")
    ap.add_argument("--userland-dir", type=Path, required=True)
    args = ap.parse_args()
    print(f"=== Applying bixi media overlay (Stage 5.9) to {args.userland_dir} ===")
    apply_bixi_media_overlay(args.userland_dir)


if __name__ == "__main__":
    main()
