#!/usr/bin/env python3
"""Apply Xiaomi MIX Flip 2 (bixi / SM8750-AB) overlay onto pinned HackiOS SM8750 kernel tree.

Safety & Hardware Adjustments Applied for bixi:
  1. Platform identity: platform_annibale.name -> "bixi" (keeps all SM8750 phone branches intact).
  2. Verified memory map: PAYLOAD_BASE 0xEB700000 -> 0xE5000000, PANIC_LOG_BASE 0xF3700000 -> 0xED000000
     so the 129 MiB payload/panic window sits cleanly inside bixi's free DDR (0xD5100000..0xF3000000)
     without overlapping HWFence_Shmem (0xD4E00000) or Kernel_Log (0xF3000000).
  3. Inner OLED geometry: fallback 1156x2510 -> 1224x2912 (matches live PABL-FB GOP 1224x2912 @ 0xFC800000)
     and MiniFramebufferIsland.h panel bounds -> 1224x2912.
  4. Hard slot-write guard (BIXI_DISABLE_SLOT_WRITE): disables all GPT slot / UFS Boot LUN4 writes in
     xnuloader (slot_apply_active & slot_set_active_other) to obey the bixi anti-brick rule.
"""
import argparse
import os
import shutil
import struct
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXPECTED_COMMIT = "1ddda4fb6aae893c7ec7a99844e220931d760dad"


def patch_file(path, replacements, tag):
    with open(path, "r", encoding="utf-8") as f:
        text = f.read()
    changed = False
    for old, new in replacements:
        if new in text:
            continue
        if old not in text:
            raise RuntimeError(f"[{tag}] Expected anchor not found in {path}:\n{old}")
        if text.count(old) != 1:
            raise RuntimeError(f"[{tag}] Anchor matched {text.count(old)} times in {path}:\n{old}")
        text = text.replace(old, new, 1)
        changed = True
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"  [PATCHED] {tag} -> {os.path.relpath(path)}")
    else:
        print(f"  [OK/IDEMPOTENT] {tag}")


def verify_efi_pe_arm64(efi_path):
    with open(efi_path, "rb") as f:
        data = f.read()
    if len(data) < 0x200 or data[:2] != b"MZ":
        raise RuntimeError(f"Invalid DOS header in {efi_path}")
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe_off:pe_off + 4] != b"PE\x00\x00":
        raise RuntimeError(f"Invalid PE signature in {efi_path}")
    machine = struct.unpack_from("<H", data, pe_off + 4)[0]
    if machine != 0xAA64:
        raise RuntimeError(f"Unexpected PE machine 0x{machine:04X} (expected 0xAA64)")
    opt_magic = struct.unpack_from("<H", data, pe_off + 24)[0]
    subsys = struct.unpack_from("<H", data, pe_off + 24 + 68)[0]
    if opt_magic != 0x20B or subsys != 10:
        raise RuntimeError(f"Unexpected PE32+/EFI subsystem (magic=0x{opt_magic:X}, subsys={subsys})")
    print(f"  [PASS] Verified AArch64 UEFI PE/COFF: {efi_path} ({len(data)} bytes)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--k90-dir", required=True, help="Path to cloned hackios-xnu-kernel (k90-port)")
    ap.add_argument("--build-loader", action="store_true", help="Compile loader-bixi.efi using clang + lld-link")
    ap.add_argument("--out-dir", default=os.path.join(ROOT, "out"), help="Output directory for built loader")
    ap.add_argument("--allow-unpinned", action="store_true", help="Skip strict commit hash check")
    args = ap.parse_args()

    k90 = os.path.abspath(args.k90_dir)
    if not os.path.isdir(os.path.join(k90, "xnuloader")):
        sys.exit(f"ERROR: {k90} does not look like hackios-xnu-kernel")

    if not args.allow_unpinned and os.path.isdir(os.path.join(k90, ".git")):
        head = subprocess.check_output(["git", "-C", k90, "rev-parse", "HEAD"], text=True).strip()
        if head != EXPECTED_COMMIT:
            print(f"  [WARN] Upstream commit is {head[:12]} (pinned baseline: {EXPECTED_COMMIT[:12]})")

    print("=== Applying Xiaomi MIX Flip 2 (bixi) overlay ===")

    # 1. Platform identity ("bixi")
    patch_file(
        os.path.join(k90, "xnuloader/platform_private.h"),
        [
            ('.name = "annibale", .io_base = 0x00400000', '.name = "bixi", .io_base = 0x00400000'),
        ],
        "platform-name-bixi",
    )

    # 2. Safe dynamic memory window via UEFI AllocatePages (avoids any stock ABL TZ/PIL/Kernel_Log carveouts)
    patch_file(
        os.path.join(k90, "xnuloader/loader_01_base_log_dt.inc"),
        [
            (
                '#define PAYLOAD_BASE        0xEB700000ULL',
                'static uint64_t bixi_payload_base;\n#define PAYLOAD_BASE        (bixi_payload_base)',
            ),
            (
                '#define PANIC_LOG_BASE      0xF3700000ULL',
                '#define PANIC_LOG_BASE      (bixi_payload_base + PAYLOAD_CONTAINER_MAX)',
            ),
        ],
        "safe-dynamic-memory-window",
    )

    patch_file(
        os.path.join(k90, "xnuloader/loader_04_fault_payload_nvram.inc"),
        [
            (
                '\tstruct payload_header *ph = (struct payload_header *)PAYLOAD_BASE;\n'
                '\tint bad = 0, ended = 0;',
                '\tint bad = 0, ended = 0;\n'
                '\tif (PAYLOAD_BASE == 0) { memset(pi, 0, sizeof(*pi)); pi->cmdline = ""; return 0; }\n'
                '\tstruct payload_header *ph = (struct payload_header *)(uintptr_t)PAYLOAD_BASE;',
            ),
        ],
        "parse-payload-null-guard",
    )

    # 3. Inner OLED fallback geometry (1224x2912) + ESP payload/log extension + direct launch
    shutil.copy2(os.path.join(ROOT, "tools/bixi_esp_ext.inc"),
                 os.path.join(k90, "xnuloader/bixi_esp_ext.inc"))

    patch_file(
        os.path.join(k90, "xnuloader/loader_06a_screen_ui.inc"),
        [
            (
                '\t\tuint64_t bytes = (uint64_t)SCREEN.height * SCREEN.stride;\n'
                '\t\tclean_dcache(SCREEN.base, SCREEN.base + bytes);\n'
                '\t\tmemcpy((void *)(uintptr_t)0xfd400000ULL, (const void *)(uintptr_t)SCREEN.base, bytes);\n'
                '\t\tclean_dcache(0xfd400000ULL, 0xfd400000ULL + bytes);',
                '\t\tuint64_t bytes = (uint64_t)SCREEN.height * SCREEN.stride;\n'
                '\t\t/* bixi 1224x2912x4 = 0xD98C00 bytes overlaps 0xFD400000; GOP scans 0xFC800000 directly */\n'
                '\t\tclean_dcache(SCREEN.base, SCREEN.base + bytes);',
            ),
        ],
        "fix-bixi-fb-overlap-0xfd400000",
    )

    patch_file(
        os.path.join(k90, "xnuloader/loader_02_platform_cpu_ufs_survey.inc"),
        [
            ('#define SILENCE_SECONDS         50', '#define SILENCE_SECONDS         15'),
        ],
        "bixi-stage1-silence-15s",
    )

    patch_file(
        os.path.join(k90, "xnuloader/loader_06_usb_entry.inc"),
        [
            (
                '\t\tSCREEN.width = 1156;\n\t\tSCREEN.height = 2510;\n\t\tSCREEN.stride = 1156 * 4;',
                '\t\tSCREEN.width = 1224;\n\t\tSCREEN.height = 2912;\n\t\tSCREEN.stride = 1224 * 4;',
            ),
            (
                '/* ------------------------------------------------------------------------ */\n\nefi_status EFIAPI\nefi_main(',
                '#include "bixi_esp_ext.inc"\n\n/* ------------------------------------------------------------------------ */\n\nefi_status EFIAPI\nefi_main(',
            ),
            (
                '\tscreen_quiet = 1;\n'
                '\tint have_payload = parse_payload(&pi, 0);\n'
                '\tmenu_kernel_version(pi.kernel, pi.kernel_size);   /* for the menu footer: unknown without a kernel */\n'
                '\tblock_start();\n'
                '\tinspect_storage();\n'
                '\tmenu_ios_title = menu_read_ios_title();\n'
                '\tslot_detect();\n'
                '\tslot_snapshot_start();\n'
                '\t/* Start USB peripheral before the boot menu so host tools can interrupt or attach at any time. */\n'
                '\t(void)usb_start();\n'
                '\tusb_hp_on_usb_started();\n'
                '\tint menu_choice = nvram_fastboot_consume() ? MENU_CHOICE_FASTBOOT : ui_boot_menu();',
                '\t/* Keep live loader progress visible on inner OLED during Stage 1 bring-up */\n'
                '\tscreen_quiet = 0;\n'
                '\tint direct_launch = bixi_is_direct_launch();\n'
                '\tprint("[1/5] bixi-stage1: direct_launch=%d\\n", (uint64_t)direct_launch);\n'
                '\tbixi_esp_load_payload();\n'
                '\tint have_payload = parse_payload(&pi, 1);\n'
                '\tprint("[2/5] parse_payload -> have_payload=%d\\n", (uint64_t)have_payload);\n'
                '\tmenu_kernel_version(pi.kernel, pi.kernel_size);\n'
                '\tprint("[3/5] block_start & inspect_storage...\\n");\n'
                '\tblock_start();\n'
                '\tinspect_storage();\n'
                '\tprint("[4/5] slot_detect (read-only)...\\n");\n'
                '\tslot_detect();\n'
                '\t/* Skip re-initializing QCOM USB device protocol when launched directly from PABL-FB menu */\n'
                '\tif (!direct_launch) {\n'
                '\t\t(void)usb_start();\n'
                '\t\tusb_hp_on_usb_started();\n'
                '\t}\n'
                '\tint menu_choice = (have_payload && direct_launch) ? MENU_CHOICE_IOS :\n'
                '\t    (nvram_fastboot_consume() ? MENU_CHOICE_FASTBOOT : ui_boot_menu());\n'
                '\tprint("[5/5] menu_choice=%d have_payload=%d -> launching XNU\\n", (uint64_t)menu_choice, (uint64_t)have_payload);',
            ),
            (
                '\t\tkernel_return_intent = 0;\n'
                '\t\trun_kernel(0, 0);',
                '\t\tbixi_esp_save_preboot_log();\n'
                '\t\tkernel_return_intent = 0;\n'
                '\t\trun_kernel(0, 0);\n'
                '\t\tbixi_esp_save_log(staged_data, staged_len);',
            ),
            (
                '\t\tif (!usb_connected) {\n'
                '\t\t\tprint("boot fallback: no computer on USB: restarting\\n");\n'
                '\t\t\treboot();\n'
                '\t\t}',
                '\t\tif (!usb_connected) {\n'
                '\t\t\tprint("boot fallback: holding screen 8s then rebooting to Android\\n");\n'
                '\t\t\tBS->stall(8000000);\n'
                '\t\t\treboot();\n'
                '\t\t}',
            ),
        ],
        "inner-oled-and-esp-loader",
    )

    # 4. Hard anti-brick guard: BIXI_DISABLE_SLOT_WRITE (never write UFS LUN4 / GPT slot attrs)
    patch_file(
        os.path.join(k90, "xnuloader/loader_slots.inc"),
        [
            (
                'static int\nslot_apply_active(char target_slot)\n{',
                'static int\nslot_apply_active(char target_slot)\n{\n'
                '#ifdef BIXI_DISABLE_SLOT_WRITE\n'
                '\t(void)target_slot;\n'
                '\tprint("slot: bixi hard guard active (BIXI_DISABLE_SLOT_WRITE), skipping LUN4/GPT write\\n");\n'
                '\treturn 0;\n'
                '#endif',
            ),
        ],
        "slot-write-guard-gpt",
    )

    patch_file(
        os.path.join(k90, "xnuloader/loader_06b_android_slot.inc"),
        [
            (
                'static const char *\nslot_set_active_other(void)\n{',
                'static const char *\nslot_set_active_other(void)\n{\n'
                '#ifdef BIXI_DISABLE_SLOT_WRITE\n'
                '\tprint("slot: bixi hard guard active (BIXI_DISABLE_SLOT_WRITE), rebooting without slot switch\\n");\n'
                '\treturn NULL;\n'
                '#endif',
            ),
        ],
        "slot-write-guard-lun",
    )

    # 5. Kernel framebuffer island bounds & adaptive resolution support for bixi 1224x2910 / 1224x2912 inner OLED
    #    (while preserving backward compatibility with 1206x2622). Centers the 376 px sensor pill at x=(W-376)/2.
    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/MiniFramebufferIsland.h"),
        [
            (
                '#define FB_ISLAND_DISPLAY_WIDTH         1206u   /* ArtworkDeviceSubType 2622, 3 pixels a point */\n'
                '#define FB_ISLAND_DISPLAY_HEIGHT        2622u',
                '#define FB_ISLAND_DISPLAY_WIDTH         1224u   /* bixi native 1:1 @3x (408 x 970 pt) */\n'
                '#define FB_ISLAND_DISPLAY_HEIGHT        2910u',
            ),
            ('#define FB_ISLAND_HOLE_PANEL_WIDTH      1156u', '#define FB_ISLAND_HOLE_PANEL_WIDTH      1224u'),
            ('#define FB_ISLAND_HOLE_PANEL_HEIGHT     2510u', '#define FB_ISLAND_HOLE_PANEL_HEIGHT     2912u'),
            (
                '/* The shape on a display of W x H pixels for a runtime config; false if disabled, invalid, or non-island display. */\n'
                'static inline bool\n'
                'fb_island_shape_for_config(uint32_t W, uint32_t H, const struct fb_island_config * cfg, struct fb_island_shape * s)\n'
                '{\n'
                '\tif (W != FB_ISLAND_DISPLAY_WIDTH || H != FB_ISLAND_DISPLAY_HEIGHT || s == NULL) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (cfg == NULL) {\n'
                '\t\tint64_t x = ((int64_t) W - FB_ISLAND_WIDTH) / 2;\n'
                '\n'
                '\t\ts->island = fb_island_capsule_of(x * FB_ISLAND_Q, (int64_t) FB_ISLAND_TOP * FB_ISLAND_Q,\n'
                '\t\t    (x + FB_ISLAND_WIDTH) * FB_ISLAND_Q, (int64_t) (FB_ISLAND_TOP + FB_ISLAND_HEIGHT) * FB_ISLAND_Q);\n'
                '\t} else {\n'
                '\t\tif (!cfg->enabled || !fb_island_config_valid(cfg)) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\ts->island = fb_island_capsule_r(\n'
                '\t\t    (int64_t) cfg->x * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) cfg->y * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) (cfg->x + cfg->w) * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) (cfg->y + cfg->h) * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) cfg->r * FB_ISLAND_Q);\n'
                '\t}',
                'static inline bool\n'
                'fb_island_display_supported(uint32_t W, uint32_t H)\n'
                '{\n'
                '\treturn (W == 1224u && (H == 2910u || H == 2912u)) || (W == 1206u && H == 2622u);\n'
                '}\n'
                '\n'
                '/* The shape on a display of W x H pixels for a runtime config; false if disabled, invalid, or non-island display. */\n'
                'static inline bool\n'
                'fb_island_shape_for_config(uint32_t W, uint32_t H, const struct fb_island_config * cfg, struct fb_island_shape * s)\n'
                '{\n'
                '\tif (!fb_island_display_supported(W, H) || s == NULL) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (cfg == NULL) {\n'
                '\t\tint64_t x = ((int64_t) W - FB_ISLAND_WIDTH) / 2;\n'
                '\n'
                '\t\ts->island = fb_island_capsule_of(x * FB_ISLAND_Q, (int64_t) FB_ISLAND_TOP * FB_ISLAND_Q,\n'
                '\t\t    (x + FB_ISLAND_WIDTH) * FB_ISLAND_Q, (int64_t) (FB_ISLAND_TOP + FB_ISLAND_HEIGHT) * FB_ISLAND_Q);\n'
                '\t} else {\n'
                '\t\tif (!cfg->enabled || !fb_island_config_valid(cfg)) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tint32_t ix = cfg->x;\n'
                '\t\tif (ix == FB_ISLAND_DEF_X && cfg->w == FB_ISLAND_DEF_W && W != FB_ISLAND_DISPLAY_WIDTH) {\n'
                '\t\t\tix = ((int32_t) W - cfg->w) / 2;\n'
                '\t\t}\n'
                '\t\tif (ix < 0 || ix + cfg->w > (int32_t) W) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\ts->island = fb_island_capsule_r(\n'
                '\t\t    (int64_t) ix * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) cfg->y * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) (ix + cfg->w) * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) (cfg->y + cfg->h) * FB_ISLAND_Q,\n'
                '\t\t    (int64_t) cfg->r * FB_ISLAND_Q);\n'
                '\t}',
            ),
        ],
        "kernel-panel-1224x2912-island",
    )

    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/MiniFramebufferRows.inc"),
        [
            (
                '\tbool want_mask = !fbd_island_masked() && gFBIslandCfg.enabled &&\n'
                '\t    fWidth == FB_ISLAND_DISPLAY_WIDTH && fHeight == FB_ISLAND_DISPLAY_HEIGHT;',
                '\tbool want_mask = !fbd_island_masked() && gFBIslandCfg.enabled &&\n'
                '\t    fb_island_display_supported(fWidth, fHeight);',
            ),
        ],
        "kernel-rows-island-adaptive",
    )

    # 6. Fix upstream minicrypto mc_ce_arm64.c bugs caught on live bixi boot:
    #    (a) ID_AA64ISAR0_EL1 bits [19:16] is CRC32, NOT SHA512; FEAT_SHA512 is SHA2 [15:12] >= 2.
    #    (b) XNU DEVELOPMENT_ARM64_BCM2837 builds with __ARM_NEON enabled; omitting v0..v18 clobbers
    #        under bare `#ifdef KERNEL` lets Clang hold live SHA-512 loop vars in v1/v2 across inline asm,
    #        corrupting SHA-384/SHA-512 self-test at mc_provider.c:522.
    mc_ce_path = os.path.join(k90, "xnu/files/osfmk/minicrypto/mc_ce_arm64.c")
    with open(mc_ce_path, "r", encoding="utf-8") as f:
        mc_txt = f.read()
    mc_changed = False
    old_sha512_det = (
        "\tuint64_t sha2_val = (isar0 >> 12) & 0xf;\n"
        "\tuint64_t sha512_val = (isar0 >> 16) & 0xf;\n"
        "\tuint64_t rndr_val = (isar0 >> 60) & 0xf;\n\n"
        "\tmc_ce_caps.has_aes = (aes_val >= 1);\n"
        "\tmc_ce_caps.has_pmull = (aes_val >= 2);\n"
        "\tmc_ce_caps.has_sha1 = (sha1_val >= 1);\n"
        "\tmc_ce_caps.has_sha256 = (sha2_val >= 1);\n"
        "\tmc_ce_caps.has_sha512 = (sha512_val >= 1);"
    )
    new_sha512_det = (
        "\tuint64_t sha2_val = (isar0 >> 12) & 0xf;\n"
        "\tuint64_t rndr_val = (isar0 >> 60) & 0xf;\n\n"
        "\tmc_ce_caps.has_aes = (aes_val >= 1);\n"
        "\tmc_ce_caps.has_pmull = (aes_val >= 2);\n"
        "\tmc_ce_caps.has_sha1 = (sha1_val >= 1);\n"
        "\tmc_ce_caps.has_sha256 = (sha2_val >= 1);\n"
        "\tmc_ce_caps.has_sha512 = (sha2_val >= 2);"
    )
    if new_sha512_det not in mc_txt:
        if old_sha512_det not in mc_txt:
            raise RuntimeError("[fix-mc-ce-sha512-detect] Anchor not found in mc_ce_arm64.c")
        mc_txt = mc_txt.replace(old_sha512_det, new_sha512_det, 1)
        mc_changed = True
    if "\n#ifdef KERNEL\n" in mc_txt:
        mc_txt = mc_txt.replace("\n#ifdef KERNEL\n", "\n#if defined(KERNEL) && !defined(__ARM_NEON)\n")
        mc_changed = True
    if mc_changed:
        with open(mc_ce_path, "w", encoding="utf-8") as f:
            f.write(mc_txt)
        print(f"  [PATCHED] fix-mc-ce-neon-clobbers-and-sha512 -> {os.path.relpath(mc_ce_path)}")
    else:
        print("  [OK/IDEMPOTENT] fix-mc-ce-neon-clobbers-and-sha512")

    # 7. Hook periodic Core 0 blackbox flushing into xnuloader watch loop
    patch_file(
        os.path.join(k90, "xnuloader/loader_03_ufs_block_watch.inc"),
        [
            (
                'static void usb_hp_watch_idle(uint64_t started, uint64_t budget, uint64_t last_pet);',
                'static void usb_hp_watch_idle(uint64_t started, uint64_t budget, uint64_t last_pet);\n'
                'static void bixi_watch_flush_blackbox(const struct kernel_live *live, uint64_t slide);',
            ),
            (
                '\t\tusb_hp_watch_idle(started, budget, last_pet);\n'
                '\t\tui_watch_kernel_boot(live, slide);',
                '\t\tusb_hp_watch_idle(started, budget, last_pet);\n'
                '\t\tui_watch_kernel_boot(live, slide);\n'
                '\t\tbixi_watch_flush_blackbox(live, slide);',
            ),
        ],
        "loader-watch-live-blackbox",
    )

    # 8. Xiaomi MIX Flip 2 (bixi) inner OLED Synaptics S3910 touch driver overlay:
    #    - AVDD GPIO 114 (K90) -> GPIO 112 (bixi)
    #    - Precision CNTVCT_EL0-timed Mode-0 bit-bang SPI (~800 kHz, 0xFF read fill)
    #    - Replace Goodix protocol with verified S3910 TouchComm v1 (keeps annibale_goodix_* ABI)
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_touch_bus_private.h"),
        [
            (
                '#define PIN_AVDD                114u      /* high = analog supply on */',
                '#define PIN_AVDD                112u      /* bixi inner S3910 AVDD 3.3V enable */',
            ),
            (
                'static bool\n'
                'bitbang_transfer(const uint8_t *tx, uint8_t *rx, uint32_t length)\n'
                '{\n'
                '\tgpio_set(PIN_CS, false);\n'
                '\tfor (uint32_t i = 0; i < length; i++) {\n'
                '\t\tuint8_t out = tx ? tx[i] : 0, in = 0;\n'
                '\n'
                '\t\tfor (int bit = 7; bit >= 0; bit--) {\n'
                '\t\t\tgpio_set(bitbang_out, out >> bit & 1);\n'
                '\t\t\tgpio_set(PIN_CLK, true);\n'
                '\t\t\tin = (uint8_t)(in << 1 | gpio_get(bitbang_in));\n'
                '\t\t\tgpio_set(PIN_CLK, false);\n'
                '\t\t}\n'
                '\t\tif (rx) {\n'
                '\t\t\trx[i] = in;\n'
                '\t\t}\n'
                '\t}\n'
                '\tgpio_set(PIN_CS, true);\n'
                '\treturn true;\n'
                '}',
                'static inline void\n'
                'bitbang_wait_ticks(uint64_t ticks)\n'
                '{\n'
                '\tuint64_t start, now;\n'
                '\t__asm__ volatile ("mrs %0, cntvct_el0" : "=r" (start));\n'
                '\tdo {\n'
                '\t\t__asm__ volatile ("mrs %0, cntvct_el0" : "=r" (now));\n'
                '\t} while ((now - start) < ticks);\n'
                '}\n'
                '\n'
                'static bool\n'
                'bitbang_transfer(const uint8_t *tx, uint8_t *rx, uint32_t length)\n'
                '{\n'
                '\tgpio_set(PIN_CLK, false);\n'
                '\tgpio_set(PIN_CS, false);\n'
                '\t__builtin_arm_dsb(0xf);\n'
                '\tbitbang_wait_ticks(58u); /* ~3 us CS setup at 19.2 MHz */\n'
                '\tfor (uint32_t i = 0; i < length; i++) {\n'
                '\t\tuint8_t out = tx ? tx[i] : 0xffu, in = 0;\n'
                '\n'
                '\t\tfor (int bit = 7; bit >= 0; bit--) {\n'
                '\t\t\tgpio_set(bitbang_out, (out >> bit) & 1u);\n'
                '\t\t\t__builtin_arm_dsb(0xf);\n'
                '\t\t\tbitbang_wait_ticks(11u); /* ~570 ns */\n'
                '\t\t\tgpio_set(PIN_CLK, true);\n'
                '\t\t\t__builtin_arm_dsb(0xf);\n'
                '\t\t\tbitbang_wait_ticks(11u);\n'
                '\t\t\tin = (uint8_t)((in << 1) | (gpio_get(bitbang_in) ? 1u : 0u));\n'
                '\t\t\tgpio_set(PIN_CLK, false);\n'
                '\t\t\t__builtin_arm_dsb(0xf);\n'
                '\t\t}\n'
                '\t\tif (rx) {\n'
                '\t\t\trx[i] = in;\n'
                '\t\t}\n'
                '\t}\n'
                '\tbitbang_wait_ticks(58u); /* ~3 us CS hold */\n'
                '\tgpio_set(PIN_CS, true);\n'
                '\t__builtin_arm_dsb(0xf);\n'
                '\tbitbang_wait_ticks(192u); /* ~10 us inter-xfer quiet gap */\n'
                '\treturn true;\n'
                '}',
            ),
        ],
        "bixi-s3910-bus-gpio112-timed-spi",
    )

    shutil.copy2(
        os.path.join(ROOT, "tools/bixi_s3910_touch.c"),
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_goodix.c"),
    )
    print("  [INSTALLED] bixi-s3910-touch -> xnu/files/bsd/dev/annibale/annibale_goodix.c")

    # 9. Safe bixi kernel boot defaults (1224x2910 native aspect, WCN7860 Wi-Fi 7 + BT 5.4; disable K90-only mesa/sensors)
    patch_file(
        os.path.join(k90, "xnu/files/pexpert/gen/annibale_boot_defaults.h"),
        [
            (
                '\t"sensors_accel_diag=1 sensors_gyro_diag=1 sensors_mag_diag=1 " \\\n',
                '',
            ),
            (
                '\t"fbwidth=1206 fbheight=2622 fbpitch=460 fb_threads=2 fb_flip=2 fb_beat=0 fb_hz=120 fb_ca_hz=120 " \\\n'
                '\t"fb_idle_probe=3 " \\\n'
                '\t"pcie_power=1 pcie_sleep_clock=board pcie_bdf=bd_p11.elf pcie_smps_hpm=1 pcie_bt_en=1 " \\\n'
                '\t"pcie_aop_pdc=1 pcie_rddm=1 wifi_mlo=1 wifi_station=1 wifi_ba=1 wifi_lpi=3 " \\\n'
                '\t"ufs_native_auto_hibern8=2 " \\\n'
                '\t"bt=4 mesa=1"',
                '\t"fbwidth=1224 fbheight=2910 fbpitch=460 fb_threads=4 fb_flip=2 fb_direct=1 fb_beat=0 fb_hz=120 fb_ca_hz=120 " \\\n'
                '\t"fb_idle_probe=0 " \\\n'
                '\t"pcie_power=1 pcie_sleep_clock=board pcie_smps_hpm=1 pcie_bt_en=1 " \\\n'
                '\t"pcie_aop_pdc=1 pcie_rddm=1 wifi_mlo=1 wifi_station=1 wifi_ba=1 wifi_lpi=3 wifi_card_sleep=0 " \\\n'
                '\t"ufs_native_auto_hibern8=2 " \\\n'
                '\t"battery=1 hv_haptic=4 bt=4 bt_no_ibs=1 bt_baud=3200000 mesa=0"',
            ),
        ],
        "bixi-safe-boot-defaults",
    )

    # 10. Unlock DPU 12.0 QSEED3LITE upscaling (1206x2622 -> 1224x2912, 1.015x H / 1.111x V)
    #     Enables fb_direct=1 zero-copy 120 Hz hardware scanout on bixi's 1224x2912 inner OLED.
    #     Verified against mainline Linux drivers/gpu/drm/msm/disp/dpu1/dpu_plane.c + dpu_hw_util.c.
    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/MiniFramebufferDpuScale.inc"),
        [
            (
                '\tif (src_w < dst_w || src_h < dst_h || src_w > dst_w * 4u || src_h > dst_h * 4u) {\n'
                '\t\treturn false;\n'
                '\t}',
                '\t/* Allow both downscale (<=4x) and upscale (<=4x) for bixi 1206x2622 -> 1224x2912 QSEED3LITE. */\n'
                '\tif (src_w == 0 || src_h == 0 ||\n'
                '\t    src_w > dst_w * 4u || src_h > dst_h * 4u ||\n'
                '\t    dst_w > src_w * 4u || dst_h > src_h * 4u) {\n'
                '\t\treturn false;\n'
                '\t}',
            ),
        ],
        "bixi-dpu-qseed3lite-upscale",
    )

    # 11. Dual-cell TI BQ27Z561 aggregation for MIX Flip 2 (bixi live DT):
    #     - Master cell (3900 mAh, 0xf3c): QUP1 SE5 (i2c@a94000, SDA=GPIO52, SCL=GPIO53, addr 0x55)
    #     - Slave cell  (1265 mAh, 0x4f1): QUP1 SE6 (i2c@a98000, SDA=GPIO56, SCL=GPIO57, addr 0x55)
    #     Combined design capacity = 5165 mAh (0x142d). Falls back gracefully to master-only if SE6 is busy.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_battery.c"),
        [
            (
                'static vm_offset_t pins, dwc3_dev;',
                'static vm_offset_t pins, pins_master, pins_slave, dwc3_dev;',
            ),
            (
                'static bool\nsample(void)\n{',
                'static bool\n'
                'read_slave_gauge(const uint8_t *registers, unsigned reg_count, uint16_t *out)\n'
                '{\n'
                '\tif (pins_slave == 0 || reg_count == 0) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tunsigned count = 0;\n'
                '\tpins = pins_slave;\n'
                '\tfor (unsigned pin = 0; pin < 2; pin++) {\n'
                '\t\tsaved_cfg[pin] = rd(pin, 0);\n'
                '\t\tsaved_io[pin] = rd(pin, 4) & 2;\n'
                '\t\tinput_cfg[pin] = (saved_cfg[pin] & ~(0x3fu | OUTPUT)) | 3;\n'
                '\t\twr(pin, 0, input_cfg[pin]);\n'
                '\t\twr(pin, 4, 0);\n'
                '\t}\n'
                '\tif ((rd(SDA, 4) & 1) && (rd(SCL, 4) & 1)) {\n'
                '\t\tfor (; count < reg_count; count++) {\n'
                '\t\t\tif (!gauge_word(registers[count], &out[count])) {\n'
                '\t\t\t\tout[count] = 0;\n'
                '\t\t\t\tbreak;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}\n'
                '\tline(SDA, true);\n'
                '\tline(SCL, true);\n'
                '\tfor (unsigned pin = 0; pin < 2; pin++) {\n'
                '\t\twr(pin, 4, saved_io[pin]);\n'
                '\t\twr(pin, 0, saved_cfg[pin]);\n'
                '\t}\n'
                '\tpins = pins_master;\n'
                '\tif (count != reg_count) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (out[0] > 100 || out[1] < 2500 || out[1] > 5000 ||\n'
                '\t    out[3] < 2331 || out[3] > 3582 ||\n'
                '\t    out[4] > GAUGE_MAH_MAX || out[5] > GAUGE_MAH_MAX || out[6] > GAUGE_MAH_MAX) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\treturn true;\n'
                '}\n'
                '\n'
                'static bool\n'
                'sample(void)\n'
                '{',
            ),
            (
                '\tif (!has_temperature) {\n'
                '\t\t/* QBG supplies no temperature. Notify fail-closed protection without publishing a sample. */\n'
                '\t\tsample_note_invalid();\n'
                '\t\tprintf("battery: BQ27Z561 read failed at command %#x (%u completed)\\n", registers[count], count);\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tstruct annibale_battery_state state = {0};',
                '\tif (!has_temperature) {\n'
                '\t\t/* QBG supplies no temperature. Notify fail-closed protection without publishing a sample. */\n'
                '\t\tsample_note_invalid();\n'
                '\t\tprintf("battery: BQ27Z561 read failed at command %#x (%u completed)\\n", registers[count], count);\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t/* bixi dual-cell parallel pack: merge slave BQ27Z561 (QUP1 SE6 GPIO56/57, 1265 mAh) */\n'
                '\tstatic uint16_t slave_cache[8];\n'
                '\tstatic bool slave_valid;\n'
                '\tstatic unsigned slave_misses, dual_log_tick;\n'
                '\tuint16_t slave_vals[8] = {0};\n'
                '\tif (read_slave_gauge(registers, (unsigned)sizeof(registers), slave_vals)) {\n'
                '\t\tmemcpy(slave_cache, slave_vals, sizeof(slave_cache));\n'
                '\t\tslave_valid = true;\n'
                '\t\tslave_misses = 0;\n'
                '\t} else if (slave_valid && ++slave_misses > 6u) {\n'
                '\t\tslave_valid = false;\n'
                '\t}\n'
                '\tif (slave_valid) {\n'
                '\t\tuint16_t m_soc = values[0], m_mv = values[1], m_rm = values[4], m_fcc = values[5];\n'
                '\t\tint16_t m_ma = (int16_t)values[2];\n'
                '\t\tuint32_t tot_rm = (uint32_t)values[4] + (uint32_t)slave_cache[4];\n'
                '\t\tuint32_t tot_fcc = (uint32_t)values[5] + (uint32_t)slave_cache[5];\n'
                '\t\tuint32_t tot_dc = (uint32_t)values[6] + (uint32_t)slave_cache[6];\n'
                '\t\tint32_t tot_ma = (int32_t)m_ma + (int32_t)(int16_t)slave_cache[2];\n'
                '\t\tif (tot_ma > 32767) tot_ma = 32767;\n'
                '\t\tif (tot_ma < -32768) tot_ma = -32768;\n'
                '\t\tuint16_t merged_soc = tot_fcc > 0u ? (uint16_t)((tot_rm * 100u + tot_fcc / 2u) / tot_fcc) : m_soc;\n'
                '\t\tif (merged_soc > 100u) merged_soc = 100u;\n'
                '\t\tvalues[0] = merged_soc;\n'
                '\t\tif (slave_cache[1] > values[1]) values[1] = slave_cache[1];\n'
                '\t\tvalues[2] = (uint16_t)(int16_t)tot_ma;\n'
                '\t\tif (slave_cache[3] > values[3]) values[3] = slave_cache[3];\n'
                '\t\tvalues[4] = tot_rm > GAUGE_MAH_MAX ? GAUGE_MAH_MAX : (uint16_t)tot_rm;\n'
                '\t\tvalues[5] = tot_fcc > GAUGE_MAH_MAX ? GAUGE_MAH_MAX : (uint16_t)tot_fcc;\n'
                '\t\tvalues[6] = tot_dc > GAUGE_MAH_MAX ? GAUGE_MAH_MAX : (uint16_t)tot_dc;\n'
                '\t\tif ((dual_log_tick++ % 12u) == 0u) {\n'
                '\t\t\tprintf("battery: bixi dual-cell master(%u%% %umV %dmA %u/%umAh) + "\n'
                '\t\t\t    "slave(%u%% %umV %dmA %u/%umAh) => %u%% %u/%umAh (DC=%umAh)\\n",\n'
                '\t\t\t    m_soc, m_mv, (int)m_ma, m_rm, m_fcc,\n'
                '\t\t\t    slave_cache[0], slave_cache[1], (int)(int16_t)slave_cache[2],\n'
                '\t\t\t    slave_cache[4], slave_cache[5],\n'
                '\t\t\t    values[0], values[4], values[5], values[6]);\n'
                '\t\t}\n'
                '\t}\n'
                '\tstruct annibale_battery_state state = {0};',
            ),
            (
                '\tprintf("battery: BQ27Z561 on GPIO52/53, address %#x; reading standard commands\\n", GAUGE_ADDRESS);\n'
                '\tpins = ml_io_map(0x0f134000UL, 0x2000);',
                '\tprintf("battery: bixi dual BQ27Z561 master GPIO52/53 + slave GPIO56/57, address %#x\\n", GAUGE_ADDRESS);\n'
                '\tpins_master = ml_io_map(0x0f134000UL, 0x2000);\n'
                '\tpins_slave = ml_io_map(0x0f138000UL, 0x2000);\n'
                '\tpins = pins_master;',
            ),
        ],
        "bixi-dual-cell-bq27z561",
    )

    # 12. Live bixi DT mca_buckchg_jeita 10-band safety table (dual-cell 5165 mAh pack):
    #     Caps charge current to bixi's 5940 mA max (vs K90's 17600 mA), iterm 248 mA (vs 344 mA),
    #     hot band 48..55C -> 2475 mA / 4060 mV, and conservatively caps normal FV at 4500 mV (< 4530 mV OVP).
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_charger_policy.inc"),
        [
            (
                '#define CHARGE_BAND_MIDDLE      6       /* 23..35 C, the band the others are restrictions of */',
                '#define CHARGE_BAND_MIDDLE      5       /* bixi 18..30 C, the band the others are restrictions of */',
            ),
            (
                '#define CHARGE_ITERM_COMP_MA    30      /* pmic_iterm_compensation (pmic_fv_compensation is 0) */',
                '#define CHARGE_ITERM_COMP_MA    0       /* bixi live DT pmic_iterm_compensation = 0 */',
            ),
            (
                'static const struct charge_band charge_bands[] = {\n'
                '\t{ INT8_MIN, -9, 0, 0,     0,     0, 4500, 344 },\n'
                '\t{ -9,        3, 1, 2,   688,   535, 4500, 344 },\n'
                '\t{  3,        8, 1, 2,  1376,  1032, 4500, 344 },\n'
                '\t{  8,       13, 1, 2,  2064,  1376, 4500, 344 },\n'
                '\t{ 13,       18, 1, 2,  8256,  6880, 4500, 344 },\n'
                '\t{ 18,       23, 2, 0, 12400, 12400, 4480, 344 },\n'
                '\t{ 23,       35, 2, 0, 17600, 17600, 4480, 344 },\n'
                '\t{ 35,       40, 2, 0, 17600, 17600, 4470, 344 },\n'
                '\t{ 40,       48, 2, 0, 17600, 17600, 4460, 344 },\n'
                '\t{ 48,       55, 2, 2,  3440,  3440, 4070, 344 },\n'
                '\t{ 55, INT8_MAX, 2, 2,     0,     0, 4070, 344 },\n'
                '};',
                '/* Xiaomi MIX Flip 2 (bixi) live DT mca_buckchg_jeita (5165 mAh dual-cell; FV capped <=4500 mV) */\n'
                'static const struct charge_band charge_bands[] = {\n'
                '\t{ INT8_MIN, -9, 0, 0,    0,    0, 4500, 248 },\n'
                '\t{ -9,        3, 1, 2,  660,  395, 4500, 248 },\n'
                '\t{  3,        8, 1, 2, 1434,  682, 4500, 248 },\n'
                '\t{  8,       13, 1, 2, 2374,  990, 4500, 248 },\n'
                '\t{ 13,       18, 0, 2, 5890, 5890, 4500, 248 },\n'
                '\t{ 18,       30, 2, 2, 5940, 5940, 4500, 248 },\n'
                '\t{ 30,       40, 2, 2, 5940, 5940, 4500, 248 },\n'
                '\t{ 40,       48, 2, 0, 5940, 5940, 4500, 248 },\n'
                '\t{ 48,       55, 2, 2, 2475, 2475, 4060, 248 },\n'
                '\t{ 55, INT8_MAX, 2, 2,    0,    0, 4060, 248 },\n'
                '};',
            ),
        ],
        "bixi-jeita-charger-table",
    )

    # 13. Align PMIH010X HV-Haptics LRA resonant period and base VMAX to live bixi DT:
    #     qcom,lra-period-us = <0x16fa> (5882 us, 170.0 Hz), qcom,vmax-mv = <0x640> (1600 mV).
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_haptic_data.h"),
        [
            (
                '#define VIB_CAL_F0_DECIDHZ      1737                    /* K90 persist calibration vib_cal_f0 = 173.7 Hz */',
                '#define VIB_CAL_F0_DECIDHZ      1700                    /* bixi live DT nominal f0 = 170.0 Hz (5882 us) */',
            ),
            (
                '#define LRA_PERIOD_US           5714                    /* the device tree\'s lra-period-us 0x1652 */',
                '#define LRA_PERIOD_US           5882                    /* bixi live DT lra-period-us 0x16fa (170 Hz) */',
            ),
            (
                '#define VMAX_MV                 1300                    /* its vmax-mv 0x514: DIRECT_PLAY\'s (Android\'s constant effect) */',
                '#define VMAX_MV                 1600                    /* bixi live DT vmax-mv 0x640 (1600 mV) */',
            ),
        ],
        "bixi-haptic-lra-5882us",
    )

    # 14. Dual-screen foldable DPU isolation (bixi inner OLED ctl0/vig0+1 @ 0xfc800000,
    #     cover OLED ctl1/vig2+3 @ 0xfd598c00..0xfdc00400):
    #     - Select primary CTL driving INTF1 first and filter pipes strictly by its CTL_FETCH_ACTIVE
    #       so cover-display vig2/vig3 are never pulled into inner flip.pipes / flip.flush.
    #     - Keep slot_bytes within [fb, ext_lo) and place buffer B after ext_hi (0xfdd00000)
    #       so inner A/B buffers never overlap cover-display splash memory.
    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/MiniFramebufferFlip.inc"),
        [
            (
                '\tuint32_t slot_bytes = (dpu_scale_enabled() && bytes < FLIP_DPU_SCALE_SLOT_BYTES) ? FLIP_DPU_SCALE_SLOT_BYTES : bytes;\n'
                '\n'
                '\tb = (fb + slot_bytes + 0xfffff) & ~0xfffffULL;\n'
                '\tif (gFlip < 2 || fb < FLIP_SPLASH_PHYS || b + slot_bytes > FLIP_SPLASH_PHYS + FLIP_SPLASH_SIZE) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\t/* the pipes that read A, or B where a kernel before this one left them */\n'
                '\tfor (unsigned p = 0; p < FLIP_PIPES; p++) {\n'
                '\t\tuint32_t at = flip_rd(FLIP_MDP + flipPipe[p].base + FLIP_SSPP_SRC0_ADDR);\n'
                '\n'
                '\t\tif (flip_rd(FLIP_MDP + flipPipe[p].base + FLIP_SSPP_SRC_SIZE) != 0 && at != 0 &&\n'
                '\t\t    ((at >= fb && at < fb + slot_bytes) || (at >= b && at < b + slot_bytes))) {\n'
                '\t\t\tflip.pipes |= 1u << p;\n'
                '\t\t\tflip.flush |= flipPipe[p].flush;\n'
                '\t\t\tflip.offset[p] = (uint32_t) (at - (at >= b ? b : fb));\n'
                '\t\t}\n'
                '\t}\n'
                '\tfor (flip.ctl = 0; flip.ctl < 6 && !(flip_rd(FLIP_CTL(flip.ctl) + FLIP_CTL_INTF_ACTIVE) & 0x6); flip.ctl++) {\n'
                '\t}\n'
                '\tif (flip.pipes == 0 || flip.ctl == 6) {\n'
                '\t\tIOLog("MiniIOMobileFramebuffer: flip: %s: the processor draws on the panel\'s memory\\n",\n'
                '\t\t    flip.pipes == 0 ? "no pipe reads the boot framebuffer" : "no CTL drives a DSI interface");\n'
                '\t\treturn;\n'
                '\t}',
                '\t/* Find primary DSI CTL (prefer INTF1 = inner display on dual-screen devices like bixi). */\n'
                '\tfor (flip.ctl = 0; flip.ctl < 6 && !(flip_rd(FLIP_CTL(flip.ctl) + FLIP_CTL_INTF_ACTIVE) & (1u << 1)); flip.ctl++) {\n'
                '\t}\n'
                '\tif (flip.ctl == 6) {\n'
                '\t\tfor (flip.ctl = 0; flip.ctl < 6 && !(flip_rd(FLIP_CTL(flip.ctl) + FLIP_CTL_INTF_ACTIVE) & 0x6); flip.ctl++) {\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (flip.ctl == 6) {\n'
                '\t\tIOLog("MiniIOMobileFramebuffer: flip: no CTL drives a DSI interface: the processor draws on the panel\'s memory\\n");\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tuint32_t ctl_fetch = flip_rd(FLIP_CTL(flip.ctl) + FLIP_CTL_FETCH_ACTIVE);\n'
                '\t/* Detect secondary-display splash ranges (e.g. bixi cover OLED vig2/vig3 at 0xfd598c00) so we never overlap them. */\n'
                '\tuint64_t ext_lo = ~0ULL, ext_hi = 0;\n'
                '\tfor (unsigned p = 0; p < FLIP_PIPES; p++) {\n'
                '\t\tuint32_t fbit = (p < 4u) ? (1u << (16u + p)) : (1u << (p - 4u));\n'
                '\t\tif (ctl_fetch != 0 && (ctl_fetch & fbit) != 0) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tuint32_t pb = FLIP_MDP + flipPipe[p].base;\n'
                '\t\tuint32_t sz = flip_rd(pb + FLIP_SSPP_SRC_SIZE);\n'
                '\t\tuint32_t at = flip_rd(pb + FLIP_SSPP_SRC0_ADDR);\n'
                '\t\tuint32_t st = flip_rd(pb + FLIP_SSPP_YSTRIDE0);\n'
                '\t\tif (sz != 0 && at >= FLIP_SPLASH_PHYS && at < FLIP_SPLASH_PHYS + FLIP_SPLASH_SIZE) {\n'
                '\t\t\tuint64_t p_end = (uint64_t) at + (uint64_t) (sz >> 16) * (uint64_t) (st ? st : (sz & 0xffffu) * 4u);\n'
                '\t\t\tif (at < ext_lo) ext_lo = at;\n'
                '\t\t\tif (p_end > ext_hi) ext_hi = p_end;\n'
                '\t\t}\n'
                '\t}\n'
                '\tuint32_t slot_bytes = (dpu_scale_enabled() && bytes < FLIP_DPU_SCALE_SLOT_BYTES) ? FLIP_DPU_SCALE_SLOT_BYTES : bytes;\n'
                '\tif (ext_lo != ~0ULL && fb + slot_bytes > ext_lo) {\n'
                '\t\tslot_bytes = bytes;\n'
                '\t}\n'
                '\tuint64_t b_min = fb + slot_bytes;\n'
                '\tif (ext_hi > b_min && ext_hi < FLIP_SPLASH_PHYS + FLIP_SPLASH_SIZE) {\n'
                '\t\tb_min = ext_hi;\n'
                '\t}\n'
                '\tb = (b_min + 0xfffffULL) & ~0xfffffULL;\n'
                '\tif (gFlip < 2 || fb < FLIP_SPLASH_PHYS || b + slot_bytes > FLIP_SPLASH_PHYS + FLIP_SPLASH_SIZE) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\t/* Only take pipes belonging to primary flip.ctl (never steal cover display vig2/vig3). */\n'
                '\tfor (unsigned p = 0; p < FLIP_PIPES; p++) {\n'
                '\t\tuint32_t fbit = (p < 4u) ? (1u << (16u + p)) : (1u << (p - 4u));\n'
                '\t\tif (ctl_fetch != 0 && (ctl_fetch & fbit) == 0) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tuint32_t at = flip_rd(FLIP_MDP + flipPipe[p].base + FLIP_SSPP_SRC0_ADDR);\n'
                '\t\tif (flip_rd(FLIP_MDP + flipPipe[p].base + FLIP_SSPP_SRC_SIZE) != 0 && at != 0 &&\n'
                '\t\t    ((at >= fb && at < fb + slot_bytes) || (at >= b && at < b + slot_bytes))) {\n'
                '\t\t\tflip.pipes |= 1u << p;\n'
                '\t\t\tflip.flush |= flipPipe[p].flush;\n'
                '\t\t\tflip.offset[p] = (uint32_t) (at - (at >= b ? b : fb));\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (flip.pipes == 0) {\n'
                '\t\tIOLog("MiniIOMobileFramebuffer: flip: no pipe reads the boot framebuffer: the processor draws on the panel\'s memory\\n");\n'
                '\t\treturn;\n'
                '\t}',
            ),
        ],
        "bixi-dual-screen-dpu-isolation",
    )

    # 15. Dual-screen island overlay: prefer free DMA1/2 pipes (leaving cover-display VIG2/3 untouched)
    #     and check FETCH_ACTIVE / PIPE_ACTIVE across all 6 CTLs in fbd_pipes_free().
    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/MiniFramebufferDirect.inc"),
        [
            (
                '\tif (first + 1 >= FLIP_PIPES || ((flip_rd(FLIP_CTL(flip.ctl) + FLIP_CTL_FETCH_ACTIVE) |\n'
                '\t    flip_rd(FLIP_CTL(flip.ctl) + FBD_CTL_PIPE_ACTIVE)) & mask) != 0) {\n'
                '\t\treturn false;\n'
                '\t}',
                '\tif (first + 1 >= FLIP_PIPES) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tfor (unsigned c = 0; c < 6u; c++) {\n'
                '\t\tif (((flip_rd(FLIP_CTL(c) + FLIP_CTL_FETCH_ACTIVE) |\n'
                '\t\t    flip_rd(FLIP_CTL(c) + FBD_CTL_PIPE_ACTIVE)) & mask) != 0) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t}',
            ),
            (
                '\t/* DMA1/2 take the unscaled island, leaving VIG2/3 and their scalers for detached video. */\n'
                '\tbool dma = gFbPlanes == 1 && (fbd.under.surface || fbd_planes_available()) &&\n'
                '\t    fbd_pipes_free(5, FBD_CTL_DMA_FETCH_BIT(1) | FBD_CTL_DMA_FETCH_BIT(2));',
                '\t/* Prefer free DMA1/2 for the unscaled island so dual-screen cover display (VIG2/3) stays untouched. */\n'
                '\tbool dma = fbd_pipes_free(5, FBD_CTL_DMA_FETCH_BIT(1) | FBD_CTL_DMA_FETCH_BIT(2));',
            ),
        ],
        "bixi-island-prefer-dma12-pipes",
    )

    # 16. Xiaomi MIX Flip 2 (bixi) triple Cirrus Logic CS35L43 smart amplifier overlay:
    #     Replaces K90 dual TFA9865 driver with verified bixi B/TF/TB CS35L43 driver on hub_i2c0
    #     (0x40 RST=GPIO83, 0x41 RST=GPIO107, 0x42 RST=GPIO118, ldob15 1.8V, I2S 48kHz 32-bit stereo).
    shutil.copy2(
        os.path.join(ROOT, "tools/bixi_cs35l43_amp.c"),
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_audio_amp.c"),
    )
    print("  [INSTALLED] bixi-cs35l43-amp -> xnu/files/bsd/dev/annibale/annibale_audio_amp.c")

    # 17. Xiaomi MIX Flip 2 (bixi) WCN7860 (peach_v2, PCI 17cb:110e) power rails & AOP PDC config:
    #     Verified directly against live bixi DT (qcom,cnss-peach@b0000000) and mainline sm8750-xiaomi-bixi.dts:
    #     - Drops K90-only smpd1; aligns 2 PHY + 7 WLAN rails (ldof1/ldog3/ldof3/ldof2/ldok6/smpf5/smpd4/smpg3/smpi7)
    #     - Replaces K90 21-entry PDC table (which touched s1d) with bixi's 4-entry s5f qcom,pdc_init_table.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/mhi/mhi_pcie_power.c"),
        [
            (
                'static const struct supply {\n'
                '\tconst char *name, *what;\n'
                '\tuint32_t mv, min_uv, max_uv;\n'
                '\tbool ldo;\n'
                '} supplies[] = {\n'
                '\t{ "ldof1", "PHY vdda-phy (L1F)", 880, 880000, 920000, true },\n'
                '\t{ "ldog3", "PHY vdda-pll (L3G)", 1200, 1200000, 1256000, true },\n'
                '\t{ "ldof3", "card vdd-wlan-io (L3F)", 1800, 1800000, 1800000, true },\n'
                '\t{ "ldof2", "card vdd-wlan-io12 (L2F)", 1200, 1200000, 1200000, true },\n'
                '\t{ "ldok6", "card vdd-wlan-ant-share (L6K)", 1800, 1800000, 1800000, true },\n'
                '\t{ "smpf5", "card vdd-wlan (S5F)", 954, 932000, 1000000, false },\n'
                '\t{ "smpd4", "card vdd-wlan-aon (S4D)", 976, 976000, 1036000, false },\n'
                '\t{ "smpd1", "card vdd-wlan-dig (S1D)", 976, 916000, 1100000, false },\n'
                '\t{ "smpg3", "card vdd-wlan-rfa1 (S3G)", 1866, 1864000, 2000000, false },\n'
                '\t{ "smpi7", "card vdd-wlan-rfa2 (S7I)", 1316, 1316000, 1340000, false },\n'
                '};',
                '/* Xiaomi MIX Flip 2 (bixi) WCN7860 live DT supplies (no smpd1; smpg3 kept HPM via pcie_smps_hpm=1) */\n'
                'static const struct supply {\n'
                '\tconst char *name, *what;\n'
                '\tuint32_t mv, min_uv, max_uv;\n'
                '\tbool ldo;\n'
                '} supplies[] = {\n'
                '\t{ "ldof1", "PHY vdda-phy (L1F)", 880, 880000, 920000, true },\n'
                '\t{ "ldog3", "PHY vdda-pll (L3G)", 1200, 1200000, 1256000, true },\n'
                '\t{ "ldof3", "card vdd-wlan-io (L3F)", 1800, 1800000, 1800000, true },\n'
                '\t{ "ldof2", "card vdd-wlan-io12 (L2F)", 1200, 1200000, 1200000, true },\n'
                '\t{ "ldok6", "card vdd-wlan-ant-share (L6K)", 1800, 1800000, 1860000, true },\n'
                '\t{ "smpf5", "card vdd-wlan-dig (S5F)", 876, 876000, 1000000, false },\n'
                '\t{ "smpd4", "card vdd-wlan-aon (S4D)", 876, 876000, 1036000, false },\n'
                '\t{ "smpg3", "card vdd-wlan-rfa1 (S3G)", 1866, 1860000, 2000000, false },\n'
                '\t{ "smpi7", "card vdd-wlan-rfa2 (S7I)", 1316, 1312000, 1340000, false },\n'
                '};',
            ),
            (
                'static const char *const pdc_messages[] = {\n'
                '\t"{class: wlan_pdc, ss: rf, res: s3g.v, upval: 1856}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s3g.v, dwnval: 1844}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s7i.v, upval: 1316}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s7i.v, dwnval: 972}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s1d.m, enable: 1}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s1d.v, enable: 1}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s1d.v, upval: 916}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s1d.v, dwnval: 880}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s4d.v, upval: 976}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s4d.v, dwnval: 536}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s5f.m, enable: 1}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s5f.v, enable: 1}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s5f.v, upval: 932}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s5f.v, dwnval: 444}",\n'
                '\t/* the OL CPR voltages */\n'
                '\t"{class: wlan_pdc, ss: rf, res: s1d.v, upval: 914}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s5f.v, upval: 954}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s5f.v, dwnval: 414}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s4d.v, upval: 974}",\n'
                '\t"{class: wlan_pdc, ss: bb, res: s4d.v, dwnval: 586}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s7i.v, upval: 1314}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s3g.v, upval: 1866}",\n'
                '};',
                '/* Xiaomi MIX Flip 2 (bixi) live DT qcom,pdc_init_table (qcom,cnss-peach@b0000000) */\n'
                'static const char *const pdc_messages[] = {\n'
                '\t"{class: wlan_pdc, ss: rf, res: s5f.m, enable: 1}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s5f.v, enable: 1}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s5f.v, upval: 876}",\n'
                '\t"{class: wlan_pdc, ss: rf, res: s5f.v, dwnval: 876}",\n'
                '};',
            ),
            (
                '#define PIN_WLAN_EN             16\n'
                '#define PIN_PERST               102\n'
                '#define PIN_CLKREQ              103\n'
                '#define PIN_WAKE                104\n'
                '#define CTL_OUT_LOW_2MA         0x201               /* pull-down, gpio, 2 mA, output enable */\n'
                '#define CTL_OUT_LOW_8MA         0x2c1               /* pull-down, gpio, 8 mA, output enable */\n'
                '#define CTL_CLKREQ_FUNCTION     0x007               /* pull-up, function 1 (pcie0_clk_req_n) */\n'
                '#define CTL_IN_PULL_UP          0x003',
                '#define PIN_WLAN_EN             16\n'
                '#define PIN_WCN_SW_CTRL         18\n'
                '#define PIN_WCN_SW              19\n'
                '#define PIN_PERST               102\n'
                '#define PIN_CLKREQ              103\n'
                '#define PIN_WAKE                104\n'
                '#define PIN_WLAN_HOST_SOL       202\n'
                '#define CTL_OUT_LOW_2MA         0x201               /* pull-down, gpio, 2 mA, output enable */\n'
                '#define CTL_OUT_LOW_8MA         0x2c1               /* pull-down, gpio, 8 mA, output enable */\n'
                '#define CTL_CLKREQ_FUNCTION     0x007               /* pull-up, function 1 (pcie0_clk_req_n) */\n'
                '#define CTL_WCN_SW_FUNC         0x004               /* no-pull, function 1 (wcn_sw_ctrl / wcn_sw) */\n'
                '#define CTL_HOST_SOL_PD_4MA     0x041               /* pull-down, gpio, 4 mA (wlan_host_sol) */\n'
                '#define CTL_IN_PULL_UP          0x003',
            ),
            (
                '\twr(PIN_IO(PIN_WLAN_EN), PIN_IO_OUT_HIGH);\n'
                '\tdelay_for_interval(50, NSEC_PER_MSEC);',
                '\t/* bixi stock CNSS pinctrl: GPIO18=wcn_sw_ctrl(func1), GPIO19=wcn_sw(func1), GPIO202=pd 4mA */\n'
                '\twr(PIN_CTL(PIN_WCN_SW_CTRL), CTL_WCN_SW_FUNC);\n'
                '\twr(PIN_CTL(PIN_WCN_SW), CTL_WCN_SW_FUNC);\n'
                '\twr(PIN_CTL(PIN_WLAN_HOST_SOL), CTL_HOST_SOL_PD_4MA);\n'
                '\twr(PIN_IO(PIN_WLAN_EN), PIN_IO_OUT_HIGH);\n'
                '\tdelay_for_interval(50, NSEC_PER_MSEC);',
            ),
        ],
        "bixi-wcn7860-power-and-pdc",
    )

    # 18. WCN7860 (17cb:110e) PCI ID, QCC2072/WCN7860 window & hot-reset registers, aux_ucode/board firmware mapping,
    #     and early en0 / AnnibaleWLAN attach before wifid starts (prevents race causing "Wi-Fi Unavailable").
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/mhi/mhi_pcie.c"),
        [
            (
                '#define WCN7850_DEVICE            0x1107',
                '#define WCN7850_DEVICE            0x110e            /* bixi WCN7860 (peach_v2) */',
            ),
            (
                'const uint8_t *\n'
                'mhi_pcie_radio_file(const char *name, uint64_t *size)\n'
                '{\n'
                '\tstatic char board[32] = "bdwlan.elf";\n'
                '\tconst char *last = strrchr(name, \'/\'), *file = NULL;\n'
                '\tuint32_t firmware = 0;\n'
                '\tint disk = 0;\n'
                '\n'
                '\tlast = last == NULL ? name : last + 1;\n'
                '\tif (strcmp(last, "board.bin") == 0) {\n'
                '\t\t(void)PE_parse_boot_argn("pcie_bdf", board, sizeof(board));\n'
                '\t\tfile = board;\n'
                '\t} else if (strcmp(last, "regdb.bin") == 0) {\n'
                '\t\tfile = "regdb.bin";\n'
                '\t} else if (strcmp(last, "m3.bin") == 0) {\n'
                '\t\t(void)PE_parse_boot_argn("pcie_fw", &firmware, sizeof(firmware));\n'
                '\t\tfile = firmware == 3 ? "lfw-m3.bin" : "phy_ucode20.elf";\n'
                '\t}\n'
                '\tprintf("pcie: the driver asks for %s: %s\\n", last, file == NULL ? "not there" : file);\n'
                '\treturn file == NULL ? NULL : annibale_image_file("fw", file, size, &disk);\n'
                '}',
                'const uint8_t *\n'
                'mhi_pcie_radio_file(const char *name, uint64_t *size)\n'
                '{\n'
                '\tstatic char board[32] = "bd_o8.elf";\n'
                '\tconst char *last = strrchr(name, \'/\'), *file = NULL;\n'
                '\tuint32_t firmware = 0;\n'
                '\tint disk = 0;\n'
                '\n'
                '\tlast = last == NULL ? name : last + 1;\n'
                '\tif (strcmp(last, "board.bin") == 0) {\n'
                '\t\t(void)PE_parse_boot_argn("pcie_bdf", board, sizeof(board));\n'
                '\t\tfile = board;\n'
                '\t\tconst uint8_t *data = annibale_image_file("fw", file, size, &disk);\n'
                '\t\tif (data != NULL || strcmp(file, "bdwlan.elf") == 0) {\n'
                '\t\t\tprintf("pcie: the driver asks for %s: %s\\n", last, file);\n'
                '\t\t\treturn data;\n'
                '\t\t}\n'
                '\t\tfile = "bdwlan.elf";\n'
                '\t} else if (strcmp(last, "regdb.bin") == 0) {\n'
                '\t\tfile = "regdb.bin";\n'
                '\t} else if (strcmp(last, "m3.bin") == 0) {\n'
                '\t\t(void)PE_parse_boot_argn("pcie_fw", &firmware, sizeof(firmware));\n'
                '\t\tfile = firmware == 3 ? "lfw-m3.bin" : "phy_ucode20.elf";\n'
                '\t} else if (strcmp(last, "aux_ucode.bin") == 0) {\n'
                '\t\tfile = "aux_ucode20.elf";\n'
                '\t} else if (strcmp(last, "qdss.cfg") == 0) {\n'
                '\t\tfile = "qdss_trace_config_v2.cfg";\n'
                '\t}\n'
                '\tprintf("pcie: the driver asks for %s: %s\\n", last, file == NULL ? "not there" : file);\n'
                '\treturn file == NULL ? NULL : annibale_image_file("fw", file, size, &disk);\n'
                '}',
            ),
            (
                '\tif (steps > 10) {\n'
                '\t\tsteps = 10;\n'
                '\t}\n'
                '\tif (kernel_thread_start(pcie_thread, (void *)(uintptr_t)steps, &thread) == KERN_SUCCESS) {',
                '\tif (steps > 10) {\n'
                '\t\tsteps = 10;\n'
                '\t}\n'
                '\tif (steps >= 10) {\n'
                '\t\t/* Pre-attach en0 & AnnibaleWLAN synchronously before launchd starts wifid. */\n'
                '\t\tannibale_lx_net_early();\n'
                '\t}\n'
                '\tif (kernel_thread_start(pcie_thread, (void *)(uintptr_t)steps, &thread) == KERN_SUCCESS) {',
            ),
        ],
        "bixi-wcn7860-mhi-pcie",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/mhi/mhi_pcie_fw.c"),
        [
            (
                '#define WINDOW_REG                0x310c',
                '#define WINDOW_REG                0x3278            /* WCN7860 / QCC2072 */',
            ),
            (
                '#define GCC_PCIE_HOT_RST          0x1e40304',
                '#define GCC_PCIE_HOT_RST          0x1e65304         /* WCN7860 / QCC2072 */',
            ),
            (
                '/* for the driver (annibale_lx.c): its memory for the card, in pages; the card sees it at its physical address */\n'
                'void *\n'
                'mhi_pcie_radio_memory(uint64_t bytes, uint64_t *pa)\n'
                '{\n'
                '\treturn dma_alloc_aligned(bytes, 4096, pa);\n'
                '}',
                '/* for the driver (annibale_lx.c): prefer 16 MiB alignment for large pools so LX_ALIGN_NATURAL wastes 0 bytes */\n'
                'void *\n'
                'mhi_pcie_radio_memory(uint64_t bytes, uint64_t *pa)\n'
                '{\n'
                '\tif (bytes >= (16ULL << 20)) {\n'
                '\t\tvoid *aligned = dma_alloc_aligned(bytes, 16ULL << 20, pa);\n'
                '\t\tif (aligned != NULL) {\n'
                '\t\t\treturn aligned;\n'
                '\t\t}\n'
                '\t}\n'
                '\treturn dma_alloc_aligned(bytes, 4096, pa);\n'
                '}',
            ),
            (
                'uint64_t\n'
                'mhi_pcie_get_sink_pa(void)\n'
                '{\n'
                '\tif (mhi_pcie_sink_pa == 0) {\n'
                '\t\t(void)dma_alloc(4096, &mhi_pcie_sink_pa);\n'
                '\t}\n'
                '\treturn mhi_pcie_sink_pa;\n'
                '}',
                '/* Carve the 4 KiB MSI sink from the TAIL of lowdma so dma.pa keeps its 16 MiB alignment for POOL_RINGS. */\n'
                'uint64_t\n'
                'mhi_pcie_get_sink_pa(void)\n'
                '{\n'
                '\tif (mhi_pcie_sink_pa == 0 && dma_open() && dma.size - dma.used >= 4096) {\n'
                '\t\tdma.size -= 4096;\n'
                '\t\tmhi_pcie_sink_pa = dma.pa + dma.size;\n'
                '\t\tbzero((void *)(dma.va + dma.size), 4096);\n'
                '\t}\n'
                '\treturn mhi_pcie_sink_pa;\n'
                '}',
            ),
            (
                '\tcard_wr(0x360, 0);                              /* BHIe TX and RX vector doorbells and status */\n'
                '\tcard_wr(0x368, 0);\n'
                '\tcard_wr(0x394, 0);\n'
                '\tcard_wr(0x39c, 0);',
                '\t/* Read actual BHIEOFF (WCN7860=0x224, WCN7850=0x324) so we clear real BHIe regs, not CHDBOFF (0x300). */\n'
                '\tuint32_t bhie = rd(bar + MHI_BHIEOFF);\n'
                '\tif (bhie < 0x100u || bhie > BAR_MAP - 0x80u || (bhie & 3u) != 0) {\n'
                '\t\tbhie = 0x324u;\n'
                '\t}\n'
                '\tcard_wr(bhie + MHI_BHIE_TXVECDB, 0);            /* BHIe TX and RX vector doorbells and status */\n'
                '\tcard_wr(bhie + MHI_BHIE_TXVECSTATUS, 0);\n'
                '\tcard_wr(bhie + 0x70u, 0);\n'
                '\tcard_wr(bhie + 0x78u, 0);',
            ),
            (
                '/* the card\'s DMA memory and image, laid out; false (said why) when something is missing */\n'
                'static bool\n'
                'stage_image(uint64_t *seg_pa, uint32_t *size, uint32_t *segments)\n'
                '{\n'
                '\tstatic const char *const names[] = { NULL, "amss.bin", "amss20.bin", "lfw-amss.bin" };\n'
                '\tuint64_t soc_version, disk_size = 0;\n'
                '\tuint32_t which = 0;\n'
                '\tconst uint8_t *image;\n'
                '\tint disk = 0;\n'
                '\n'
                '\tif (!dma_open()) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tsoc_version = card_rd(TCSR_SOC_HW_VERSION);\n'
                '\t(void)PE_parse_boot_argn("pcie_fw", &which, sizeof(which));\n'
                '\tif (which == 0 || which >= sizeof(names) / sizeof(names[0])) {\n'
                '\t\twhich = ((soc_version >> 8) & 0xf) == 2 ? 2 : 1;\n'
                '\t}\n'
                '\timage = annibale_image_file("fw", names[which], &disk_size, &disk);\n'
                '\tprintf("pcie: step 7: SoC version %#llx (major %llu minor %llu): %s, %llu bytes from md%d\\n", soc_version,\n'
                '\t    (soc_version >> 8) & 0xf, (soc_version >> 4) & 0xf, names[which], disk_size, disk);\n'
                '\tif (image == NULL || disk_size == 0 || disk_size > MAX_SEGMENTS * SEGMENT) {\n'
                '\t\tprintf("pcie: step 7: no image in fw/ of the RAM disk (package.py WIFI_FW=1)\\n");\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t*size = (uint32_t)disk_size;\n'
                '\t*segments = (*size + SEGMENT - 1) / SEGMENT;\n'
                '\tfor (uint32_t i = 0; i < *segments; i++) {\n'
                '\t\tuint8_t *seg = dma_alloc(SEGMENT, &seg_pa[i]);\n'
                '\n'
                '\t\tif (seg == NULL) {\n'
                '\t\t\tprintf("pcie: step 7: no DMA memory for segment %u\\n", i);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tmemcpy(seg, image + i * SEGMENT, MIN(SEGMENT, *size - i * SEGMENT));\n'
                '\t}\n'
                '\treturn true;\n'
                '}',
                '/* the card\'s DMA memory and image, laid out; false (said why) when something is missing */\n'
                'static bool\n'
                'stage_image(uint64_t *seg_pa, uint32_t *size, uint32_t *segments, bool *dual_elf)\n'
                '{\n'
                '\tstatic const char *const names[] = { NULL, "amss.bin", "amss20.bin", "lfw-amss.bin" };\n'
                '\tuint64_t soc_version, disk_size = 0;\n'
                '\tuint32_t which = 0;\n'
                '\tconst uint8_t *image;\n'
                '\tint disk = 0;\n'
                '\n'
                '\t*dual_elf = false;\n'
                '\tif (!dma_open()) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tsoc_version = card_rd(TCSR_SOC_HW_VERSION);\n'
                '\t(void)PE_parse_boot_argn("pcie_fw", &which, sizeof(which));\n'
                '\tif (which == 0 || which >= sizeof(names) / sizeof(names[0])) {\n'
                '\t\twhich = ((soc_version >> 8) & 0xf) == 2 ? 2 : 1;\n'
                '\t}\n'
                '\timage = annibale_image_file("fw", names[which], &disk_size, &disk);\n'
                '\tprintf("pcie: step 7: SoC version %#llx (major %llu minor %llu): %s, %llu bytes from md%d\\n", soc_version,\n'
                '\t    (soc_version >> 8) & 0xf, (soc_version >> 4) & 0xf, names[which], disk_size, disk);\n'
                '\tif (image == NULL || disk_size == 0 || disk_size > MAX_SEGMENTS * SEGMENT) {\n'
                '\t\tprintf("pcie: step 7: no image in fw/ of the RAM disk (package.py WIFI_FW=1)\\n");\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t/* WCN7860 amss20.bin packs two separate ELFs: 512 KiB SBL at 0 and WLAN AMSS at +SEGMENT (Linux mhi boot.c). */\n'
                '\tif (disk_size > SEGMENT + 4u && image[SEGMENT] == 0x7fu && image[SEGMENT + 1] == \'E\' &&\n'
                '\t    image[SEGMENT + 2] == \'L\' && image[SEGMENT + 3] == \'F\') {\n'
                '\t\t*dual_elf = true;\n'
                '\t\tprintf("pcie: step 7: dual-ELF image detected: SBL %u B + BHIe AMSS %llu B\\n",\n'
                '\t\t    SEGMENT, disk_size - SEGMENT);\n'
                '\t}\n'
                '\t*size = (uint32_t)disk_size;\n'
                '\t*segments = (*size + SEGMENT - 1) / SEGMENT;\n'
                '\tfor (uint32_t i = 0; i < *segments; i++) {\n'
                '\t\tuint8_t *seg = dma_alloc(SEGMENT, &seg_pa[i]);\n'
                '\n'
                '\t\tif (seg == NULL) {\n'
                '\t\t\tprintf("pcie: step 7: no DMA memory for segment %u\\n", i);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tmemcpy(seg, image + i * SEGMENT, MIN(SEGMENT, *size - i * SEGMENT));\n'
                '\t}\n'
                '\treturn true;\n'
                '}',
            ),
            (
                '\tuint32_t size = 0, segments = 0, entries, phase, last;\n'
                '\tunsigned acks = 0;\n'
                '\tMhiBhieEntry *table;\n'
                '\tMhiBoot boot;\n'
                '\tMhiIo io = { mhi_read, mhi_write, NULL, BAR_MAP };\n'
                '\n'
                '\t/* The MSI sink and ath12k pool precede the per-boot MHI allocations. */\n'
                '\tfirmware_dma_start = dma.used;\n'
                '\tconf = card->conf;\n'
                '\troot_port = card->dm_core;\n'
                '\tbar = bar != 0 ? bar : card->bar0 != 0 ? ml_io_map(card->bar0, BAR_MAP) : 0;\n'
                '\twindow = UINT32_MAX;                            /* (the driver moves it too, pcie=10) */\n'
                '\tif (bar == 0) {\n'
                '\t\tprintf("pcie: step 7: no BAR0 to map\\n");\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (!stage_image(seg_pa, &size, &segments)) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\ttable = dma_alloc(4096, &table_pa);\n'
                '\tctx_va = dma_alloc(32 << 10, &ctx_pa);\n'
                '\tif (table == NULL || ctx_va == NULL || (mhi_pcie_sink_pa == 0 && dma_alloc(4096, &mhi_pcie_sink_pa) == NULL)) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tsink_pa = mhi_pcie_sink_pa;\n'
                '\tentries = mhi_bhie_table(table, 4096 / sizeof(MhiBhieEntry), seg_pa, size, SEGMENT);\n'
                '\t__builtin_arm_dsb(0xf);\n'
                '\tprintf("pcie: step 7: image %u bytes in %u segments from %#llx, table %#llx (%u entries), contexts %#llx\\n",\n'
                '\t    size, segments, seg_pa[0], table_pa, entries, ctx_pa);',
                '\tuint32_t size = 0, segments = 0, entries, phase, last;\n'
                '\tbool dual_elf = false;\n'
                '\tunsigned acks = 0;\n'
                '\tMhiBhieEntry *table;\n'
                '\tMhiBoot boot;\n'
                '\tMhiIo io = { mhi_read, mhi_write, NULL, BAR_MAP };\n'
                '\n'
                '\t/* The MSI sink and ath12k pool precede the per-boot MHI allocations. */\n'
                '\tfirmware_dma_start = dma.used;\n'
                '\trddm.va = NULL;\n'
                '\tconf = card->conf;\n'
                '\troot_port = card->dm_core;\n'
                '\tbar = bar != 0 ? bar : card->bar0 != 0 ? ml_io_map(card->bar0, BAR_MAP) : 0;\n'
                '\twindow = UINT32_MAX;                            /* (the driver moves it too, pcie=10) */\n'
                '\tif (bar == 0) {\n'
                '\t\tprintf("pcie: step 7: no BAR0 to map\\n");\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (!stage_image(seg_pa, &size, &segments, &dual_elf)) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\ttable = dma_alloc(4096, &table_pa);\n'
                '\tctx_va = dma_alloc(32 << 10, &ctx_pa);\n'
                '\tif (table == NULL || ctx_va == NULL || mhi_pcie_get_sink_pa() == 0) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tsink_pa = mhi_pcie_sink_pa;\n'
                '\tconst uint64_t *bhie_segs = dual_elf ? (seg_pa + 1) : seg_pa;\n'
                '\tuint32_t bhie_size = dual_elf ? (size - SEGMENT) : size;\n'
                '\tentries = mhi_bhie_table(table, 4096 / sizeof(MhiBhieEntry), bhie_segs, bhie_size, SEGMENT);\n'
                '\tif (entries == 0) {\n'
                '\t\tprintf("pcie: step 7: failed to build BHIe table (bhie_size=%u)\\n", bhie_size);\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t__builtin_arm_dsb(0xf);\n'
                '\tprintf("pcie: step 7: image %u bytes in %u segments (sbl=%#llx, bhie=%#llx %u B %u entries%s), table %#llx, contexts %#llx\\n",\n'
                '\t    size, segments, seg_pa[0], bhie_segs[0], bhie_size, entries, dual_elf ? " dual-ELF" : "", table_pa, ctx_pa);',
            ),
            (
                '#define CMD_ELEMENTS            8u',
                '#define CMD_ELEMENTS            128u              /* Linux MHI CMD_EL_PER_RING */',
            ),
            (
                '#define W32(at, v) do { v32 = (v); memcpy(ctx_va + (at), &v32, 4); } while (0)\n'
                '#define W64(at, v) do { v64 = (v); memcpy(ctx_va + (at), &v64, 8); } while (0)\n'
                '\tfor (uint32_t i = 0; i < EVENT_RINGS; i++) {\n'
                '\t\tuint32_t at = ev_off + i * CTX;\n'
                '\n'
                '\t\tev_base[i] = ev_pa[i] = pa + cur;\n'
                '\t\tW32(at, i == 0 ? 0 : 1u << 16);             /* interrupt moderation */\n'
                '\t\tW32(at + 4, 1);                             /* a valid event ring */\n'
                '\t\tW32(at + 8, i + 1);                         /* its MSI vector */\n'
                '\t\tW64(at + 12, ev_base[i]);\n'
                '\t\tW64(at + 20, ev_len[i]);\n'
                '\t\tW64(at + 28, ev_base[i]);\n'
                '\t\tW64(at + 36, ev_base[i] + ev_len[i] - ELEMENT);\n'
                '\t\tcur += ev_len[i];\n'
                '\t}\n'
                '\tcmd_base = cmd_pa = pa + cur;',
                '#define W32(at, v) do { v32 = (v); memcpy(ctx_va + (at), &v32, 4); } while (0)\n'
                '#define W64(at, v) do { v64 = (v); memcpy(ctx_va + (at), &v64, 8); } while (0)\n'
                '\t/* Linux mhi_init_dev_ctxt(): pre-populate IPCR channel contexts (DISABLED | MHI_DB_BRST_DISABLE). */\n'
                '\tW32(IPCR_UL * CTX + 0, 2u << 8);\n'
                '\tW32(IPCR_UL * CTX + 4, 1u);\n'
                '\tW32(IPCR_UL * CTX + 8, 1u);\n'
                '\tW32(IPCR_DL * CTX + 0, 2u << 8);\n'
                '\tW32(IPCR_DL * CTX + 4, 2u);\n'
                '\tW32(IPCR_DL * CTX + 8, 1u);\n'
                '\t/* Linux mhi_alloc_aligned_ring(): every MHI ring base must be aligned to its own ring length. */\n'
                '\tfor (uint32_t i = 0; i < EVENT_RINGS; i++) {\n'
                '\t\tuint32_t at = ev_off + i * CTX;\n'
                '\n'
                '\t\tcur = (cur + ev_len[i] - 1u) & ~(ev_len[i] - 1u);\n'
                '\t\tev_base[i] = ev_pa[i] = pa + cur;\n'
                '\t\tW32(at, i == 0 ? 0 : 1u << 16);             /* interrupt moderation */\n'
                '\t\tW32(at + 4, 1);                             /* a valid event ring */\n'
                '\t\tW32(at + 8, i + 1);                         /* its MSI vector */\n'
                '\t\tW64(at + 12, ev_base[i]);\n'
                '\t\tW64(at + 20, ev_len[i]);\n'
                '\t\tW64(at + 28, ev_base[i]);\n'
                '\t\tW64(at + 36, ev_base[i] + ev_len[i] - ELEMENT);\n'
                '\t\tcur += ev_len[i];\n'
                '\t}\n'
                '\tcur = (cur + CMD_ELEMENTS * ELEMENT - 1u) & ~(CMD_ELEMENTS * ELEMENT - 1u);\n'
                '\tcmd_base = cmd_pa = pa + cur;',
            ),
            (
                '\trddm.entries = mhi_bhie_table(table, 4096 / sizeof(MhiBhieEntry), seg_pa, RDDM_SIZE, SEGMENT);\n'
                '\trddm.bhie = bhie;\n'
                '\t__builtin_arm_dsb(0xf);\n'
                '\trddm_arm(0x2dd3);',
                '\trddm.entries = mhi_bhie_table(table, 4096 / sizeof(MhiBhieEntry), seg_pa, RDDM_SIZE, SEGMENT);\n'
                '\trddm.bhie = bhie;\n'
                '\t/* Clear undefined POR BHIe RX registers before arming RDDM vector (Linux mhi init.c). */\n'
                '\tfor (uint32_t off = BHIE_RXVECADDR_LOW; off <= BHIE_RXVECSTATUS; off += 4u) {\n'
                '\t\twr(bar + bhie + off, 0);\n'
                '\t}\n'
                '\t__builtin_arm_dsb(0xf);\n'
                '\trddm_arm(0x2dd3);',
            ),
            (
                '\tfor (uint32_t at = 0; at < 64 && at < used; at += 16) {\n'
                '\t\tconst uint8_t *b = rddm.va + at;\n'
                '\n'
                '\t\tprintf("pcie: rddm: %04x: %02x%02x%02x%02x %02x%02x%02x%02x %02x%02x%02x%02x %02x%02x%02x%02x\\n", at, b[0], b[1], b[2],\n'
                '\t\t    b[3], b[4], b[5], b[6], b[7], b[8], b[9], b[10], b[11], b[12], b[13], b[14], b[15]);\n'
                '\t}',
                '\tfor (uint32_t at = 0; at < 64 && at + 16 <= used; at += 16) {\n'
                '\t\tconst uint8_t *b = rddm.va + at;\n'
                '\n'
                '\t\tprintf("pcie: rddm: %04x: %02x%02x%02x%02x %02x%02x%02x%02x %02x%02x%02x%02x %02x%02x%02x%02x\\n", at, b[0], b[1], b[2],\n'
                '\t\t    b[3], b[4], b[5], b[6], b[7], b[8], b[9], b[10], b[11], b[12], b[13], b[14], b[15]);\n'
                '\t}\n'
                '\t/* Parse Qualcomm RDDM table (version=1, 8 B hdr + N*64 B entries) and print Q6-SFR.bin plaintext. */\n'
                '\tif (used >= 72u) {\n'
                '\t\tuint32_t rver = 0, rhdr = 0;\n'
                '\t\tmemcpy(&rver, rddm.va, 4);\n'
                '\t\tmemcpy(&rhdr, rddm.va + 4, 4);\n'
                '\t\tif (rver == 1u && rhdr >= 72u && rhdr <= used && rhdr <= 4096u) {\n'
                '\t\t\tuint32_t nent = (rhdr - 8u) / 64u;\n'
                '\t\t\tuint32_t data_off = rhdr;\n'
                '\t\t\tprintf("pcie: rddm: table version=%u header=%#x entries=%u\\n", rver, rhdr, nent);\n'
                '\t\t\tfor (uint32_t idx = 0; idx < nent && idx < 32u; idx++) {\n'
                '\t\t\t\tconst uint8_t *e = rddm.va + 8u + idx * 64u;\n'
                '\t\t\t\tuint64_t ebase = 0, esize = 0;\n'
                '\t\t\t\tchar desc[21], fname[21];\n'
                '\t\t\t\tmemcpy(&ebase, e, 8);\n'
                '\t\t\t\tmemcpy(&esize, e + 16, 8);\n'
                '\t\t\t\tmemcpy(desc, e + 24, 20); desc[20] = \'\\0\';\n'
                '\t\t\t\tmemcpy(fname, e + 44, 20); fname[20] = \'\\0\';\n'
                '\t\t\t\tprintf("pcie: rddm: entry[%u]: %s (%s) base=%#llx off=%#x size=%#llx\\n",\n'
                '\t\t\t\t    idx, fname, desc, (unsigned long long)ebase, data_off, (unsigned long long)esize);\n'
                '\t\t\t\tif (data_off < used && esize > 0 && esize <= 1024u) {\n'
                '\t\t\t\t\tuint32_t avail = (uint32_t)MIN((uint64_t)(used - data_off), MIN(esize, 256ull));\n'
                '\t\t\t\t\tchar text[257];\n'
                '\t\t\t\t\tuint32_t tlen = 0;\n'
                '\t\t\t\t\tfor (uint32_t k = 0; k < avail; k++) {\n'
                '\t\t\t\t\t\tuint8_t ch = rddm.va[data_off + k];\n'
                '\t\t\t\t\t\tif (ch >= 0x20u && ch <= 0x7eu) {\n'
                '\t\t\t\t\t\t\ttext[tlen++] = (char)ch;\n'
                '\t\t\t\t\t\t} else if (tlen > 0 && text[tlen - 1] != \' \') {\n'
                '\t\t\t\t\t\t\ttext[tlen++] = \' \';\n'
                '\t\t\t\t\t\t}\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\twhile (tlen > 0 && text[tlen - 1] == \' \') {\n'
                '\t\t\t\t\t\ttlen--;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\ttext[tlen] = \'\\0\';\n'
                '\t\t\t\t\tprintf("pcie: rddm: %s text: \\"%s\\"\\n", fname[0] ? fname : desc, text);\n'
                '\t\t\t\t\tfor (uint32_t h = 0; h < avail && h < 128u; h += 16u) {\n'
                '\t\t\t\t\t\tconst uint8_t *p = rddm.va + data_off + h;\n'
                '\t\t\t\t\t\tuint32_t rem = MIN(16u, avail - h);\n'
                '\t\t\t\t\t\tuint8_t row[16] = { 0 };\n'
                '\t\t\t\t\t\tmemcpy(row, p, rem);\n'
                '\t\t\t\t\t\tprintf("pcie: rddm: %s +%03x: %02x%02x%02x%02x %02x%02x%02x%02x %02x%02x%02x%02x %02x%02x%02x%02x\\n",\n'
                '\t\t\t\t\t\t    fname[0] ? fname : desc, h,\n'
                '\t\t\t\t\t\t    row[0], row[1], row[2], row[3], row[4], row[5], row[6], row[7],\n'
                '\t\t\t\t\t\t    row[8], row[9], row[10], row[11], row[12], row[13], row[14], row[15]);\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t}\n'
                '\t\t\t\tif (esize > (uint64_t)(used - data_off)) {\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tdata_off += (uint32_t)esize;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}',
            ),
            (
                '\tif (!contexts(ctx_pa, boot.bhi)) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tmhi_pcie_pause("step 7: the boot loader through BHI");',
                '\tif (!contexts(ctx_pa, boot.bhi)) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t/* Arm RDDM BHIe RX vector before boot begins (Linux mhi_prepare_for_power_up). */\n'
                '\trddm_prepare(boot.bhie);\n'
                '\tmhi_pcie_pause("step 7: the boot loader through BHI");',
            ),
            (
                '\tlast = phase;\n'
                '\tstart = since = uptime_ms();\n'
                '\twhile (phase != MhiDone && phase != MhiFailed && uptime_ms() - start < RUN_LIMIT_MS) {\n'
                '\t\tif (phase == MhiNeedContexts) {\n'
                '\t\t\tif (!contexts(ctx_pa, boot.bhi)) {\n'
                '\t\t\t\treturn false;\n'
                '\t\t\t}\n'
                '\t\t\tphase = mhi_boot_contexts_done(&boot);\n'
                '\t\t} else {\n'
                '\t\t\tphase = mhi_boot_step(&boot);\n'
                '\t\t}\n'
                '\t\tif (phase != MhiNeedContexts && phase != MhiDone && phase != MhiFailed) {\n'
                '\t\t\tacks += events_ack();\n'
                '\t\t}\n'
                '\t\tif (phase != last) {\n'
                '\t\t\tprintf("pcie: step 7: %s after %llu ms (execution environment %u, state %u, status %#x)\\n",\n'
                '\t\t\t    phases[phase], uptime_ms() - start, boot.ee, boot.state, boot.last_status);\n'
                '\t\t\tlast = phase;\n'
                '\t\t\tsince = uptime_ms();\n'
                '\t\t} else if (uptime_ms() - since > PHASE_LIMIT_MS) {\n'
                '\t\t\tphase = mhi_boot_timeout(&boot);\n'
                '\t\t}\n'
                '\t\tms(5);\n'
                '\t}\n'
                '\tprintf("pcie: step 7: the end after %llu ms: %s (error %u in %s; execution environment %u, state %u, BHI status "\n'
                '\t    "%#x error %#x; %u event ring moves)\\n", uptime_ms() - start, phases[MIN(phase, 9u)], boot.error,\n'
                '\t    phases[MIN(boot.failed_phase, 9u)], mhi_boot_ee(&boot), mhi_boot_state(&boot),\n'
                '\t    rd(bar + boot.bhi + 0x2c), rd(bar + boot.bhi + 0x30), acks);\n'
                '\tif (phase == MhiDone) {\n'
                '\t\trddm_prepare(boot.bhie);\n'
                '\t}',
                '\tlast = phase;\n'
                '\tuint64_t hb = uptime_ms();\n'
                '\tstart = since = hb;\n'
                '\twhile (phase != MhiDone && phase != MhiFailed && uptime_ms() - start < RUN_LIMIT_MS) {\n'
                '\t\tif (phase == MhiNeedContexts) {\n'
                '\t\t\tif (!contexts(ctx_pa, boot.bhi)) {\n'
                '\t\t\t\treturn false;\n'
                '\t\t\t}\n'
                '\t\t\tphase = mhi_boot_contexts_done(&boot);\n'
                '\t\t} else {\n'
                '\t\t\tphase = mhi_boot_step(&boot);\n'
                '\t\t}\n'
                '\t\tif (phase != MhiNeedContexts && phase != MhiDone && phase != MhiFailed) {\n'
                '\t\t\tacks += events_ack();\n'
                '\t\t}\n'
                '\t\tuint64_t now = uptime_ms();\n'
                '\t\tif (phase != last) {\n'
                '\t\t\tprintf("pcie: step 7: %s after %llu ms (execution environment %u, state %u, status %#x)\\n",\n'
                '\t\t\t    phases[phase], now - start, boot.ee, boot.state, boot.last_status);\n'
                '\t\t\tlast = phase;\n'
                '\t\t\tsince = hb = now;\n'
                '\t\t} else if (now - since > PHASE_LIMIT_MS) {\n'
                '\t\t\tphase = mhi_boot_timeout(&boot);\n'
                '\t\t} else if (now - hb >= 3000u) {\n'
                '\t\t\tprintf("pcie: step 7: still %s at %llu ms (EE %u, state %u, MHI %#x, BHI %#x err %#x dbg %#x/%#x/%#x, TXVEC %#x)\\n",\n'
                '\t\t\t    phases[MIN(phase, 9u)], now - start, mhi_boot_ee(&boot), mhi_boot_state(&boot),\n'
                '\t\t\t    rd(bar + MHI_STATUS), rd(bar + boot.bhi + 0x2c), rd(bar + boot.bhi + 0x30),\n'
                '\t\t\t    rd(bar + boot.bhi + 0x34), rd(bar + boot.bhi + 0x38), rd(bar + boot.bhi + 0x3c),\n'
                '\t\t\t    rd(bar + boot.bhie + MHI_BHIE_TXVECSTATUS));\n'
                '\t\t\thb = now;\n'
                '\t\t}\n'
                '\t\tms(5);\n'
                '\t}\n'
                '\tprintf("pcie: step 7: the end after %llu ms: %s (error %u in %s; execution environment %u, state %u, BHI status "\n'
                '\t    "%#x error %#x dbg %#x/%#x/%#x, TXVEC %#x; %u event ring moves)\\n", uptime_ms() - start,\n'
                '\t    phases[MIN(phase, 9u)], boot.error, phases[MIN(boot.failed_phase, 9u)], mhi_boot_ee(&boot),\n'
                '\t    mhi_boot_state(&boot), rd(bar + boot.bhi + 0x2c), rd(bar + boot.bhi + 0x30),\n'
                '\t    rd(bar + boot.bhi + 0x34), rd(bar + boot.bhi + 0x38), rd(bar + boot.bhi + 0x3c),\n'
                '\t    rd(bar + boot.bhie + MHI_BHIE_TXVECSTATUS), acks);\n'
                '\tif (phase != MhiDone && (boot.error == MhiErrRddm || boot.error == MhiErrSysErr || mhi_boot_ee(&boot) == MhiEeRddm)) {\n'
                '\t\trddm_collect();\n'
                '\t}',
            ),
            (
                '\tfor (start = uptime_ms(); commands_done == before && uptime_ms() - start < 2000;) {\n'
                '\t\tevents(0);\n'
                '\t\tms(5);\n'
                '\t}',
                '\tfor (start = uptime_ms(); commands_done == before && mhi_pcie_radio_ready() && uptime_ms() - start < 2000;) {\n'
                '\t\tevents(0);\n'
                '\t\tms(5);\n'
                '\t}',
            ),
        ],
        "bixi-wcn7860-mhi-fw-regs",
    )

    # 19. ath12k WCN7860 (17cb:110e) bus glue + upstream 0009 fuzz=0 fix + 0015-bixi-wcn7860.patch
    patch_file(
        os.path.join(k90, "wifi/lx/ath12k/lx_pci.c"),
        [
            (
                '#define WCN7850_WINDOW_REG\t0x310c\t\t/* wifi7/pci.c: WINDOW_REG_ADDRESS */',
                '#define WCN7850_WINDOW_REG\t0x3278\t\t/* WCN7860 / QCC2072 WINDOW_REG_ADDRESS_QCC2072 */',
            ),
            (
                '#define WCN7850_DEVICE\t\t0x1107',
                '#define WCN7850_DEVICE\t\t0x110e\t\t/* bixi WCN7860 (peach_v2) */',
            ),
            (
                '\tab->hw_rev = ATH12K_HW_WCN7850_HW20;',
                '\tab->hw_rev = ATH12K_HW_QCC2072_HW10;\t/* WCN7860 hw2.0 (patched in 0015-bixi-wcn7860.patch) */',
            ),
        ],
        "bixi-wcn7860-lx-pci",
    )

    # Normalize 0009-p2p-roc-reuse.patch to symmetric 3+3 context so both GNU patch and BSD patch pass --fuzz=0
    patch_0009 = os.path.join(k90, "wifi/lx/ath12k/patches/0009-p2p-roc-reuse.patch")
    patch_0009_clean = (
        "--- a/mac.c\n"
        "+++ b/mac.c\n"
        "@@ -5395,6 +5395,10 @@\n"
        " \tif (!arvif || arvif->is_started)\n"
        " \t\tgoto work_complete;\n"
        " \n"
        "+\t/* The P2P interface owns its scan link until remove_interface. */\n"
        "+\tif (ar->scan.is_roc && arvif->ahvif->vif->type == NL80211_IFTYPE_P2P_DEVICE)\n"
        "+\t\tgoto work_complete;\n"
        "+\n"
        " \tath12k_dbg(ar->ab, ATH12K_DBG_MAC, \"mac clean scan vdev (link id %u)\",\n"
        " \t\t   arvif->link_id);\n"
        " \n"
    )
    if open(patch_0009, "r", encoding="utf-8").read() != patch_0009_clean:
        with open(patch_0009, "w", encoding="utf-8") as f:
            f.write(patch_0009_clean)
        print("  [PATCHED] normalize-0009-p2p-roc-reuse-fuzz0")
    else:
        print("  [OK/IDEMPOTENT] normalize-0009-p2p-roc-reuse-fuzz0")

    shutil.copy2(
        os.path.join(ROOT, "tools/0015-bixi-wcn7860.patch"),
        os.path.join(k90, "wifi/lx/ath12k/patches/0015-bixi-wcn7860.patch"),
    )
    print("  [INSTALLED] 0015-bixi-wcn7860.patch -> wifi/lx/ath12k/patches/0015-bixi-wcn7860.patch")

    # 20. xnuloader: 16 MiB aligned <4 GiB lowdma allocation when 0xA8000000 is occupied (avoids 15 MiB alignment loss).
    patch_file(
        os.path.join(k90, "xnuloader/loader_05_layout_run_kernel.inc"),
        [
            (
                '\tif (low_dma_requested && low_dma == 0) {\n'
                '\t\tuint64_t at = LOW_DMA_AT;\n'
                '\n'
                '\t\tif (EFI_ERROR(BS->allocate_pages(AllocateAddress, EfiLoaderData, LOW_DMA_SIZE >> 12, &at))) {\n'
                '\t\t\tprint("low DMA memory: %x is in use\\n", LOW_DMA_AT);\n'
                '\t\t\tat = 0xFFFFFFFFULL;\n'
                '\t\t\tif (EFI_ERROR(BS->allocate_pages(AllocateMaxAddress, EfiLoaderData, LOW_DMA_SIZE >> 12, &at))) {\n'
                '\t\t\t\tat = 0;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tlow_dma = at;\n'
                '\t\tprint("low DMA memory %x size %x\\n", low_dma, LOW_DMA_SIZE);\n'
                '\t}',
                '\tif (low_dma_requested && low_dma == 0) {\n'
                '\t\tuint64_t at = LOW_DMA_AT;\n'
                '\n'
                '\t\tif (EFI_ERROR(BS->allocate_pages(AllocateAddress, EfiLoaderData, LOW_DMA_SIZE >> 12, &at))) {\n'
                '\t\t\tstatic uint8_t lowdma_map[65536];\n'
                '\t\t\tuint64_t map_size = sizeof(lowdma_map), map_key, desc_size;\n'
                '\t\t\tuint32_t desc_ver;\n'
                '\t\t\tuint64_t pay_lo = PAYLOAD_BASE, pay_hi = PAYLOAD_BASE + PAYLOAD_RESERVE_SIZE;\n'
                '\t\t\tuint64_t pref_base = 0, high_base = 0;\n'
                '\t\t\tunsigned shown = 0;\n'
                '\n'
                '\t\t\tprint("low DMA memory: %x is in use\\n", LOW_DMA_AT);\n'
                '\t\t\tat = 0;\n'
                '\t\t\tif (!EFI_ERROR(BS->get_memory_map(&map_size, lowdma_map, &map_key, &desc_size, &desc_ver)) &&\n'
                '\t\t\t    desc_size >= sizeof(efi_memory_descriptor)) {\n'
                '\t\t\t\tfor (uint64_t off = 0; off < map_size; off += desc_size) {\n'
                '\t\t\t\t\tefi_memory_descriptor *d = (efi_memory_descriptor *)(lowdma_map + off);\n'
                '\t\t\t\t\tif (d->type != EfiConventionalMemory) {\n'
                '\t\t\t\t\t\tcontinue;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tuint64_t lo = d->phys_start;\n'
                '\t\t\t\t\tuint64_t hi = d->phys_start + (d->pages << 12);\n'
                '\t\t\t\t\tif (lo >= 0x100000000ULL) {\n'
                '\t\t\t\t\t\tcontinue;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tif (hi > 0x100000000ULL) {\n'
                '\t\t\t\t\t\thi = 0x100000000ULL;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tif (hi > lo && hi - lo >= 0x1000000ULL && shown < 12) {\n'
                '\t\t\t\t\t\tprint("low DMA map: %x..%x\\n", lo, hi);\n'
                '\t\t\t\t\t\tshown++;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tuint64_t seg_lo[2] = { lo, 0 }, seg_hi[2] = { hi, 0 };\n'
                '\t\t\t\t\tunsigned segs = 1;\n'
                '\t\t\t\t\tif (pay_lo != 0 && lo < pay_hi && hi > pay_lo) {\n'
                '\t\t\t\t\t\tsegs = 0;\n'
                '\t\t\t\t\t\tif (pay_lo > lo) {\n'
                '\t\t\t\t\t\t\tseg_lo[segs] = lo;\n'
                '\t\t\t\t\t\t\tseg_hi[segs++] = pay_lo;\n'
                '\t\t\t\t\t\t}\n'
                '\t\t\t\t\t\tif (hi > pay_hi) {\n'
                '\t\t\t\t\t\t\tseg_lo[segs] = pay_hi;\n'
                '\t\t\t\t\t\t\tseg_hi[segs++] = hi;\n'
                '\t\t\t\t\t\t}\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tfor (unsigned s = 0; s < segs; s++) {\n'
                '\t\t\t\t\t\tuint64_t a_lo = (seg_lo[s] + 0xFFFFFFULL) & ~0xFFFFFFULL;\n'
                '\t\t\t\t\t\tuint64_t a_hi = seg_hi[s] & ~0xFFFFFFULL;\n'
                '\t\t\t\t\t\tif (a_hi <= a_lo || a_hi - a_lo < LOW_DMA_SIZE) {\n'
                '\t\t\t\t\t\t\tcontinue;\n'
                '\t\t\t\t\t\t}\n'
                '\t\t\t\t\t\tuint64_t cand = a_hi - LOW_DMA_SIZE;\n'
                '\t\t\t\t\t\tif (cand > high_base) {\n'
                '\t\t\t\t\t\t\thigh_base = cand;\n'
                '\t\t\t\t\t\t}\n'
                '\t\t\t\t\t\tuint64_t p_lo = a_lo > 0x98000000ULL ? a_lo : 0x98000000ULL;\n'
                '\t\t\t\t\t\tuint64_t p_hi = a_hi < 0xB8000000ULL ? a_hi : 0xB8000000ULL;\n'
                '\t\t\t\t\t\tif (p_hi > p_lo && p_hi - p_lo >= LOW_DMA_SIZE && pref_base == 0) {\n'
                '\t\t\t\t\t\t\tpref_base = p_lo;\n'
                '\t\t\t\t\t\t}\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t\tif (pref_base != 0) {\n'
                '\t\t\t\tuint64_t try_at = pref_base;\n'
                '\t\t\t\tif (!EFI_ERROR(BS->allocate_pages(AllocateAddress, EfiLoaderData, LOW_DMA_SIZE >> 12, &try_at))) {\n'
                '\t\t\t\t\tat = try_at;\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t\tif (at == 0 && high_base != 0) {\n'
                '\t\t\t\tuint64_t try_at = high_base;\n'
                '\t\t\t\tif (!EFI_ERROR(BS->allocate_pages(AllocateAddress, EfiLoaderData, LOW_DMA_SIZE >> 12, &try_at))) {\n'
                '\t\t\t\t\tat = try_at;\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t\tif (at == 0) {\n'
                '\t\t\t\tat = 0xFFFFFFFFULL;\n'
                '\t\t\t\tif (EFI_ERROR(BS->allocate_pages(AllocateMaxAddress, EfiLoaderData, LOW_DMA_SIZE >> 12, &at))) {\n'
                '\t\t\t\t\tat = 0;\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tlow_dma = at;\n'
                '\t\tprint("low DMA memory %x size %x\\n", low_dma, LOW_DMA_SIZE);\n'
                '\t}',
            ),
        ],
        "bixi-loader-lowdma-16m-align",
    )

    # 21. WCN7860 Bluetooth UART (SE14): fix GPLL7 parent (500 MHz), support 3.2 Mbps (bixi DT max-speed)
    #     and 3.0 Mbps, add DFS high-baud picker, and fix single-byte RX packing for all high bauds (>115200).
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_bt_private.h"),
        [
            (
                '#define BT_BAUD_HIGH            3000000u\n'
                '#define QCA_BAUDRATE_115200     0x00\n'
                '#define QCA_BAUDRATE_3000000    0x0e',
                '#define BT_BAUD_HIGH            3000000u\n'
                '#define BT_BAUD_3200000         3200000u\n'
                '#define QCA_BAUDRATE_115200     0x00\n'
                '#define QCA_BAUDRATE_3000000    0x0e\n'
                '#define QCA_BAUDRATE_3200000    0x11',
            ),
            (
                '/* dynamic baud rate switch (115200 <-> 3000000): reconfigures S6 RCG clock & GENI dividers */\n'
                'bool annibale_bt_uart_set_baud(uint32_t baud);\n'
                'uint32_t annibale_bt_uart_get_baud(void);',
                '/* dynamic baud rate switch (115200 / 3000000 / 3200000): reconfigures S6 RCG clock & GENI dividers */\n'
                'bool annibale_bt_uart_set_baud(uint32_t baud);\n'
                'uint32_t annibale_bt_uart_pick_high_baud(uint32_t preferred);\n'
                'uint32_t annibale_bt_uart_get_baud(void);',
            ),
        ],
        "bixi-wcn7860-bt-private-3200k",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_bt_uart.c"),
        [
            (
                '/* parent map of the wrap2 engine clocks: XO, GPLL0, GPLL0 even at 6 (inferred from gcc-sm8750.c\'s map 0) */\n'
                'static const uint32_t s6_parent_hz[8] = { 19200000, 600000000, 0, 0, 0, 0, 300000000, 0 };',
                '/* gcc_parent_map_5 for gcc_qupv3_wrap2_s6_clk_src: 0=XO(19.2M), 1=GPLL0(600M), 2=GPLL7(500M), 6=GPLL0_EVEN(300M) */\n'
                'static const uint32_t s6_parent_hz[8] = { 19200000, 600000000, 500000000, 0, 0, 0, 300000000, 0 };',
            ),
            (
                '\twr(se + SE_GENI_RX_PACK0, baud == BT_BAUD_HIGH ? cfg[0] | 1u : cfg[0] | cfg[1] << 10);\n'
                '\twr(se + SE_GENI_RX_PACK1, baud == BT_BAUD_HIGH ? 0 : cfg[2] | cfg[3] << 10);',
                '\twr(se + SE_GENI_RX_PACK0, baud > BT_BAUD ? cfg[0] | 1u : cfg[0] | cfg[1] << 10);\n'
                '\twr(se + SE_GENI_RX_PACK1, baud > BT_BAUD ? 0 : cfg[2] | cfg[3] << 10);',
            ),
            (
                'bool\n'
                'annibale_bt_uart_set_baud(uint32_t baud)\n'
                '{\n'
                '\tvm_offset_t r = gcc + GCC_QUP2_S6_RCG;\n'
                '\tuint32_t oversampling = uart_oversampling;\n'
                '\tuint32_t clock_hz = 0, select = 0;\n'
                '\n'
                '\tif (baud != BT_BAUD && baud != BT_BAUD_HIGH) {\n'
                '\t\tbt_say("bt: stop: uart: unsupported baud %u (supported: 115200, 3000000)\\n", baud);\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (rd(r) & 1) {\n'
                '\t\tbt_say("bt: stop: previous s6 clock update is pending\\n");\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tbool dfs = (rd(r + RCG_DFSR) & 1) != 0;\n'
                '\tif (dfs) {\n'
                '\t\tfor (uint32_t level = 0; level < 8; level++) {\n'
                '\t\t\tuint32_t hz = rcg_hz(rd(r + RCG_PERF_CFG(level)), rd(r + RCG_PERF_M(level)), rd(r + RCG_PERF_N(level)));\n'
                '\n'
                '\t\t\tif (hz != 0 && hz % (baud * oversampling) == 0 && (clock_hz == 0 || hz < clock_hz)) {\n'
                '\t\t\t\tclock_hz = hz;\n'
                '\t\t\t\tselect = level;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tif (clock_hz == 0) {\n'
                '\t\t\tbt_say("bt: stop: clock: no DFS preset rate divides into %u x %u\\n", baud, oversampling);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (!stop_uart_commands()) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (!dfs) {\n'
                '\t\t/* GPLL0 even (300 MHz) supplies either rate through its M/N divider. */\n'
                '\t\tuint32_t m = baud == BT_BAUD ? 384 : oversampling / 4u;\n'
                '\t\tuint32_t n = baud == BT_BAUD ? 15625 : 25;\n'
                '\n'
                '\t\twr(r + 8, m);\n'
                '\t\twr(r + 0xc, ~(n - m) & 0xffffu);\n'
                '\t\twr(r + 0x10, ~n & 0xffffu);\n'
                '\t\twr(r + 4, (rd(r + 4) & (1u << 20)) | 1u | 6u << 8 | 2u << 12);\n'
                '\t\twr(r, rd(r) | 1);\n'
                '\t\tfor (int i = 0; i < 1000 && (rd(r) & 1); i++) {\n'
                '\t\t\tus(1);\n'
                '\t\t}\n'
                '\t\tclock_hz = rcg_hz(rd(r + 4), rd(r + 8), rd(r + 0xc));\n'
                '\t\tif ((rd(r) & 1) || clock_hz == 0 || clock_hz % (baud * oversampling) != 0) {\n'
                '\t\t\tbt_say("bt: stop: clock: s6 rate %u Hz, update %#x, requested %u x %u\\n", clock_hz,\n'
                '\t\t\t    rd(r), baud, oversampling);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t}',
                'static bool\n'
                'dfs_has_baud(uint32_t baud, uint32_t oversampling)\n'
                '{\n'
                '\tvm_offset_t r = gcc + GCC_QUP2_S6_RCG;\n'
                '\tfor (uint32_t level = 0; level < 8; level++) {\n'
                '\t\tuint32_t hz = rcg_hz(rd(r + RCG_PERF_CFG(level)), rd(r + RCG_PERF_M(level)), rd(r + RCG_PERF_N(level)));\n'
                '\t\tif (hz != 0 && hz % (baud * oversampling) == 0) {\n'
                '\t\t\treturn true;\n'
                '\t\t}\n'
                '\t}\n'
                '\treturn false;\n'
                '}\n'
                '\n'
                'uint32_t\n'
                'annibale_bt_uart_pick_high_baud(uint32_t preferred)\n'
                '{\n'
                '\tif (preferred != BT_BAUD_3200000 && preferred != BT_BAUD_HIGH) {\n'
                '\t\treturn BT_BAUD;\n'
                '\t}\n'
                '\tvm_offset_t r = gcc + GCC_QUP2_S6_RCG;\n'
                '\tif ((rd(r + RCG_DFSR) & 1) == 0) {\n'
                '\t\treturn preferred;\n'
                '\t}\n'
                '\tif (dfs_has_baud(preferred, uart_oversampling)) {\n'
                '\t\treturn preferred;\n'
                '\t}\n'
                '\tuint32_t alt = preferred == BT_BAUD_3200000 ? BT_BAUD_HIGH : BT_BAUD_3200000;\n'
                '\tif (dfs_has_baud(alt, uart_oversampling)) {\n'
                '\t\tbt_say("bt: clock: DFS lacks %u baud preset (os=%u), selecting %u baud\\n", preferred, uart_oversampling, alt);\n'
                '\t\treturn alt;\n'
                '\t}\n'
                '\tbt_say("bt: clock: DFS has neither %u nor %u baud preset (os=%u), keeping %u baud\\n",\n'
                '\t    preferred, alt, uart_oversampling, BT_BAUD);\n'
                '\treturn BT_BAUD;\n'
                '}\n'
                '\n'
                'bool\n'
                'annibale_bt_uart_set_baud(uint32_t baud)\n'
                '{\n'
                '\tvm_offset_t r = gcc + GCC_QUP2_S6_RCG;\n'
                '\tuint32_t oversampling = uart_oversampling;\n'
                '\tuint32_t clock_hz = 0, select = 0;\n'
                '\n'
                '\tif (baud != BT_BAUD && baud != BT_BAUD_HIGH && baud != BT_BAUD_3200000) {\n'
                '\t\tbt_say("bt: stop: uart: unsupported baud %u (supported: 115200, 3000000, 3200000)\\n", baud);\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (rd(r) & 1) {\n'
                '\t\tbt_say("bt: stop: previous s6 clock update is pending\\n");\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tbool dfs = (rd(r + RCG_DFSR) & 1) != 0;\n'
                '\tif (dfs) {\n'
                '\t\tfor (uint32_t level = 0; level < 8; level++) {\n'
                '\t\t\tuint32_t hz = rcg_hz(rd(r + RCG_PERF_CFG(level)), rd(r + RCG_PERF_M(level)), rd(r + RCG_PERF_N(level)));\n'
                '\n'
                '\t\t\tif (hz != 0 && hz % (baud * oversampling) == 0 && (clock_hz == 0 || hz < clock_hz)) {\n'
                '\t\t\t\tclock_hz = hz;\n'
                '\t\t\t\tselect = level;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tif (clock_hz == 0) {\n'
                '\t\t\tbt_say("bt: stop: clock: no DFS preset rate divides into %u x %u\\n", baud, oversampling);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (!stop_uart_commands()) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (!dfs) {\n'
                '\t\t/* GPLL0 even (300 MHz): 115.2k -> 384/15625 (7.3728 MHz), 3.0M -> 4/25 or 8/25 (48/96 MHz), 3.2M -> 64/375 or 128/375 (51.2/102.4 MHz). */\n'
                '\t\tuint32_t m, n;\n'
                '\t\tif (baud == BT_BAUD) {\n'
                '\t\t\tm = 384;\n'
                '\t\t\tn = 15625;\n'
                '\t\t} else if (baud == BT_BAUD_3200000) {\n'
                '\t\t\tm = oversampling * 4u;\n'
                '\t\t\tn = 375;\n'
                '\t\t} else {\n'
                '\t\t\tm = oversampling / 4u;\n'
                '\t\t\tn = 25;\n'
                '\t\t}\n'
                '\t\tif (m == 0 || m >= n) {\n'
                '\t\t\tbt_say("bt: stop: clock: invalid M/N %u/%u for %u baud os=%u\\n", m, n, baud, oversampling);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\twr(r + 8, m);\n'
                '\t\twr(r + 0xc, ~(n - m) & 0xffffu);\n'
                '\t\twr(r + 0x10, ~n & 0xffffu);\n'
                '\t\twr(r + 4, (rd(r + 4) & (1u << 20)) | 1u | 6u << 8 | 2u << 12);\n'
                '\t\twr(r, rd(r) | 1);\n'
                '\t\tfor (int i = 0; i < 1000 && (rd(r) & 1); i++) {\n'
                '\t\t\tus(1);\n'
                '\t\t}\n'
                '\t\tclock_hz = rcg_hz(rd(r + 4), rd(r + 8), rd(r + 0xc));\n'
                '\t\tif ((rd(r) & 1) || clock_hz == 0 || clock_hz % (baud * oversampling) != 0) {\n'
                '\t\t\tbt_say("bt: stop: clock: s6 rate %u Hz, update %#x, requested %u x %u\\n", clock_hz,\n'
                '\t\t\t    rd(r), baud, oversampling);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t}',
            ),
            (
                '\t\tuint32_t bytes = current_baud == BT_BAUD_HIGH ? 1 : 4;',
                '\t\tuint32_t bytes = current_baud > BT_BAUD ? 1 : 4;',
            ),
        ],
        "bixi-wcn7860-bt-uart-3200k",
    )

    # 22. WCN7860 Bluetooth HCI (gngbtfwXX.mbn ELF_TYPE_PATCH + gngbtnvXX.bYY/.bin + gngbtfwXX.ver,
    #     Peri 0x31 set-baudrate + 0x34 response skip, 3.2 Mbps / 3.0 Mbps / 115200 auto-fallback, 10s ELF tail ack).
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_bt_hci.c"),
        [
            (
                '#define H4_EVENT                0x04',
                '#define H4_EVENT                0x04\n'
                '#define H4_PERI_EVT             0x34    /* WCN7860 peri response packet: 3-byte hdr + rx[2] payload */',
            ),
            (
                'static struct {\n'
                '\tuint32_t product, soc;\n'
                '\tuint16_t patch, rom, board;\n'
                '\tuint8_t rom_ver;\n'
                '} chip;',
                'static struct {\n'
                '\tuint32_t product, soc;\n'
                '\tuint16_t patch, rom, board;\n'
                '\tuint8_t rom_ver;\n'
                '} chip;\n'
                'static bool bt_use_gng;\n'
                '\n'
                'static uint8_t\n'
                'qca_baudrate_code(uint32_t baud)\n'
                '{\n'
                '\tif (baud == BT_BAUD_3200000) {\n'
                '\t\treturn QCA_BAUDRATE_3200000;\n'
                '\t}\n'
                '\tif (baud == BT_BAUD_HIGH) {\n'
                '\t\treturn QCA_BAUDRATE_3000000;\n'
                '\t}\n'
                '\treturn QCA_BAUDRATE_115200;\n'
                '}',
            ),
            (
                '\t\twhile (skip < have && rx[skip] != H4_EVENT && rx[skip] != H4_ACL && rx[skip] != H4_SCO) {',
                '\t\twhile (skip < have && rx[skip] != H4_EVENT && rx[skip] != H4_ACL && rx[skip] != H4_SCO && rx[skip] != H4_PERI_EVT) {',
            ),
            (
                '\t\t} else if (have >= 4 && rx[0] == H4_SCO) {\n'
                '\t\t\twhole = 4u + rx[3];\n'
                '\t\t}',
                '\t\t} else if (have >= 4 && rx[0] == H4_SCO) {\n'
                '\t\t\twhole = 4u + rx[3];\n'
                '\t\t} else if (have >= 3 && rx[0] == H4_PERI_EVT) {\n'
                '\t\t\twhole = 3u + rx[2];\n'
                '\t\t}',
            ),
            (
                '\t\tif (id == NVM_TAG_HCI && len >= 2 && *count + 2 <= 12) {\n'
                '\t\t\tuint32_t baud = annibale_bt_uart_get_baud();\n'
                '\t\t\tuint8_t code = baud == BT_BAUD_HIGH ? QCA_BAUDRATE_3000000 : QCA_BAUDRATE_115200;\n'
                '\t\t\tbt_say("bt: nvm: tag 17 (HCI transport) %02x %02x -> %02x %02x: in-band sleep, %u baud\\n", data[d],\n'
                '\t\t\t    data[d + 1], data[d] | 0x80, code, baud);\n'
                '\t\t\tedit[(*count)++] = (struct edit){ d, (uint8_t)(data[d] | 0x80) };\n'
                '\t\t\tedit[(*count)++] = (struct edit){ d + 1, code };\n'
                '\t\t\thci = true;\n'
                '\t\t} else if (id == NVM_TAG_DEEP_SLEEP && len >= 1 && *count + 1 <= 12) {\n'
                '\t\t\tbt_say("bt: nvm: tag 27 (deep sleep) %02x -> %02x\\n", data[d], data[d] | 1);\n'
                '\t\t\tedit[(*count)++] = (struct edit){ d, (uint8_t)(data[d] | 1) };\n'
                '\t\t} else if (id == NVM_TAG_BD_ADDR && len == 6 && *count + 6 <= 12) {',
                '\t\tif (id == NVM_TAG_HCI && len >= 2 && *count + 2 <= 32) {\n'
                '\t\t\tuint32_t baud = annibale_bt_uart_get_baud(), no_ibs = 0;\n'
                '\t\t\t(void)PE_parse_boot_argn("bt_no_ibs", &no_ibs, sizeof(no_ibs));\n'
                '\t\t\tuint8_t flags = no_ibs ? (uint8_t)(data[d] & ~0x80u) : (uint8_t)(data[d] | 0x80u);\n'
                '\t\t\tuint8_t code = qca_baudrate_code(baud);\n'
                '\t\t\tbt_say("bt: nvm: tag 17 (HCI transport) %02x %02x -> %02x %02x: %s, %u baud\\n", data[d],\n'
                '\t\t\t    data[d + 1], flags, code, no_ibs ? "no-ibs" : "in-band sleep", baud);\n'
                '\t\t\tedit[(*count)++] = (struct edit){ d, flags };\n'
                '\t\t\tedit[(*count)++] = (struct edit){ d + 1, code };\n'
                '\t\t\thci = true;\n'
                '\t\t} else if (id == NVM_TAG_DEEP_SLEEP && len >= 1 && *count + 1 <= 32) {\n'
                '\t\t\tuint32_t no_ibs = 0;\n'
                '\t\t\t(void)PE_parse_boot_argn("bt_no_ibs", &no_ibs, sizeof(no_ibs));\n'
                '\t\t\tuint8_t ds = no_ibs ? (uint8_t)(data[d] & ~1u) : (uint8_t)(data[d] | 1u);\n'
                '\t\t\tbt_say("bt: nvm: tag 27 (deep sleep) %02x -> %02x\\n", data[d], ds);\n'
                '\t\t\tedit[(*count)++] = (struct edit){ d, ds };\n'
                '\t\t} else if (id == NVM_TAG_BD_ADDR && len == 6 && *count + 6 <= 32) {',
            ),
            (
                '\tstruct edit edit[12];',
                '\tstruct edit edit[32];',
            ),
            (
                '\tif (nvm) {\n'
                '\t\tif (!nvm_edits(data, size, edit, &edits)) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t} else {\n'
                '\t\tif (data[0] != 1) {\n'
                '\t\t\tbt_say("bt: stop: %s: TLV type %u, not a patch (1)\\n", name, data[0]);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tmode = data[14];\n'
                '\t}\n'
                '\tbt_say("bt: %s: sending %u bytes in %u pieces, %s\\n", name, size, (size + EDL_SEGMENT - 1) / EDL_SEGMENT,\n'
                '\t    nvm || mode == 0 ? "waiting for a reply per piece" : "no per-piece reply expected");\n'
                '\tcmd[0] = EDL_PATCH_TLV;\n'
                '\t__atomic_store_n(&bt_piece, 0, __ATOMIC_RELAXED);\n'
                '\twhile (sent < size) {\n'
                '\t\tuint32_t piece = size - sent < EDL_SEGMENT ? size - sent : EDL_SEGMENT, n;\n'
                '\t\tbool answer = nvm || mode == 0;',
                '\tbool is_elf = false;\n'
                '\tif (nvm) {\n'
                '\t\tif (!nvm_edits(data, size, edit, &edits)) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t} else if (data[0] == 0x7f && data[1] == \'E\' && data[2] == \'L\' && data[3] == \'F\') {\n'
                '\t\t/* WCN7860 ELF_TYPE_PATCH (gngbtfwXX.mbn): skip per-piece reply, ack last piece (btqca.c) */\n'
                '\t\tis_elf = true;\n'
                '\t\tmode = 3;\n'
                '\t} else {\n'
                '\t\tif (data[0] != 1) {\n'
                '\t\t\tbt_say("bt: stop: %s: TLV type %u, not a patch (1)\\n", name, data[0]);\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tmode = data[14];\n'
                '\t}\n'
                '\tbt_say("bt: %s: sending %u bytes in %u pieces, %s\\n", name, size, (size + EDL_SEGMENT - 1) / EDL_SEGMENT,\n'
                '\t    nvm || mode == 0 ? "waiting for a reply per piece" :\n'
                '\t    (is_elf ? "ELF/MBN stream, reply on last piece" : "no per-piece reply expected"));\n'
                '\tcmd[0] = EDL_PATCH_TLV;\n'
                '\t__atomic_store_n(&bt_piece, 0, __ATOMIC_RELAXED);\n'
                '\twhile (sent < size) {\n'
                '\t\tuint32_t piece = size - sent < EDL_SEGMENT ? size - sent : EDL_SEGMENT, n;\n'
                '\t\tbool answer = nvm || mode == 0 || (is_elf && (sent + piece) >= size);',
            ),
            (
                '\t\t} else if ((n = hci_cmd(OP_EDL, cmd, 2 + piece, ev, sizeof(ev), 2000)) < 8 || ev[1] != EV_COMMAND_COMPLETE ||',
                '\t\t} else if ((n = hci_cmd(OP_EDL, cmd, 2 + piece, ev, sizeof(ev),\n'
                '\t\t    (is_elf && (sent + piece) >= size) ? 10000 : 2000)) < 8 || ev[1] != EV_COMMAND_COMPLETE ||',
            ),
            (
                '\tif (!nvm && mode != 0) {',
                '\tif (!nvm && mode != 0 && !is_elf) {',
            ),
            (
                '\tif (chip.board != 0) {\n'
                '\t\tsnprintf(names[count++], sizeof(names[0]), (chip.board & 0xff00) ? "hmtnv%02x.b%x" : "hmtnv%02x.b%02x",\n'
                '\t\t    chip.rom_ver, chip.board);\n'
                '\t\tsnprintf(names[count], sizeof(names[0]), "hmtnv%02x.b%04x", chip.rom_ver, chip.board);\n'
                '\t\tcount += strcmp(names[count], names[0]) != 0;\n'
                '\t}\n'
                '\tsnprintf(names[count++], sizeof(names[0]), "hmtnv%02x.bin", chip.rom_ver);',
                '\tconst char *stem = bt_use_gng ? "gngbtnv" : "hmtnv";\n'
                '\tif (chip.board != 0 && chip.board != 0xffffu) {\n'
                '\t\tsnprintf(names[count++], sizeof(names[0]), (chip.board & 0xff00) ? "%s%02x.b%x" : "%s%02x.b%02x",\n'
                '\t\t    stem, chip.rom_ver, chip.board);\n'
                '\t\tsnprintf(names[count], sizeof(names[0]), "%s%02x.b%04x", stem, chip.rom_ver, chip.board);\n'
                '\t\tcount += strcmp(names[count], names[0]) != 0;\n'
                '\t}\n'
                '\tsnprintf(names[count++], sizeof(names[0]), "%s%02x.bin", stem, chip.rom_ver);',
            ),
            (
                '\tsnprintf(name, sizeof(name), "hmtbtfw%02x.ver", chip.rom_ver);',
                '\tsnprintf(name, sizeof(name), "%s%02x.ver", bt_use_gng ? "gngbtfw" : "hmtbtfw", chip.rom_ver);',
            ),
            (
                '/* WCN7850 changes speed after TX drains. Confirm the link with an EDL version request at the new rate. */\n'
                'static bool\n'
                'select_download_rate(void)\n'
                '{\n'
                '\tuint32_t baud = BT_BAUD;\n'
                '\tuint32_t steps = 0;\n'
                '\tuint8_t param = QCA_BAUDRATE_3000000;\n'
                '\n'
                '\tif (PE_parse_boot_argn("bt_baud", &baud, sizeof(baud)) && baud != BT_BAUD_HIGH) {\n'
                '\t\treturn true;\n'
                '\t}\n'
                '\tif (baud != BT_BAUD_HIGH &&\n'
                '\t    (PE_parse_boot_argn("bt", &steps, sizeof(steps)) && steps == 4)) {\n'
                '\t\tbaud = BT_BAUD_HIGH;\n'
                '\t}\n'
                '\tif (baud != BT_BAUD_HIGH) {\n'
                '\t\treturn true;\n'
                '\t}\n'
                '\tuint32_t soc = chip.soc;\n'
                '\tuint16_t rom = chip.rom;\n'
                '\tannibale_bt_uart_flow_control(false);\n'
                '\tbool sent = hci_send(OP_QCA_SET_BAUDRATE, &param, sizeof(param));\n'
                '\tbool switched = false;\n'
                '\tif (sent) {\n'
                '\t\tms(5);\n'
                '\t\tswitched = annibale_bt_uart_set_baud(baud);\n'
                '\t}\n'
                '\tannibale_bt_uart_flow_control(true);\n'
                '\tif (!switched || !rom_version("at download rate") || soc != chip.soc || rom != chip.rom) {\n'
                '\t\tbt_say("bt: stop: ROM did not confirm %u baud\\n", baud);\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\treturn true;\n'
                '}\n'
                '\n'
                'static void\n'
                'bring_up(uint32_t steps)\n'
                '{\n'
                '\tuint8_t ev[64], addr[6] = { 0 };\n'
                '\tchar patch[32], nvm_used[32] = "";\n'
                '\tuint32_t n, manufacturer = 0, devices;\n'
                '\tstatic const uint8_t logging_off[2] = { 0x14, 0x00 };\n'
                '\n'
                '\tif (!select_download_rate()) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tsnprintf(patch, sizeof(patch), "hmtbtfw%02x.tlv", chip.rom_ver);\n'
                '\tif (!download(patch, false)) {\n'
                '\t\treturn;\n'
                '\t}',
                'static bool\n'
                'reset_to_rom_115200(void)\n'
                '{\n'
                '\tif (!annibale_bt_uart_reset()) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tif (!annibale_bt_uart_set_baud(BT_BAUD)) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tannibale_bt_uart_flow_control(true);\n'
                '\tms(50);\n'
                '\t(void)annibale_bt_uart_poll();\n'
                '\t(void)discard_startup_rx();\n'
                '\treturn rom_version("after baud reset");\n'
                '}\n'
                '\n'
                'static bool\n'
                'try_set_download_rate(uint32_t baud, bool with_peri, uint32_t soc, uint16_t rom)\n'
                '{\n'
                '\tuint8_t code = qca_baudrate_code(baud);\n'
                '\n'
                '\tif (with_peri) {\n'
                '\t\t/* Linux hci_qca.c qca_send_peri_set_baudrate_cmd for WCN7860: wake + 0x31 peri frame */\n'
                '\t\tstatic const uint8_t ibs_wake = 0xfd;\n'
                '\t\tuint8_t peri_cmd[7] = { 0x31, 0x00, 0xf1, 0xff, 0x02, 0x02, code };\n'
                '\n'
                '\t\t(void)annibale_bt_uart_write(&ibs_wake, 1);\n'
                '\t\tms(10);\n'
                '\t\t(void)annibale_bt_uart_write(peri_cmd, sizeof(peri_cmd));\n'
                '\t\tms(100);\n'
                '\t\t(void)annibale_bt_uart_poll();\n'
                '\t}\n'
                '\tannibale_bt_uart_flow_control(false);\n'
                '\tbool sent = hci_send(OP_QCA_SET_BAUDRATE, &code, sizeof(code));\n'
                '\tbool switched = false;\n'
                '\tif (sent) {\n'
                '\t\tms(5);\n'
                '\t\tswitched = annibale_bt_uart_set_baud(baud);\n'
                '\t}\n'
                '\tannibale_bt_uart_flow_control(true);\n'
                '\tif (switched && rom_version("at download rate") && soc == chip.soc && rom == chip.rom) {\n'
                '\t\tbt_say("bt: download rate confirmed at %u baud (peri=%u)\\n", baud, with_peri ? 1u : 0u);\n'
                '\t\treturn true;\n'
                '\t}\n'
                '\tbt_say("bt: baud switch attempt failed (%u baud, peri=%u, sent=%u, switched=%u)\\n",\n'
                '\t    baud, with_peri ? 1u : 0u, sent ? 1u : 0u, switched ? 1u : 0u);\n'
                '\treturn false;\n'
                '}\n'
                '\n'
                '/* WCN7850/WCN7860 download baud switch with WCN7860 Peri protocol and safe reset fallback chain. */\n'
                'static bool\n'
                'select_download_rate(void)\n'
                '{\n'
                '\tuint32_t requested = BT_BAUD;\n'
                '\tuint32_t steps = 0;\n'
                '\n'
                '\tif (!PE_parse_boot_argn("bt_baud", &requested, sizeof(requested))) {\n'
                '\t\tif (PE_parse_boot_argn("bt", &steps, sizeof(steps)) && steps == 4) {\n'
                '\t\t\trequested = bt_use_gng ? BT_BAUD_3200000 : BT_BAUD_HIGH;\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (requested <= BT_BAUD) {\n'
                '\t\treturn true;\n'
                '\t}\n'
                '\tuint32_t primary = annibale_bt_uart_pick_high_baud(requested);\n'
                '\tif (primary <= BT_BAUD) {\n'
                '\t\treturn true;\n'
                '\t}\n'
                '\tuint32_t soc = chip.soc;\n'
                '\tuint16_t rom = chip.rom;\n'
                '\tuint32_t rates[2] = { primary, 0 };\n'
                '\tunsigned nrates = 1;\n'
                '\tuint32_t alt = primary == BT_BAUD_3200000 ? BT_BAUD_HIGH : BT_BAUD_3200000;\n'
                '\tif (annibale_bt_uart_pick_high_baud(alt) == alt) {\n'
                '\t\trates[nrates++] = alt;\n'
                '\t}\n'
                '\tbool first_try = true;\n'
                '\tfor (unsigned r = 0; r < nrates; r++) {\n'
                '\t\tbool peri_modes[2] = { bt_use_gng, false };\n'
                '\t\tunsigned nmodes = bt_use_gng ? 2u : 1u;\n'
                '\t\tfor (unsigned m = 0; m < nmodes; m++) {\n'
                '\t\t\tif (!first_try && !reset_to_rom_115200()) {\n'
                '\t\t\t\tbt_say("bt: stop: ROM reset failed during baud fallback\\n");\n'
                '\t\t\t\treturn false;\n'
                '\t\t\t}\n'
                '\t\t\tfirst_try = false;\n'
                '\t\t\tif (try_set_download_rate(rates[r], peri_modes[m], soc, rom)) {\n'
                '\t\t\t\treturn true;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}\n'
                '\tbt_say("bt: high-baud switch exhausted; resetting ROM to 115200 baud fallback\\n");\n'
                '\tif (!reset_to_rom_115200()) {\n'
                '\t\tbt_say("bt: stop: ROM did not recover at 115200 baud\\n");\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\treturn true;\n'
                '}\n'
                '\n'
                'static void\n'
                'bring_up(uint32_t steps)\n'
                '{\n'
                '\tuint8_t ev[64], addr[6] = { 0 };\n'
                '\tchar patch[32], nvm_used[32] = "";\n'
                '\tuint32_t n, manufacturer = 0, devices;\n'
                '\tstatic const uint8_t logging_off[2] = { 0x14, 0x00 };\n'
                '\n'
                '\tsnprintf(patch, sizeof(patch), "gngbtfw%02x.mbn", chip.rom_ver);\n'
                '\tuint64_t patch_sz = 0;\n'
                '\tif (annibale_image_file("fw", patch, &patch_sz, NULL) != NULL) {\n'
                '\t\tbt_use_gng = true;\n'
                '\t} else {\n'
                '\t\tbt_use_gng = false;\n'
                '\t\tsnprintf(patch, sizeof(patch), "hmtbtfw%02x.tlv", chip.rom_ver);\n'
                '\t}\n'
                '\tif (!select_download_rate()) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tif (!download(patch, false)) {\n'
                '\t\treturn;\n'
                '\t}',
            ),
        ],
        "bixi-wcn7860-bt-hci",
    )

    # 23. WCN7860 Bluetooth IBS disable (bt_no_ibs=1): bixi DTS specifies qcom,no-inband-sleep / qcom,no-deep-sleep;
    #     prevent annibale_bt_sleep.inc from sending 0xFE/0xFD or stopping SE14 RX when bt_no_ibs=1.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_bt_sleep.inc"),
        [
            (
                'static bool ibs_resting;                /* the receiver is stopped, the pin armed */',
                'static bool ibs_resting;                /* the receiver is stopped, the pin armed */\n'
                'static bool ibs_disabled;               /* bt_no_ibs=1 (bixi WCN7860 qcom,no-inband-sleep) */',
            ),
            (
                'static void\n'
                'ibs_note(void)\n'
                '{\n'
                '\tbool resting = __atomic_load_n(&ibs_resting, __ATOMIC_ACQUIRE);',
                'static void\n'
                'ibs_note(void)\n'
                '{\n'
                '\tif (ibs_disabled) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tbool resting = __atomic_load_n(&ibs_resting, __ATOMIC_ACQUIRE);',
            ),
            (
                '\tcase IBS_SLEEP_IND:\n'
                '\t\tibs_said.chip_sleeps++;\n'
                '\t\t__atomic_store_n(&ibs_called, 0, __ATOMIC_RELEASE);\n'
                '\t\tannibale_bt_chip_sends = *asked = false;\n'
                '\t\tbreak;',
                '\tcase IBS_SLEEP_IND:\n'
                '\t\tibs_said.chip_sleeps++;\n'
                '\t\t__atomic_store_n(&ibs_called, 0, __ATOMIC_RELEASE);\n'
                '\t\t*asked = false;\n'
                '\t\tif (!ibs_disabled) {\n'
                '\t\t\tannibale_bt_chip_sends = false;\n'
                '\t\t}\n'
                '\t\tbreak;',
            ),
            (
                'static void\n'
                'bt_wake_locked(void)\n'
                '{\n'
                '\tconst uint8_t wake = IBS_WAKE_IND;\n'
                '\tuint64_t began = mach_absolute_time(), us;',
                'static void\n'
                'bt_wake_locked(void)\n'
                '{\n'
                '\tif (ibs_disabled) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tconst uint8_t wake = IBS_WAKE_IND;\n'
                '\tuint64_t began = mach_absolute_time(), us;',
            ),
            (
                'static uint64_t\n'
                'ibs_tend(void)\n'
                '{\n'
                '\tconst uint8_t sleep = IBS_SLEEP_IND;\n'
                '\tuint64_t now = mach_absolute_time(), next = 0;',
                'static uint64_t\n'
                'ibs_tend(void)\n'
                '{\n'
                '\tif (ibs_disabled) {\n'
                '\t\treturn ibs_in(IBS_LOOK_MS);\n'
                '\t}\n'
                '\tconst uint8_t sleep = IBS_SLEEP_IND;\n'
                '\tuint64_t now = mach_absolute_time(), next = 0;',
            ),
            (
                'static void\n'
                'ibs_start(void)\n'
                '{\n'
                '\tibs_host_until = ibs_in(IBS_FIRST_MS);\n'
                '\tibs_note();\n'
                '\t(void)annibale_wake_pin_setup(&ibs_pin);\n'
                '}',
                'static void\n'
                'ibs_start(void)\n'
                '{\n'
                '\tuint32_t no_ibs = 0;\n'
                '\n'
                '\t(void)PE_parse_boot_argn("bt_no_ibs", &no_ibs, sizeof(no_ibs));\n'
                '\tif (no_ibs != 0) {\n'
                '\t\tibs_disabled = true;\n'
                '\t\tibs_host = IBS_AWAKE;\n'
                '\t\tannibale_bt_chip_sends = true;\n'
                '\t\tannibale_busy(ANNIBALE_BUSY_BLUETOOTH, true);\n'
                '\t\tbt_say("bt: in-band sleep disabled (bt_no_ibs=1)\\n");\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tibs_host_until = ibs_in(IBS_FIRST_MS);\n'
                '\tibs_note();\n'
                '\t(void)annibale_wake_pin_setup(&ibs_pin);\n'
                '}',
            ),
        ],
        "bixi-wcn7860-bt-sleep-no-ibs",
    )

    # 24. WCN7860 Bluetooth iOS H4 pump: skip 0x34 Peri response packets cleanly and accept 3.2 Mbps (0x11) VSC baud.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_bt_ios.c"),
        [
            (
                '\t\t\tif (bt_h4_type == 0x04 && bt_h4_hdr_pos == 2) { bt_h4_rem = b; bt_h4_type = 0; }\n'
                '\t\t\telse if (bt_h4_type == 0x02 && bt_h4_hdr_pos == 3) { bt_h4_len_lo = b; }\n'
                '\t\t\telse if (bt_h4_type == 0x02 && bt_h4_hdr_pos == 4) { bt_h4_rem = bt_h4_len_lo | ((uint32_t)b << 8); bt_h4_type = 0; }\n'
                '\t\t\telse if (bt_h4_type == 0x03 && bt_h4_hdr_pos == 3) { bt_h4_rem = b; bt_h4_type = 0; }',
                '\t\t\tif ((bt_h4_type == 0x04 || bt_h4_type == 0x34) && bt_h4_hdr_pos == 2) { bt_h4_rem = b; bt_h4_type = 0; }\n'
                '\t\t\telse if (bt_h4_type == 0x02 && bt_h4_hdr_pos == 3) { bt_h4_len_lo = b; }\n'
                '\t\t\telse if (bt_h4_type == 0x02 && bt_h4_hdr_pos == 4) { bt_h4_rem = bt_h4_len_lo | ((uint32_t)b << 8); bt_h4_type = 0; }\n'
                '\t\t\telse if (bt_h4_type == 0x03 && bt_h4_hdr_pos == 3) { bt_h4_rem = b; bt_h4_type = 0; }',
            ),
            (
                '\t\tif (b == 0x04 || b == 0x02 || b == 0x03) {\n'
                '\t\t\tif (ring_full) break;\n'
                '\t\t\tconsumed++;\n'
                '\t\t\tif (!bt_h4_discard) bt_ring[bt_ring_staged++ % BT_RING] = b;\n'
                '\t\t\tbt_h4_type = b;\n'
                '\t\t\tbt_h4_hdr_pos = 0;\n'
                '\t\t\tcontinue;\n'
                '\t\t}',
                '\t\tif (b == 0x34) {\n'
                '\t\t\t/* WCN7860 peri response packet (3-byte hdr + payload): discard whole frame cleanly. */\n'
                '\t\t\tconsumed++;\n'
                '\t\t\tbt_h4_discard = true;\n'
                '\t\t\tbt_h4_type = b;\n'
                '\t\t\tbt_h4_hdr_pos = 0;\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tif (b == 0x04 || b == 0x02 || b == 0x03) {\n'
                '\t\t\tif (ring_full) break;\n'
                '\t\t\tconsumed++;\n'
                '\t\t\tif (!bt_h4_discard) bt_ring[bt_ring_staged++ % BT_RING] = b;\n'
                '\t\t\tbt_h4_type = b;\n'
                '\t\t\tbt_h4_hdr_pos = 0;\n'
                '\t\t\tcontinue;\n'
                '\t\t}',
            ),
            (
                '\tif (packet[1] == 0x48 && packet[2] == 0xfc) {\n'
                '\t\tif (n != 5 || (packet[4] != QCA_BAUDRATE_115200 && packet[4] != QCA_BAUDRATE_3000000)) {\n'
                '\t\t\treturn -EINVAL;\n'
                '\t\t}\n'
                '\t\tuint32_t baud = packet[4] == QCA_BAUDRATE_3000000 ? BT_BAUD_HIGH : BT_BAUD;\n'
                '\t\treturn bt_change_baud(packet, n, baud);\n'
                '\t}',
                '\tif (packet[1] == 0x48 && packet[2] == 0xfc) {\n'
                '\t\tif (n != 5 || (packet[4] != QCA_BAUDRATE_115200 && packet[4] != QCA_BAUDRATE_3000000 &&\n'
                '\t\t    packet[4] != QCA_BAUDRATE_3200000)) {\n'
                '\t\t\treturn -EINVAL;\n'
                '\t\t}\n'
                '\t\tuint32_t baud = packet[4] == QCA_BAUDRATE_3200000 ? BT_BAUD_3200000 :\n'
                '\t\t    (packet[4] == QCA_BAUDRATE_3000000 ? BT_BAUD_HIGH : BT_BAUD);\n'
                '\t\treturn bt_change_baud(packet, n, baud);\n'
                '\t}',
            ),
        ],
        "bixi-wcn7860-bt-ios-peri-and-3200k",
    )

    # 13. bixi Stage 4.0 Cellular (MPSS + IPA): prioritize Slot B (OS4.0.4.0 modem_b / modemfirmware_b)
    #     and support both FAT16 and FAT32 modem/firmware partitions (512B/4096B sectors + LFN).
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_ufs_rw.inc"),
        [
            (
                'static bool\n'
                'ufs_fat16_lookup(const char *part, uint32_t fat_off, uint32_t root_off, uint32_t root_sz, uint32_t data_off,\n'
                '    uint32_t csize, uint8_t *sec, uint16_t dir_clus, const char *name, bool want_dir, uint16_t *clus, uint32_t *size)\n'
                '{\n'
                '\tchar target11[11], lfn[256] = { 0 };\n'
                '\tbool has_83 = ufs_fat83_name(name, target11);\n'
                '\tuint16_t cur = dir_clus;\n'
                '\n'
                '\tfor (unsigned hop = 0; hop < 4096; hop++) {\n'
                '\t\tuint64_t base = dir_clus == 0 ? root_off : data_off + (uint64_t)(cur - 2u) * csize;\n'
                '\t\tuint32_t span = dir_clus == 0 ? root_sz : csize;\n'
                '\n'
                '\t\tfor (uint32_t off = 0; off < span; off += 4096) {\n'
                '\t\t\tuint32_t ask = span - off > 4096 ? 4096 : span - off;\n'
                '\t\t\tif (annibale_ufs_part_read(part, base + off, sec, ask) != 0) return false;\n'
                '\t\t\tfor (uint32_t e = 0; e < ask; e += 32) {\n'
                '\t\t\t\tif (sec[e] == 0x00) return false;\n'
                '\t\t\t\tif (sec[e] == 0xe5) { lfn[0] = \'\\0\'; continue; }\n'
                '\t\t\t\tif (sec[e + 11] == 0x0f) { ufs_lfn_feed(sec + e, lfn); continue; }\n'
                '\t\t\t\tif ((sec[e + 11] & 0x08) == 0 && ((sec[e + 11] & 0x10) != 0) == want_dir &&\n'
                '\t\t\t\t    ((has_83 && memcmp(sec + e, target11, 11) == 0) || (lfn[0] != \'\\0\' && ufs_lfn_eq(lfn, name)))) {\n'
                '\t\t\t\t\t*clus = (uint16_t)(sec[e + 26] | (sec[e + 27] << 8));\n'
                '\t\t\t\t\tmemcpy(size, sec + e + 28, 4);\n'
                '\t\t\t\t\treturn true;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tlfn[0] = \'\\0\';\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tif (dir_clus == 0) return false;\n'
                '\t\tuint8_t fe[2];\n'
                '\t\tif (annibale_ufs_part_read(part, fat_off + (uint32_t)cur * 2u, fe, 2) != 0) return false;\n'
                '\t\tcur = (uint16_t)(fe[0] | (fe[1] << 8));\n'
                '\t\tif (cur < 2 || cur >= 0xfff8) return false;\n'
                '\t}\n'
                '\treturn false;\n'
                '}\n'
                '\n'
                '/*\n'
                ' * A file of the modem firmware volume by its path from the volume\'s root, components separated by\n'
                ' * \'/\': its size, and its bytes when dst_buf is given. The first of the four partitions that has it.\n'
                ' */\n'
                'typedef bool (*annibale_fat16_sink_t)(void *ctx, uint64_t offset, const uint8_t *data, uint32_t len);\n'
                '\n'
                'static bool\n'
                'ufs_fat16_path_read_impl(const char *path, uint64_t *size_out, volatile void *dst_buf, uint64_t dst_cap,\n'
                '    annibale_fat16_sink_t sink, void *sink_ctx)\n'
                '{\n'
                '\tstatic const char *const parts[4] = {\n'
                '\t\t"modem_a", "modemfirmware_a", "modem_b", "modemfirmware_b"\n'
                '\t};\n'
                '\n'
                '\tuint8_t *sec = kalloc_data(8192, Z_WAITOK);\n'
                '\tif (sec == NULL) return false;\n'
                '\n'
                '\tfor (unsigned p = 0; p < 4; p++) {\n'
                '\t\tif (annibale_ufs_part_read(parts[p], 0, sec, 512) != 0) continue;\n'
                '\t\tuint16_t bps = (uint16_t)(sec[11] | (sec[12] << 8));\n'
                '\t\tuint8_t spc = sec[13];\n'
                '\t\tuint16_t rsvd = (uint16_t)(sec[14] | (sec[15] << 8));\n'
                '\t\tuint8_t nfats = sec[16];\n'
                '\t\tuint16_t root_ents = (uint16_t)(sec[17] | (sec[18] << 8));\n'
                '\t\tuint16_t spf = (uint16_t)(sec[22] | (sec[23] << 8));\n'
                '\t\tif ((bps != 512 && bps != 4096) || spc == 0 || nfats == 0 || root_ents == 0 || spf == 0) continue;\n'
                '\n'
                '\t\tuint32_t fat_off = (uint32_t)rsvd * bps;\n'
                '\t\tuint32_t root_off = fat_off + (uint32_t)nfats * spf * bps;\n'
                '\t\tuint32_t root_sz = (uint32_t)root_ents * 32u;\n'
                '\t\tuint32_t data_off = root_off + ((root_sz + bps - 1u) & ~(bps - 1u));\n'
                '\t\tuint32_t csize = (uint32_t)spc * bps;\n'
                '\n'
                '\t\tuint16_t file_clus = 0, cur;\n'
                '\t\tuint32_t file_sz = 0;\n'
                '\t\tbool found = true;\n'
                '\t\tfor (const char *at = path; found && *at != \'\\0\';) {\n'
                '\t\t\tchar name[256];\n'
                '\t\t\tsize_t n = 0;\n'
                '\n'
                '\t\t\twhile (at[n] != \'\\0\' && at[n] != \'/\') n++;\n'
                '\t\t\tif (n == 0 || n >= sizeof(name)) { found = false; break; }\n'
                '\t\t\tmemcpy(name, at, n);\n'
                '\t\t\tname[n] = \'\\0\';\n'
                '\t\t\tfound = ufs_fat16_lookup(parts[p], fat_off, root_off, root_sz, data_off, csize, sec, file_clus, name,\n'
                '\t\t\t    at[n] == \'/\', &file_clus, &file_sz) && file_clus >= 2;\n'
                '\t\t\tat += n + (at[n] == \'/\' ? 1u : 0u);\n'
                '\t\t}\n'
                '\t\tif (!found || file_sz == 0) continue;\n'
                '\t\tif (size_out != NULL) *size_out = file_sz;\n'
                '\t\tif (dst_buf == NULL && sink == NULL) {\n'
                '\t\t\tkfree_data(sec, 8192);\n'
                '\t\t\treturn true;\n'
                '\t\t}\n'
                '\t\tif (file_sz > dst_cap) break;\n'
                '\n'
                '\t\tuint32_t rem = file_sz, written = 0;\n'
                '\t\tuint32_t io_cap = 262144u;\n'
                '\t\tuint8_t *io_buf = kalloc_data(io_cap, Z_WAITOK);\n'
                '\t\tif (io_buf == NULL) {\n'
                '\t\t\tio_buf = sec;\n'
                '\t\t\tio_cap = 4096u;\n'
                '\t\t}\n'
                '\t\tuint8_t *fat_sec = sec + 4096;\n'
                '\t\tuint32_t fat_sec_base = UINT32_MAX;\n'
                '\t\tcur = file_clus;\n'
                '\t\tvolatile uint8_t *out = (volatile uint8_t *)dst_buf;\n'
                '\t\tfor (unsigned hop = 0; hop < 65536 && rem > 0 && cur >= 2 && cur < 0xfff8; hop++) {\n'
                '\t\t\tuint32_t run = 1;\n'
                '\t\t\tuint16_t nxt = cur;\n'
                '\t\t\tbool run_broke = false;\n'
                '\t\t\twhile (rem > run * csize && run < 256) {\n'
                '\t\t\t\tuint32_t ent_off = fat_off + (uint32_t)nxt * 2u;\n'
                '\t\t\t\tuint32_t aligned = ent_off & ~4095u;\n'
                '\t\t\t\tif (aligned != fat_sec_base) {\n'
                '\t\t\t\t\tif (annibale_ufs_part_read(parts[p], aligned, fat_sec, 4096) != 0) break;\n'
                '\t\t\t\t\tfat_sec_base = aligned;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tuint32_t idx = ent_off - aligned;\n'
                '\t\t\t\tuint16_t c2 = (uint16_t)(fat_sec[idx] | (fat_sec[idx + 1] << 8));\n'
                '\t\t\t\tif (c2 != nxt + 1) {\n'
                '\t\t\t\t\tnxt = c2;\n'
                '\t\t\t\t\trun_broke = true;\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tnxt = c2;\n'
                '\t\t\t\trun++;\n'
                '\t\t\t}\n'
                '\t\t\tif (!run_broke) {\n'
                '\t\t\t\tuint32_t ent_off = fat_off + (uint32_t)nxt * 2u;\n'
                '\t\t\t\tuint32_t aligned = ent_off & ~4095u;\n'
                '\t\t\t\tif (aligned != fat_sec_base &&\n'
                '\t\t\t\t    annibale_ufs_part_read(parts[p], aligned, fat_sec, 4096) == 0) {\n'
                '\t\t\t\t\tfat_sec_base = aligned;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tif (aligned == fat_sec_base) {\n'
                '\t\t\t\t\tuint32_t idx = ent_off - aligned;\n'
                '\t\t\t\t\tnxt = (uint16_t)(fat_sec[idx] | (fat_sec[idx + 1] << 8));\n'
                '\t\t\t\t} else {\n'
                '\t\t\t\t\tnxt = 0xffff;\n'
                '\t\t\t\t}\n'
                '\t\t\t}',
                'static bool\n'
                'ufs_fat16_lookup(const char *part, uint64_t fat_off, uint64_t root_off, uint32_t root_sz, uint64_t data_off,\n'
                '    uint32_t csize, bool is_fat32, uint8_t *sec, uint32_t dir_clus, const char *name, bool want_dir,\n'
                '    uint32_t *clus, uint32_t *size)\n'
                '{\n'
                '\tchar target11[11], lfn[256] = { 0 };\n'
                '\tbool has_83 = ufs_fat83_name(name, target11);\n'
                '\tuint32_t cur = dir_clus;\n'
                '\tuint32_t eoc = is_fat32 ? 0x0ffffff8u : 0xfff8u;\n'
                '\n'
                '\tfor (unsigned hop = 0; hop < 4096; hop++) {\n'
                '\t\tbool fixed_root = (!is_fat32 && dir_clus == 0u);\n'
                '\t\tif (!fixed_root && cur < 2u) return false;\n'
                '\t\tuint64_t base = fixed_root ? root_off : data_off + (uint64_t)(cur - 2u) * csize;\n'
                '\t\tuint32_t span = fixed_root ? root_sz : csize;\n'
                '\n'
                '\t\tfor (uint32_t off = 0; off < span; off += 4096) {\n'
                '\t\t\tuint32_t ask = span - off > 4096 ? 4096 : span - off;\n'
                '\t\t\tif (annibale_ufs_part_read(part, base + off, sec, ask) != 0) return false;\n'
                '\t\t\tfor (uint32_t e = 0; e < ask; e += 32) {\n'
                '\t\t\t\tif (sec[e] == 0x00) return false;\n'
                '\t\t\t\tif (sec[e] == 0xe5) { lfn[0] = \'\\0\'; continue; }\n'
                '\t\t\t\tif (sec[e + 11] == 0x0f) { ufs_lfn_feed(sec + e, lfn); continue; }\n'
                '\t\t\t\tif ((sec[e + 11] & 0x08) == 0 && ((sec[e + 11] & 0x10) != 0) == want_dir &&\n'
                '\t\t\t\t    ((has_83 && memcmp(sec + e, target11, 11) == 0) || (lfn[0] != \'\\0\' && ufs_lfn_eq(lfn, name)))) {\n'
                '\t\t\t\t\tuint32_t lo = (uint32_t)sec[e + 26] | ((uint32_t)sec[e + 27] << 8);\n'
                '\t\t\t\t\tuint32_t hi = is_fat32 ? ((uint32_t)sec[e + 20] | ((uint32_t)sec[e + 21] << 8)) : 0u;\n'
                '\t\t\t\t\t*clus = (lo | (hi << 16)) & (is_fat32 ? 0x0fffffffu : 0xffffu);\n'
                '\t\t\t\t\tmemcpy(size, sec + e + 28, 4);\n'
                '\t\t\t\t\treturn true;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tlfn[0] = \'\\0\';\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tif (fixed_root) return false;\n'
                '\t\tif (is_fat32) {\n'
                '\t\t\tuint8_t fe[4];\n'
                '\t\t\tif (annibale_ufs_part_read(part, fat_off + (uint64_t)cur * 4u, fe, 4) != 0) return false;\n'
                '\t\t\tcur = ((uint32_t)fe[0] | ((uint32_t)fe[1] << 8) | ((uint32_t)fe[2] << 16) | ((uint32_t)fe[3] << 24)) & 0x0fffffffu;\n'
                '\t\t} else {\n'
                '\t\t\tuint8_t fe[2];\n'
                '\t\t\tif (annibale_ufs_part_read(part, fat_off + (uint64_t)cur * 2u, fe, 2) != 0) return false;\n'
                '\t\t\tcur = (uint32_t)fe[0] | ((uint32_t)fe[1] << 8);\n'
                '\t\t}\n'
                '\t\tif (cur < 2u || cur >= eoc) return false;\n'
                '\t}\n'
                '\treturn false;\n'
                '}\n'
                '\n'
                '/*\n'
                ' * A file of the modem firmware volume by its path from the volume\'s root, components separated by\n'
                ' * \'/\': its size, and its bytes when dst_buf is given. bixi prefers Slot B (stock OS4.0.4.0) first\n'
                ' * and supports both FAT16 and FAT32 firmware partitions.\n'
                ' */\n'
                'typedef bool (*annibale_fat16_sink_t)(void *ctx, uint64_t offset, const uint8_t *data, uint32_t len);\n'
                '\n'
                'static uint32_t\n'
                'ufs_fat_next_cluster(const char *part, uint64_t fat_off, bool is_fat32, uint32_t cur,\n'
                '    uint8_t *fat_sec, uint64_t *fat_sec_base)\n'
                '{\n'
                '\tuint64_t ent_off = fat_off + (uint64_t)cur * (is_fat32 ? 4u : 2u);\n'
                '\tuint64_t aligned = ent_off & ~4095ULL;\n'
                '\tif (aligned != *fat_sec_base) {\n'
                '\t\tif (annibale_ufs_part_read(part, aligned, fat_sec, 4096) != 0) {\n'
                '\t\t\treturn 0x0fffffffu;\n'
                '\t\t}\n'
                '\t\t*fat_sec_base = aligned;\n'
                '\t}\n'
                '\tuint32_t idx = (uint32_t)(ent_off - aligned);\n'
                '\tif (is_fat32) {\n'
                '\t\treturn ((uint32_t)fat_sec[idx] | ((uint32_t)fat_sec[idx + 1] << 8) |\n'
                '\t\t    ((uint32_t)fat_sec[idx + 2] << 16) | ((uint32_t)fat_sec[idx + 3] << 24)) & 0x0fffffffu;\n'
                '\t}\n'
                '\treturn (uint32_t)fat_sec[idx] | ((uint32_t)fat_sec[idx + 1] << 8);\n'
                '}\n'
                '\n'
                'static bool\n'
                'ufs_fat16_path_read_impl(const char *path, uint64_t *size_out, volatile void *dst_buf, uint64_t dst_cap,\n'
                '    annibale_fat16_sink_t sink, void *sink_ctx)\n'
                '{\n'
                '\tstatic const char *const parts[4] = {\n'
                '\t\t"modem_b", "modemfirmware_b", "modem_a", "modemfirmware_a"\n'
                '\t};\n'
                '\tstatic uint8_t bixi_fw_logged_mask;\n'
                '\n'
                '\tuint8_t *sec = kalloc_data(8192, Z_WAITOK);\n'
                '\tif (sec == NULL) return false;\n'
                '\n'
                '\tfor (unsigned p = 0; p < 4; p++) {\n'
                '\t\tif (annibale_ufs_part_read(parts[p], 0, sec, 512) != 0) continue;\n'
                '\t\tuint16_t bps = (uint16_t)(sec[11] | (sec[12] << 8));\n'
                '\t\tuint8_t spc = sec[13];\n'
                '\t\tuint16_t rsvd = (uint16_t)(sec[14] | (sec[15] << 8));\n'
                '\t\tuint8_t nfats = sec[16];\n'
                '\t\tuint16_t root_ents = (uint16_t)(sec[17] | (sec[18] << 8));\n'
                '\t\tuint16_t spf16 = (uint16_t)(sec[22] | (sec[23] << 8));\n'
                '\t\tif ((bps != 512 && bps != 4096) || spc == 0 || nfats == 0 || rsvd == 0) continue;\n'
                '\n'
                '\t\tbool is_fat32 = (root_ents == 0 && spf16 == 0);\n'
                '\t\tuint32_t spf = spf16;\n'
                '\t\tuint32_t root_clus = 0u;\n'
                '\t\tif (is_fat32) {\n'
                '\t\t\tmemcpy(&spf, sec + 36, 4);\n'
                '\t\t\tmemcpy(&root_clus, sec + 44, 4);\n'
                '\t\t\troot_clus &= 0x0fffffffu;\n'
                '\t\t\tif (spf == 0 || root_clus < 2u) continue;\n'
                '\t\t} else if (root_ents == 0 || spf == 0) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\n'
                '\t\tuint64_t fat_off = (uint64_t)rsvd * bps;\n'
                '\t\tuint64_t root_off = fat_off + (uint64_t)nfats * spf * bps;\n'
                '\t\tuint32_t root_sz = is_fat32 ? 0u : (uint32_t)root_ents * 32u;\n'
                '\t\tuint64_t data_off = root_off + (is_fat32 ? 0ULL : (((uint64_t)root_sz + bps - 1ULL) & ~(uint64_t)(bps - 1u)));\n'
                '\t\tuint32_t csize = (uint32_t)spc * bps;\n'
                '\t\tuint32_t eoc = is_fat32 ? 0x0ffffff8u : 0xfff8u;\n'
                '\n'
                '\t\tuint32_t file_clus = root_clus, cur;\n'
                '\t\tuint32_t file_sz = 0;\n'
                '\t\tbool found = true;\n'
                '\t\tfor (const char *at = path; found && *at != \'\\0\';) {\n'
                '\t\t\tchar name[256];\n'
                '\t\t\tsize_t n = 0;\n'
                '\n'
                '\t\t\twhile (at[n] != \'\\0\' && at[n] != \'/\') n++;\n'
                '\t\t\tif (n == 0 || n >= sizeof(name)) { found = false; break; }\n'
                '\t\t\tmemcpy(name, at, n);\n'
                '\t\t\tname[n] = \'\\0\';\n'
                '\t\t\tfound = ufs_fat16_lookup(parts[p], fat_off, root_off, root_sz, data_off, csize, is_fat32, sec,\n'
                '\t\t\t    file_clus, name, at[n] == \'/\', &file_clus, &file_sz) && file_clus >= 2u;\n'
                '\t\t\tat += n + (at[n] == \'/\' ? 1u : 0u);\n'
                '\t\t}\n'
                '\t\tif (!found || file_sz == 0) continue;\n'
                '\t\t{\n'
                '\t\t\tuint8_t bit = 0;\n'
                '\t\t\tif (strcmp(path, "image/modem.mdt") == 0) bit = 1u << 0;\n'
                '\t\t\telse if (strcmp(path, "image/modem_dtb.mdt") == 0) bit = 1u << 1;\n'
                '\t\t\telse if (strcmp(path, "image/ipa_fws.mdt") == 0) bit = 1u << 2;\n'
                '\t\t\telse if (strcmp(path, "image/adsp.mdt") == 0) bit = 1u << 3;\n'
                '\t\t\tif (bit != 0 && (bixi_fw_logged_mask & bit) == 0) {\n'
                '\t\t\t\tbixi_fw_logged_mask |= bit;\n'
                '\t\t\t\tprintf("ufs: fw \'%s\' matched on %s (%s, %u bytes)\\n",\n'
                '\t\t\t\t    path, parts[p], is_fat32 ? "FAT32" : "FAT16", file_sz);\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tif (size_out != NULL) *size_out = file_sz;\n'
                '\t\tif (dst_buf == NULL && sink == NULL) {\n'
                '\t\t\tkfree_data(sec, 8192);\n'
                '\t\t\treturn true;\n'
                '\t\t}\n'
                '\t\tif (file_sz > dst_cap) break;\n'
                '\n'
                '\t\tuint32_t rem = file_sz, written = 0;\n'
                '\t\tuint32_t io_cap = 262144u;\n'
                '\t\tuint8_t *io_buf = kalloc_data(io_cap, Z_WAITOK);\n'
                '\t\tif (io_buf == NULL) {\n'
                '\t\t\tio_buf = sec;\n'
                '\t\t\tio_cap = 4096u;\n'
                '\t\t}\n'
                '\t\tuint8_t *fat_sec = sec + 4096;\n'
                '\t\tuint64_t fat_sec_base = UINT64_MAX;\n'
                '\t\tcur = file_clus;\n'
                '\t\tvolatile uint8_t *out = (volatile uint8_t *)dst_buf;\n'
                '\t\tfor (unsigned hop = 0; hop < 65536 && rem > 0 && cur >= 2u && cur < eoc; hop++) {\n'
                '\t\t\tuint32_t run = 1;\n'
                '\t\t\tuint32_t nxt = cur;\n'
                '\t\t\tbool run_broke = false;\n'
                '\t\t\twhile (rem > run * csize && run < 256) {\n'
                '\t\t\t\tuint32_t c2 = ufs_fat_next_cluster(parts[p], fat_off, is_fat32, nxt, fat_sec, &fat_sec_base);\n'
                '\t\t\t\tif (c2 != nxt + 1u) {\n'
                '\t\t\t\t\tnxt = c2;\n'
                '\t\t\t\t\trun_broke = true;\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tnxt = c2;\n'
                '\t\t\t\trun++;\n'
                '\t\t\t}\n'
                '\t\t\tif (!run_broke) {\n'
                '\t\t\t\tnxt = ufs_fat_next_cluster(parts[p], fat_off, is_fat32, nxt, fat_sec, &fat_sec_base);\n'
                '\t\t\t}',
            ),
            (
                '\t\t\t\tif (annibale_ufs_part_read(parts[p], disk_off + off, io_buf, ask) != 0) {\n'
                '\t\t\t\t\trem = 1;\n'
                '\t\t\t\t\tcur = 0xffff;\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tif (sink != NULL) {\n'
                '\t\t\t\t\tif (!sink(sink_ctx, (uint64_t)written + off, io_buf, ask)) {\n'
                '\t\t\t\t\t\trem = 1;\n'
                '\t\t\t\t\t\tcur = 0xffff;\n'
                '\t\t\t\t\t\tbreak;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tcontinue;\n'
                '\t\t\t\t}',
                '\t\t\t\tif (annibale_ufs_part_read(parts[p], disk_off + off, io_buf, ask) != 0) {\n'
                '\t\t\t\t\trem = 1;\n'
                '\t\t\t\t\tcur = 0x0fffffffu;\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tif (sink != NULL) {\n'
                '\t\t\t\t\tif (!sink(sink_ctx, (uint64_t)written + off, io_buf, ask)) {\n'
                '\t\t\t\t\t\trem = 1;\n'
                '\t\t\t\t\t\tcur = 0x0fffffffu;\n'
                '\t\t\t\t\t\tbreak;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tcontinue;\n'
                '\t\t\t\t}',
            ),
            (
                '\t\t\tif (cur == 0xffff) break;',
                '\t\t\tif (cur >= eoc) break;',
            ),
        ],
        "bixi-ufs-slot-b-fat32-modem-fw",
    )

    # 30. Stage 4.1: Fix IPA 5.5 POWER failure (stop=5) on bixi when ufs_native falls back to ufs=2.
    #     On K90, annibale_ufshc_power.inc pre-registers MC0/SH0/SH1/SN0/CN0 in rpmh_requests[].
    #     On bixi under PABL-FB UEFI, native UFS is not used, so SH1/SN0/CN0 have addr==0 when
    #     annibale_rpmh_ipa_icc_active() runs. Upstream returned NOT_SUBMITTED on addr==0 for
    #     required BCMs, stalling IPA at IPA_STOP_POWER (stop=5) and breaking QMI 0x31 / WDS.
    #     Safely allocate distinct slots for uninitialized required BCMs (preserving mask & keepalive
    #     semantics matching K90/Linux sm8750.c) and atomically roll back newly allocated slots if
    #     the table is full or TCS submission fails.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_rpmh.c"),
        [
            (
                '\tuint32_t addresses[count_bcms], addresses_to_send[count_bcms], values[count_bcms];\n'
                '\tstruct rpmh_request *requests[count_bcms];\n'
                '\tstruct rpmh_ipa_vote votes[count_bcms];\n'
                '\tunsigned count = 0;\n'
                '\tuint32_t wait_mask = 0;\n'
                '\tuint8_t last_vcd = 0;\n'
                '\tenum rpmh_tcs_result result = RPMH_TCS_NOT_SUBMITTED;\n'
                '\n'
                '\tfor (unsigned i = 0; i < count_bcms; i++) {\n'
                '\t\tconst uint8_t *data = NULL;\n'
                '\t\tuint32_t len = 0;\n'
                '\t\taddresses[i] = annibale_cmd_db_lookup(bcms[i].name, &data, &len);\n'
                '\t\tif (((addresses[i] >> 16) & 7u) != 5u || data == NULL || len != 8u || data[6] != bcms[i].vcd) {\n'
                '\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t}\n'
                '\t\tif (i == mc0_index && data[4] == 0 && data[5] == 0) {\n'
                '\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t}\n'
                '\t\tfor (unsigned j = 0; j < i; j++) {\n'
                '\t\t\tif (addresses[j] == addresses[i]) {\n'
                '\t\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\tuint32_t mc0_peak = 0;\n'
                '\tif (acquire) {\n'
                '\t\t/* llcc_to_ebi1, 1,300,000 kB/s peak. SLAVE_EBI1 is 4 bytes wide. */\n'
                '\t\tmc0_peak = annibale_rpmh_bcm_kbps("MC0", 1300000u, 4u);\n'
                '\t\tif (mc0_peak == 0) {\n'
                '\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\tlck_mtx_lock(&annibale_rpmh_request_lock);\n'
                '\tfor (unsigned i = 0; i < count_bcms; i++) {\n'
                '\t\tstruct rpmh_request *request = rpmh_request_of(addresses[i]);\n'
                '\t\tif (request == NULL || request->addr == 0) {\n'
                '\t\t\t/* A firmware vote can precede our first locally managed request. */\n'
                '\t\t\tif (bcms[i].kind == RPMH_IPA_NONE) {\n'
                '\t\t\t\tcontinue;\n'
                '\t\t\t}\n'
                '\t\t\tgoto out;\n'
                '\t\t}\n'
                '\t\tstruct rpmh_request updated = *request;\n'
                '\t\tupdated.ipa = (struct rpmh_ipa_vote){ 0 };\n'
                '\t\tif (acquire) {\n'
                '\t\t\tupdated.ipa.kind = bcms[i].kind;\n'
                '\t\t\tupdated.ipa.y = i == mc0_index ? mc0_peak : bcms[i].kind == RPMH_IPA_MASK;\n'
                '\t\t}\n'
                '\t\tif (count != 0 && bcms[i].vcd != last_vcd) {\n'
                '\t\t\tvalues[count - 1u] |= BCM_CMD_COMMIT;\n'
                '\t\t\twait_mask |= 1u << (count - 1u);\n'
                '\t\t}\n'
                '\t\tlast_vcd = bcms[i].vcd;\n'
                '\t\taddresses_to_send[count] = addresses[i];\n'
                '\t\tvalues[count] = rpmh_bcm_value(&updated);\n'
                '\t\trequests[count] = request;\n'
                '\t\tvotes[count++] = updated.ipa;\n'
                '\t}\n'
                '\tvalues[count - 1u] |= BCM_CMD_COMMIT;\n'
                '\twait_mask |= 1u << (count - 1u);\n'
                '\tresult = rpmh_tcs_send_slots(addresses_to_send, values, count, wait_mask,\n'
                '\t    (1u << RSC_ACTIVE_SLOTS) - 1u, 200u, 50u, 25u);\n'
                '\t/* On a late response, retain the intent until a later transaction can complete. */\n'
                '\tif (result == RPMH_TCS_COMPLETED || result == RPMH_TCS_UNCONFIRMED) {\n'
                '\t\tfor (unsigned i = 0; i < count; i++) {\n'
                '\t\t\trequests[i]->ipa = votes[i];\n'
                '\t\t}\n'
                '\t}\n'
                'out:\n'
                '\tlck_mtx_unlock(&annibale_rpmh_request_lock);',
                '\tuint32_t addresses[count_bcms], addresses_to_send[count_bcms], values[count_bcms];\n'
                '\tstruct rpmh_request *requests[count_bcms];\n'
                '\tstruct rpmh_ipa_vote votes[count_bcms];\n'
                '\tbool is_new[count_bcms], new_mask[count_bcms], new_keepalive[count_bcms];\n'
                '\tunsigned count = 0;\n'
                '\tuint32_t wait_mask = 0;\n'
                '\tuint8_t last_vcd = 0;\n'
                '\tenum rpmh_tcs_result result = RPMH_TCS_NOT_SUBMITTED;\n'
                '\n'
                '\tfor (unsigned i = 0; i < count_bcms; i++) {\n'
                '\t\tconst uint8_t *data = NULL;\n'
                '\t\tuint32_t len = 0;\n'
                '\t\taddresses[i] = annibale_cmd_db_lookup(bcms[i].name, &data, &len);\n'
                '\t\tif (((addresses[i] >> 16) & 7u) != 5u || data == NULL || len != 8u || data[6] != bcms[i].vcd) {\n'
                '#ifdef KERNEL\n'
                '\t\t\tprintf("annibale-rpmh: ipa_icc cmd_db check failed for %s addr=%#x len=%u vcd=%u(exp %u)\\n",\n'
                '\t\t\t    bcms[i].name, addresses[i], len, data != NULL && len >= 7u ? data[6] : 0xffu, bcms[i].vcd);\n'
                '#endif\n'
                '\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t}\n'
                '\t\tif (i == mc0_index && data[4] == 0 && data[5] == 0) {\n'
                '\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t}\n'
                '\t\tfor (unsigned j = 0; j < i; j++) {\n'
                '\t\t\tif (addresses[j] == addresses[i]) {\n'
                '\t\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\tuint32_t mc0_peak = 0;\n'
                '\tif (acquire) {\n'
                '\t\t/* llcc_to_ebi1, 1,300,000 kB/s peak. SLAVE_EBI1 is 4 bytes wide. */\n'
                '\t\tmc0_peak = annibale_rpmh_bcm_kbps("MC0", 1300000u, 4u);\n'
                '\t\tif (mc0_peak == 0) {\n'
                '\t\t\treturn ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED;\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\tlck_mtx_lock(&annibale_rpmh_request_lock);\n'
                '\tfor (unsigned i = 0; i < count_bcms; i++) {\n'
                '\t\tstruct rpmh_request *request = rpmh_request_of(addresses[i]);\n'
                '\t\tif (request == NULL) {\n'
                '\t\t\tif (bcms[i].kind == RPMH_IPA_NONE) {\n'
                '\t\t\t\tcontinue;\n'
                '\t\t\t}\n'
                '#ifdef KERNEL\n'
                '\t\t\tprintf("annibale-rpmh: ipa_icc request table full for %s (%#x)\\n", bcms[i].name, addresses[i]);\n'
                '#endif\n'
                '\t\t\tgoto rollback;\n'
                '\t\t}\n'
                '\t\tbool allocated = false;\n'
                '\t\tif (request->addr == 0) {\n'
                '\t\t\t/* Optional BCMs (SN3, ACV) with no local owner are skipped; required BCMs (e.g. SH1/SN0/CN0\n'
                '\t\t\t * when native UFS did not pre-seed rpmh_requests[]) allocate a slot here and claim addr\n'
                '\t\t\t * immediately so subsequent iterations do not collide on the same spare slot. */\n'
                '\t\t\tif (bcms[i].kind == RPMH_IPA_NONE) {\n'
                '\t\t\t\tcontinue;\n'
                '\t\t\t}\n'
                '\t\t\t*request = (struct rpmh_request){ 0 };\n'
                '\t\t\trequest->addr = addresses[i];\n'
                '\t\t\tallocated = true;\n'
                '\t\t}\n'
                '\t\tbool want_mask = rpmh_bcm_is_mask(bcms[i].name);\n'
                '\t\tbool want_keepalive = bcms[i].kind == RPMH_IPA_BANDWIDTH_FLOOR ||\n'
                '\t\t    bcms[i].kind == RPMH_IPA_MASK_FLOOR;\n'
                '\t\tstruct rpmh_request updated = *request;\n'
                '\t\tupdated.mask = updated.mask || want_mask;\n'
                '\t\tif (allocated) {\n'
                '\t\t\tupdated.keepalive = want_keepalive;\n'
                '\t\t}\n'
                '\t\tupdated.ipa = (struct rpmh_ipa_vote){ 0 };\n'
                '\t\tif (acquire) {\n'
                '\t\t\tupdated.ipa.kind = bcms[i].kind;\n'
                '\t\t\tupdated.ipa.y = i == mc0_index ? mc0_peak : bcms[i].kind == RPMH_IPA_MASK;\n'
                '\t\t}\n'
                '\t\tif (count != 0 && bcms[i].vcd != last_vcd) {\n'
                '\t\t\tvalues[count - 1u] |= BCM_CMD_COMMIT;\n'
                '\t\t\twait_mask |= 1u << (count - 1u);\n'
                '\t\t}\n'
                '\t\tlast_vcd = bcms[i].vcd;\n'
                '\t\taddresses_to_send[count] = addresses[i];\n'
                '\t\tvalues[count] = rpmh_bcm_value(&updated);\n'
                '\t\trequests[count] = request;\n'
                '\t\tvotes[count] = updated.ipa;\n'
                '\t\tis_new[count] = allocated;\n'
                '\t\tnew_mask[count] = want_mask;\n'
                '\t\tnew_keepalive[count] = want_keepalive;\n'
                '\t\tcount++;\n'
                '\t}\n'
                '\tif (count == 0) {\n'
                '\t\tgoto rollback;\n'
                '\t}\n'
                '\tvalues[count - 1u] |= BCM_CMD_COMMIT;\n'
                '\twait_mask |= 1u << (count - 1u);\n'
                '\tresult = rpmh_tcs_send_slots(addresses_to_send, values, count, wait_mask,\n'
                '\t    (1u << RSC_ACTIVE_SLOTS) - 1u, 200u, 50u, 25u);\n'
                '\t/* On a late response, retain the intent until a later transaction can complete. */\n'
                '\tif (result == RPMH_TCS_COMPLETED || result == RPMH_TCS_UNCONFIRMED) {\n'
                '\t\tfor (unsigned i = 0; i < count; i++) {\n'
                '\t\t\tif (is_new[i]) {\n'
                '\t\t\t\trequests[i]->mask = requests[i]->mask || new_mask[i];\n'
                '\t\t\t\trequests[i]->keepalive = requests[i]->keepalive || new_keepalive[i];\n'
                '\t\t\t}\n'
                '\t\t\trequests[i]->ipa = votes[i];\n'
                '\t\t}\n'
                '\t\tgoto out;\n'
                '\t}\n'
                'rollback:\n'
                '\tfor (unsigned i = 0; i < count; i++) {\n'
                '\t\tif (is_new[i]) {\n'
                '\t\t\t*requests[i] = (struct rpmh_request){ 0 };\n'
                '\t\t}\n'
                '\t}\n'
                '#ifdef KERNEL\n'
                '\tprintf("annibale-rpmh: ipa_icc(acq=%d) failed count=%u result=%d\\n", acquire ? 1 : 0, count, (int)result);\n'
                '#endif\n'
                'out:\n'
                '\tlck_mtx_unlock(&annibale_rpmh_request_lock);',
            ),
        ],
        "bixi-rpmh-ipa-icc-alloc-slots",
    )

    # 31. Stage 4.1: Do not leave ipa_power_started latched when IPA ICC vote was never submitted,
    #     so annibale_ipa_return_safe() does not falsely block MPSS SSR recovery on an unpowered IPA.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_ipa_data.inc"),
        [
            (
                '\t__atomic_store_n(&ipa_power_started, true, __ATOMIC_RELEASE);\n'
                '#ifdef KERNEL\n'
                '\tprintf("annibale-ipa: step POWER starting (IP0 addr=%#x vote=%u)\\n", addr, vote);\n'
                '#endif\n'
                '\tif (annibale_rpmh_ipa_icc_active(true) != ANNIBALE_RPMH_IPA_ICC_COMPLETED) {\n'
                '\t\treturn EIO;\n'
                '\t}',
                '\t__atomic_store_n(&ipa_power_started, true, __ATOMIC_RELEASE);\n'
                '#ifdef KERNEL\n'
                '\tprintf("annibale-ipa: step POWER starting (IP0 addr=%#x vote=%u)\\n", addr, vote);\n'
                '#endif\n'
                '\tenum annibale_rpmh_ipa_icc_result icc_rc = annibale_rpmh_ipa_icc_active(true);\n'
                '\tif (icc_rc != ANNIBALE_RPMH_IPA_ICC_COMPLETED) {\n'
                '\t\tif (icc_rc == ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED) {\n'
                '\t\t\t__atomic_store_n(&ipa_power_started, false, __ATOMIC_RELEASE);\n'
                '\t\t}\n'
                '#ifdef KERNEL\n'
                '\t\tprintf("annibale-ipa: step POWER icc failed rc=%d\\n", (int)icc_rc);\n'
                '#endif\n'
                '\t\treturn EIO;\n'
                '\t}',
            ),
        ],
        "bixi-ipa-power-not-submitted-reset",
    )

    # 32. Stage 4.2/4.3/4.4/4.5: Append compact persistent radio/QTEE/PFM/tzsc/qteels/TFTP/IPA/
    #     MPSS-crash/SSR/mpss_svcs diagnostics to annibale_bb_report() AND export lock-free
    #     annibale_bb_format_snapshot() so bixi_blackbox_thread appends a live 4 KiB footer
    #     directly onto darwin_nvram +24 MiB immune to bluetoothd/wifid/cameracaptured chatter.
    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/AnnibaleBaseband.cpp"),
        [
            (
                'bool annibale_bb_pdp_is_blocked(uint32_t pdp_idx);\n'
                'bool annibale_ipa_data_ready(void);\n'
                '}',
                'bool annibale_bb_pdp_is_blocked(uint32_t pdp_idx);\n'
                'bool annibale_ipa_data_ready(void);\n'
                'bool annibale_ufs_native_active(void);\n'
                'struct annibale_qtee_diag_ext {\n'
                '\tuint64_t gpfs_ops;\n'
                '\tuint64_t rpmb_rd_ops;\n'
                '\tuint64_t rpmb_wr_ops;\n'
                '\tint32_t  qwes_res;\n'
                '\tint32_t  ssg_env_res;\n'
                '\tint32_t  ssg_qwes_res;\n'
                '\tint32_t  qwesd_env_res;\n'
                '\tint32_t  fids_res;\n'
                '\tuint32_t fids_len;\n'
                '\tuint32_t fids_cnt;\n'
                '\tuint32_t fids_has1118;\n'
                '\tuint32_t fids_list[16];\n'
                '\tuint32_t inst_tot;\n'
                '\tuint32_t inst_ok;\n'
                '\tuint32_t inst_via;\n'
                '\tint32_t  inst_last_res;\n'
                '\tuint32_t inst_bo_lens[3];\n'
                '\tuint64_t inst_flags;\n'
                '\tint32_t  tzsc_ldr_res;\n'
                '\tint32_t  tzsc_ac_res;\n'
                '\tint32_t  tzsc_obj_res;\n'
                '\tuint32_t tzsc_svc_handle;\n'
                '\tint32_t  tzsc_cb_res;\n'
                '\tuint32_t tzsc_cb_ops;\n'
                '\tuint32_t store0_size;\n'
                '\tuint32_t store0_hdr;\n'
                '\tuint32_t unk_cb_cnt;\n'
                '\tuint32_t unk_cb_last;\n'
                '\tuint32_t fs_miss_cnt;\n'
                '\tuint32_t gpfs_miss_cnt;\n'
                '\tuint32_t cpfm_via_ssg;\n'
                '\tchar     last_miss_fs[48];\n'
                '\tchar     last_miss_gpfs[48];\n'
                '\tchar     inst_err_hint[48];\n'
                '\tchar     cb_trace[256];\n'
                '\tchar     cb_post[256];\n'
                '\tchar     storage_last[96];\n'
                '};\n'
                'void annibale_qtee_get_diag(int *ready, uint64_t *calls, uint64_t *ok, uint64_t *err,\n'
                '    uint64_t *rpmb_ops, uint64_t *fs_ops, uint64_t *time_ops, int32_t *last_res);\n'
                'void annibale_qtee_get_diag_ext(struct annibale_qtee_diag_ext *out);\n'
                'void annibale_qteels_get_diag(uint32_t *reqs, uint32_t *ok, int *last_rc, uint32_t *last_st);\n'
                'void annibale_qteels_format_trace(char *out, size_t cap);\n'
                'void annibale_tzsc_format_diag(char *out, size_t cap);\n'
                'void annibale_qrtr_format_mpss_svcs(char *out, size_t cap);\n'
                'void annibale_ipa_get_diag(int *stage, int *stop, int *dpm_open, int *qmi_ready);\n'
                'void annibale_tftp_get_diag(char *out, size_t cap);\n'
                'void annibale_modem_last_crash_str(char *out, size_t cap, uint32_t *seq_out);\n'
                'void annibale_modem_get_ssr_diag(int *running, int *offline, uint32_t *crashes,\n'
                '    uint32_t *restarts, char *outcome, size_t cap);\n'
                'size_t annibale_bb_format_snapshot(char *dst, size_t cap);\n'
                '}',
            ),
            (
                '\t\tIOLog("annibale-bb: shared port svc 0x%x sub %u %s: %u clients, in flight %u, answered %u, indications %u, dropped %u, "\n'
                '\t\t    "given up %u\\n", bbq_mux_service(m), bbq_mux_sub(m), bb_mux_port[m] != NULL ? "open" : "closed", clients, x->waiting,\n'
                '\t\t    x->answered, x->indications, x->dropped, x->evicted);\n'
                '\t}\n'
                '\tIOLockUnlock(bb_lock);',
                '\t\tIOLog("annibale-bb: shared port svc 0x%x sub %u %s: %u clients, in flight %u, answered %u, indications %u, dropped %u, "\n'
                '\t\t    "given up %u\\n", bbq_mux_service(m), bbq_mux_sub(m), bb_mux_port[m] != NULL ? "open" : "closed", clients, x->waiting,\n'
                '\t\t    x->answered, x->indications, x->dropped, x->evicted);\n'
                '\t}\n'
                '\tIOLog("annibale-bb: radio nas0=%d/%u nas1=%d/%u dms=%d(ack=%d seen=%d sets=%u) stops=%u ipa=%d\\n",\n'
                '\t    bb_serving[0].known ? (int)bb_serving[0].reg : -1, bb_serving[0].rat,\n'
                '\t    bb_serving[1].known ? (int)bb_serving[1].reg : -1, bb_serving[1].rat,\n'
                '\t    bb_dms_mode, bb_dms.ack, bb_dms.seen, bb_dms_sets, bb_mpss_stops,\n'
                '\t    annibale_ipa_data_ready() ? 1 : 0);\n'
                '\tIOLockUnlock(bb_lock);\n'
                '\t{\n'
                '\t\tchar *snap = static_cast<char *>(IOMallocData(3584u));\n'
                '\t\tif (snap != NULL) {\n'
                '\t\t\tbzero(snap, 3584u);\n'
                '\t\t\tsize_t sn = annibale_bb_format_snapshot(snap, 3584u);\n'
                '\t\t\tif (sn > 0) {\n'
                '\t\t\t\tchar *line = snap;\n'
                '\t\t\t\twhile (*line != \'\\0\') {\n'
                '\t\t\t\t\tchar *nl = line;\n'
                '\t\t\t\t\twhile (*nl != \'\\0\' && *nl != \'\\n\') nl++;\n'
                '\t\t\t\t\tbool had_nl = (*nl == \'\\n\');\n'
                '\t\t\t\t\t*nl = \'\\0\';\n'
                '\t\t\t\t\tif (*line != \'\\0\') IOLog("%s\\n", line);\n'
                '\t\t\t\t\tline = had_nl ? (nl + 1) : nl;\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t\tIOFreeData(snap, 3584u);\n'
                '\t\t}\n'
                '\t}\n'
                '}\n'
                '\n'
                'static size_t\n'
                'bixi_snap_append(size_t cap, size_t pos, int w)\n'
                '{\n'
                '\tif (w <= 0 || pos + 1u >= cap) {\n'
                '\t\treturn pos;\n'
                '\t}\n'
                '\tif ((size_t)w >= cap - pos) {\n'
                '\t\treturn cap - 1u;\n'
                '\t}\n'
                '\treturn pos + (size_t)w;\n'
                '}\n'
                '\n'
                'extern "C" size_t\n'
                'annibale_bb_format_snapshot(char *dst, size_t cap)\n'
                '{\n'
                '\tif (dst == NULL || cap < 64u) {\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\tdst[0] = \'\\0\';\n'
                '\tsize_t pos = 0;\n'
                '\tint q_rdy = 0, ql_rc = 0, ipa_st = 0, ipa_stop = 0, ipa_dpm = 0, ipa_qmi = 0;\n'
                '\tint m_run = 0, m_off = 0;\n'
                '\tint32_t q_last = 0;\n'
                '\tuint64_t q_calls = 0, q_ok = 0, q_err = 0, q_rpmb = 0, q_fs = 0, q_time = 0;\n'
                '\tuint32_t ql_req = 0, ql_ok = 0, ql_st = 0, cseq = 0, m_cr = 0, m_rs = 0;\n'
                '\tstruct annibale_qtee_diag_ext *qext = static_cast<struct annibale_qtee_diag_ext *>(IOMallocData(sizeof(*qext)));\n'
                '\tchar *aux = static_cast<char *>(IOMallocData(1536u));\n'
                '\tif (qext == NULL || aux == NULL) {\n'
                '\t\tif (qext != NULL) IOFreeData(qext, sizeof(*qext));\n'
                '\t\tif (aux != NULL) IOFreeData(aux, 1536u);\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\tbzero(qext, sizeof(*qext));\n'
                '\tbzero(aux, 1536u);\n'
                '\tchar *crash_buf = aux + 0u;    /* 160 B */\n'
                '\tchar *ssr_buf   = aux + 160u;  /* 64 B */\n'
                '\tchar *tftp_buf  = aux + 224u;  /* 256 B */\n'
                '\tchar *qtr_buf   = aux + 480u;  /* 544 B */\n'
                '\tchar *tzsc_buf  = aux + 1024u; /* 256 B */\n'
                '\tchar *msvc_buf  = aux + 1280u; /* 256 B */\n'
                '\tannibale_qtee_get_diag(&q_rdy, &q_calls, &q_ok, &q_err, &q_rpmb, &q_fs, &q_time, &q_last);\n'
                '\tannibale_qtee_get_diag_ext(qext);\n'
                '\tannibale_qteels_get_diag(&ql_req, &ql_ok, &ql_rc, &ql_st);\n'
                '\tannibale_qteels_format_trace(qtr_buf, 544u);\n'
                '\tannibale_tzsc_format_diag(tzsc_buf, 256u);\n'
                '\tannibale_qrtr_format_mpss_svcs(msvc_buf, 256u);\n'
                '\tannibale_ipa_get_diag(&ipa_st, &ipa_stop, &ipa_dpm, &ipa_qmi);\n'
                '\tannibale_tftp_get_diag(tftp_buf, 256u);\n'
                '\tannibale_modem_last_crash_str(crash_buf, 160u, &cseq);\n'
                '\tannibale_modem_get_ssr_diag(&m_run, &m_off, &m_cr, &m_rs, ssr_buf, 64u);\n'
                '\t/* Lock-free atomic/scalar snapshot of baseband state (zero deadlock risk from blackbox thread). */\n'
                '\tint nas0 = __atomic_load_n(&bb_serving[0].known, __ATOMIC_RELAXED) ? (int)__atomic_load_n(&bb_serving[0].reg, __ATOMIC_RELAXED) : -1;\n'
                '\tunsigned rat0 = (unsigned)__atomic_load_n(&bb_serving[0].rat, __ATOMIC_RELAXED);\n'
                '\tint nas1 = __atomic_load_n(&bb_serving[1].known, __ATOMIC_RELAXED) ? (int)__atomic_load_n(&bb_serving[1].reg, __ATOMIC_RELAXED) : -1;\n'
                '\tunsigned rat1 = (unsigned)__atomic_load_n(&bb_serving[1].rat, __ATOMIC_RELAXED);\n'
                '\tint dms_m = __atomic_load_n(&bb_dms_mode, __ATOMIC_RELAXED);\n'
                '\tuint32_t dms_s = __atomic_load_n(&bb_dms_sets, __ATOMIC_RELAXED);\n'
                '\tuint32_t stops = __atomic_load_n(&bb_mpss_stops, __ATOMIC_RELAXED);\n'
                '\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t    "annibale-bb: live radio nas0=%d/%u nas1=%d/%u dms=%d(sets=%u) stops=%u ipa=%d ssr(run=%d off=%d cr=%u rs=%u \'%s\')\\n",\n'
                '\t    nas0, rat0, nas1, rat1, dms_m, dms_s, stops, annibale_ipa_data_ready() ? 1 : 0,\n'
                '\t    m_run, m_off, m_cr, m_rs, ssr_buf));\n'
                '\t{\n'
                '\t\tunsigned a_ext = __atomic_load_n(&bb_act.extended, __ATOMIC_RELAXED) ? 1u : 0u;\n'
                '\t\tunsigned a_reg = __atomic_load_n(&bb_act.registered, __ATOMIC_RELAXED) ? 1u : 0u;\n'
                '\t\tuint32_t a_sent = __atomic_load_n(&bb_act.sent, __ATOMIC_RELAXED);\n'
                '\t\tunsigned s0_ic = __atomic_load_n(&bb_act.slot[0].iccid_known, __ATOMIC_RELAXED) ? 1u : 0u;\n'
                '\t\tunsigned s0_im = __atomic_load_n(&bb_act.slot[0].imsi_known, __ATOMIC_RELAXED) ? 1u : 0u;\n'
                '\t\tunsigned s1_ic = __atomic_load_n(&bb_act.slot[1].iccid_known, __ATOMIC_RELAXED) ? 1u : 0u;\n'
                '\t\tunsigned s1_im = __atomic_load_n(&bb_act.slot[1].imsi_known, __ATOMIC_RELAXED) ? 1u : 0u;\n'
                '\t\tuint32_t ok0 = __atomic_load_n(&bb_sim_read_ok[0], __ATOMIC_RELAXED);\n'
                '\t\tuint32_t ok1 = __atomic_load_n(&bb_sim_read_ok[1], __ATOMIC_RELAXED);\n'
                '\t\tuint32_t abs0 = __atomic_load_n(&bb_sim_absent_clears[0], __ATOMIC_RELAXED);\n'
                '\t\tuint32_t abs1 = __atomic_load_n(&bb_sim_absent_clears[1], __ATOMIC_RELAXED);\n'
                '\t\tuint32_t unk_c = __atomic_load_n(&bb_sim_unk_cnt, __ATOMIC_RELAXED);\n'
                '\t\tint unk_s = __atomic_load_n(&bb_sim_unk_last_sess, __ATOMIC_RELAXED);\n'
                '\t\tunsigned cs0 = (unsigned)__atomic_load_n(&bb_serving[0].cs, __ATOMIC_RELAXED);\n'
                '\t\tunsigned ps0 = (unsigned)__atomic_load_n(&bb_serving[0].ps, __ATOMIC_RELAXED);\n'
                '\t\tunsigned cs1 = (unsigned)__atomic_load_n(&bb_serving[1].cs, __ATOMIC_RELAXED);\n'
                '\t\tunsigned ps1 = (unsigned)__atomic_load_n(&bb_serving[1].ps, __ATOMIC_RELAXED);\n'
                '\t\tint sl0 = __atomic_load_n(&bb_sub_sig_lte[0], __ATOMIC_RELAXED);\n'
                '\t\tint sn0 = __atomic_load_n(&bb_sub_sig_nr[0], __ATOMIC_RELAXED);\n'
                '\t\tuint32_t sc0 = __atomic_load_n(&bb_sub_sig_cnt[0], __ATOMIC_RELAXED);\n'
                '\t\tint sl1 = __atomic_load_n(&bb_sub_sig_lte[1], __ATOMIC_RELAXED);\n'
                '\t\tint sn1 = __atomic_load_n(&bb_sub_sig_nr[1], __ATOMIC_RELAXED);\n'
                '\t\tuint32_t sc1 = __atomic_load_n(&bb_sub_sig_cnt[1], __ATOMIC_RELAXED);\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: dualsim act(ext=%u reg=%u sent=%u s0=%u/%u s1=%u/%u ok=%u/%u abs=%u/%u unk=%u/%d) "\n'
                '\t\t    "nas(s0=%u/%u s1=%u/%u) sig(s0=%d/%d#%u s1=%d/%d#%u)\\n",\n'
                '\t\t    a_ext, a_reg, a_sent, s0_ic, s0_im, s1_ic, s1_im, ok0, ok1, abs0, abs1, unk_c, unk_s,\n'
                '\t\t    cs0, ps0, cs1, ps1, sl0, sn0, sc0, sl1, sn1, sc1));\n'
                '\t}\n'
                '\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t    "annibale-bb: diag ufs_native=%d qtee(rdy=%d pfm=%llu/%llu/%llu res=%d rpmb=%llu fs=%llu time=%llu) "\n'
                '\t    "qteels(req=%u ok=%u rc=%d st=%u) ipa(st=%d stop=%d dpm=%d qmi=%d)\\n",\n'
                '\t    annibale_ufs_native_active() ? 1 : 0, q_rdy,\n'
                '\t    (unsigned long long)q_calls, (unsigned long long)q_ok, (unsigned long long)q_err,\n'
                '\t    (int)q_last, (unsigned long long)q_rpmb, (unsigned long long)q_fs, (unsigned long long)q_time,\n'
                '\t    ql_req, ql_ok, ql_rc, ql_st, ipa_st, ipa_stop, ipa_dpm, ipa_qmi));\n'
                '\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t    "annibale-bb: qtee2 gpfs=%llu rpmb_rw=%llu/%llu qwes=%d(ssg=%d/%d qwesd=%d via=%u) "\n'
                '\t    "fids(res=%d len=%u cnt=%u 1118=%u list=",\n'
                '\t    (unsigned long long)qext->gpfs_ops,\n'
                '\t    (unsigned long long)qext->rpmb_rd_ops, (unsigned long long)qext->rpmb_wr_ops,\n'
                '\t    (int)qext->qwes_res, (int)qext->ssg_env_res, (int)qext->ssg_qwes_res,\n'
                '\t    (int)qext->qwesd_env_res, qext->cpfm_via_ssg,\n'
                '\t    (int)qext->fids_res, qext->fids_len, qext->fids_cnt, qext->fids_has1118));\n'
                '\tuint32_t fn = qext->fids_cnt < 16u ? qext->fids_cnt : 16u;\n'
                '\tfor (uint32_t i = 0; i < fn; i++) {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos, "%s%u", i ? "," : "", qext->fids_list[i]));\n'
                '\t}\n'
                '\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t    ") inst=%u/%u(via=%u res=%d bo=%u/%u/%u flg=%#llx err=\'%s\') store0=%u(%#x) unk_cb=%u(%#x) miss=%u/%u\\n",\n'
                '\t    qext->inst_ok, qext->inst_tot, qext->inst_via, (int)qext->inst_last_res,\n'
                '\t    qext->inst_bo_lens[0], qext->inst_bo_lens[1], qext->inst_bo_lens[2],\n'
                '\t    (unsigned long long)qext->inst_flags, qext->inst_err_hint,\n'
                '\t    qext->store0_size, qext->store0_hdr, qext->unk_cb_cnt, qext->unk_cb_last,\n'
                '\t    qext->fs_miss_cnt, qext->gpfs_miss_cnt));\n'
                '\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t    "annibale-bb: tzsc ta(ldr=%d ac=%d obj=%d svc=%u cb=%d ops=%u) %s\\n",\n'
                '\t    (int)qext->tzsc_ldr_res, (int)qext->tzsc_ac_res, (int)qext->tzsc_obj_res,\n'
                '\t    qext->tzsc_svc_handle, (int)qext->tzsc_cb_res, qext->tzsc_cb_ops, tzsc_buf));\n'
                '\tif (qext->storage_last[0] != \'\\0\') {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: qtee_st %s\\n", qext->storage_last));\n'
                '\t}\n'
                '\tif (qext->cb_trace[0] != \'\\0\') {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: qtee_cb %s\\n", qext->cb_trace));\n'
                '\t}\n'
                '\tif (qext->cb_post[0] != \'\\0\') {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: qtee_cb_post %s\\n", qext->cb_post));\n'
                '\t}\n'
                '\tif (qext->fs_miss_cnt != 0 || qext->gpfs_miss_cnt != 0) {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: qtee_miss fs=\'%s\' gpfs=\'%s\'\\n", qext->last_miss_fs, qext->last_miss_gpfs));\n'
                '\t}\n'
                '\tif (qtr_buf[0] != \'\\0\') {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: qteels_trace %s\\n", qtr_buf));\n'
                '\t}\n'
                '\tif (msvc_buf[0] != \'\\0\') {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: mpss_svcs %s\\n", msvc_buf));\n'
                '\t}\n'
                '\tif (tftp_buf[0] != \'\\0\') {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: tftp %s\\n", tftp_buf));\n'
                '\t}\n'
                '\tif (cseq != 0 || crash_buf[0] != \'\\0\') {\n'
                '\t\tpos = bixi_snap_append(cap, pos, snprintf(dst + pos, cap - pos,\n'
                '\t\t    "annibale-bb: last_mpss_crash(#%u): %s\\n", cseq, crash_buf[0] ? crash_buf : "<empty>"));\n'
                '\t}\n'
                '\tIOFreeData(aux, 1536u);\n'
                '\tIOFreeData(qext, sizeof(*qext));\n'
                '\treturn pos;',
            ),
            (
                '\t\t\tif (r.service == BBQ_SERVICE_NAS) {\n'
                '\t\t\t\tbb_nas_serving(bbq_mux_sub(m), r.slot, sdu, (uint32_t)length);\n'
                '\t\t\t\tbb_nas_observe_pref(bbq_mux_sub(m), sdu, (uint32_t)length);\n'
                '\t\t\t}',
                '\t\t\tif (r.service == BBQ_SERVICE_NAS) {\n'
                '\t\t\t\tbb_nas_serving(bbq_mux_sub(m), r.slot, sdu, (uint32_t)length);\n'
                '\t\t\t\tbb_nas_observe_pref(bbq_mux_sub(m), sdu, (uint32_t)length);\n'
                '\t\t\t\tbb_nas_observe_signal(bbq_mux_sub(m), sdu, (uint32_t)length);\n'
                '\t\t\t}',
            ),
        ],
        "bixi-bb-report-radio-and-qtee-diag",
    )

    # 33. Stage 4.2: Prime UFSHC UEFI slot 0 with a real SCSI READ(10) right after flush_log()
    #     and before handing off to XNU. On bixi, bixi_esp_save_preboot_log() writes + flushes
    #     darwin_nvram leaving CDB 0x35 (SYNCHRONIZE CACHE) in UEFI slot 0, which caused
    #     annibale_ufshc.c hc_uefi_slot0() to reject ufs_native=1 -> UFS W-LUN 0xC4 RPMB returned
    #     ENXIO -> QTEE CPFM / qteels Smart Transmit license check failed -> MPSS crashed (stops=1).
    patch_file(
        os.path.join(k90, "xnuloader/loader_05_layout_run_kernel.inc"),
        [
            (
                'static void ui_boot_progress(int pct, const char *stage, const char *klog, uint32_t klog_len);',
                'static void ui_boot_progress(int pct, const char *stage, const char *klog, uint32_t klog_len);\n'
                'static void bixi_ufs_prime_slot0_read(int quiet);',
            ),
            (
                '\tflush_log();\n'
                '\t/* From here on the kernel feeds the watchdog (boot-arg hv_wdt_pet, see loader_return.c in XNU). */',
                '\tflush_log();\n'
                '\tbixi_ufs_prime_slot0_read(0);\n'
                '\t/* From here on the kernel feeds the watchdog (boot-arg hv_wdt_pet, see loader_return.c in XNU). */',
            ),
        ],
        "bixi-loader-prime-ufs-slot0-read",
    )

    # 34. Stage 4.2/4.3/4.4/4.5: Seed /persist/rfs/msm/mpss read-only into QTEE VFS and expose it
    #     as a read-only fallback seed for annibale_tftp.inc /readwrite/<rel> requests, add
    #     read-only FS/GPFS PFM fallback + RPMB key-program guard + CPFM FID 1118 CBOR check /
    #     qwesd & ssgtzd identity alignment + tzsc embedded TA callback bridge + post-init
    #     cb_post trace + serial-redacted storage.txt capture + TFTP tail miss names.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_qtee_fs.inc"),
        [
            (
                'static uint64_t qtee_rpmb_ops;\n'
                'static uint64_t qtee_fs_ops;\n'
                'static uint64_t qtee_gpfs_ops;\n'
                'static uint64_t qtee_time_ops;\n'
                '\n'
                'static void qtee_vfs_note_mutation(const char *norm_path, int node_idx, bool is_unlink);',
                'static uint64_t qtee_rpmb_ops;\n'
                'static uint64_t qtee_rpmb_rd_ops;\n'
                'static uint64_t qtee_rpmb_wr_ops;\n'
                'static uint64_t qtee_fs_ops;\n'
                'static uint64_t qtee_gpfs_ops;\n'
                'static uint64_t qtee_time_ops;\n'
                'static uint32_t qtee_store0_size;\n'
                'static uint32_t qtee_store0_hdr;\n'
                'static uint32_t qtee_fs_miss_cnt;\n'
                'static uint32_t qtee_gpfs_miss_cnt;\n'
                'static char qtee_last_miss_fs[48];\n'
                'static char qtee_last_miss_gpfs[48];\n'
                'static char qtee_cb_trace[256];\n'
                'static uint32_t qtee_cb_trace_len;\n'
                'static uint32_t qtee_cb_trace_cnt;\n'
                'static bool qtee_cb_post_armed;\n'
                'static char qtee_cb_post[256];\n'
                'static uint32_t qtee_cb_post_len;\n'
                'static uint32_t qtee_cb_post_cnt;\n'
                'static char qtee_storage_last[96];\n'
                '\n'
                'static void qtee_vfs_note_mutation(const char *norm_path, int node_idx, bool is_unlink);',
            ),
            (
                'static int\n'
                'qtee_vfs_find(const char *norm_path)\n'
                '{\n'
                '\tfor (uint32_t i = 0; i < QTEE_VFS_MAX_NODES; i++) {\n'
                '\t\tif (qtee_vfs_nodes[i].used && strcmp(qtee_vfs_nodes[i].path, norm_path) == 0) {\n'
                '\t\t\treturn (int)i;\n'
                '\t\t}\n'
                '\t}\n'
                '\treturn -1;\n'
                '}',
                'static int\n'
                'qtee_vfs_find(const char *norm_path)\n'
                '{\n'
                '\tfor (uint32_t i = 0; i < QTEE_VFS_MAX_NODES; i++) {\n'
                '\t\tif (qtee_vfs_nodes[i].used && strcmp(qtee_vfs_nodes[i].path, norm_path) == 0) {\n'
                '\t\t\treturn (int)i;\n'
                '\t\t}\n'
                '\t}\n'
                '\treturn -1;\n'
                '}\n'
                '\n'
                '/* Read-only relative-path lookup under seeded /persist/data/pfm for CPFM/GPFS callers. */\n'
                'static int\n'
                'qtee_vfs_find_pfm_fallback(const char *raw)\n'
                '{\n'
                '\tstatic const char *const fmts[3] = {\n'
                '\t\t"/persist/data/pfm/licenses/%s",\n'
                '\t\t"/persist/data/pfm/%s",\n'
                '\t\t"/persist/%s",\n'
                '\t};\n'
                '\tif (raw == NULL || raw[0] == \'\\0\' || raw[0] == \'/\') {\n'
                '\t\treturn -1;\n'
                '\t}\n'
                '\tfor (size_t i = 0; i < QTEE_VFS_PATH_MAX && raw[i] != \'\\0\'; i++) {\n'
                '\t\tif (raw[i] == \'.\' && i + 1u < QTEE_VFS_PATH_MAX && raw[i + 1u] == \'.\') {\n'
                '\t\t\treturn -1;\n'
                '\t\t}\n'
                '\t}\n'
                '\tfor (uint32_t i = 0; i < 3u; i++) {\n'
                '\t\tchar cand[QTEE_VFS_PATH_MAX];\n'
                '\t\tint n = snprintf(cand, sizeof(cand), fmts[i], raw);\n'
                '\t\tif (n > 0 && (size_t)n < sizeof(cand)) {\n'
                '\t\t\tchar norm[QTEE_VFS_PATH_MAX];\n'
                '\t\t\tqtee_vfs_norm_path(cand, norm, sizeof(norm));\n'
                '\t\t\tint idx = qtee_vfs_find(norm);\n'
                '\t\t\tif (idx >= 0 && !qtee_vfs_nodes[idx].is_dir) {\n'
                '\t\t\t\treturn idx;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}\n'
                '\treturn -1;\n'
                '}\n'
                '\n'
                'static void\n'
                'qtee_note_miss(bool is_gpfs, uint32_t cmd, const char *p)\n'
                '{\n'
                '\tchar *dst = is_gpfs ? qtee_last_miss_gpfs : qtee_last_miss_fs;\n'
                '\tsize_t cap = is_gpfs ? sizeof(qtee_last_miss_gpfs) : sizeof(qtee_last_miss_fs);\n'
                '\tif (is_gpfs) {\n'
                '\t\tqtee_gpfs_miss_cnt++;\n'
                '\t} else {\n'
                '\t\tqtee_fs_miss_cnt++;\n'
                '\t}\n'
                '\tsnprintf(dst, cap, "%u:%s", cmd, p != NULL ? p : "");\n'
                '}\n'
                '\n'
                'static bool\n'
                'qtee_path_ends_with(const char *path, const char *suffix)\n'
                '{\n'
                '\tif (path == NULL || suffix == NULL) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tsize_t plen = strlen(path);\n'
                '\tsize_t slen = strlen(suffix);\n'
                '\treturn plen >= slen && strcmp(path + plen - slen, suffix) == 0;\n'
                '}\n'
                '\n'
                'static bool\n'
                'qtee_is_hex_ch(uint8_t c)\n'
                '{\n'
                '\treturn (c >= \'0\' && c <= \'9\') || (c >= \'a\' && c <= \'f\') || (c >= \'A\' && c <= \'F\');\n'
                '}\n'
                '\n'
                '/*\n'
                ' * Capture the last non-empty CSV line written to /persist/data/pfm/storage.txt while\n'
                ' * unconditionally redacting field #3 (40-hex license serial) and any >=12-char hex run\n'
                ' * outside field #0 (unix timestamp) to "***".\n'
                ' */\n'
                'static void\n'
                'qtee_record_storage_line(const uint8_t *data, size_t len)\n'
                '{\n'
                '\tif (data == NULL || len == 0) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tsize_t end = len;\n'
                '\twhile (end > 0 && (data[end - 1u] == \'\\n\' || data[end - 1u] == \'\\r\' ||\n'
                '\t    data[end - 1u] == \' \' || data[end - 1u] == \'\\t\' || data[end - 1u] == 0u)) {\n'
                '\t\tend--;\n'
                '\t}\n'
                '\tif (end == 0) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tsize_t start = end;\n'
                '\twhile (start > 0 && data[start - 1u] != \'\\n\' && data[start - 1u] != \'\\r\') {\n'
                '\t\tstart--;\n'
                '\t}\n'
                '\tchar out[sizeof(qtee_storage_last)];\n'
                '\tsize_t opos = 0;\n'
                '\tuint32_t field = 0;\n'
                '\tbool masked_f3 = false;\n'
                '\tsize_t hex_run = 0;\n'
                '\tsize_t hex_start_opos = 0;\n'
                '\tbool skipping_hex = false;\n'
                '\tfor (size_t i = start; i < end && opos + 1u < sizeof(out); i++) {\n'
                '\t\tuint8_t ch = data[i];\n'
                '\t\tif (ch == \',\') {\n'
                '\t\t\tfield++;\n'
                '\t\t\tmasked_f3 = false;\n'
                '\t\t\thex_run = 0;\n'
                '\t\t\tskipping_hex = false;\n'
                '\t\t\tout[opos++] = \',\';\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tif (field == 3u) {\n'
                '\t\t\tif (!masked_f3 && opos + 3u < sizeof(out)) {\n'
                '\t\t\t\tout[opos++] = \'*\';\n'
                '\t\t\t\tout[opos++] = \'*\';\n'
                '\t\t\t\tout[opos++] = \'*\';\n'
                '\t\t\t\tmasked_f3 = true;\n'
                '\t\t\t}\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tif (ch < 0x20u || ch > 0x7eu || ch == \'\\\'\' || ch == \'"\') {\n'
                '\t\t\thex_run = 0;\n'
                '\t\t\tskipping_hex = false;\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tif (ch == \' \' && (opos == 0 || out[opos - 1u] == \',\' || out[opos - 1u] == \' \')) {\n'
                '\t\t\thex_run = 0;\n'
                '\t\t\tskipping_hex = false;\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tif (field > 0u && qtee_is_hex_ch(ch)) {\n'
                '\t\t\tif (skipping_hex) {\n'
                '\t\t\t\tcontinue;\n'
                '\t\t\t}\n'
                '\t\t\tif (hex_run == 0) {\n'
                '\t\t\t\thex_start_opos = opos;\n'
                '\t\t\t}\n'
                '\t\t\thex_run++;\n'
                '\t\t\tif (hex_run >= 12u) {\n'
                '\t\t\t\topos = hex_start_opos;\n'
                '\t\t\t\tif (opos + 3u < sizeof(out)) {\n'
                '\t\t\t\t\tout[opos++] = \'*\';\n'
                '\t\t\t\t\tout[opos++] = \'*\';\n'
                '\t\t\t\t\tout[opos++] = \'*\';\n'
                '\t\t\t\t}\n'
                '\t\t\t\tskipping_hex = true;\n'
                '\t\t\t\tcontinue;\n'
                '\t\t\t}\n'
                '\t\t} else {\n'
                '\t\t\thex_run = 0;\n'
                '\t\t\tskipping_hex = false;\n'
                '\t\t}\n'
                '\t\tout[opos++] = (char)ch;\n'
                '\t}\n'
                '\twhile (opos > 0 && (out[opos - 1u] == \' \' || out[opos - 1u] == \',\')) {\n'
                '\t\topos--;\n'
                '\t}\n'
                '\tout[opos] = \'\\0\';\n'
                '\tif (opos > 0) {\n'
                '\t\tstrlcpy(qtee_storage_last, out, sizeof(qtee_storage_last));\n'
                '\t}\n'
                '}\n'
                '\n'
                '/* Bounded compact trace of FS/GPFS/RPMB/TIME/TZSC callbacks (init -> cb_trace, post-init -> cb_post). */\n'
                'static void\n'
                'qtee_trace_cb(char tag, uint32_t cmd, int32_t ret, const char *path)\n'
                '{\n'
                '\tchar *dst = qtee_cb_post_armed ? qtee_cb_post : qtee_cb_trace;\n'
                '\tsize_t dcap = qtee_cb_post_armed ? sizeof(qtee_cb_post) : sizeof(qtee_cb_trace);\n'
                '\tuint32_t *dlen = qtee_cb_post_armed ? &qtee_cb_post_len : &qtee_cb_trace_len;\n'
                '\tuint32_t *dcnt = qtee_cb_post_armed ? &qtee_cb_post_cnt : &qtee_cb_trace_cnt;\n'
                '\tif (*dcnt >= 20u || *dlen + 8u >= dcap) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tchar base[17];\n'
                '\tsize_t blen = 0;\n'
                '\tif (path != NULL && path[0] != \'\\0\') {\n'
                '\t\tconst char *p = path;\n'
                '\t\tconst char *last = p;\n'
                '\t\twhile (*p != \'\\0\') {\n'
                '\t\t\tif (*p == \'/\' && p[1] != \'\\0\') {\n'
                '\t\t\t\tlast = p + 1;\n'
                '\t\t\t}\n'
                '\t\t\tp++;\n'
                '\t\t}\n'
                '\t\twhile (*last != \'\\0\' && *last != \'/\' && blen + 1u < sizeof(base)) {\n'
                '\t\t\tuint8_t ch = (uint8_t)*last++;\n'
                '\t\t\tif (ch >= 0x21u && ch <= 0x7eu && ch != \'\\\'\' && ch != \'(\' && ch != \')\') {\n'
                '\t\t\t\tbase[blen++] = (char)ch;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}\n'
                '\tbase[blen] = \'\\0\';\n'
                '\tsize_t rem = dcap - (size_t)(*dlen);\n'
                '\tint w;\n'
                '\tif (blen > 0) {\n'
                '\t\tw = snprintf(dst + *dlen, rem, "%s%c%u(%s):%d",\n'
                '\t\t    *dlen > 0 ? " " : "", tag, cmd, base, (int)ret);\n'
                '\t} else {\n'
                '\t\tw = snprintf(dst + *dlen, rem, "%s%c%u:%d",\n'
                '\t\t    *dlen > 0 ? " " : "", tag, cmd, (int)ret);\n'
                '\t}\n'
                '\tif (w > 0) {\n'
                '\t\tif ((size_t)w >= rem) {\n'
                '\t\t\t*dlen = (uint32_t)(dcap - 1u);\n'
                '\t\t} else {\n'
                '\t\t\t*dlen += (uint32_t)w;\n'
                '\t\t}\n'
                '\t\t(*dcnt)++;\n'
                '\t}\n'
                '}',
            ),
            (
                '\tuint32_t qtifp_ino = qtee_ext4_lookup_child(&sb, 2u, "qti_fp");\n'
                '\tif (qtifp_ino != 0) {\n'
                '\t\tqtee_ext4_import_dir(&sb, qtifp_ino, "/persist/qti_fp", 0, &imported);\n'
                '\t}\n'
                '\tprintf("qtee: seeded VFS from persist ext4: %u files (%zu bytes)\\n", imported, qtee_vfs_total_bytes);',
                '\tuint32_t qtifp_ino = qtee_ext4_lookup_child(&sb, 2u, "qti_fp");\n'
                '\tif (qtifp_ino != 0) {\n'
                '\t\tqtee_ext4_import_dir(&sb, qtifp_ino, "/persist/qti_fp", 0, &imported);\n'
                '\t}\n'
                '\tuint32_t rfs_ino = qtee_ext4_lookup_child(&sb, 2u, "rfs");\n'
                '\tuint32_t rfs_msm_ino = rfs_ino ? qtee_ext4_lookup_child(&sb, rfs_ino, "msm") : 0;\n'
                '\tuint32_t rfs_mpss_ino = rfs_msm_ino ? qtee_ext4_lookup_child(&sb, rfs_msm_ino, "mpss") : 0;\n'
                '\tif (rfs_mpss_ino != 0) {\n'
                '\t\tuint32_t before_rfs = imported;\n'
                '\t\tqtee_ext4_import_dir(&sb, rfs_mpss_ino, "/persist/rfs/msm/mpss", 0, &imported);\n'
                '\t\tprintf("qtee: seeded persist/rfs/msm/mpss: %u files\\n", imported - before_rfs);\n'
                '\t}\n'
                '\tint s0 = qtee_vfs_find("/persist/data/pfm/licenses/store_0");\n'
                '\tif (s0 >= 0 && !qtee_vfs_nodes[s0].is_dir) {\n'
                '\t\tqtee_store0_size = (uint32_t)qtee_vfs_nodes[s0].size;\n'
                '\t\tif (qtee_vfs_nodes[s0].size >= 4u && qtee_vfs_nodes[s0].data != NULL) {\n'
                '\t\t\tqtee_store0_hdr = qtee_rd_u32(qtee_vfs_nodes[s0].data);\n'
                '\t\t}\n'
                '\t}\n'
                '\tprintf("qtee: seeded VFS from persist ext4: %u files (%zu bytes, store0=%u hdr=%#x)\\n",\n'
                '\t    imported, qtee_vfs_total_bytes, qtee_store0_size, qtee_store0_hdr);',
            ),
            (
                '\t\tint nidx = qtee_vfs_find(path);\n'
                '\t\tbool created = false;\n'
                '\t\tif (nidx < 0 && (flags & QTEE_LINUX_O_CREAT) != 0) {\n'
                '\t\t\tnidx = qtee_vfs_create_file(path, NULL, 0);\n'
                '\t\t\tcreated = (nidx >= 0);\n'
                '\t\t} else if (nidx >= 0 && (flags & QTEE_LINUX_O_CREAT) != 0 && (flags & QTEE_LINUX_O_EXCL) != 0) {\n'
                '\t\t\tqtee_fs_last_errno = EEXIST;\n'
                '\t\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\treturn;\n'
                '\t\t}\n'
                '\t\tif (nidx < 0 || qtee_vfs_nodes[nidx].is_dir) {\n'
                '\t\t\tqtee_fs_last_errno = (nidx < 0) ? ENOENT : EISDIR;\n'
                '\t\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\treturn;\n'
                '\t\t}',
                '\t\tint nidx = qtee_vfs_find(path);\n'
                '\t\tbool created = false;\n'
                '\t\tif (nidx < 0 && (flags & (QTEE_LINUX_O_WRONLY | QTEE_LINUX_O_RDWR | QTEE_LINUX_O_CREAT)) == 0) {\n'
                '\t\t\tnidx = qtee_vfs_find_pfm_fallback(raw);\n'
                '\t\t}\n'
                '\t\tif (nidx < 0 && (flags & QTEE_LINUX_O_CREAT) != 0) {\n'
                '\t\t\tnidx = qtee_vfs_create_file(path, NULL, 0);\n'
                '\t\t\tcreated = (nidx >= 0);\n'
                '\t\t} else if (nidx >= 0 && (flags & QTEE_LINUX_O_CREAT) != 0 && (flags & QTEE_LINUX_O_EXCL) != 0) {\n'
                '\t\t\tqtee_trace_cb(\'F\', cmd, -1, path);\n'
                '\t\t\tqtee_fs_last_errno = EEXIST;\n'
                '\t\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\treturn;\n'
                '\t\t}\n'
                '\t\tif (nidx < 0 || qtee_vfs_nodes[nidx].is_dir) {\n'
                '\t\t\tif (nidx < 0) {\n'
                '\t\t\t\tqtee_note_miss(false, cmd, path);\n'
                '\t\t\t}\n'
                '\t\t\tqtee_trace_cb(\'F\', cmd, -1, path);\n'
                '\t\t\tqtee_fs_last_errno = (nidx < 0) ? ENOENT : EISDIR;\n'
                '\t\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\treturn;\n'
                '\t\t}',
            ),
            (
                '\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, fd);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'F\', cmd, fd, qtee_vfs_nodes[nidx].path);\n'
                '\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, fd);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_wr_u32(buf, 519u);\n'
                '\t\tqtee_wr_i32(buf + QTEE_FS_MAX_IO + 4u, (int32_t)take);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'F\', 519u, (int32_t)take, n->path);\n'
                '\t\tqtee_wr_u32(buf, 519u);\n'
                '\t\tqtee_wr_i32(buf + QTEE_FS_MAX_IO + 4u, (int32_t)take);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_vfs_note_mutation(n->path, (int)f->node_idx, false);\n'
                '\t\tqtee_wr_u32(buf, 520u);\n'
                '\t\tqtee_wr_i32(buf + 4, (int32_t)count);\n'
                '\t\treturn;',
                '\t\tif (count > 0 && (size_t)count + 8u <= buf_len &&\n'
                '\t\t    qtee_path_ends_with(n->path, "/storage.txt")) {\n'
                '\t\t\tqtee_record_storage_line(buf + 8, (size_t)count);\n'
                '\t\t}\n'
                '\t\tqtee_vfs_note_mutation(n->path, (int)f->node_idx, false);\n'
                '\t\tqtee_trace_cb(\'F\', 520u, (int32_t)count, n->path);\n'
                '\t\tqtee_wr_u32(buf, 520u);\n'
                '\t\tqtee_wr_i32(buf + 4, (int32_t)count);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_wr_u32(buf, 521u);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'F\', 521u, ret, NULL);\n'
                '\t\tqtee_wr_u32(buf, 521u);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_wr_u32(buf, 522u);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'F\', 522u, ret, NULL);\n'
                '\t\tqtee_wr_u32(buf, 522u);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;',
            ),
            (
                '\t\t\tif (has_child) {\n'
                '\t\t\t\tqtee_fs_last_errno = ENOTEMPTY;\n'
                '\t\t\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\t\treturn;\n'
                '\t\t\t}',
                '\t\t\tif (has_child) {\n'
                '\t\t\t\tqtee_trace_cb(\'F\', cmd, -1, path);\n'
                '\t\t\t\tqtee_fs_last_errno = ENOTEMPTY;\n'
                '\t\t\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\t\treturn;\n'
                '\t\t\t}',
            ),
            (
                '\t\t} else {\n'
                '\t\t\tqtee_fs_last_errno = ENOENT;\n'
                '\t\t}\n'
                '\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tcase 526u: { /* fstat */',
                '\t\t} else {\n'
                '\t\t\tqtee_fs_last_errno = ENOENT;\n'
                '\t\t}\n'
                '\t\tqtee_trace_cb(\'F\', cmd, ret, path);\n'
                '\t\tqtee_wr_u32(buf, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tcase 526u: { /* fstat */',
            ),
            (
                '\t\tif (fd >= 1 && (uint32_t)fd <= QTEE_VFS_MAX_FDS && qtee_vfs_fds[fd - 1].used) {\n'
                '\t\t\tqtee_fs_fill_stat(buf, &qtee_vfs_nodes[qtee_vfs_fds[fd - 1].node_idx]);\n'
                '\t\t} else {\n'
                '\t\t\tqtee_fs_last_errno = EBADF;\n'
                '\t\t\tqtee_wr_i32(buf + 100, -1);\n'
                '\t\t}',
                '\t\tif (fd >= 1 && (uint32_t)fd <= QTEE_VFS_MAX_FDS && qtee_vfs_fds[fd - 1].used) {\n'
                '\t\t\tstruct qtee_vfs_node *fn = &qtee_vfs_nodes[qtee_vfs_fds[fd - 1].node_idx];\n'
                '\t\t\tqtee_trace_cb(\'F\', 526u, (int32_t)fn->size, fn->path);\n'
                '\t\t\tqtee_fs_fill_stat(buf, fn);\n'
                '\t\t} else {\n'
                '\t\t\tqtee_trace_cb(\'F\', 526u, -1, NULL);\n'
                '\t\t\tqtee_fs_last_errno = EBADF;\n'
                '\t\t\tqtee_wr_i32(buf + 100, -1);\n'
                '\t\t}',
            ),
            (
                '\t\tqtee_vfs_norm_path(raw, path, sizeof(path));\n'
                '\t\tint idx = qtee_vfs_find(path);\n'
                '\t\tqtee_wr_u32(buf, 527u);\n'
                '\t\tif (idx >= 0) {\n'
                '\t\t\tqtee_fs_fill_stat(buf, &qtee_vfs_nodes[idx]);\n'
                '\t\t} else {\n'
                '\t\t\tqtee_fs_last_errno = ENOENT;\n'
                '\t\t\tqtee_wr_i32(buf + 100, -1);\n'
                '\t\t}',
                '\t\tqtee_vfs_norm_path(raw, path, sizeof(path));\n'
                '\t\tint idx = qtee_vfs_find(path);\n'
                '\t\tif (idx < 0) {\n'
                '\t\t\tidx = qtee_vfs_find_pfm_fallback(raw);\n'
                '\t\t}\n'
                '\t\tqtee_wr_u32(buf, 527u);\n'
                '\t\tif (idx >= 0) {\n'
                '\t\t\tqtee_trace_cb(\'F\', 527u, (int32_t)qtee_vfs_nodes[idx].size, qtee_vfs_nodes[idx].path);\n'
                '\t\t\tqtee_fs_fill_stat(buf, &qtee_vfs_nodes[idx]);\n'
                '\t\t} else {\n'
                '\t\t\tqtee_note_miss(false, 527u, path);\n'
                '\t\t\tqtee_trace_cb(\'F\', 527u, -1, path);\n'
                '\t\t\tqtee_fs_last_errno = ENOENT;\n'
                '\t\t\tqtee_wr_i32(buf + 100, -1);\n'
                '\t\t}',
            ),
            (
                '\t\tqtee_wr_u32(buf, 528u);\n'
                '\t\tqtee_wr_i32(buf + 4, idx >= 0 ? 0 : -1);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'F\', 528u, idx >= 0 ? 0 : -1, path);\n'
                '\t\tqtee_wr_u32(buf, 528u);\n'
                '\t\tqtee_wr_i32(buf + 4, idx >= 0 ? 0 : -1);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_wr_u32(buf, 529u);\n'
                '\t\tqtee_wr_i32(buf + 4, (idx >= 0 && qtee_vfs_nodes[idx].is_dir) ? 1 : 0);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'F\', 529u, (idx >= 0 && qtee_vfs_nodes[idx].is_dir) ? 1 : 0, path);\n'
                '\t\tqtee_wr_u32(buf, 529u);\n'
                '\t\tqtee_wr_i32(buf + 4, (idx >= 0 && qtee_vfs_nodes[idx].is_dir) ? 1 : 0);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_wr_u32(buf, 535u);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'F\', 535u, ret, path2);\n'
                '\t\tqtee_wr_u32(buf, 535u);\n'
                '\t\tqtee_wr_i32(buf + 4, ret);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_vfs_norm_path(raw, path, sizeof(path));\n'
                '\t\tint idx = qtee_vfs_find(path);\n'
                '\t\tqtee_wr_u32(buf, 537u);\n'
                '\t\tif (idx < 0 || !qtee_vfs_nodes[idx].is_dir) {\n'
                '\t\t\tqtee_fs_last_errno = ENOENT;',
                '\t\tqtee_vfs_norm_path(raw, path, sizeof(path));\n'
                '\t\tint idx = qtee_vfs_find(path);\n'
                '\t\tqtee_wr_u32(buf, 537u);\n'
                '\t\tif (idx < 0 || !qtee_vfs_nodes[idx].is_dir) {\n'
                '\t\t\tqtee_note_miss(false, 537u, path);\n'
                '\t\t\tqtee_trace_cb(\'F\', 537u, -3, path);\n'
                '\t\t\tqtee_fs_last_errno = ENOENT;',
            ),
            (
                '\t\t\t\tqtee_wr_u64(buf + 4, (uint64_t)(d + 1u));\n'
                '\t\t\t\tqtee_wr_i32(buf + 12, 0);\n'
                '\t\t\t\treturn;',
                '\t\t\t\tqtee_trace_cb(\'F\', 537u, 0, path);\n'
                '\t\t\t\tqtee_wr_u64(buf + 4, (uint64_t)(d + 1u));\n'
                '\t\t\t\tqtee_wr_i32(buf + 12, 0);\n'
                '\t\t\t\treturn;',
            ),
            (
                '\t\t\tstrlcpy((char *)(buf + 23), child, 256u);\n'
                '\t\t\tqtee_wr_i32(buf + 279, 0);\n'
                '\t\t\treturn;',
                '\t\t\tqtee_trace_cb(\'F\', 538u, 0, child);\n'
                '\t\t\tstrlcpy((char *)(buf + 23), child, 256u);\n'
                '\t\t\tqtee_wr_i32(buf + 279, 0);\n'
                '\t\t\treturn;',
            ),
            (
                '\t\tif (ver >= 2u) {\n'
                '\t\t\tqtee_wr_u32(buf + 20, 9u); /* UFS */\n'
                '\t\t\tbzero(buf + 24, 16u);\n'
                '\t\t}\n'
                '\t\treturn;',
                '\t\tif (ver >= 2u) {\n'
                '\t\t\tqtee_wr_u32(buf + 20, 9u); /* UFS */\n'
                '\t\t\tbzero(buf + 24, 16u);\n'
                '\t\t}\n'
                '\t\tqtee_trace_cb(\'R\', 257u, st, NULL);\n'
                '\t\treturn;',
            ),
            (
                '\tcase 258u: { /* RPMB_READ */\n'
                '\t\tuint32_t num_blks = qtee_rd_u32(buf + 4);',
                '\tcase 258u: { /* RPMB_READ */\n'
                '\t\tqtee_rpmb_rd_ops++;\n'
                '\t\tuint32_t num_blks = qtee_rd_u32(buf + 4);',
            ),
            (
                '\t\tqtee_wr_u32(buf + 0, 258u);\n'
                '\t\tqtee_wr_i32(buf + 4, e == 0 ? 0 : -1);\n'
                '\t\tqtee_wr_u32(buf + 8, e == 0 ? total_bytes : 0);\n'
                '\t\tqtee_wr_u32(buf + 12, 20u);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'R\', 258u, e == 0 ? (int32_t)num_blks : -e, NULL);\n'
                '\t\tqtee_wr_u32(buf + 0, 258u);\n'
                '\t\tqtee_wr_i32(buf + 4, e == 0 ? 0 : -1);\n'
                '\t\tqtee_wr_u32(buf + 8, e == 0 ? total_bytes : 0);\n'
                '\t\tqtee_wr_u32(buf + 12, 20u);\n'
                '\t\treturn;',
            ),
            (
                '\tcase 259u: { /* RPMB_WRITE */\n'
                '\t\tuint32_t num_blks = qtee_rd_u32(buf + 4);\n'
                '\t\tuint32_t req_off = qtee_rd_u32(buf + 12);\n'
                '\t\tuint32_t rel_wr = qtee_rd_u32(buf + 20);\n'
                '\t\tuint8_t result_req[512] = { 0 };\n'
                '\t\tuint8_t resp_frame[512] = { 0 };\n'
                '\t\tint e = 0;\n'
                '\n'
                '\t\tif (rel_wr == 0) {\n'
                '\t\t\trel_wr = 1u;\n'
                '\t\t}\n'
                '\t\tif (num_blks == 0 || req_off >= buf_len || (uint64_t)num_blks * 512u > buf_len - req_off) {\n'
                '\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\tqtee_wr_u32(buf + 8, 0);\n'
                '\t\t\tqtee_wr_u32(buf + 12, 20u);\n'
                '\t\t\treturn;\n'
                '\t\t}',
                '\tcase 259u: { /* RPMB_WRITE */\n'
                '\t\tqtee_rpmb_wr_ops++;\n'
                '\t\tuint32_t num_blks = qtee_rd_u32(buf + 4);\n'
                '\t\tuint32_t req_off = qtee_rd_u32(buf + 12);\n'
                '\t\tuint32_t rel_wr = qtee_rd_u32(buf + 20);\n'
                '\t\tuint8_t result_req[512] = { 0 };\n'
                '\t\tuint8_t resp_frame[512] = { 0 };\n'
                '\t\tint e = 0;\n'
                '\n'
                '\t\tif (rel_wr == 0) {\n'
                '\t\t\trel_wr = 1u;\n'
                '\t\t}\n'
                '\t\tif (num_blks == 0 || req_off >= buf_len || (uint64_t)num_blks * 512u > buf_len - req_off) {\n'
                '\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\tqtee_wr_u32(buf + 8, 0);\n'
                '\t\t\tqtee_wr_u32(buf + 12, 20u);\n'
                '\t\t\treturn;\n'
                '\t\t}\n'
                '\t\t/* Refuse RPMB Auth Key Programming (0x0001) unconditionally. */\n'
                '\t\tfor (uint32_t k = 0; k < num_blks; k++) {\n'
                '\t\t\tconst uint8_t *wf = buf + req_off + k * 512u;\n'
                '\t\t\tuint16_t wtype = ((uint16_t)wf[510] << 8) | wf[511];\n'
                '\t\t\tif (wtype == 0x0001u) {\n'
                '\t\t\t\tprintf("qtee: rpmb write refused key-program frame\\n");\n'
                '\t\t\t\tqtee_trace_cb(\'R\', 259u, -99, NULL);\n'
                '\t\t\t\tqtee_wr_u32(buf + 0, 259u);\n'
                '\t\t\t\tqtee_wr_i32(buf + 4, -1);\n'
                '\t\t\t\tqtee_wr_u32(buf + 8, 0);\n'
                '\t\t\t\tqtee_wr_u32(buf + 12, 20u);\n'
                '\t\t\t\treturn;\n'
                '\t\t\t}\n'
                '\t\t}',
            ),
            (
                '\t\tqtee_wr_u32(buf + 0, 259u);\n'
                '\t\tqtee_wr_i32(buf + 4, e == 0 ? 0 : -1);\n'
                '\t\tqtee_wr_u32(buf + 8, e == 0 ? 512u : 0);\n'
                '\t\tqtee_wr_u32(buf + 12, 20u);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'R\', 259u, e == 0 ? (int32_t)num_blks : -e, NULL);\n'
                '\t\tqtee_wr_u32(buf + 0, 259u);\n'
                '\t\tqtee_wr_i32(buf + 4, e == 0 ? 0 : -1);\n'
                '\t\tqtee_wr_u32(buf + 8, e == 0 ? 512u : 0);\n'
                '\t\tqtee_wr_u32(buf + 12, 20u);\n'
                '\t\treturn;',
            ),
        ],
        "bixi-qtee-seed-persist-rfs-mpss",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_qtee_persist.inc"),
        [
            (
                '\tcase 12u: /* gpFileCheckVersion -> version=2, err=0 */\n'
                '\t\tqtee_wr_u32(buf + 0, 12u);\n'
                '\t\tqtee_wr_u32(buf + 4, 2u);\n'
                '\t\tqtee_wr_i32(buf + 8, 0);\n'
                '\t\treturn;',
                '\tcase 12u: /* gpFileCheckVersion -> version=2, err=0 */\n'
                '\t\tqtee_trace_cb(\'G\', 12u, 0, NULL);\n'
                '\t\tqtee_wr_u32(buf + 0, 12u);\n'
                '\t\tqtee_wr_u32(buf + 4, 2u);\n'
                '\t\tqtee_wr_i32(buf + 8, 0);\n'
                '\t\treturn;',
            ),
            (
                '\t\tint nidx = qtee_vfs_find(path1);\n'
                '\t\tif (nidx < 0 || qtee_vfs_nodes[nidx].is_dir) {\n'
                '\t\t\tqtee_wr_u32(buf + 0, cmd);\n'
                '\t\t\tqtee_wr_i32(buf + 4, QTEE_GPFS_LINUX_ENOENT);\n'
                '\t\t\tqtee_wr_u32(buf + 8, 0);\n'
                '\t\t\treturn;\n'
                '\t\t}',
                '\t\tint nidx = qtee_vfs_find(path1);\n'
                '\t\tif (nidx < 0) {\n'
                '\t\t\tnidx = qtee_vfs_find_pfm_fallback(raw1);\n'
                '\t\t}\n'
                '\t\tif (nidx < 0 || qtee_vfs_nodes[nidx].is_dir) {\n'
                '\t\t\tqtee_note_miss(true, cmd, raw1);\n'
                '\t\t\tqtee_trace_cb(\'G\', cmd, -2, raw1);\n'
                '\t\t\tqtee_wr_u32(buf + 0, cmd);\n'
                '\t\t\tqtee_wr_i32(buf + 4, QTEE_GPFS_LINUX_ENOENT);\n'
                '\t\t\tqtee_wr_u32(buf + 8, 0);\n'
                '\t\t\treturn;\n'
                '\t\t}',
            ),
            (
                '\t\tqtee_wr_u32(buf + 0, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, 0);\n'
                '\t\tqtee_wr_u32(buf + 8, (uint32_t)take);\n'
                '\t\treturn;',
                '\t\tqtee_trace_cb(\'G\', cmd, (int32_t)take, raw1);\n'
                '\t\tqtee_wr_u32(buf + 0, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, 0);\n'
                '\t\tqtee_wr_u32(buf + 8, (uint32_t)take);\n'
                '\t\treturn;',
            ),
            (
                '\t\tqtee_vfs_note_mutation(n->path, nidx, false);\n'
                '\t\tqtee_wr_u32(buf + 0, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, 0);\n'
                '\t\tqtee_wr_u32(buf + 8, count);\n'
                '\t\treturn;',
                '\t\tqtee_vfs_note_mutation(n->path, nidx, false);\n'
                '\t\tqtee_trace_cb(\'G\', cmd, (int32_t)count, raw1);\n'
                '\t\tqtee_wr_u32(buf + 0, cmd);\n'
                '\t\tqtee_wr_i32(buf + 4, 0);\n'
                '\t\tqtee_wr_u32(buf + 8, count);\n'
                '\t\treturn;',
            ),
        ],
        "bixi-qtee-gpfs-pfm-ro-fallback",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_qtee.h"),
        [
            (
                '/* Returns true when all 4 /persist/fingerprint/meta/bge_00000{0,1,2,3}00.dat matrices exist in QTEE VFS. */\n'
                'bool annibale_qtee_vfs_has_bge_bins(void);',
                '/* Returns true when all 4 /persist/fingerprint/meta/bge_00000{0,1,2,3}00.dat matrices exist in QTEE VFS. */\n'
                'bool annibale_qtee_vfs_has_bge_bins(void);\n'
                '\n'
                '/* Copy a read-only file from the seeded persist VFS into a kalloc_data() buffer for TFTP /readwrite seeding. */\n'
                'bool annibale_qtee_persist_file_copy(const char *vfs_path, uint8_t **data_out, uint32_t *size_out);\n'
                '\n'
                '/* Embedded tzsc TA <-> MPSS SSGSCA(85) bridge primitives (lock-safe; TX queue drained unlocked). */\n'
                'int annibale_qtee_tzsc_register_cb(void (*wake_fn)(void));\n'
                'int annibale_qtee_tzsc_send_msg(const uint8_t *data, size_t len);\n'
                'bool annibale_qtee_tzsc_pop_tx(uint8_t *out, size_t cap, size_t *len_out);\n'
                '\n'
                '/* Export compact QTEE/CPFM/RPMB/FS counters for persistent baseband diagnostics. */\n'
                'void annibale_qtee_get_diag(int *ready, uint64_t *calls, uint64_t *ok, uint64_t *err,\n'
                '    uint64_t *rpmb_ops, uint64_t *fs_ops, uint64_t *time_ops, int32_t *last_res);\n'
                '\n'
                'struct annibale_qtee_diag_ext {\n'
                '\tuint64_t gpfs_ops;\n'
                '\tuint64_t rpmb_rd_ops;\n'
                '\tuint64_t rpmb_wr_ops;\n'
                '\tint32_t  qwes_res;\n'
                '\tint32_t  ssg_env_res;\n'
                '\tint32_t  ssg_qwes_res;\n'
                '\tint32_t  qwesd_env_res;\n'
                '\tint32_t  fids_res;\n'
                '\tuint32_t fids_len;\n'
                '\tuint32_t fids_cnt;\n'
                '\tuint32_t fids_has1118;\n'
                '\tuint32_t fids_list[16];\n'
                '\tuint32_t inst_tot;\n'
                '\tuint32_t inst_ok;\n'
                '\tuint32_t inst_via;\n'
                '\tint32_t  inst_last_res;\n'
                '\tuint32_t inst_bo_lens[3];\n'
                '\tuint64_t inst_flags;\n'
                '\tint32_t  tzsc_ldr_res;\n'
                '\tint32_t  tzsc_ac_res;\n'
                '\tint32_t  tzsc_obj_res;\n'
                '\tuint32_t tzsc_svc_handle;\n'
                '\tint32_t  tzsc_cb_res;\n'
                '\tuint32_t tzsc_cb_ops;\n'
                '\tuint32_t store0_size;\n'
                '\tuint32_t store0_hdr;\n'
                '\tuint32_t unk_cb_cnt;\n'
                '\tuint32_t unk_cb_last;\n'
                '\tuint32_t fs_miss_cnt;\n'
                '\tuint32_t gpfs_miss_cnt;\n'
                '\tuint32_t cpfm_via_ssg;\n'
                '\tchar     last_miss_fs[48];\n'
                '\tchar     last_miss_gpfs[48];\n'
                '\tchar     inst_err_hint[48];\n'
                '\tchar     cb_trace[256];\n'
                '\tchar     cb_post[256];\n'
                '\tchar     storage_last[96];\n'
                '};\n'
                '\n'
                'void annibale_qtee_get_diag_ext(struct annibale_qtee_diag_ext *out);',
            ),
        ],
        "bixi-qtee-h-persist-copy-and-diag",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_qtee.c"),
        [
            (
                '#define QTEE_ROOT_OP_REG_CRED   5u\n'
                '#define QTEE_ROOT_OP_REG_LEGACY 2u\n'
                '#define QTEE_CLIENTENV_OP_OPEN  0u\n'
                '\n'
                '#define QTEE_UID_APPLOADER      3u\n'
                '#define QTEE_UID_REG_LISTENER   87u\n'
                '#define QTEE_UID_CPFM           119u\n'
                '#define QTEE_UID_NFC_SEC        0x108u\n'
                '\n'
                '#define QTEE_APPLOADER_OP_EMBED 2u\n'
                '#define QTEE_CPFM_OP_CHECK_SEC  4u\n'
                '#define QTEE_CPFM_OP_CHECK_FIDS 7u',
                '#define QTEE_ROOT_OP_GET_ENV    1u\n'
                '#define QTEE_ROOT_OP_REG_CRED   5u\n'
                '#define QTEE_ROOT_OP_REG_LEGACY 2u\n'
                '#define QTEE_CLIENTENV_OP_OPEN  0u\n'
                '\n'
                '#define QTEE_UID_APPLOADER      3u\n'
                '#define QTEE_UID_REG_LISTENER   87u\n'
                '#define QTEE_UID_CPFM           119u\n'
                '#define QTEE_UID_APPCLIENT      124u\n'
                '#define QTEE_UID_NFC_SEC        0x108u\n'
                '\n'
                '#define QTEE_APPLOADER_OP_EMBED 2u\n'
                '#define QTEE_APPCLIENT_OP_GET   0u\n'
                '#define QTEE_APPCTRL_OP_GET_OBJ 2u\n'
                '#define QTEE_TZSC_OP_REGISTER_CB 1u\n'
                '#define QTEE_TZSC_OP_SEND_MSG   3u\n'
                '#define QTEE_TZSC_CB_OBJID      5u\n'
                '#define QTEE_TZSC_MAX_MSG       1024u\n'
                '#define QTEE_TZSC_TX_Q_DEPTH    16u\n'
                '#define QTEE_CPFM_OP_INSTALL    0u\n'
                '#define QTEE_CPFM_OP_CHECK_SEC  4u\n'
                '#define QTEE_CPFM_OP_GET_FIDS   5u\n'
                '#define QTEE_CPFM_OP_CHECK_FIDS 7u\n'
                '#define QTEE_FID_SMART_TRANSMIT 1118u',
            ),
            (
                'static uint32_t qtee_client_env;\n'
                'static uint32_t qtee_app_loader;\n'
                'static uint32_t qtee_qwes_ctrl;\n'
                'static uint32_t qtee_cpfm_obj;\n'
                '\n'
                'static uint64_t qtee_pfm_calls;\n'
                'static uint64_t qtee_pfm_ok;\n'
                'static uint64_t qtee_pfm_err;',
                'static uint32_t qtee_client_env;\n'
                'static uint32_t qtee_ssg_env;\n'
                'static uint32_t qtee_app_loader;\n'
                'static uint32_t qtee_qwes_ctrl;\n'
                'static uint32_t qtee_tzsc_ctrl;\n'
                'static uint32_t qtee_tzsc_svc;\n'
                'static uint32_t qtee_cpfm_obj;\n'
                '\n'
                'struct qtee_tzsc_tx_slot {\n'
                '\tuint16_t len;\n'
                '\tuint8_t  data[QTEE_TZSC_MAX_MSG];\n'
                '};\n'
                'static struct qtee_tzsc_tx_slot qtee_tzsc_tx_q[QTEE_TZSC_TX_Q_DEPTH];\n'
                'static uint32_t qtee_tzsc_tx_head;\n'
                'static uint32_t qtee_tzsc_tx_tail;\n'
                'static uint32_t qtee_tzsc_tx_count;\n'
                'static void (*qtee_tzsc_wake_fn)(void);\n'
                '\n'
                'static uint64_t qtee_pfm_calls;\n'
                'static uint64_t qtee_pfm_ok;\n'
                'static uint64_t qtee_pfm_err;\n'
                'static int32_t qtee_last_pfm_res;\n'
                'static struct annibale_qtee_diag_ext qtee_diag_ext = {\n'
                '\t.qwes_res = -999,\n'
                '\t.ssg_env_res = -999,\n'
                '\t.ssg_qwes_res = -999,\n'
                '\t.qwesd_env_res = -999,\n'
                '\t.fids_res = -999,\n'
                '\t.inst_last_res = -999,\n'
                '\t.tzsc_ldr_res = -999,\n'
                '\t.tzsc_ac_res = -999,\n'
                '\t.tzsc_obj_res = -999,\n'
                '\t.tzsc_cb_res = -999,\n'
                '};\n'
                '\n'
                'static void\n'
                'qtee_tzsc_tx_push_locked(const uint8_t *data, size_t len)\n'
                '{\n'
                '\tif (data == NULL || len == 0 || len > QTEE_TZSC_MAX_MSG ||\n'
                '\t    qtee_tzsc_tx_count >= QTEE_TZSC_TX_Q_DEPTH) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tstruct qtee_tzsc_tx_slot *s = &qtee_tzsc_tx_q[qtee_tzsc_tx_tail];\n'
                '\ts->len = (uint16_t)len;\n'
                '\tmemcpy(s->data, data, len);\n'
                '\tqtee_tzsc_tx_tail = (qtee_tzsc_tx_tail + 1u) % QTEE_TZSC_TX_Q_DEPTH;\n'
                '\t__atomic_store_n(&qtee_tzsc_tx_count, qtee_tzsc_tx_count + 1u, __ATOMIC_RELEASE);\n'
                '}\n'
                '\n'
                'static void\n'
                'qtee_tzsc_maybe_wake_unlocked(void)\n'
                '{\n'
                '\tvoid (*fn)(void) = __atomic_load_n(&qtee_tzsc_wake_fn, __ATOMIC_ACQUIRE);\n'
                '\tif (fn != NULL && __atomic_load_n(&qtee_tzsc_tx_count, __ATOMIC_ACQUIRE) > 0u) {\n'
                '\t\tfn();\n'
                '\t}\n'
                '}',
            ),
            (
                '\tqtee_time_ops++;\n'
                '\tclock_get_calendar_nanotime(&sec, &nsec);',
                '\tqtee_time_ops++;\n'
                '\tqtee_trace_cb(\'T\', cmd, 0, NULL);\n'
                '\tclock_get_calendar_nanotime(&sec, &nsec);',
            ),
            (
                '\tprintf("qtee: inbound cb unknown srvr=%u objid=%u op=%u\\n", srvr, objid, op);\n'
                '\tcb->result = QTEE_OBJ_ERR_BADOBJ;',
                '\tif (srvr == QTEE_CBOBJ_SRVR_ID && objid == QTEE_TZSC_CB_OBJID) {\n'
                '\t\tif (op == QTEE_OP_RETAIN || op == QTEE_OP_RELEASE) {\n'
                '\t\t\tcb->result = QTEE_OBJ_OK;\n'
                '\t\t\treturn;\n'
                '\t\t}\n'
                '\t\tuint32_t n_bi = counts & 0xfu;\n'
                '\t\tuint32_t n_bo = (counts >> 4) & 0xfu;\n'
                '\t\tuint32_t n_oi = (counts >> 8) & 0xfu;\n'
                '\t\tuint32_t n_oo = (counts >> 12) & 0xfu;\n'
                '\t\tif (n_bi + n_bo + n_oi + n_oo > QTEE_MAX_ARGS) {\n'
                '\t\t\tcb->result = QTEE_OBJ_ERR_INVALID;\n'
                '\t\t\treturn;\n'
                '\t\t}\n'
                '\t\tqtee_diag_ext.tzsc_cb_ops++;\n'
                '\t\tbool pushed = false;\n'
                '\t\tfor (uint32_t i = 0; i < n_bi; i++) {\n'
                '\t\t\tuint32_t boff = cb->args[i].b.offset;\n'
                '\t\t\tuint32_t blen = cb->args[i].b.size;\n'
                '\t\t\tif (blen > 0 && blen <= QTEE_TZSC_MAX_MSG &&\n'
                '\t\t\t    boff <= qtee_out_shm.size && blen <= qtee_out_shm.size - boff) {\n'
                '\t\t\t\tqtee_tzsc_tx_push_locked(qtee_out_shm.va + boff, (size_t)blen);\n'
                '\t\t\t\tqtee_trace_cb(\'Z\', op, (int32_t)blen, NULL);\n'
                '\t\t\t\tpushed = true;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tif (!pushed) {\n'
                '\t\t\tqtee_trace_cb(\'Z\', op, -(int32_t)(counts & 0xffffu), NULL);\n'
                '\t\t}\n'
                '\t\tfor (uint32_t i = 0; i < n_oo; i++) {\n'
                '\t\t\tcb->args[n_bi + n_bo + n_oi + i].handle = 0;\n'
                '\t\t}\n'
                '\t\tcb->result = QTEE_OBJ_OK;\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tqtee_diag_ext.unk_cb_cnt++;\n'
                '\tqtee_diag_ext.unk_cb_last = ((uint32_t)srvr << 16) | (uint32_t)objid;\n'
                '\tprintf("qtee: inbound cb unknown srvr=%u objid=%u op=%u\\n", srvr, objid, op);\n'
                '\tcb->result = QTEE_OBJ_ERR_BADOBJ;',
            ),
            (
                '\tif (obj_res != QTEE_OBJ_OK) {\n'
                '\t\tprintf("qtee: invoke obj=%u op=%u counts=%#x -> resp_type=%llu res=%d r3=%#llx cbs=%u\\n",\n'
                '\t\t    obj, op, hdr->counts, (unsigned long long)resp_type, obj_res, (unsigned long long)r3, cb_iter);\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\n'
                '\tfor (uint32_t i = 0; i < n_bo; i++) {\n'
                '\t\tuint32_t ai = n_bi + i;\n'
                '\t\tuint32_t roff = args[ai].b.offset;\n'
                '\t\tuint32_t rlen = args[ai].b.size;\n'
                '\t\tif (roff > qtee_in_shm.size || rlen > qtee_in_shm.size - roff) {\n'
                '\t\t\treturn EPROTO;\n'
                '\t\t}\n'
                '\t\tbo[i].raw_len = (size_t)rlen;\n'
                '\t\tsize_t copy_len = MIN((size_t)rlen, bo[i].size);\n'
                '\t\tif (copy_len > 0 && bo[i].ptr != NULL) {\n'
                '\t\t\tmemcpy(bo[i].ptr, qtee_in_shm.va + roff, copy_len);\n'
                '\t\t}\n'
                '\t\tbo[i].out_len = copy_len;\n'
                '\t}\n'
                '\tfor (uint32_t i = 0; i < n_oo; i++) {\n'
                '\t\tuint32_t ai = n_bi + n_bo + n_oi + i;\n'
                '\t\too[i] = (uint32_t)args[ai].handle;\n'
                '\t}',
                '\t/* Copy output buffers even on non-zero obj_res (e.g. IPFM op=0 err_str in bo[1]). */\n'
                '\tfor (uint32_t i = 0; i < n_bo; i++) {\n'
                '\t\tuint32_t ai = n_bi + i;\n'
                '\t\tuint32_t roff = args[ai].b.offset;\n'
                '\t\tuint32_t rlen = args[ai].b.size;\n'
                '\t\tif (roff > qtee_in_shm.size || rlen > qtee_in_shm.size - roff) {\n'
                '\t\t\tif (obj_res != QTEE_OBJ_OK) {\n'
                '\t\t\t\tcontinue;\n'
                '\t\t\t}\n'
                '\t\t\treturn EPROTO;\n'
                '\t\t}\n'
                '\t\tbo[i].raw_len = (size_t)rlen;\n'
                '\t\tsize_t copy_len = MIN((size_t)rlen, bo[i].size);\n'
                '\t\tif (copy_len > 0 && bo[i].ptr != NULL) {\n'
                '\t\t\tmemcpy(bo[i].ptr, qtee_in_shm.va + roff, copy_len);\n'
                '\t\t}\n'
                '\t\tbo[i].out_len = copy_len;\n'
                '\t}\n'
                '\tif (obj_res != QTEE_OBJ_OK) {\n'
                '\t\tprintf("qtee: invoke obj=%u op=%u counts=%#x -> resp_type=%llu res=%d r3=%#llx cbs=%u\\n",\n'
                '\t\t    obj, op, hdr->counts, (unsigned long long)resp_type, obj_res, (unsigned long long)r3, cb_iter);\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\tfor (uint32_t i = 0; i < n_oo; i++) {\n'
                '\t\tuint32_t ai = n_bi + n_bo + n_oi + i;\n'
                '\t\too[i] = (uint32_t)args[ai].handle;\n'
                '\t}',
            ),
            (
                'static int\n'
                'qtee_client_env_open(uint32_t uid, uint32_t *obj_out)\n'
                '{\n'
                '\tuint32_t uid_le = uid;\n'
                '\tstruct qtee_buf_arg bi = { .ptr = &uid_le, .size = sizeof(uid_le) };\n'
                '\tint32_t res = -1;\n'
                '\tint e = qtee_invoke(qtee_client_env, QTEE_CLIENTENV_OP_OPEN,\n'
                '\t    &bi, 1, NULL, 0, NULL, 0, obj_out, 1, &res);\n'
                '\tif (e != 0 || res != QTEE_OBJ_OK || *obj_out == QTEE_OBJ_NULL) {\n'
                '\t\tprintf("qtee: IClientEnv_open(uid=%u) failed (e=%d res=%d obj=%u)\\n",\n'
                '\t\t    uid, e, res, *obj_out);\n'
                '\t\treturn e != 0 ? e : EIO;\n'
                '\t}\n'
                '\treturn 0;\n'
                '}',
                'static int\n'
                'qtee_env_open_uid(uint32_t env_obj, uint32_t uid, uint32_t *obj_out)\n'
                '{\n'
                '\tuint32_t uid_le = uid;\n'
                '\tstruct qtee_buf_arg bi = { .ptr = &uid_le, .size = sizeof(uid_le) };\n'
                '\tint32_t res = -1;\n'
                '\t*obj_out = QTEE_OBJ_NULL;\n'
                '\tint e = qtee_invoke(env_obj, QTEE_CLIENTENV_OP_OPEN,\n'
                '\t    &bi, 1, NULL, 0, NULL, 0, obj_out, 1, &res);\n'
                '\tif (e != 0 || res != QTEE_OBJ_OK || *obj_out == QTEE_OBJ_NULL) {\n'
                '\t\tprintf("qtee: IClientEnv_open(env=%u uid=%u) failed (e=%d res=%d obj=%u)\\n",\n'
                '\t\t    env_obj, uid, e, res, *obj_out);\n'
                '\t\treturn e != 0 ? e : EIO;\n'
                '\t}\n'
                '\treturn 0;\n'
                '}\n'
                '\n'
                'static int\n'
                'qtee_client_env_open(uint32_t uid, uint32_t *obj_out)\n'
                '{\n'
                '\treturn qtee_env_open_uid(qtee_client_env, uid, obj_out);\n'
                '}\n'
                '\n'
                'static void\n'
                'qtee_obj_release_locked(uint32_t obj)\n'
                '{\n'
                '\tif (obj == QTEE_OBJ_NULL) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tint32_t r = 0;\n'
                '\t(void)qtee_invoke(obj, QTEE_OP_RELEASE, NULL, 0, NULL, 0, NULL, 0, NULL, 0, &r);\n'
                '}\n'
                '\n'
                'static bool\n'
                'qtee_pfm_has_inst_suffix(const char *path)\n'
                '{\n'
                '\tstatic const char prefix[] = "/persist/data/pfm/licenses/";\n'
                '\tstatic const char suffix[] = ".pfm.inst";\n'
                '\tsize_t plen = sizeof(prefix) - 1u;\n'
                '\tsize_t slen = sizeof(suffix) - 1u;\n'
                '\tif (path == NULL) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tsize_t len = strlen(path);\n'
                '\tif (len <= plen + slen) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\treturn strncmp(path, prefix, plen) == 0 &&\n'
                '\t    strcmp(path + len - slen, suffix) == 0;\n'
                '}\n'
                '\n'
                'static bool\n'
                'qtee_cbor_read_item(const uint8_t *buf, size_t len, size_t *pos, uint8_t *major_out, uint64_t *val_out)\n'
                '{\n'
                '\tif (*pos >= len) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tuint8_t b = buf[(*pos)++];\n'
                '\tuint8_t major = (uint8_t)(b >> 5);\n'
                '\tuint8_t ai = (uint8_t)(b & 0x1fu);\n'
                '\tuint64_t val = 0;\n'
                '\tif (ai < 24u) {\n'
                '\t\tval = ai;\n'
                '\t} else if (ai == 24u) {\n'
                '\t\tif (*pos + 1u > len) return false;\n'
                '\t\tval = buf[(*pos)++];\n'
                '\t} else if (ai == 25u) {\n'
                '\t\tif (*pos + 2u > len) return false;\n'
                '\t\tval = ((uint64_t)buf[*pos] << 8) | (uint64_t)buf[*pos + 1u];\n'
                '\t\t*pos += 2u;\n'
                '\t} else if (ai == 26u) {\n'
                '\t\tif (*pos + 4u > len) return false;\n'
                '\t\tval = ((uint64_t)buf[*pos] << 24) | ((uint64_t)buf[*pos + 1u] << 16) |\n'
                '\t\t    ((uint64_t)buf[*pos + 2u] << 8) | (uint64_t)buf[*pos + 3u];\n'
                '\t\t*pos += 4u;\n'
                '\t} else if (ai == 27u) {\n'
                '\t\tif (*pos + 8u > len) return false;\n'
                '\t\tfor (unsigned k = 0; k < 8u; k++) {\n'
                '\t\t\tval = (val << 8) | (uint64_t)buf[*pos + k];\n'
                '\t\t}\n'
                '\t\t*pos += 8u;\n'
                '\t} else {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t*major_out = major;\n'
                '\t*val_out = val;\n'
                '\treturn true;\n'
                '}\n'
                '\n'
                '/* Parse CPFM IPFM op=5 CBOR {"FIDs": [u16/u32, ...]} response; fallback to LE u32 scan if non-CBOR. */\n'
                'static void\n'
                'qtee_pfm_fids_scan(const uint8_t *buf, size_t len, uint32_t *cnt_out,\n'
                '    bool *has1118_out, uint32_t list16[16])\n'
                '{\n'
                '\tuint32_t cnt = 0;\n'
                '\tbool has1118 = false;\n'
                '\tfor (uint32_t i = 0; i < 16u; i++) {\n'
                '\t\tlist16[i] = 0;\n'
                '\t}\n'
                '\tif (buf == NULL || len == 0) {\n'
                '\t\tif (cnt_out != NULL) *cnt_out = 0;\n'
                '\t\tif (has1118_out != NULL) *has1118_out = false;\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tstatic const uint8_t key_fids[5] = { 0x64u, \'F\', \'I\', \'D\', \'s\' };\n'
                '\tfor (size_t off = 0; off + sizeof(key_fids) < len; off++) {\n'
                '\t\tif (memcmp(buf + off, key_fids, sizeof(key_fids)) != 0) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tsize_t p = off + sizeof(key_fids);\n'
                '\t\tif (buf[p] == 0x9fu) {\n'
                '\t\t\t/* Indefinite-length CBOR array terminated by 0xff break byte. */\n'
                '\t\t\tp++;\n'
                '\t\t\twhile (p < len && buf[p] != 0xffu) {\n'
                '\t\t\t\tuint8_t maj = 0;\n'
                '\t\t\t\tuint64_t v = 0;\n'
                '\t\t\t\tif (!qtee_cbor_read_item(buf, len, &p, &maj, &v) || maj != 0u) {\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tuint32_t fid = (v <= 0xffffffffULL) ? (uint32_t)v : 0u;\n'
                '\t\t\t\tif (cnt < 16u) list16[cnt] = fid;\n'
                '\t\t\t\tcnt++;\n'
                '\t\t\t\tif (fid == QTEE_FID_SMART_TRANSMIT) has1118 = true;\n'
                '\t\t\t}\n'
                '\t\t\tif (cnt_out != NULL) *cnt_out = cnt;\n'
                '\t\t\tif (has1118_out != NULL) *has1118_out = has1118;\n'
                '\t\t\treturn;\n'
                '\t\t}\n'
                '\t\tuint8_t amaj = 0;\n'
                '\t\tuint64_t alen = 0;\n'
                '\t\tif (!qtee_cbor_read_item(buf, len, &p, &amaj, &alen) || amaj != 4u) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tfor (uint64_t i = 0; i < alen && p < len; i++) {\n'
                '\t\t\tuint8_t maj = 0;\n'
                '\t\t\tuint64_t v = 0;\n'
                '\t\t\tif (!qtee_cbor_read_item(buf, len, &p, &maj, &v) || maj != 0u) {\n'
                '\t\t\t\tbreak;\n'
                '\t\t\t}\n'
                '\t\t\tuint32_t fid = (v <= 0xffffffffULL) ? (uint32_t)v : 0u;\n'
                '\t\t\tif (cnt < 16u) list16[cnt] = fid;\n'
                '\t\t\tcnt++;\n'
                '\t\t\tif (fid == QTEE_FID_SMART_TRANSMIT) has1118 = true;\n'
                '\t\t}\n'
                '\t\tif (cnt_out != NULL) *cnt_out = cnt;\n'
                '\t\tif (has1118_out != NULL) *has1118_out = has1118;\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tuint32_t words = 0;\n'
                '\tfor (size_t off = 0; off + 4u <= len; off += 4u, words++) {\n'
                '\t\tuint32_t w = qtee_rd_u32(buf + off);\n'
                '\t\tif (words < 16u) {\n'
                '\t\t\tlist16[words] = w;\n'
                '\t\t}\n'
                '\t\tif (w != 0u) {\n'
                '\t\t\tcnt++;\n'
                '\t\t}\n'
                '\t\tif (w == QTEE_FID_SMART_TRANSMIT) {\n'
                '\t\t\thas1118 = true;\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (cnt_out != NULL) *cnt_out = cnt;\n'
                '\tif (has1118_out != NULL) *has1118_out = has1118;\n'
                '}\n'
                '\n'
                'static bool\n'
                'qtee_pfm_query_fids_locked(uint32_t cpfm_obj)\n'
                '{\n'
                '\tuint8_t *fbuf = kalloc_data(512u, Z_WAITOK | Z_ZERO);\n'
                '\tif (fbuf == NULL) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tstruct qtee_buf_arg bo = { .ptr = fbuf, .size = 512u, .out_len = 0 };\n'
                '\tint32_t res = -1;\n'
                '\tint e = qtee_invoke(cpfm_obj, QTEE_CPFM_OP_GET_FIDS,\n'
                '\t    NULL, 0, &bo, 1, NULL, 0, NULL, 0, &res);\n'
                '\tuint32_t cnt = 0, list16[16] = { 0 };\n'
                '\tbool has1118 = false;\n'
                '\tif (e == 0 && res == QTEE_OBJ_OK && bo.out_len > 0) {\n'
                '\t\tqtee_pfm_fids_scan(fbuf, bo.out_len, &cnt, &has1118, list16);\n'
                '\t}\n'
                '\tqtee_diag_ext.fids_res = (e != 0) ? -e : res;\n'
                '\tqtee_diag_ext.fids_len = (uint32_t)bo.out_len;\n'
                '\tqtee_diag_ext.fids_cnt = cnt;\n'
                '\tqtee_diag_ext.fids_has1118 = has1118 ? 1u : 0u;\n'
                '\tfor (uint32_t i = 0; i < 16u; i++) {\n'
                '\t\tqtee_diag_ext.fids_list[i] = list16[i];\n'
                '\t}\n'
                '\tprintf("qtee: IPFM op=5 obj=%u e=%d res=%d len=%zu cnt=%u has1118=%u fids=%u,%u,%u,%u,%u,%u,%u,%u\\n",\n'
                '\t    cpfm_obj, e, (int)res, bo.out_len, cnt, has1118 ? 1u : 0u,\n'
                '\t    list16[0], list16[1], list16[2], list16[3],\n'
                '\t    list16[4], list16[5], list16[6], list16[7]);\n'
                '\tkfree_data(fbuf, 512u);\n'
                '\treturn e == 0 && res == QTEE_OBJ_OK && has1118;\n'
                '}\n'
                '\n'
                'static uint32_t\n'
                'qtee_pfm_install_from_vfs_locked(uint32_t cpfm_obj, uint32_t via_tag)\n'
                '{\n'
                '\t/* Snapshot matching .pfm.inst paths first so FS listener callbacks cannot perturb iteration. */\n'
                '\t/* Match stock libloc_qwes_iface.so buffer sizes: bo[0]=256 (serial, never logged), bo[1]=1024, bo[2]=8 (flags). */\n'
                '\tchar *paths = kalloc_data(16u * QTEE_VFS_PATH_MAX, Z_WAITOK | Z_ZERO);\n'
                '\tuint8_t *scratch = kalloc_data(1288u, Z_WAITOK | Z_ZERO);\n'
                '\tif (paths == NULL || scratch == NULL) {\n'
                '\t\tif (paths != NULL) kfree_data(paths, 16u * QTEE_VFS_PATH_MAX);\n'
                '\t\tif (scratch != NULL) kfree_data(scratch, 1288u);\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\tuint32_t npaths = 0;\n'
                '\tfor (uint32_t i = 0; i < QTEE_VFS_MAX_NODES && npaths < 16u; i++) {\n'
                '\t\tif (qtee_vfs_nodes[i].used && !qtee_vfs_nodes[i].is_dir &&\n'
                '\t\t    qtee_vfs_nodes[i].size > 0 && qtee_vfs_nodes[i].size <= 65536u &&\n'
                '\t\t    qtee_pfm_has_inst_suffix(qtee_vfs_nodes[i].path)) {\n'
                '\t\t\tstrlcpy(paths + npaths * QTEE_VFS_PATH_MAX, qtee_vfs_nodes[i].path, QTEE_VFS_PATH_MAX);\n'
                '\t\t\tnpaths++;\n'
                '\t\t}\n'
                '\t}\n'
                '\tuint32_t tot = 0, ok = 0;\n'
                '\tint32_t last_res = -999;\n'
                '\tfor (uint32_t i = 0; i < npaths; i++) {\n'
                '\t\tconst char *p = paths + i * QTEE_VFS_PATH_MAX;\n'
                '\t\tint idx = qtee_vfs_find(p);\n'
                '\t\tif (idx < 0 || qtee_vfs_nodes[idx].is_dir || qtee_vfs_nodes[idx].data == NULL ||\n'
                '\t\t    qtee_vfs_nodes[idx].size == 0 || qtee_vfs_nodes[idx].size > 65536u) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tsize_t lsz = qtee_vfs_nodes[idx].size;\n'
                '\t\tuint8_t *lbuf = kalloc_data(lsz, Z_WAITOK);\n'
                '\t\tif (lbuf == NULL) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tmemcpy(lbuf, qtee_vfs_nodes[idx].data, lsz);\n'
                '\t\tbzero(scratch, 1288u);\n'
                '\t\tstruct qtee_buf_arg bi = { .ptr = lbuf, .size = lsz };\n'
                '\t\tstruct qtee_buf_arg bo[3] = {\n'
                '\t\t\t{ .ptr = scratch + 0u,    .size = 256u  },\n'
                '\t\t\t{ .ptr = scratch + 256u,  .size = 1024u },\n'
                '\t\t\t{ .ptr = scratch + 1280u, .size = 8u    },\n'
                '\t\t};\n'
                '\t\tint32_t res = -1;\n'
                '\t\tint e = qtee_invoke(cpfm_obj, QTEE_CPFM_OP_INSTALL,\n'
                '\t\t    &bi, 1, bo, 3, NULL, 0, NULL, 0, &res);\n'
                '\t\ttot++;\n'
                '\t\tqtee_diag_ext.inst_bo_lens[0] = (uint32_t)bo[0].raw_len;\n'
                '\t\tqtee_diag_ext.inst_bo_lens[1] = (uint32_t)bo[1].raw_len;\n'
                '\t\tqtee_diag_ext.inst_bo_lens[2] = (uint32_t)bo[2].raw_len;\n'
                '\t\tif (bo[2].out_len >= 8u) {\n'
                '\t\t\tuint64_t flg = (uint64_t)qtee_rd_u32(scratch + 1280u) |\n'
                '\t\t\t    ((uint64_t)qtee_rd_u32(scratch + 1284u) << 32);\n'
                '\t\t\tqtee_diag_ext.inst_flags = flg;\n'
                '\t\t}\n'
                '\t\tif (e == 0 && res == QTEE_OBJ_OK) {\n'
                '\t\t\tok++;\n'
                '\t\t\tlast_res = 0;\n'
                '\t\t} else {\n'
                '\t\t\tlast_res = (e != 0) ? -e : res;\n'
                '\t\t\tif (bo[1].out_len > 0 && qtee_diag_ext.inst_err_hint[0] == \'\\0\') {\n'
                '\t\t\t\tsize_t out_n = 0;\n'
                '\t\t\t\tfor (size_t k = 0; k < bo[1].out_len && k < 255u && out_n + 1u < sizeof(qtee_diag_ext.inst_err_hint); k++) {\n'
                '\t\t\t\t\tuint8_t ch = scratch[256u + k];\n'
                '\t\t\t\t\tif (ch == 0u) break;\n'
                '\t\t\t\t\tif (ch >= 0x20u && ch <= 0x7eu && ch != \'\\\'\') {\n'
                '\t\t\t\t\t\tqtee_diag_ext.inst_err_hint[out_n++] = (char)ch;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t}\n'
                '\t\t\t\tqtee_diag_ext.inst_err_hint[out_n] = \'\\0\';\n'
                '\t\t\t\tif (out_n == 0) {\n'
                '\t\t\t\t\tsize_t hn = MIN(bo[1].out_len, 12u);\n'
                '\t\t\t\t\tsize_t hpos = 0;\n'
                '\t\t\t\t\tint hw = snprintf(qtee_diag_ext.inst_err_hint, sizeof(qtee_diag_ext.inst_err_hint), "hex:");\n'
                '\t\t\t\t\tif (hw > 0) hpos = (size_t)hw;\n'
                '\t\t\t\t\tfor (size_t k = 0; k < hn && hpos + 2u < sizeof(qtee_diag_ext.inst_err_hint); k++) {\n'
                '\t\t\t\t\t\thw = snprintf(qtee_diag_ext.inst_err_hint + hpos,\n'
                '\t\t\t\t\t\t    sizeof(qtee_diag_ext.inst_err_hint) - hpos, "%02x", scratch[256u + k]);\n'
                '\t\t\t\t\t\tif (hw > 0) hpos += (size_t)hw;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tkfree_data(lbuf, lsz);\n'
                '\t}\n'
                '\tqtee_diag_ext.inst_tot = tot;\n'
                '\tqtee_diag_ext.inst_ok = ok;\n'
                '\tqtee_diag_ext.inst_via = via_tag;\n'
                '\tqtee_diag_ext.inst_last_res = last_res;\n'
                '\tprintf("qtee: IPFM op=0 install obj=%u via=%u -> %u/%u (res=%d bo=%u/%u/%u flg=%#llx err=\'%s\')\\n",\n'
                '\t    cpfm_obj, via_tag, ok, tot, (int)last_res,\n'
                '\t    qtee_diag_ext.inst_bo_lens[0], qtee_diag_ext.inst_bo_lens[1], qtee_diag_ext.inst_bo_lens[2],\n'
                '\t    (unsigned long long)qtee_diag_ext.inst_flags, qtee_diag_ext.inst_err_hint);\n'
                '\tkfree_data(scratch, 1288u);\n'
                '\tkfree_data(paths, 16u * QTEE_VFS_PATH_MAX);\n'
                '\treturn ok;\n'
                '}\n'
                '\n'
                'static int\n'
                'qtee_open_named_env_locked(const char *name, uint32_t *env_out, int32_t *res_out)\n'
                '{\n'
                '\t/* CBOR {1: 1000, 3: name} matching stock /vendor/bin/ssgtzd & qwesd identities. */\n'
                '\tif (name == NULL || env_out == NULL) {\n'
                '\t\treturn EINVAL;\n'
                '\t}\n'
                '\tsize_t nlen = strlen(name);\n'
                '\tif (nlen == 0 || nlen >= 24u) {\n'
                '\t\treturn EINVAL;\n'
                '\t}\n'
                '\tuint8_t cbor[32];\n'
                '\tcbor[0] = 0xa2u;\n'
                '\tcbor[1] = 0x01u; cbor[2] = 0x1au;\n'
                '\tcbor[3] = 0x00u; cbor[4] = 0x00u; cbor[5] = 0x03u; cbor[6] = 0xe8u;\n'
                '\tcbor[7] = 0x03u; cbor[8] = (uint8_t)(0x60u + nlen);\n'
                '\tmemcpy(cbor + 9u, name, nlen);\n'
                '\tstruct qtee_buf_arg bi = { .ptr = cbor, .size = 9u + nlen };\n'
                '\tint32_t res = -1;\n'
                '\t*env_out = QTEE_OBJ_NULL;\n'
                '\tint e = qtee_invoke(QTEE_OBJ_ROOT, QTEE_ROOT_OP_GET_ENV,\n'
                '\t    &bi, 1, NULL, 0, NULL, 0, env_out, 1, &res);\n'
                '\tif (res_out != NULL) {\n'
                '\t\t*res_out = (e != 0) ? -e : res;\n'
                '\t}\n'
                '\treturn (e == 0 && res == QTEE_OBJ_OK && *env_out != QTEE_OBJ_NULL) ? 0 : (e != 0 ? e : EIO);\n'
                '}\n'
                '\n'
                'static int\n'
                'qtee_open_ssgtzd_env_locked(uint32_t *env_out, int32_t *res_out)\n'
                '{\n'
                '\treturn qtee_open_named_env_locked("ssgtzd", env_out, res_out);\n'
                '}\n'
                '\n'
                'static void\n'
                'qtee_load_tzsc_locked(uint32_t env_obj)\n'
                '{\n'
                '\tif (qtee_tzsc_svc != QTEE_OBJ_NULL || env_obj == QTEE_OBJ_NULL) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tuint32_t ctrl = qtee_tzsc_ctrl;\n'
                '\tchar app_name[4] = { \'t\', \'z\', \'s\', \'c\' };\n'
                '\tstruct qtee_buf_arg bi = { .ptr = app_name, .size = sizeof(app_name) };\n'
                '\tif (ctrl == QTEE_OBJ_NULL) {\n'
                '\t\tuint32_t ldr = QTEE_OBJ_NULL;\n'
                '\t\tif (qtee_env_open_uid(env_obj, QTEE_UID_APPLOADER, &ldr) == 0) {\n'
                '\t\t\tint32_t lr = -1;\n'
                '\t\t\tint le = qtee_invoke(ldr, QTEE_APPLOADER_OP_EMBED,\n'
                '\t\t\t    &bi, 1, NULL, 0, NULL, 0, &ctrl, 1, &lr);\n'
                '\t\t\tqtee_diag_ext.tzsc_ldr_res = (le != 0) ? -le : lr;\n'
                '\t\t\tif (le != 0 || lr != QTEE_OBJ_OK) {\n'
                '\t\t\t\tctrl = QTEE_OBJ_NULL;\n'
                '\t\t\t}\n'
                '\t\t\tqtee_obj_release_locked(ldr);\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (ctrl == QTEE_OBJ_NULL) {\n'
                '\t\tuint32_t ac = QTEE_OBJ_NULL;\n'
                '\t\tif (qtee_env_open_uid(env_obj, QTEE_UID_APPCLIENT, &ac) == 0) {\n'
                '\t\t\tint32_t ar = -1;\n'
                '\t\t\tint ae = qtee_invoke(ac, QTEE_APPCLIENT_OP_GET,\n'
                '\t\t\t    &bi, 1, NULL, 0, NULL, 0, &ctrl, 1, &ar);\n'
                '\t\t\tqtee_diag_ext.tzsc_ac_res = (ae != 0) ? -ae : ar;\n'
                '\t\t\tif (ae != 0 || ar != QTEE_OBJ_OK) {\n'
                '\t\t\t\tctrl = QTEE_OBJ_NULL;\n'
                '\t\t\t}\n'
                '\t\t\tqtee_obj_release_locked(ac);\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (ctrl == QTEE_OBJ_NULL) {\n'
                '\t\tprintf("qtee: tzsc TA unavailable (ldr=%d ac=%d)\\n",\n'
                '\t\t    (int)qtee_diag_ext.tzsc_ldr_res, (int)qtee_diag_ext.tzsc_ac_res);\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tqtee_tzsc_ctrl = ctrl;\n'
                '\tuint32_t svc = QTEE_OBJ_NULL;\n'
                '\tint32_t sr = -1;\n'
                '\tint se = qtee_invoke(ctrl, QTEE_APPCTRL_OP_GET_OBJ,\n'
                '\t    NULL, 0, NULL, 0, NULL, 0, &svc, 1, &sr);\n'
                '\tqtee_diag_ext.tzsc_obj_res = (se != 0) ? -se : sr;\n'
                '\tif (se == 0 && sr == QTEE_OBJ_OK && svc != QTEE_OBJ_NULL) {\n'
                '\t\tqtee_tzsc_svc = svc;\n'
                '\t\tqtee_diag_ext.tzsc_svc_handle = svc;\n'
                '\t\tprintf("qtee: embedded tzsc TA ready (ctrl=%u svc=%u)\\n", ctrl, svc);\n'
                '\t} else {\n'
                '\t\tprintf("qtee: tzsc getAppObject failed (e=%d res=%d svc=%u)\\n", se, (int)sr, svc);\n'
                '\t}\n'
                '}',
            ),
            (
                '\t\tif (e != 0 || res != QTEE_OBJ_OK || qtee_qwes_ctrl == QTEE_OBJ_NULL) {\n'
                '\t\t\tprintf("qtee: IAppLoader_loadEmbedded(qwes) failed (e=%d res=%d ctrl=%u)\\n",\n'
                '\t\t\t    e, res, qtee_qwes_ctrl);\n'
                '\t\t\t/* Continue to try CPFM open in case qwes was already loaded by TZ. */\n'
                '\t\t} else {\n'
                '\t\t\tprintf("qtee: embedded qwes TA loaded (ctrl=%u)\\n", qtee_qwes_ctrl);\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\t/* 4. Open CPFM (LicenseManager, UID 119). */\n'
                '\tif (qtee_cpfm_obj == QTEE_OBJ_NULL) {\n'
                '\t\tif (qtee_client_env_open(QTEE_UID_CPFM, &qtee_cpfm_obj) != 0) {\n'
                '\t\t\tlck_mtx_unlock(&qtee_lock);\n'
                '\t\t\treturn EIO;\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\tqtee_ready_flag = 1;\n'
                '\tprintf("qtee: CPFM (UID 119) ready (handle=%u rpmb_ops=%llu fs_ops=%llu time_ops=%llu)\\n",\n'
                '\t    qtee_cpfm_obj, qtee_rpmb_ops, qtee_fs_ops, qtee_time_ops);\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\treturn 0;',
                '\t\tqtee_diag_ext.qwes_res = (e != 0) ? -e : res;\n'
                '\t\tif (e != 0 || res != QTEE_OBJ_OK || qtee_qwes_ctrl == QTEE_OBJ_NULL) {\n'
                '\t\t\tprintf("qtee: IAppLoader_loadEmbedded(qwes) failed (e=%d res=%d ctrl=%u)\\n",\n'
                '\t\t\t    e, res, qtee_qwes_ctrl);\n'
                '\t\t\t/* Continue to try CPFM open in case qwes was already loaded by TZ. */\n'
                '\t\t} else {\n'
                '\t\t\tprintf("qtee: embedded qwes TA loaded (ctrl=%u)\\n", qtee_qwes_ctrl);\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\t/* 3b. Always open stock ssgtzd CBOR clientEnv ({1:1000, 3:"ssgtzd"}) and load embedded tzsc TA. */\n'
                '\tif (qtee_ssg_env == QTEE_OBJ_NULL) {\n'
                '\t\tint32_t ssg_res = -999;\n'
                '\t\tif (qtee_open_ssgtzd_env_locked(&qtee_ssg_env, &ssg_res) == 0) {\n'
                '\t\t\tqtee_diag_ext.ssg_env_res = 0;\n'
                '\t\t\tif (qtee_qwes_ctrl == QTEE_OBJ_NULL) {\n'
                '\t\t\t\tuint32_t ssg_ldr = QTEE_OBJ_NULL;\n'
                '\t\t\t\tif (qtee_env_open_uid(qtee_ssg_env, QTEE_UID_APPLOADER, &ssg_ldr) == 0) {\n'
                '\t\t\t\t\tchar app_name[4] = { \'q\', \'w\', \'e\', \'s\' };\n'
                '\t\t\t\t\tstruct qtee_buf_arg bi = { .ptr = app_name, .size = sizeof(app_name) };\n'
                '\t\t\t\t\tint32_t qr = -1;\n'
                '\t\t\t\t\tuint32_t qctrl = QTEE_OBJ_NULL;\n'
                '\t\t\t\t\tint qe = qtee_invoke(ssg_ldr, QTEE_APPLOADER_OP_EMBED,\n'
                '\t\t\t\t\t    &bi, 1, NULL, 0, NULL, 0, &qctrl, 1, &qr);\n'
                '\t\t\t\t\tqtee_diag_ext.ssg_qwes_res = (qe != 0) ? -qe : qr;\n'
                '\t\t\t\t\tif (qe == 0 && qr == QTEE_OBJ_OK && qctrl != QTEE_OBJ_NULL) {\n'
                '\t\t\t\t\t\tqtee_qwes_ctrl = qctrl;\n'
                '\t\t\t\t\t}\n'
                '\t\t\t\t\tqtee_obj_release_locked(ssg_ldr);\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t} else {\n'
                '\t\t\tqtee_diag_ext.ssg_env_res = ssg_res;\n'
                '\t\t}\n'
                '\t}\n'
                '\tqtee_load_tzsc_locked(qtee_ssg_env != QTEE_OBJ_NULL ? qtee_ssg_env : qtee_client_env);\n'
                '\tif (qtee_tzsc_svc == QTEE_OBJ_NULL && qtee_ssg_env != QTEE_OBJ_NULL && qtee_client_env != QTEE_OBJ_NULL) {\n'
                '\t\tqtee_load_tzsc_locked(qtee_client_env);\n'
                '\t}\n'
                '\n'
                '\t/* 4. Open CPFM (LicenseManager, UID 119): prefer ssgtzd identity so CheckSecured matches stock ssgtzd. */\n'
                '\tif (qtee_cpfm_obj == QTEE_OBJ_NULL) {\n'
                '\t\tif (qtee_ssg_env != QTEE_OBJ_NULL &&\n'
                '\t\t    qtee_env_open_uid(qtee_ssg_env, QTEE_UID_CPFM, &qtee_cpfm_obj) == 0) {\n'
                '\t\t\tqtee_diag_ext.cpfm_via_ssg = 1u;\n'
                '\t\t} else if (qtee_client_env_open(QTEE_UID_CPFM, &qtee_cpfm_obj) == 0) {\n'
                '\t\t\tqtee_diag_ext.cpfm_via_ssg = 0u;\n'
                '\t\t} else {\n'
                '\t\t\tlck_mtx_unlock(&qtee_lock);\n'
                '\t\t\treturn EIO;\n'
                '\t\t}\n'
                '\t}\n'
                '\n'
                '\t/* 5. Verify Smart Transmit FID 1118 is installed; if missing, seed via stock qwesd identity first. */\n'
                '\tbool has1118 = qtee_pfm_query_fids_locked(qtee_cpfm_obj);\n'
                '\tif (!has1118) {\n'
                '\t\tuint32_t qwesd_env = QTEE_OBJ_NULL, qwesd_cpfm = QTEE_OBJ_NULL;\n'
                '\t\tint32_t qwesd_res = -999;\n'
                '\t\tif (qtee_open_named_env_locked("qwesd", &qwesd_env, &qwesd_res) == 0) {\n'
                '\t\t\tqtee_diag_ext.qwesd_env_res = 0;\n'
                '\t\t\tif (qtee_env_open_uid(qwesd_env, QTEE_UID_CPFM, &qwesd_cpfm) == 0) {\n'
                '\t\t\t\t(void)qtee_pfm_install_from_vfs_locked(qwesd_cpfm, 2u);\n'
                '\t\t\t\tqtee_obj_release_locked(qwesd_cpfm);\n'
                '\t\t\t\thas1118 = qtee_pfm_query_fids_locked(qtee_cpfm_obj);\n'
                '\t\t\t}\n'
                '\t\t\tqtee_obj_release_locked(qwesd_env);\n'
                '\t\t} else {\n'
                '\t\t\tqtee_diag_ext.qwesd_env_res = qwesd_res;\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (!has1118) {\n'
                '\t\t(void)qtee_pfm_install_from_vfs_locked(qtee_cpfm_obj, qtee_diag_ext.cpfm_via_ssg ? 1u : 0u);\n'
                '\t\thas1118 = qtee_pfm_query_fids_locked(qtee_cpfm_obj);\n'
                '\t}\n'
                '\n'
                '\tqtee_cb_post_armed = true;\n'
                '\t__atomic_store_n(&qtee_ready_flag, 1, __ATOMIC_RELEASE);\n'
                '\tprintf("qtee: CPFM (UID 119) ready (handle=%u via_ssg=%u has1118=%u tzsc=%u rpmb=%llu fs=%llu gpfs=%llu time=%llu)\\n",\n'
                '\t    qtee_cpfm_obj, qtee_diag_ext.cpfm_via_ssg, qtee_diag_ext.fids_has1118, qtee_tzsc_svc,\n'
                '\t    (unsigned long long)qtee_rpmb_ops, (unsigned long long)qtee_fs_ops,\n'
                '\t    (unsigned long long)qtee_gpfs_ops, (unsigned long long)qtee_time_ops);\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\tqtee_tzsc_maybe_wake_unlocked();\n'
                '\treturn 0;',
            ),
            (
                '\t\tif (e == 0 && res == QTEE_OBJ_OK) {\n'
                '\t\t\t*resp_len_out = bo.out_len;\n'
                '\t\t\tqtee_pfm_ok++;\n'
                '\t\t\tlck_mtx_unlock(&qtee_lock);\n'
                '\t\t\treturn 0;\n'
                '\t\t}',
                '\t\tif (e == 0 && res == QTEE_OBJ_OK) {\n'
                '\t\t\t*resp_len_out = bo.out_len;\n'
                '\t\t\tqtee_pfm_ok++;\n'
                '\t\t\tqtee_last_pfm_res = 0;\n'
                '\t\t\tlck_mtx_unlock(&qtee_lock);\n'
                '\t\t\tqtee_tzsc_maybe_wake_unlocked();\n'
                '\t\t\treturn 0;\n'
                '\t\t}',
            ),
            (
                '\tqtee_pfm_err++;\n'
                '\tprintf("qtee: CPFM op=%u failed (e=%d res=%d rpmb_ops=%llu fs_ops=%llu time_ops=%llu)\\n",\n'
                '\t    op, e, res, qtee_rpmb_ops, qtee_fs_ops, qtee_time_ops);\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\treturn e != 0 ? -e : (res != 0 ? res : -EIO);',
                '\tqtee_pfm_err++;\n'
                '\tqtee_last_pfm_res = (e != 0) ? -e : (res != 0 ? res : -EIO);\n'
                '\tprintf("qtee: CPFM op=%u failed (e=%d res=%d rpmb_ops=%llu fs_ops=%llu time_ops=%llu)\\n",\n'
                '\t    op, e, res, (unsigned long long)qtee_rpmb_ops,\n'
                '\t    (unsigned long long)qtee_fs_ops, (unsigned long long)qtee_time_ops);\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\tqtee_tzsc_maybe_wake_unlocked();\n'
                '\treturn e != 0 ? -e : (res != 0 ? res : -EIO);',
            ),
            (
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\treturn ok;\n'
                '}\n'
                '\n'
                '#include "annibale_qtee_compat.inc"',
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\treturn ok;\n'
                '}\n'
                '\n'
                'int\n'
                'annibale_qtee_tzsc_register_cb(void (*wake_fn)(void))\n'
                '{\n'
                '\t__atomic_store_n(&qtee_tzsc_wake_fn, wake_fn, __ATOMIC_RELEASE);\n'
                '\tif (!__atomic_load_n(&qtee_ready_flag, __ATOMIC_ACQUIRE)) {\n'
                '\t\tint ie = annibale_qtee_init();\n'
                '\t\tif (ie != 0) {\n'
                '\t\t\treturn -ie;\n'
                '\t\t}\n'
                '\t}\n'
                '\tlck_mtx_lock(&qtee_lock);\n'
                '\tif (qtee_tzsc_svc == QTEE_OBJ_NULL) {\n'
                '\t\tqtee_load_tzsc_locked(qtee_ssg_env != QTEE_OBJ_NULL ? qtee_ssg_env : qtee_client_env);\n'
                '\t\tif (qtee_tzsc_svc == QTEE_OBJ_NULL && qtee_ssg_env != QTEE_OBJ_NULL && qtee_client_env != QTEE_OBJ_NULL) {\n'
                '\t\t\tqtee_load_tzsc_locked(qtee_client_env);\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (qtee_tzsc_svc == QTEE_OBJ_NULL) {\n'
                '\t\tlck_mtx_unlock(&qtee_lock);\n'
                '\t\treturn -ENOENT;\n'
                '\t}\n'
                '\tuint32_t cb_h = QTEE_HANDLE_MAKE_LOCAL(QTEE_CBOBJ_SRVR_ID, QTEE_TZSC_CB_OBJID);\n'
                '\tint32_t res = -1;\n'
                '\tint e = EIO;\n'
                '\tfor (unsigned attempt = 0; attempt < 3u; attempt++) {\n'
                '\t\tres = -1;\n'
                '\t\te = qtee_invoke(qtee_tzsc_svc, QTEE_TZSC_OP_REGISTER_CB,\n'
                '\t\t    NULL, 0, NULL, 0, &cb_h, 1, NULL, 0, &res);\n'
                '\t\tif (e == 0 && res == QTEE_OBJ_ERR_BUSY && attempt + 1u < 3u) {\n'
                '\t\t\tIOSleep(200);\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tbreak;\n'
                '\t}\n'
                '\tqtee_diag_ext.tzsc_cb_res = (e != 0) ? -e : res;\n'
                '\tprintf("qtee: tzsc.registerCB(svc=%u cb=%#x) -> e=%d res=%d tx_q=%u\\n",\n'
                '\t    qtee_tzsc_svc, cb_h, e, (int)res, qtee_tzsc_tx_count);\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\tqtee_tzsc_maybe_wake_unlocked();\n'
                '\treturn (e == 0 && res == QTEE_OBJ_OK) ? 0 : (e != 0 ? -e : (res != 0 ? res : -EIO));\n'
                '}\n'
                '\n'
                'int\n'
                'annibale_qtee_tzsc_send_msg(const uint8_t *data, size_t len)\n'
                '{\n'
                '\tif (data == NULL || len == 0 || len > QTEE_TZSC_MAX_MSG) {\n'
                '\t\treturn -EINVAL;\n'
                '\t}\n'
                '\tif (!__atomic_load_n(&qtee_ready_flag, __ATOMIC_ACQUIRE)) {\n'
                '\t\tint ie = annibale_qtee_init();\n'
                '\t\tif (ie != 0) {\n'
                '\t\t\treturn -ie;\n'
                '\t\t}\n'
                '\t}\n'
                '\tlck_mtx_lock(&qtee_lock);\n'
                '\tif (qtee_tzsc_svc == QTEE_OBJ_NULL) {\n'
                '\t\tlck_mtx_unlock(&qtee_lock);\n'
                '\t\treturn -ENOENT;\n'
                '\t}\n'
                '\tstruct qtee_buf_arg bi = { .ptr = __DECONST(uint8_t *, data), .size = len };\n'
                '\tint32_t res = -1;\n'
                '\tint e = qtee_invoke(qtee_tzsc_svc, QTEE_TZSC_OP_SEND_MSG,\n'
                '\t    &bi, 1, NULL, 0, NULL, 0, NULL, 0, &res);\n'
                '\tprintf("qtee: tzsc.sendMsg(%zuB) -> e=%d res=%d tx_q=%u\\n",\n'
                '\t    len, e, (int)res, qtee_tzsc_tx_count);\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\tqtee_tzsc_maybe_wake_unlocked();\n'
                '\treturn (e == 0 && res == QTEE_OBJ_OK) ? 0 : (e != 0 ? -e : (res != 0 ? res : -EIO));\n'
                '}\n'
                '\n'
                'bool\n'
                'annibale_qtee_tzsc_pop_tx(uint8_t *out, size_t cap, size_t *len_out)\n'
                '{\n'
                '\tif (out == NULL || cap == 0 || len_out == NULL) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t*len_out = 0;\n'
                '\tif (__atomic_load_n(&qtee_tzsc_tx_count, __ATOMIC_ACQUIRE) == 0u) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\tbool got = false;\n'
                '\tlck_mtx_lock(&qtee_lock);\n'
                '\tif (qtee_tzsc_tx_count > 0u) {\n'
                '\t\tstruct qtee_tzsc_tx_slot *s = &qtee_tzsc_tx_q[qtee_tzsc_tx_head];\n'
                '\t\tsize_t n = MIN((size_t)s->len, cap);\n'
                '\t\tif (n > 0) {\n'
                '\t\t\tmemcpy(out, s->data, n);\n'
                '\t\t}\n'
                '\t\t*len_out = n;\n'
                '\t\tqtee_tzsc_tx_head = (qtee_tzsc_tx_head + 1u) % QTEE_TZSC_TX_Q_DEPTH;\n'
                '\t\t__atomic_store_n(&qtee_tzsc_tx_count, qtee_tzsc_tx_count - 1u, __ATOMIC_RELEASE);\n'
                '\t\tgot = (n > 0);\n'
                '\t}\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\treturn got;\n'
                '}\n'
                '\n'
                'bool\n'
                'annibale_qtee_persist_file_copy(const char *vfs_path, uint8_t **data_out, uint32_t *size_out)\n'
                '{\n'
                '\tchar norm[QTEE_VFS_PATH_MAX];\n'
                '\tbool found = false;\n'
                '\tif (vfs_path == NULL || data_out == NULL || size_out == NULL) {\n'
                '\t\treturn false;\n'
                '\t}\n'
                '\t*data_out = NULL;\n'
                '\t*size_out = 0;\n'
                '\tqtee_vfs_norm_path(vfs_path, norm, sizeof(norm));\n'
                '\tlck_mtx_lock(&qtee_lock);\n'
                '\tif (!qtee_vfs_seeded) {\n'
                '\t\tqtee_vfs_seed_from_persist();\n'
                '\t}\n'
                '\tint idx = qtee_vfs_find(norm);\n'
                '\tif (idx >= 0 && !qtee_vfs_nodes[idx].is_dir && qtee_vfs_nodes[idx].size <= (1024u * 1024u)) {\n'
                '\t\tsize_t sz = qtee_vfs_nodes[idx].size;\n'
                '\t\tif (sz == 0) {\n'
                '\t\t\tfound = true;\n'
                '\t\t} else if (qtee_vfs_nodes[idx].data != NULL) {\n'
                '\t\t\tuint8_t *copy = kalloc_data(sz, Z_WAITOK);\n'
                '\t\t\tif (copy != NULL) {\n'
                '\t\t\t\tmemcpy(copy, qtee_vfs_nodes[idx].data, sz);\n'
                '\t\t\t\t*data_out = copy;\n'
                '\t\t\t\t*size_out = (uint32_t)sz;\n'
                '\t\t\t\tfound = true;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t}\n'
                '\tlck_mtx_unlock(&qtee_lock);\n'
                '\treturn found;\n'
                '}\n'
                '\n'
                'void\n'
                'annibale_qtee_get_diag(int *ready, uint64_t *calls, uint64_t *ok, uint64_t *err,\n'
                '    uint64_t *rpmb_ops, uint64_t *fs_ops, uint64_t *time_ops, int32_t *last_res)\n'
                '{\n'
                '\tif (ready != NULL) *ready = qtee_ready_flag;\n'
                '\tif (calls != NULL) *calls = qtee_pfm_calls;\n'
                '\tif (ok != NULL) *ok = qtee_pfm_ok;\n'
                '\tif (err != NULL) *err = qtee_pfm_err;\n'
                '\tif (rpmb_ops != NULL) *rpmb_ops = qtee_rpmb_ops;\n'
                '\tif (fs_ops != NULL) *fs_ops = qtee_fs_ops;\n'
                '\tif (time_ops != NULL) *time_ops = qtee_time_ops;\n'
                '\tif (last_res != NULL) *last_res = qtee_last_pfm_res;\n'
                '}\n'
                '\n'
                'void\n'
                'annibale_qtee_get_diag_ext(struct annibale_qtee_diag_ext *out)\n'
                '{\n'
                '\tif (out == NULL) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\t*out = qtee_diag_ext;\n'
                '\tout->gpfs_ops = qtee_gpfs_ops;\n'
                '\tout->rpmb_rd_ops = qtee_rpmb_rd_ops;\n'
                '\tout->rpmb_wr_ops = qtee_rpmb_wr_ops;\n'
                '\tout->store0_size = qtee_store0_size;\n'
                '\tout->store0_hdr = qtee_store0_hdr;\n'
                '\tout->fs_miss_cnt = qtee_fs_miss_cnt;\n'
                '\tout->gpfs_miss_cnt = qtee_gpfs_miss_cnt;\n'
                '\tstrlcpy(out->last_miss_fs, qtee_last_miss_fs, sizeof(out->last_miss_fs));\n'
                '\tstrlcpy(out->last_miss_gpfs, qtee_last_miss_gpfs, sizeof(out->last_miss_gpfs));\n'
                '\tstrlcpy(out->cb_trace, qtee_cb_trace, sizeof(out->cb_trace));\n'
                '\tstrlcpy(out->cb_post, qtee_cb_post, sizeof(out->cb_post));\n'
                '\tstrlcpy(out->storage_last, qtee_storage_last, sizeof(out->storage_last));\n'
                '}\n'
                '\n'
                '#include "annibale_qtee_compat.inc"',
            ),
        ],
        "bixi-qtee-persist-copy-and-diag",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_tftp.inc"),
        [
            (
                '#define TFTP_FILES                      16u',
                '#define TFTP_FILES                      64u',
            ),
            (
                'static struct tftp_file *\n'
                'tftp_file_named(const char *name, bool create)',
                '#ifndef ANNIBALE_TFTP_HOST_TEST\n'
                'extern bool annibale_qtee_persist_file_copy(const char *vfs_path, uint8_t **data_out, uint32_t *size_out);\n'
                '#endif\n'
                '\n'
                'static uint32_t tftp_stat_rrq, tftp_stat_wrq, tftp_stat_ok, tftp_stat_miss, tftp_stat_err, tftp_stat_seeded;\n'
                'static char tftp_miss_ring[192];\n'
                'static uint32_t tftp_miss_ring_len;\n'
                'static uint32_t tftp_miss_ring_cnt;\n'
                '\n'
                'static void\n'
                'tftp_note_miss(char tag, const char *name)\n'
                '{\n'
                '\tif (tftp_miss_ring_cnt >= 6u || tftp_miss_ring_len + 6u >= sizeof(tftp_miss_ring) || name == NULL) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tsize_t nlen = strlen(name);\n'
                '\tconst char *tail = nlen > 26u ? (name + nlen - 26u) : name;\n'
                '\tsize_t rem = sizeof(tftp_miss_ring) - (size_t)tftp_miss_ring_len;\n'
                '\tint w = snprintf(tftp_miss_ring + tftp_miss_ring_len, rem, "%s%c:%.26s",\n'
                '\t    tftp_miss_ring_len > 0 ? " " : "", tag, tail);\n'
                '\tif (w > 0) {\n'
                '\t\tif ((size_t)w >= rem) {\n'
                '\t\t\ttftp_miss_ring_len = (uint32_t)(sizeof(tftp_miss_ring) - 1u);\n'
                '\t\t} else {\n'
                '\t\t\ttftp_miss_ring_len += (uint32_t)w;\n'
                '\t\t}\n'
                '\t\ttftp_miss_ring_cnt++;\n'
                '\t}\n'
                '}\n'
                '\n'
                'void annibale_tftp_get_diag(char *out, size_t cap);\n'
                'void\n'
                'annibale_tftp_get_diag(char *out, size_t cap)\n'
                '{\n'
                '\tif (out == NULL || cap == 0) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tuint32_t rrq = __atomic_load_n(&tftp_stat_rrq, __ATOMIC_RELAXED);\n'
                '\tuint32_t wrq = __atomic_load_n(&tftp_stat_wrq, __ATOMIC_RELAXED);\n'
                '\tuint32_t ok = __atomic_load_n(&tftp_stat_ok, __ATOMIC_RELAXED);\n'
                '\tuint32_t miss = __atomic_load_n(&tftp_stat_miss, __ATOMIC_RELAXED);\n'
                '\tuint32_t err = __atomic_load_n(&tftp_stat_err, __ATOMIC_RELAXED);\n'
                '\tuint32_t seeded = __atomic_load_n(&tftp_stat_seeded, __ATOMIC_RELAXED);\n'
                '\tif (tftp_miss_ring[0] != \'\\0\') {\n'
                '\t\tsnprintf(out, cap, "rrq=%u wrq=%u ok=%u miss=%u err=%u seed=%u [%s]",\n'
                '\t\t    rrq, wrq, ok, miss, err, seeded, tftp_miss_ring);\n'
                '\t} else {\n'
                '\t\tsnprintf(out, cap, "rrq=%u wrq=%u ok=%u miss=%u err=%u seed=%u",\n'
                '\t\t    rrq, wrq, ok, miss, err, seeded);\n'
                '\t}\n'
                '}\n'
                '\n'
                'static struct tftp_file *\n'
                'tftp_file_named(const char *name, bool create)',
            ),
            (
                '\twritable = tftp_is_writable_path(name);\n'
                '\treadonly = opcode == TFTP_RRQ && tftp_is_readonly_path(name);\n'
                '\tif (writable) {\n'
                '\t\tfile = tftp_file_named(name, opcode == TFTP_WRQ);\n'
                '\t}\n'
                '\tif (file == NULL && readonly) {',
                '\tif (opcode == TFTP_WRQ) {\n'
                '\t\t__atomic_add_fetch(&tftp_stat_wrq, 1u, __ATOMIC_RELAXED);\n'
                '\t} else {\n'
                '\t\t__atomic_add_fetch(&tftp_stat_rrq, 1u, __ATOMIC_RELAXED);\n'
                '\t}\n'
                '\twritable = tftp_is_writable_path(name);\n'
                '\treadonly = opcode == TFTP_RRQ && tftp_is_readonly_path(name);\n'
                '\tif (writable) {\n'
                '\t\tfile = tftp_file_named(name, opcode == TFTP_WRQ);\n'
                '#ifndef ANNIBALE_TFTP_HOST_TEST\n'
                '\t\tif (file == NULL && opcode == TFTP_RRQ && tftp_may_unlink(name)) {\n'
                '\t\t\tchar ppath[256];\n'
                '\t\t\tuint8_t *pbuf = NULL;\n'
                '\t\t\tuint32_t psz = 0;\n'
                '\t\t\tint pn = snprintf(ppath, sizeof(ppath), "/persist/rfs/msm/mpss/%s", name + 11);\n'
                '\t\t\tif (pn > 0 && (size_t)pn < sizeof(ppath) &&\n'
                '\t\t\t    annibale_qtee_persist_file_copy(ppath, &pbuf, &psz)) {\n'
                '\t\t\t\tstruct tftp_file *seeded = tftp_file_named(name, true);\n'
                '\t\t\t\tif (seeded != NULL) {\n'
                '\t\t\t\t\tseeded->data = (psz == 0) ? __DECONST(uint8_t *, "") : pbuf;\n'
                '\t\t\t\t\tseeded->size = psz;\n'
                '\t\t\t\t\tseeded->room = psz;\n'
                '\t\t\t\t\tseeded->borrowed = (psz == 0);\n'
                '\t\t\t\t\tseeded->node = node;\n'
                '\t\t\t\t\tfile = seeded;\n'
                '\t\t\t\t\t__atomic_add_fetch(&tftp_stat_seeded, 1u, __ATOMIC_RELAXED);\n'
                '\t\t\t\t\tprintf("annibale-tftp: seeded %s from %s (%u B)\\n", name, ppath, psz);\n'
                '\t\t\t\t} else if (pbuf != NULL && psz > 0) {\n'
                '\t\t\t\t\tkfree_data(pbuf, psz);\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '#endif\n'
                '\t}\n'
                '\tif (file == NULL && readonly) {',
            ),
            (
                '\tif (file == NULL) {\n'
                '\t\ttftp_send_error(node, port, 1, "file not found");\n'
                '\t\treturn;\n'
                '\t}',
                '\tif (file == NULL) {\n'
                '\t\t__atomic_add_fetch(&tftp_stat_miss, 1u, __ATOMIC_RELAXED);\n'
                '\t\ttftp_note_miss(opcode == TFTP_WRQ ? \'W\' : \'R\', name);\n'
                '\t\ttftp_send_error(node, port, 1, "file not found");\n'
                '\t\treturn;\n'
                '\t}\n'
                '\t__atomic_add_fetch(&tftp_stat_ok, 1u, __ATOMIC_RELAXED);',
            ),
            (
                '\t\t\tif (!tftp_file_room(s->file, s->file->size + n)) {\n'
                '\t\t\t\ttftp_send_error(from_node, from_port, 3, "no room");\n'
                '\t\t\t\ts->active = false;\n'
                '\t\t\t\treturn;\n'
                '\t\t\t}',
                '\t\t\tif (!tftp_file_room(s->file, s->file->size + n)) {\n'
                '\t\t\t\t__atomic_add_fetch(&tftp_stat_err, 1u, __ATOMIC_RELAXED);\n'
                '\t\t\t\ttftp_note_miss(\'O\', s->file->name);\n'
                '\t\t\t\ttftp_send_error(from_node, from_port, 3, "no room");\n'
                '\t\t\t\ts->active = false;\n'
                '\t\t\t\treturn;\n'
                '\t\t\t}',
            ),
            (
                '\t} else if (opcode == TFTP_ERROR) {\n'
                '\t\tif (tftp_logged++ < 400u) {\n'
                '\t\t\tprintf("annibale-tftp: %s: client ended with error %u\\n", s->file->name, block);\n'
                '\t\t}\n'
                '\t\ts->active = false;\n'
                '\t}',
                '\t} else if (opcode == TFTP_ERROR) {\n'
                '\t\t__atomic_add_fetch(&tftp_stat_err, 1u, __ATOMIC_RELAXED);\n'
                '\t\ttftp_note_miss(\'E\', s->file->name);\n'
                '\t\tif (tftp_logged++ < 400u) {\n'
                '\t\t\tprintf("annibale-tftp: %s: client ended with error %u\\n", s->file->name, block);\n'
                '\t\t}\n'
                '\t\ts->active = false;\n'
                '\t}',
            ),
        ],
        "bixi-tftp-persist-mpss-seed",
    )

    # 35. Stage 4.2/4.3/4.4: Export persistent MPSS crash reason (SMEM 421), SSR live state/outcome,
    #     qteels counters + per-call trace (first 4 + last call with 8B req + 16B resp header), and
    #     IPA bringup stage/stop/dpm/qmi.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_modem_boot.inc"),
        [
            (
                'static void\n'
                'modem_log_crash_reason(void)\n'
                '{\n'
                '\tuint32_t sz = 0, at = smem_find_mpss_item(ITEM_MPSS_CRASH_REASON, &sz);\n'
                '\tchar raw[256] = { 0 }, clean[256] = { 0 };\n'
                '\tuint32_t len;\n'
                '\n'
                '\tif (at == 0 || sz == 0) {\n'
                '\t\tat = smem_find_item_in_partition(SMEM_HOST_GLOBAL, SMEM_HOST_GLOBAL, ITEM_MPSS_CRASH_REASON, &sz);\n'
                '\t}\n'
                '\tif (at == 0 || sz == 0) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tlen = sz < sizeof(raw) - 1 ? sz : (uint32_t)(sizeof(raw) - 1);\n'
                '\tsmem_read_bytes(at, raw, len);\n'
                '\tmodem_sanitize_crash_str(raw, len, clean, sizeof(clean));\n'
                '\tif (clean[0] != \'\\0\') {\n'
                '\t\tprintf("annibale-modem: MPSS crash reason (SMEM 421): %s\\n", clean);\n'
                '\t}\n'
                '}',
                'static char bixi_last_crash_reason[160];\n'
                'static uint32_t bixi_crash_reason_seq;\n'
                '\n'
                'void annibale_modem_last_crash_str(char *out, size_t cap, uint32_t *seq_out);\n'
                'void\n'
                'annibale_modem_last_crash_str(char *out, size_t cap, uint32_t *seq_out)\n'
                '{\n'
                '\tif (seq_out != NULL) {\n'
                '\t\t*seq_out = __atomic_load_n(&bixi_crash_reason_seq, __ATOMIC_ACQUIRE);\n'
                '\t}\n'
                '\tif (out != NULL && cap > 0) {\n'
                '\t\tstrlcpy(out, bixi_last_crash_reason, cap);\n'
                '\t}\n'
                '}\n'
                '\n'
                'static void\n'
                'modem_log_crash_reason(void)\n'
                '{\n'
                '\tuint32_t sz = 0, at = smem_find_mpss_item(ITEM_MPSS_CRASH_REASON, &sz);\n'
                '\tchar raw[256] = { 0 }, clean[256] = { 0 };\n'
                '\tuint32_t len;\n'
                '\n'
                '\tif (at == 0 || sz == 0) {\n'
                '\t\tat = smem_find_item_in_partition(SMEM_HOST_GLOBAL, SMEM_HOST_GLOBAL, ITEM_MPSS_CRASH_REASON, &sz);\n'
                '\t}\n'
                '\tif (at == 0 || sz == 0) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tlen = sz < sizeof(raw) - 1 ? sz : (uint32_t)(sizeof(raw) - 1);\n'
                '\tsmem_read_bytes(at, raw, len);\n'
                '\tmodem_sanitize_crash_str(raw, len, clean, sizeof(clean));\n'
                '\tif (clean[0] != \'\\0\') {\n'
                '\t\tstrlcpy(bixi_last_crash_reason, clean, sizeof(bixi_last_crash_reason));\n'
                '\t\t__atomic_add_fetch(&bixi_crash_reason_seq, 1u, __ATOMIC_RELEASE);\n'
                '\t\tprintf("annibale-modem: MPSS crash reason (SMEM 421): %s\\n", clean);\n'
                '\t}\n'
                '}',
            ),
        ],
        "bixi-modem-persist-crash-reason",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_modem_ssr.inc"),
        [
            (
                'static uint32_t mpss_crash_count, mpss_restart_count;\n'
                'static uint32_t mpss_ssr_force_mode;',
                'static uint32_t mpss_crash_count, mpss_restart_count;\n'
                'static uint32_t mpss_ssr_force_mode;\n'
                'static char bixi_last_ssr_outcome[64];\n'
                '\n'
                'void annibale_modem_get_ssr_diag(int *running, int *offline, uint32_t *crashes,\n'
                '    uint32_t *restarts, char *outcome, size_t cap);\n'
                'void\n'
                'annibale_modem_get_ssr_diag(int *running, int *offline, uint32_t *crashes,\n'
                '    uint32_t *restarts, char *outcome, size_t cap)\n'
                '{\n'
                '\tif (running != NULL) *running = mpss_running ? 1 : 0;\n'
                '\tif (offline != NULL) *offline = mpss_offline ? 1 : 0;\n'
                '\tif (crashes != NULL) *crashes = mpss_crash_count;\n'
                '\tif (restarts != NULL) *restarts = mpss_restart_count;\n'
                '\tif (outcome != NULL && cap > 0) {\n'
                '\t\tstrlcpy(outcome, bixi_last_ssr_outcome, cap);\n'
                '\t}\n'
                '}',
            ),
            (
                '\tmpss_offline = !restart;\n'
                '\tprintf("annibale-modem: MPSS crash #%u handled: GLINK rx=%u tx=%u, PAS_SHUTDOWN modem=(%lld,%#llx) tries=%u "\n'
                '\t    "dtb=(%lld,%#llx), load_state off=%d, proxy votes dropped=%d, SMEM lock owner=%#x; %s (restart %u of %u)\\n",\n'
                '\t    mpss_crash_count, glink_rx, glink_tx, fw_rc, fw_res1, fw_tries, dtb_rc, dtb_res1, load_state_off ? 1 : 0,\n'
                '\t    votes_dropped ? 1 : 0, lock_owner, outcome, mpss_restart_count, MPSS_SSR_MAX_RESTARTS);\n'
                '\tif (restart && !modem_start()) {\n'
                '\t\tmpss_offline = true;\n'
                '\t\tprintf("annibale-modem: MPSS restart %u did not start the image; left off\\n", mpss_restart_count);\n'
                '\t}',
                '\tmpss_offline = !restart;\n'
                '\tstrlcpy(bixi_last_ssr_outcome, outcome, sizeof(bixi_last_ssr_outcome));\n'
                '\tprintf("annibale-modem: MPSS crash #%u handled: GLINK rx=%u tx=%u, PAS_SHUTDOWN modem=(%lld,%#llx) tries=%u "\n'
                '\t    "dtb=(%lld,%#llx), load_state off=%d, proxy votes dropped=%d, SMEM lock owner=%#x; %s (restart %u of %u)\\n",\n'
                '\t    mpss_crash_count, glink_rx, glink_tx, fw_rc, fw_res1, fw_tries, dtb_rc, dtb_res1, load_state_off ? 1 : 0,\n'
                '\t    votes_dropped ? 1 : 0, lock_owner, outcome, mpss_restart_count, MPSS_SSR_MAX_RESTARTS);\n'
                '\tif (restart && !modem_start()) {\n'
                '\t\tmpss_offline = true;\n'
                '\t\tstrlcpy(bixi_last_ssr_outcome, "left off: restart start failed", sizeof(bixi_last_ssr_outcome));\n'
                '\t\tprintf("annibale-modem: MPSS restart %u did not start the image; left off\\n", mpss_restart_count);\n'
                '\t}',
            ),
        ],
        "bixi-modem-ssr-diag-export",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_modem_qteels.inc"),
        [
            (
                'static uint16_t svc_qteels_ind_txn = 1u;',
                'static uint16_t svc_qteels_ind_txn = 1u;\n'
                'static uint32_t svc_qteels_reqs, svc_qteels_ok, svc_qteels_last_st;\n'
                'static int svc_qteels_last_rc;\n'
                '\n'
                'struct svc_qteels_trace {\n'
                '\tbool     valid;\n'
                '\tuint16_t txn;\n'
                '\tuint8_t  sec;\n'
                '\tuint16_t req_len;\n'
                '\tuint16_t resp_len;\n'
                '\tint32_t  rc;\n'
                '\tuint32_t st;\n'
                '\tint32_t  send_err;\n'
                '\tuint8_t  req_head[8];\n'
                '\tuint8_t  resp_head[16];\n'
                '};\n'
                '\n'
                'static struct svc_qteels_trace svc_qteels_first[4];\n'
                'static struct svc_qteels_trace svc_qteels_last_tr;\n'
                '\n'
                'void annibale_qteels_get_diag(uint32_t *reqs, uint32_t *ok, int *last_rc, uint32_t *last_st);\n'
                'void\n'
                'annibale_qteels_get_diag(uint32_t *reqs, uint32_t *ok, int *last_rc, uint32_t *last_st)\n'
                '{\n'
                '\tif (reqs != NULL) *reqs = svc_qteels_reqs;\n'
                '\tif (ok != NULL) *ok = svc_qteels_ok;\n'
                '\tif (last_rc != NULL) *last_rc = svc_qteels_last_rc;\n'
                '\tif (last_st != NULL) *last_st = svc_qteels_last_st;\n'
                '}\n'
                '\n'
                'static void\n'
                'svc_qteels_record_trace(uint32_t seq_idx, uint16_t txn, uint8_t sec, uint16_t req_len,\n'
                '    size_t resp_len, int rc, uint32_t st, int send_err, const uint8_t *req_buf, const uint8_t *resp_buf)\n'
                '{\n'
                '\tstruct svc_qteels_trace tr;\n'
                '\tbzero(&tr, sizeof(tr));\n'
                '\ttr.valid = true;\n'
                '\ttr.txn = txn;\n'
                '\ttr.sec = sec;\n'
                '\ttr.req_len = req_len;\n'
                '\ttr.resp_len = (uint16_t)(resp_len > 0xffffu ? 0xffffu : resp_len);\n'
                '\ttr.rc = (int32_t)rc;\n'
                '\ttr.st = st;\n'
                '\ttr.send_err = (int32_t)send_err;\n'
                '\tif (req_buf != NULL && req_len > 0) {\n'
                '\t\tsize_t qh = req_len < 8u ? req_len : 8u;\n'
                '\t\tmemcpy(tr.req_head, req_buf, qh);\n'
                '\t}\n'
                '\tif (resp_buf != NULL && resp_len > 0) {\n'
                '\t\tsize_t rh = resp_len < 16u ? resp_len : 16u;\n'
                '\t\tmemcpy(tr.resp_head, resp_buf, rh);\n'
                '\t}\n'
                '\tif (seq_idx < 4u) {\n'
                '\t\tsvc_qteels_first[seq_idx] = tr;\n'
                '\t}\n'
                '\tsvc_qteels_last_tr = tr;\n'
                '}\n'
                '\n'
                'static size_t\n'
                'svc_qteels_append_one(char *out, size_t cap, size_t pos, const char *pfx, const struct svc_qteels_trace *tr)\n'
                '{\n'
                '\tif (!tr->valid || pos + 1u >= cap) {\n'
                '\t\treturn pos;\n'
                '\t}\n'
                '\tint w = snprintf(out + pos, cap - pos,\n'
                '\t    "%s%s(t%u s%u q%u r%u rc%d st%u se%d qh=%02x%02x%02x%02x%02x%02x%02x%02x "\n'
                '\t    "rh=%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x%02x)",\n'
                '\t    pos > 0 ? " " : "", pfx, (unsigned)tr->txn, (unsigned)tr->sec,\n'
                '\t    (unsigned)tr->req_len, (unsigned)tr->resp_len, (int)tr->rc,\n'
                '\t    (unsigned)tr->st, (int)tr->send_err,\n'
                '\t    tr->req_head[0], tr->req_head[1], tr->req_head[2], tr->req_head[3],\n'
                '\t    tr->req_head[4], tr->req_head[5], tr->req_head[6], tr->req_head[7],\n'
                '\t    tr->resp_head[0], tr->resp_head[1], tr->resp_head[2], tr->resp_head[3],\n'
                '\t    tr->resp_head[4], tr->resp_head[5], tr->resp_head[6], tr->resp_head[7],\n'
                '\t    tr->resp_head[8], tr->resp_head[9], tr->resp_head[10], tr->resp_head[11],\n'
                '\t    tr->resp_head[12], tr->resp_head[13], tr->resp_head[14], tr->resp_head[15]);\n'
                '\tif (w <= 0) {\n'
                '\t\treturn pos;\n'
                '\t}\n'
                '\tif ((size_t)w >= cap - pos) {\n'
                '\t\treturn cap - 1u;\n'
                '\t}\n'
                '\treturn pos + (size_t)w;\n'
                '}\n'
                '\n'
                'void annibale_qteels_format_trace(char *out, size_t cap);\n'
                'void\n'
                'annibale_qteels_format_trace(char *out, size_t cap)\n'
                '{\n'
                '\tif (out == NULL || cap == 0) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tout[0] = \'\\0\';\n'
                '\tsize_t pos = 0;\n'
                '\tstatic const char *const tags[4] = { "#0", "#1", "#2", "#3" };\n'
                '\tfor (uint32_t i = 0; i < 4u; i++) {\n'
                '\t\tpos = svc_qteels_append_one(out, cap, pos, tags[i], &svc_qteels_first[i]);\n'
                '\t}\n'
                '\tif (svc_qteels_reqs > 4u && svc_qteels_last_tr.valid) {\n'
                '\t\tpos = svc_qteels_append_one(out, cap, pos, "L", &svc_qteels_last_tr);\n'
                '\t}\n'
                '}',
            ),
            (
                'static void\n'
                'svc_qteels_worker(__unused void *arg, __unused wait_result_t wr)\n'
                '{\n'
                '\t/* Warm up QTEE listeners and qwes TA proactively once modem services start. */\n'
                '\t(void)annibale_qtee_init();\n'
                '\n'
                '\tuint8_t *resp_buf = kalloc_data(QMI_QTEELS_MAX_DATA, Z_WAITOK);\n'
                '\tif (resp_buf == NULL) {\n'
                '\t\tprintf("annibale-modem: qteels worker OOM\\n");\n'
                '\t\treturn;\n'
                '\t}\n'
                '\n'
                '\tfor (;;) {\n'
                '\t\tstruct svc_qteels_item item;\n'
                '\t\tbool have = false;\n'
                '\n'
                '\t\tlck_mtx_lock(&svc_qteels_lock);\n'
                '\t\twhile (svc_qteels_q_count == 0) {\n'
                '\t\t\t(void)msleep(&svc_qteels_q_count, &svc_qteels_lock, PZERO, "qteels-w", NULL);\n'
                '\t\t}\n'
                '\t\titem = svc_qteels_queue[svc_qteels_q_head];\n'
                '\t\tsvc_qteels_queue[svc_qteels_q_head].used = false;\n'
                '\t\tsvc_qteels_q_head = (svc_qteels_q_head + 1u) % QTEELS_QUEUE_DEPTH;\n'
                '\t\tsvc_qteels_q_count--;\n'
                '\t\thave = item.used;\n'
                '\t\tlck_mtx_unlock(&svc_qteels_lock);\n'
                '\n'
                '\t\tif (!have) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\n'
                '\t\tsize_t resp_len = 0;\n'
                '\t\tbzero(resp_buf, QMI_QTEELS_MAX_DATA);\n'
                '\t\tint rc = annibale_qtee_pfm_check(item.is_secure != 0, item.req_data, item.req_len,\n'
                '\t\t    resp_buf, QMI_QTEELS_MAX_DATA, &resp_len);\n'
                '\n'
                '\t\tuint32_t ind_status;\n'
                '\t\tif (rc == 0) {\n'
                '\t\t\tind_status = 0u;\n'
                '\t\t} else if (!annibale_qtee_ready()) {\n'
                '\t\t\tind_status = 5u; /* no LicenseManager */\n'
                '\t\t} else {\n'
                '\t\t\tind_status = 6u; /* QTEE check error */\n'
                '\t\t}\n'
                '\n'
                '\t\tint send_err = svc_qteels_send_ind(item.from_node, item.from_port, ind_status,\n'
                '\t\t    item.transaction_id, item.is_secure, resp_buf, resp_len);\n'
                '\t\tprintf("annibale-modem: qteels txn=%u sec=%u req=%uB -> rc=%d status=%u resp=%zuB send_err=%d\\n",\n'
                '\t\t    item.transaction_id, item.is_secure, item.req_len, rc, ind_status, resp_len, send_err);\n'
                '\t}\n'
                '}',
                'static uint32_t svc_qteels_hold_ind = 1u;\n'
                '\n'
                'static void\n'
                'svc_qteels_process_item(const struct svc_qteels_item *item, uint8_t *resp_buf)\n'
                '{\n'
                '\tsize_t resp_len = 0;\n'
                '\tbzero(resp_buf, QMI_QTEELS_MAX_DATA);\n'
                '\tint rc = annibale_qtee_pfm_check(item->is_secure != 0, item->req_data, item->req_len,\n'
                '\t    resp_buf, QMI_QTEELS_MAX_DATA, &resp_len);\n'
                '\n'
                '\tuint32_t ind_status;\n'
                '\tif (rc == 0) {\n'
                '\t\tind_status = 0u;\n'
                '\t} else if (!annibale_qtee_ready()) {\n'
                '\t\tind_status = 5u; /* no LicenseManager */\n'
                '\t} else {\n'
                '\t\tind_status = 6u; /* QTEE check error */\n'
                '\t}\n'
                '\n'
                '\tuint32_t seq_idx = svc_qteels_reqs;\n'
                '\tsvc_qteels_reqs++;\n'
                '\tif (rc == 0) {\n'
                '\t\tsvc_qteels_ok++;\n'
                '\t}\n'
                '\tsvc_qteels_last_rc = rc;\n'
                '\tsvc_qteels_last_st = ind_status;\n'
                '\tint send_err;\n'
                '\tif (svc_qteels_hold_ind != 0u) {\n'
                '\t\t/* Hold async IND on bixi to prevent rtsar_framework.c:3546 Code (1,3,1) fatal; override via bixi_qteels_hold=0. */\n'
                '\t\tsend_err = -EAGAIN;\n'
                '\t} else {\n'
                '\t\tsend_err = svc_qteels_send_ind(item->from_node, item->from_port, ind_status,\n'
                '\t\t    item->transaction_id, item->is_secure, resp_buf, resp_len);\n'
                '\t}\n'
                '\tsvc_qteels_record_trace(seq_idx, item->transaction_id, item->is_secure, item->req_len,\n'
                '\t    resp_len, rc, ind_status, send_err, item->req_data, resp_buf);\n'
                '\tprintf("annibale-modem: qteels txn=%u sec=%u req=%uB -> rc=%d status=%u resp=%zuB send_err=%d%s\\n",\n'
                '\t    item->transaction_id, item->is_secure, item->req_len, rc, ind_status, resp_len, send_err,\n'
                '\t    svc_qteels_hold_ind != 0u ? " (held)" : "");\n'
                '}\n'
                '\n'
                'static void\n'
                'svc_qteels_worker(__unused void *arg, __unused wait_result_t wr)\n'
                '{\n'
                '\t/* Warm up QTEE listeners and qwes TA proactively once modem services start. */\n'
                '\t(void)annibale_qtee_init();\n'
                '\n'
                '\tuint8_t *resp_buf = kalloc_data(QMI_QTEELS_MAX_DATA, Z_WAITOK);\n'
                '\tif (resp_buf == NULL) {\n'
                '\t\tprintf("annibale-modem: qteels worker OOM\\n");\n'
                '\t\treturn;\n'
                '\t}\n'
                '\n'
                '\tfor (;;) {\n'
                '\t\tstruct svc_qteels_item item;\n'
                '\t\tbool have = false;\n'
                '\n'
                '\t\tlck_mtx_lock(&svc_qteels_lock);\n'
                '\t\twhile (svc_qteels_q_count == 0) {\n'
                '\t\t\t(void)msleep(&svc_qteels_q_count, &svc_qteels_lock, PZERO, "qteels-w", NULL);\n'
                '\t\t}\n'
                '\t\titem = svc_qteels_queue[svc_qteels_q_head];\n'
                '\t\tsvc_qteels_queue[svc_qteels_q_head].used = false;\n'
                '\t\tsvc_qteels_q_head = (svc_qteels_q_head + 1u) % QTEELS_QUEUE_DEPTH;\n'
                '\t\tsvc_qteels_q_count--;\n'
                '\t\thave = item.used;\n'
                '\t\tlck_mtx_unlock(&svc_qteels_lock);\n'
                '\n'
                '\t\tif (!have) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\n'
                '\t\tsvc_qteels_process_item(&item, resp_buf);\n'
                '\t}\n'
                '}',
            ),
            (
                'static void\n'
                'svc_qteels_start(void)\n'
                '{\n'
                '\tif (svc_qteels_port == NULL) {',
                'static void\n'
                'svc_qteels_start(void)\n'
                '{\n'
                '#ifndef ANNIBALE_FP_HOST_TEST\n'
                '\t{\n'
                '\t\tuint32_t hold_arg = svc_qteels_hold_ind;\n'
                '\t\tif (PE_parse_boot_argn("bixi_qteels_hold", &hold_arg, sizeof(hold_arg))) {\n'
                '\t\t\tsvc_qteels_hold_ind = hold_arg != 0u ? 1u : 0u;\n'
                '\t\t}\n'
                '\t}\n'
                '#endif\n'
                '\tif (svc_qteels_port == NULL) {',
            ),
        ],
        "bixi-qteels-diag-export",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_ipa_data.inc"),
        [
            (
                'bool\n'
                'annibale_ipa_data_ready(void)\n'
                '{\n'
                '\treturn __atomic_load_n(&ipa_data_is_ready, __ATOMIC_ACQUIRE);\n'
                '}',
                'bool\n'
                'annibale_ipa_data_ready(void)\n'
                '{\n'
                '\treturn __atomic_load_n(&ipa_data_is_ready, __ATOMIC_ACQUIRE);\n'
                '}\n'
                '\n'
                'void annibale_ipa_get_diag(int *stage, int *stop, int *dpm_open, int *qmi_ready);\n'
                'void\n'
                'annibale_ipa_get_diag(int *stage, int *stop, int *dpm_open, int *qmi_ready)\n'
                '{\n'
                '\tif (stage != NULL) *stage = (int)ipa_bringup_state.stage;\n'
                '\tif (stop != NULL) *stop = (int)ipa_bringup_state.stop;\n'
                '\tif (dpm_open != NULL) *dpm_open = ipa_bringup_state.dpm_opened ? 1 : 0;\n'
                '\tif (qmi_ready != NULL) *qmi_ready = ipa_bringup_state.qmi_ready ? 1 : 0;\n'
                '}',
            ),
        ],
        "bixi-ipa-diag-export",
    )

    # 36. Stage 4.2/4.4: Keep darwin_nvram +24 MiB BIXILOG1 live blackbox updating while ufs_native=1
    #     owns the UFS host controller (when Core 0 watch pauses its UEFI BlockIo flushes to avoid
    #     register contention). Strictly bounded to darwin_nvram [+24 MiB, +26 MiB) through XNU's
    #     existing hardware-whitelisted ufs_write() path, plus append a dedicated 4 KiB live
    #     cellular/QTEE/SSR/TFTP snapshot footer immune to ring chatter, and export ufs_native_active.
    patch_file(
        os.path.join(k90, "xnu/files/osfmk/arm64/loader_return.c"),
        [
            (
                '/* Oldest first: the head, a note about what was dropped, then the ring from its oldest character. */\n'
                'static void\n'
                'loader_log_linearize(void)',
                'uint32_t loader_log_snapshot(char *dst, uint32_t cap, uint32_t *seq_inout);\n'
                '\n'
                '/*\n'
                ' * Non-destructive linearized copy of loader_log for the bixi darwin_nvram +24 MiB\n'
                ' * blackbox snapshot thread while ufs_native=1 owns the UFS host controller.\n'
                ' */\n'
                'uint32_t\n'
                'loader_log_snapshot(char *dst, uint32_t cap, uint32_t *seq_inout)\n'
                '{\n'
                '\tstatic const char note[] = "\\n\\n[... bixi xnu blackbox middle dropped ...]\\n\\n";\n'
                '\tuint64_t daif;\n'
                '\tbool locked;\n'
                '\tuint32_t len, ring_at, seq;\n'
                '\tbool wrapped, linear;\n'
                '\n'
                '\tif (dst == NULL || cap < 64u) {\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\tdaif = __builtin_arm_rsr64("DAIF");\n'
                '\t__builtin_arm_wsr("DAIFSet", DAIFSC_IRQF | DAIFSC_FIQF);\n'
                '\tlocked = loader_log_acquire();\n'
                '\tlen = loader_log_len;\n'
                '\tring_at = loader_log_ring_at;\n'
                '\twrapped = loader_log_wrapped;\n'
                '\tlinear = loader_log_linear;\n'
                '\tif (locked) {\n'
                '\t\tos_atomic_store(&loader_log_lock, 0, release);\n'
                '\t}\n'
                '\t__builtin_arm_wsr64("DAIF", daif);\n'
                '\n'
                '\tif (len == 0) {\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\tif (len > LOADER_LOG_SIZE) {\n'
                '\t\tlen = LOADER_LOG_SIZE;\n'
                '\t}\n'
                '\tif (ring_at >= LOADER_LOG_RING) {\n'
                '\t\tring_at = 0;\n'
                '\t}\n'
                '\tseq = (len << 1) ^ (ring_at * 131u) ^ (wrapped ? 0x80000000u : 0u);\n'
                '\tif (seq_inout != NULL && *seq_inout == seq) {\n'
                '\t\treturn 0;\n'
                '\t}\n'
                '\tif (seq_inout != NULL) {\n'
                '\t\t*seq_inout = seq;\n'
                '\t}\n'
                '\tif (!wrapped || linear) {\n'
                '\t\tuint32_t take = len < cap ? len : cap;\n'
                '\t\t__builtin_memcpy(dst, loader_log, take);\n'
                '\t\treturn take;\n'
                '\t}\n'
                '\tuint32_t out = 0;\n'
                '\tuint32_t head_n = LOADER_LOG_HEAD < cap ? LOADER_LOG_HEAD : cap;\n'
                '\t__builtin_memcpy(dst + out, loader_log, head_n);\n'
                '\tout += head_n;\n'
                '\tuint32_t note_n = (uint32_t)(sizeof(note) - 1u);\n'
                '\tif (out + note_n < cap) {\n'
                '\t\t__builtin_memcpy(dst + out, note, note_n);\n'
                '\t\tout += note_n;\n'
                '\t}\n'
                '\tconst char *ring = loader_log + LOADER_LOG_HEAD;\n'
                '\tuint32_t tail1 = LOADER_LOG_RING - ring_at;\n'
                '\tif (tail1 > cap - out) {\n'
                '\t\ttail1 = cap - out;\n'
                '\t}\n'
                '\tif (tail1 > 0) {\n'
                '\t\t__builtin_memcpy(dst + out, ring + ring_at, tail1);\n'
                '\t\tout += tail1;\n'
                '\t}\n'
                '\tuint32_t tail2 = ring_at;\n'
                '\tif (tail2 > cap - out) {\n'
                '\t\ttail2 = cap - out;\n'
                '\t}\n'
                '\tif (tail2 > 0) {\n'
                '\t\t__builtin_memcpy(dst + out, ring, tail2);\n'
                '\t\tout += tail2;\n'
                '\t}\n'
                '\treturn out;\n'
                '}\n'
                '\n'
                '/* Oldest first: the head, a note about what was dropped, then the ring from its oldest character. */\n'
                'static void\n'
                'loader_log_linearize(void)',
            ),
        ],
        "bixi-xnu-loader-log-snapshot",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_nvram.inc"),
        [
            (
                'SYSCTL_PROC(_kern_annibale, OID_AUTO, fastboot_next, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,\n'
                '    0, 0, sysctl_var_fastboot_next, "I",\n'
                '    "One-shot darwin_nvram ANNFAST1 latch for next-boot xnuloader Fastboot idle");',
                'SYSCTL_PROC(_kern_annibale, OID_AUTO, fastboot_next, CTLTYPE_INT | CTLFLAG_RW | CTLFLAG_LOCKED,\n'
                '    0, 0, sysctl_var_fastboot_next, "I",\n'
                '    "One-shot darwin_nvram ANNFAST1 latch for next-boot xnuloader Fastboot idle");\n'
                '\n'
                '#define BIXI_BLACKBOX_AT    (24ULL << 20)\n'
                '#define BIXI_BLACKBOX_CAP   (2ULL << 20)\n'
                '#define BIXI_BLACKBOX_TAIL_CAP 4096ULL\n'
                '\n'
                'extern uint32_t loader_log_snapshot(char *dst, uint32_t cap, uint32_t *seq_inout);\n'
                'extern size_t annibale_bb_format_snapshot(char *dst, size_t cap);\n'
                'static bool bixi_blackbox_started;\n'
                '\n'
                'static uint32_t\n'
                'bixi_blackbox_fnv1a(const void *data, size_t len)\n'
                '{\n'
                '\tconst uint8_t *p = (const uint8_t *)data;\n'
                '\tuint32_t h = 2166136261u;\n'
                '\tfor (size_t i = 0; i < len; i++) {\n'
                '\t\th ^= p[i];\n'
                '\t\th *= 16777619u;\n'
                '\t}\n'
                '\treturn h;\n'
                '}\n'
                '\n'
                'static void\n'
                'bixi_blackbox_thread(__unused void *arg, __unused wait_result_t wr)\n'
                '{\n'
                '\tstatic const char footer_hdr[] = "\\n\\n=== BIXI LIVE CELLULAR/QTEE SNAPSHOT ===\\n";\n'
                '\tuint8_t *buf = kalloc_data(BIXI_BLACKBOX_CAP, Z_WAITOK);\n'
                '\tchar *tail = kalloc_data((vm_size_t)BIXI_BLACKBOX_TAIL_CAP, Z_WAITOK);\n'
                '\tuint32_t last_seq = 0, last_log_len = 0, last_tail_hash = 0;\n'
                '\tunsigned ticks = 0;\n'
                '\tif (buf == NULL || tail == NULL) {\n'
                '\t\tif (buf != NULL) kfree_data(buf, BIXI_BLACKBOX_CAP);\n'
                '\t\tif (tail != NULL) kfree_data(tail, (vm_size_t)BIXI_BLACKBOX_TAIL_CAP);\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tuint32_t log_cap = (uint32_t)(BIXI_BLACKBOX_CAP - 16ULL - BIXI_BLACKBOX_TAIL_CAP);\n'
                '\tfor (;;) {\n'
                '\t\tIOSleep(ticks < 20u ? 1500u : 3000u);\n'
                '\t\tticks++;\n'
                '\t\tif (!ufs_native_on || ufs_dead || !ufshc_available() || ufs_darwin_nvram_part < 0) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tuint32_t part = (uint32_t)ufs_darwin_nvram_part;\n'
                '\t\tif (ufs_part_bytes(part) < BIXI_BLACKBOX_AT + BIXI_BLACKBOX_CAP) {\n'
                '\t\t\tbreak;\n'
                '\t\t}\n'
                '\t\tuint32_t n = loader_log_snapshot((char *)buf + 16, log_cap, &last_seq);\n'
                '\t\tif (n > 0) {\n'
                '\t\t\tlast_log_len = n;\n'
                '\t\t}\n'
                '\t\tbzero(tail, (size_t)BIXI_BLACKBOX_TAIL_CAP);\n'
                '\t\tsize_t tlen = annibale_bb_format_snapshot(tail, (size_t)BIXI_BLACKBOX_TAIL_CAP - sizeof(footer_hdr));\n'
                '\t\tuint32_t thash = tlen > 0 ? bixi_blackbox_fnv1a(tail, tlen) : 0u;\n'
                '\t\tif (n == 0 && (tlen == 0 || thash == last_tail_hash)) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tif (last_log_len == 0 && tlen == 0) {\n'
                '\t\t\tcontinue;\n'
                '\t\t}\n'
                '\t\tuint64_t out_len = (uint64_t)last_log_len;\n'
                '\t\tif (tlen > 0) {\n'
                '\t\t\tsize_t hdr_n = sizeof(footer_hdr) - 1u;\n'
                '\t\t\tif (16ULL + out_len + hdr_n <= BIXI_BLACKBOX_CAP) {\n'
                '\t\t\t\tmemcpy(buf + 16ULL + out_len, footer_hdr, hdr_n);\n'
                '\t\t\t\tout_len += hdr_n;\n'
                '\t\t\t}\n'
                '\t\t\tsize_t avail = (size_t)(BIXI_BLACKBOX_CAP - 16ULL - out_len);\n'
                '\t\t\tsize_t take = tlen < avail ? tlen : avail;\n'
                '\t\t\tif (take > 0) {\n'
                '\t\t\t\tmemcpy(buf + 16ULL + out_len, tail, take);\n'
                '\t\t\t\tout_len += take;\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tuint64_t aligned = (16ULL + out_len + 4095ULL) & ~4095ULL;\n'
                '\t\tif (aligned > BIXI_BLACKBOX_CAP) {\n'
                '\t\t\taligned = BIXI_BLACKBOX_CAP;\n'
                '\t\t\tout_len = BIXI_BLACKBOX_CAP - 16ULL;\n'
                '\t\t}\n'
                '\t\tmemcpy(buf, "BIXILOG1", 8);\n'
                '\t\tmemcpy(buf + 8, &out_len, 8);\n'
                '\t\tif (aligned > 16ULL + out_len) {\n'
                '\t\t\tbzero(buf + 16ULL + out_len, (size_t)(aligned - 16ULL - out_len));\n'
                '\t\t}\n'
                '\t\tif (ufs_write(part, BIXI_BLACKBOX_AT, buf, aligned) == 0) {\n'
                '\t\t\tlast_tail_hash = thash;\n'
                '\t\t\t(void)annibale_nvram_flush();\n'
                '\t\t}\n'
                '\t}\n'
                '\tkfree_data(tail, (vm_size_t)BIXI_BLACKBOX_TAIL_CAP);\n'
                '\tkfree_data(buf, BIXI_BLACKBOX_CAP);\n'
                '}\n'
                '\n'
                'static void\n'
                'bixi_blackbox_start(void)\n'
                '{\n'
                '\tthread_t th = THREAD_NULL;\n'
                '\tif (bixi_blackbox_started || !ufs_native_on || ufs_darwin_nvram_part < 0 ||\n'
                '\t    ufs_part_bytes((uint32_t)ufs_darwin_nvram_part) < BIXI_BLACKBOX_AT + BIXI_BLACKBOX_CAP) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tif (kernel_thread_start(bixi_blackbox_thread, NULL, &th) == KERN_SUCCESS) {\n'
                '\t\tbixi_blackbox_started = true;\n'
                '\t\tthread_deallocate(th);\n'
                '\t\tprintf("ufs: bixi native blackbox snapshot enabled at darwin_nvram +24MiB (with 4KiB live tail)\\n");\n'
                '\t}\n'
                '}',
            ),
        ],
        "bixi-nvram-native-blackbox-thread",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_ufs.c"),
        [
            (
                'bool\n'
                'annibale_ufs_dev(dev_t dev)',
                'bool annibale_ufs_native_active(void);\n'
                'bool\n'
                'annibale_ufs_native_active(void)\n'
                '{\n'
                '\treturn ufs_native_on;\n'
                '}\n'
                '\n'
                'bool\n'
                'annibale_ufs_dev(dev_t dev)',
            ),
            (
                '\t\t\tufs_native_on = true;\n'
                '\t\t\tufs_native_writable(ufs_darwin_var_part);\n'
                '\t\t\tufs_native_writable(ufs_darwin_nvram_part);',
                '\t\t\tufs_native_on = true;\n'
                '\t\t\tufs_native_writable(ufs_darwin_var_part);\n'
                '\t\t\tufs_native_writable(ufs_darwin_nvram_part);\n'
                '\t\t\tbixi_blackbox_start();',
            ),
        ],
        "bixi-ufs-export-native-and-blackbox",
    )

    # 37. Stage 4.5: Add standalone tzsc embedded TA <-> MPSS SSGSCA(85) + MINK_QRTR_LA_SERVICE(5009)
    #     QRTR bridge in a dedicated include file (annibale_modem_tzsc.inc) so upstream
    #     test-annibale-qtee.py (which compiles annibale_modem_qteels.inc in isolation without
    #     annibale_qrtr.lookup) remains 100% unaffected.
    tzsc_inc_path = os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_modem_tzsc.inc")
    tzsc_inc_content = r'''/*
 * annibale_modem_tzsc.inc - APPS-side QRTR <-> QTEE embedded tzsc TA bridge for
 * Xiaomi MIX Flip 2 (bixi / SM8750):
 *   - Publishes MINK_QRTR_LA_SERVICE (service 5009, version 1, instance 1)
 *   - Watches MPSS SSGSCA (service 85 / 0x55) via annibale_qrtr.lookup()
 *   - Registers a local QTEE callback object on tzsc_svc (op=1) and forwards
 *     each outbound tzsc buffer as QMI REQ (flags=0x00, msg=0x0001, TLV 0x01=[u32 len][data])
 *     to MPSS SSGSCA(85)
 *   - Forwards each inbound MPSS SSGSCA(85) QMI IND (flags=0x04, TLV 0x01=[u32 len][data])
 *     back into tzsc_svc (op=3, sendMsg) and immediately drains newly produced outbound buffers.
 *
 * Lock discipline: never call annibale_qrtr.send() or annibale_qtee_*() while holding svc_tzsc_lock.
 * Included by bsd/dev/annibale/annibale_modem_svc.inc after annibale_modem_qteels.inc.
 */

#ifndef _ANNIBALE_MODEM_TZSC_INC_
#define _ANNIBALE_MODEM_TZSC_INC_

#include "annibale_qtee.h"

#define QMI_SVC_SSGSCA                  85u     /* 0x55 */
#define QMI_SSGSCA_MSG_SEND             0x0001u
#define QMI_SVC_MINK_QRTR_LA            5009u
#define QMI_MINK_QRTR_LA_VER            1u
#define QMI_MINK_QRTR_LA_INST           1u
#define SVC_TZSC_MAX_DATA               1024u
#define SVC_TZSC_RX_Q_DEPTH             16u

struct svc_tzsc_rx_item {
	uint16_t len;
	uint8_t  data[SVC_TZSC_MAX_DATA];
};

#ifndef ANNIBALE_TZSC_HOST_TEST
static LCK_GRP_DECLARE(svc_tzsc_lck_grp, "annibale-tzsc");
static LCK_MTX_DECLARE(svc_tzsc_lock, &svc_tzsc_lck_grp);
static bool svc_tzsc_worker_started;
#endif

static struct annibale_qrtr_port *svc_tzsc_ssgsca_port;
static struct annibale_qrtr_port *svc_tzsc_la_port;
static bool svc_tzsc_ssgsca_online;
static uint32_t svc_tzsc_ssgsca_node;
static uint32_t svc_tzsc_ssgsca_port_num;
static uint32_t svc_tzsc_ssgsca_gen;
static uint32_t svc_tzsc_cb_reg_gen;
static uint32_t svc_tzsc_cb_reg_tries;
static bool svc_tzsc_wake_pending;
static uint16_t svc_tzsc_tx_txn = 1u;

static struct svc_tzsc_rx_item svc_tzsc_rx_q[SVC_TZSC_RX_Q_DEPTH];
static uint32_t svc_tzsc_rx_head;
static uint32_t svc_tzsc_rx_tail;
static uint32_t svc_tzsc_rx_count;

static uint32_t svc_tzsc_tx_cnt;
static uint32_t svc_tzsc_tx_err_cnt;
static int32_t  svc_tzsc_tx_last_err;
static uint32_t svc_tzsc_last_tx_len;
static uint32_t svc_tzsc_rx_ind_cnt;
static uint32_t svc_tzsc_rx_resp_cnt;
static uint32_t svc_tzsc_rx_fwd_cnt;
static uint32_t svc_tzsc_last_rx_len;
static int32_t  svc_tzsc_send_last_rc;
static uint32_t svc_tzsc_last_resp_err;
static uint32_t svc_tzsc_rx5009_cnt;
static uint32_t svc_tzsc_la_pub_err;

static size_t
svc_tzsc_encode_qmi_req(uint8_t *out, size_t cap, uint16_t txn_id, const uint8_t *payload, size_t len)
{
	if (out == NULL || payload == NULL || len == 0 || len > SVC_TZSC_MAX_DATA || cap < 14u + len) {
		return 0;
	}
	uint16_t msg_len = (uint16_t)(3u + 4u + len);
	uint16_t tlv_len = (uint16_t)(4u + len);
	uint32_t dlen = (uint32_t)len;

	out[0] = 0x00u; /* QMI Request */
	out[1] = (uint8_t)(txn_id & 0xffu);
	out[2] = (uint8_t)(txn_id >> 8);
	out[3] = (uint8_t)(QMI_SSGSCA_MSG_SEND & 0xffu);
	out[4] = (uint8_t)(QMI_SSGSCA_MSG_SEND >> 8);
	out[5] = (uint8_t)(msg_len & 0xffu);
	out[6] = (uint8_t)(msg_len >> 8);
	out[7] = 0x01u; /* TLV 0x01: message payload */
	out[8] = (uint8_t)(tlv_len & 0xffu);
	out[9] = (uint8_t)(tlv_len >> 8);
	out[10] = (uint8_t)(dlen & 0xffu);
	out[11] = (uint8_t)((dlen >> 8) & 0xffu);
	out[12] = (uint8_t)((dlen >> 16) & 0xffu);
	out[13] = (uint8_t)(dlen >> 24);
	memcpy(out + 14u, payload, len);
	return 14u + len;
}

static bool
svc_tzsc_parse_qmi_ind(const uint8_t *pkt, size_t pkt_len, const uint8_t **data_out, uint32_t *len_out)
{
	if (pkt == NULL || data_out == NULL || len_out == NULL || pkt_len < 14u || pkt[0] != 0x04u) {
		return false;
	}
	uint16_t msg_len = (uint16_t)(pkt[5] | ((uint16_t)pkt[6] << 8));
	if ((size_t)msg_len + 7u > pkt_len) {
		return false;
	}
	uint16_t tlv_len = 0;
	const uint8_t *tlv = annibale_qmi_find_tlv(pkt + 7u, msg_len, 0x01u, &tlv_len);
	if (tlv == NULL || tlv_len < 4u) {
		return false;
	}
	uint32_t dlen = (uint32_t)tlv[0] | ((uint32_t)tlv[1] << 8) |
	    ((uint32_t)tlv[2] << 16) | ((uint32_t)tlv[3] << 24);
	if (dlen == 0 || dlen > SVC_TZSC_MAX_DATA || 4u + (size_t)dlen > (size_t)tlv_len) {
		return false;
	}
	*data_out = tlv + 4u;
	*len_out = dlen;
	return true;
}

static void
svc_tzsc_wake(void)
{
#ifndef ANNIBALE_TZSC_HOST_TEST
	lck_mtx_lock(&svc_tzsc_lock);
	svc_tzsc_wake_pending = true;
	thread_wakeup((event_t)&svc_tzsc_rx_q);
	lck_mtx_unlock(&svc_tzsc_lock);
#else
	svc_tzsc_wake_pending = true;
#endif
}

static void
svc_tzsc_ssgsca_srv(void *context, bool arrived, uint32_t service, uint32_t version, uint32_t instance,
    uint32_t node, uint32_t port)
{
	(void)context;
	if (service != QMI_SVC_SSGSCA) {
		return;
	}
#ifndef ANNIBALE_TZSC_HOST_TEST
	lck_mtx_lock(&svc_tzsc_lock);
#endif
	if (arrived) {
		svc_tzsc_ssgsca_online = true;
		svc_tzsc_ssgsca_node = node;
		svc_tzsc_ssgsca_port_num = port;
		svc_tzsc_ssgsca_gen++;
		svc_tzsc_cb_reg_tries = 0;
		svc_tzsc_wake_pending = true;
#ifndef ANNIBALE_TZSC_HOST_TEST
		thread_wakeup((event_t)&svc_tzsc_rx_q);
#endif
		printf("annibale-modem: tzsc SSGSCA(85) online v%u.%u at node=%u port=%u (gen=%u)\n",
		    version, instance, node, port, svc_tzsc_ssgsca_gen);
	} else if (svc_tzsc_ssgsca_online && svc_tzsc_ssgsca_node == node && svc_tzsc_ssgsca_port_num == port) {
		svc_tzsc_ssgsca_online = false;
		printf("annibale-modem: tzsc SSGSCA(85) offline at node=%u port=%u\n", node, port);
	}
#ifndef ANNIBALE_TZSC_HOST_TEST
	lck_mtx_unlock(&svc_tzsc_lock);
#endif
}

static void
svc_tzsc_ssgsca_rx(void *context, uint32_t from_node, uint32_t from_port, const void *data, size_t size)
{
	const uint8_t *buf = (const uint8_t *)data;
	(void)context;
	(void)from_node;
	(void)from_port;

	if (buf == NULL || size < 7u) {
		return;
	}
	if (buf[0] == 0x02u) { /* QMI Response to our SSGSCA REQ */
		uint16_t msg_len = (uint16_t)(buf[5] | ((uint16_t)buf[6] << 8));
		uint32_t rerr = 0;
		if ((size_t)msg_len + 7u <= size) {
			uint16_t rl = 0;
			const uint8_t *rv = annibale_qmi_find_tlv(buf + 7u, msg_len, 0x02u, &rl);
			if (rv != NULL && rl >= 4u) {
				uint16_t res = (uint16_t)(rv[0] | ((uint16_t)rv[1] << 8));
				uint16_t err = (uint16_t)(rv[2] | ((uint16_t)rv[3] << 8));
				rerr = ((uint32_t)res << 16) | (uint32_t)err;
			}
		}
		__atomic_add_fetch(&svc_tzsc_rx_resp_cnt, 1u, __ATOMIC_RELAXED);
		__atomic_store_n(&svc_tzsc_last_resp_err, rerr, __ATOMIC_RELAXED);
		return;
	}
	const uint8_t *payload = NULL;
	uint32_t dlen = 0;
	if (!svc_tzsc_parse_qmi_ind(buf, size, &payload, &dlen)) {
		return;
	}
	__atomic_add_fetch(&svc_tzsc_rx_ind_cnt, 1u, __ATOMIC_RELAXED);
	__atomic_store_n(&svc_tzsc_last_rx_len, dlen, __ATOMIC_RELAXED);
#ifndef ANNIBALE_TZSC_HOST_TEST
	lck_mtx_lock(&svc_tzsc_lock);
#endif
	if (svc_tzsc_rx_count < SVC_TZSC_RX_Q_DEPTH) {
		struct svc_tzsc_rx_item *slot = &svc_tzsc_rx_q[svc_tzsc_rx_tail];
		slot->len = (uint16_t)dlen;
		memcpy(slot->data, payload, dlen);
		svc_tzsc_rx_tail = (svc_tzsc_rx_tail + 1u) % SVC_TZSC_RX_Q_DEPTH;
		svc_tzsc_rx_count++;
		svc_tzsc_wake_pending = true;
#ifndef ANNIBALE_TZSC_HOST_TEST
		thread_wakeup((event_t)&svc_tzsc_rx_q);
#endif
	}
#ifndef ANNIBALE_TZSC_HOST_TEST
	lck_mtx_unlock(&svc_tzsc_lock);
#endif
}

static void
svc_tzsc_la_rx(void *context, uint32_t from_node, uint32_t from_port, const void *data, size_t size)
{
	(void)context;
	(void)data;
	uint32_t cnt = __atomic_add_fetch(&svc_tzsc_rx5009_cnt, 1u, __ATOMIC_RELAXED);
	if (cnt <= 8u) {
		printf("annibale-modem: MINK_QRTR_LA(5009) rx #%u from node=%u port=%u len=%zu\n",
		    cnt, from_node, from_port, size);
	}
}

static void
svc_tzsc_drain_tx_unlocked(void)
{
	uint8_t payload[SVC_TZSC_MAX_DATA];
	uint8_t pkt[14u + SVC_TZSC_MAX_DATA];

	for (unsigned i = 0; i < 16u; i++) {
		bool online;
		uint32_t node, port;
		struct annibale_qrtr_port *qport;
#ifndef ANNIBALE_TZSC_HOST_TEST
		lck_mtx_lock(&svc_tzsc_lock);
#endif
		online = svc_tzsc_ssgsca_online;
		node = svc_tzsc_ssgsca_node;
		port = svc_tzsc_ssgsca_port_num;
		qport = svc_tzsc_ssgsca_port;
#ifndef ANNIBALE_TZSC_HOST_TEST
		lck_mtx_unlock(&svc_tzsc_lock);
#endif
		if (!online || qport == NULL) {
			break;
		}
		size_t plen = 0;
		if (!annibale_qtee_tzsc_pop_tx(payload, sizeof(payload), &plen) || plen == 0) {
			break;
		}
		uint16_t txn = svc_tzsc_tx_txn++;
		if (svc_tzsc_tx_txn == 0) {
			svc_tzsc_tx_txn = 1u;
		}
		size_t pkt_len = svc_tzsc_encode_qmi_req(pkt, sizeof(pkt), txn, payload, plen);
		if (pkt_len == 0) {
			continue;
		}
		int err = annibale_qrtr.send(qport, node, port, pkt, pkt_len);
		__atomic_store_n(&svc_tzsc_last_tx_len, (uint32_t)plen, __ATOMIC_RELAXED);
		if (err == 0) {
			__atomic_add_fetch(&svc_tzsc_tx_cnt, 1u, __ATOMIC_RELAXED);
		} else {
			__atomic_add_fetch(&svc_tzsc_tx_err_cnt, 1u, __ATOMIC_RELAXED);
			__atomic_store_n(&svc_tzsc_tx_last_err, (int32_t)err, __ATOMIC_RELAXED);
		}
		printf("annibale-modem: tzsc TX SSGSCA(85) txn=%u len=%zu -> node=%u port=%u err=%d\n",
		    txn, plen, node, port, err);
	}
}

static bool
svc_tzsc_step_once(void)
{
	bool did_work = false;
	bool need_reg = false;
	uint32_t reg_gen = 0;

#ifndef ANNIBALE_TZSC_HOST_TEST
	lck_mtx_lock(&svc_tzsc_lock);
#endif
	if (svc_tzsc_ssgsca_online && svc_tzsc_cb_reg_gen != svc_tzsc_ssgsca_gen &&
	    svc_tzsc_cb_reg_tries < 3u) {
		need_reg = true;
		reg_gen = svc_tzsc_ssgsca_gen;
	}
#ifndef ANNIBALE_TZSC_HOST_TEST
	lck_mtx_unlock(&svc_tzsc_lock);
#endif

	if (need_reg) {
		did_work = true;
		int rc = annibale_qtee_tzsc_register_cb(svc_tzsc_wake);
#ifndef ANNIBALE_TZSC_HOST_TEST
		lck_mtx_lock(&svc_tzsc_lock);
#endif
		if (rc == 0) {
			svc_tzsc_cb_reg_gen = reg_gen;
			svc_tzsc_cb_reg_tries = 0;
		} else {
			svc_tzsc_cb_reg_tries++;
		}
#ifndef ANNIBALE_TZSC_HOST_TEST
		lck_mtx_unlock(&svc_tzsc_lock);
#endif
	}

	svc_tzsc_drain_tx_unlocked();

	for (unsigned i = 0; i < 16u; i++) {
		struct svc_tzsc_rx_item item;
		bool have = false;
#ifndef ANNIBALE_TZSC_HOST_TEST
		lck_mtx_lock(&svc_tzsc_lock);
#endif
		if (svc_tzsc_rx_count > 0) {
			item = svc_tzsc_rx_q[svc_tzsc_rx_head];
			svc_tzsc_rx_head = (svc_tzsc_rx_head + 1u) % SVC_TZSC_RX_Q_DEPTH;
			svc_tzsc_rx_count--;
			have = true;
		}
#ifndef ANNIBALE_TZSC_HOST_TEST
		lck_mtx_unlock(&svc_tzsc_lock);
#endif
		if (!have) {
			break;
		}
		did_work = true;
		int rc = annibale_qtee_tzsc_send_msg(item.data, item.len);
		__atomic_add_fetch(&svc_tzsc_rx_fwd_cnt, 1u, __ATOMIC_RELAXED);
		__atomic_store_n(&svc_tzsc_send_last_rc, (int32_t)rc, __ATOMIC_RELAXED);
		svc_tzsc_drain_tx_unlocked();
	}

	return did_work;
}

#ifndef ANNIBALE_TZSC_HOST_TEST
static void
svc_tzsc_worker(__unused void *arg, __unused wait_result_t wr)
{
	for (;;) {
		(void)svc_tzsc_step_once();
		lck_mtx_lock(&svc_tzsc_lock);
		while (!svc_tzsc_wake_pending && svc_tzsc_rx_count == 0) {
			(void)lck_mtx_sleep(&svc_tzsc_lock, LCK_SLEEP_DEFAULT, (event_t)&svc_tzsc_rx_q, THREAD_UNINT);
		}
		svc_tzsc_wake_pending = false;
		lck_mtx_unlock(&svc_tzsc_lock);
	}
}
#endif

void annibale_tzsc_format_diag(char *out, size_t cap);
void
annibale_tzsc_format_diag(char *out, size_t cap)
{
	if (out == NULL || cap == 0) {
		return;
	}
	bool online = __atomic_load_n(&svc_tzsc_ssgsca_online, __ATOMIC_RELAXED);
	uint32_t node = __atomic_load_n(&svc_tzsc_ssgsca_node, __ATOMIC_RELAXED);
	uint32_t port = __atomic_load_n(&svc_tzsc_ssgsca_port_num, __ATOMIC_RELAXED);
	uint32_t gen = __atomic_load_n(&svc_tzsc_ssgsca_gen, __ATOMIC_RELAXED);
	uint32_t rgen = __atomic_load_n(&svc_tzsc_cb_reg_gen, __ATOMIC_RELAXED);
	uint32_t tx = __atomic_load_n(&svc_tzsc_tx_cnt, __ATOMIC_RELAXED);
	uint32_t tx_err = __atomic_load_n(&svc_tzsc_tx_err_cnt, __ATOMIC_RELAXED);
	int32_t last_tx_e = __atomic_load_n(&svc_tzsc_tx_last_err, __ATOMIC_RELAXED);
	uint32_t ltx = __atomic_load_n(&svc_tzsc_last_tx_len, __ATOMIC_RELAXED);
	uint32_t rxi = __atomic_load_n(&svc_tzsc_rx_ind_cnt, __ATOMIC_RELAXED);
	uint32_t rxr = __atomic_load_n(&svc_tzsc_rx_resp_cnt, __ATOMIC_RELAXED);
	uint32_t rxf = __atomic_load_n(&svc_tzsc_rx_fwd_cnt, __ATOMIC_RELAXED);
	uint32_t lrx = __atomic_load_n(&svc_tzsc_last_rx_len, __ATOMIC_RELAXED);
	int32_t src = __atomic_load_n(&svc_tzsc_send_last_rc, __ATOMIC_RELAXED);
	uint32_t rerr = __atomic_load_n(&svc_tzsc_last_resp_err, __ATOMIC_RELAXED);
	uint32_t rx5009 = __atomic_load_n(&svc_tzsc_rx5009_cnt, __ATOMIC_RELAXED);
	uint32_t la_err = __atomic_load_n(&svc_tzsc_la_pub_err, __ATOMIC_RELAXED);

	snprintf(out, cap,
	    "ssgsca(up=%u@%u:%u g=%u/%u) tx=%u(e=%u/%d l=%u) rx(ind=%u rsp=%u/%#x fwd=%u rc=%d l=%u) la5009(e=%u rx=%u)",
	    online ? 1u : 0u, node, port, rgen, gen,
	    tx, tx_err, (int)last_tx_e, ltx,
	    rxi, rxr, rerr, rxf, (int)src, lrx,
	    la_err, rx5009);
}

static void
svc_tzsc_start(void)
{
	if (svc_tzsc_la_port == NULL) {
		svc_tzsc_la_port = annibale_qrtr.open(svc_tzsc_la_rx, NULL, NULL);
		if (svc_tzsc_la_port != NULL) {
			int pe = annibale_qrtr_publish(svc_tzsc_la_port,
			    QMI_SVC_MINK_QRTR_LA, QMI_MINK_QRTR_LA_VER, QMI_MINK_QRTR_LA_INST);
			svc_tzsc_la_pub_err = (uint32_t)(pe < 0 ? -pe : pe);
			printf("annibale-modem: MINK_QRTR_LA_SERVICE(5009, v1, inst=1) published (err=%d)\n", pe);
		}
	}
	if (svc_tzsc_ssgsca_port == NULL) {
		svc_tzsc_ssgsca_port = annibale_qrtr.open(svc_tzsc_ssgsca_rx, svc_tzsc_ssgsca_srv, NULL);
		if (svc_tzsc_ssgsca_port != NULL) {
			int le = annibale_qrtr.lookup(svc_tzsc_ssgsca_port, QMI_SVC_SSGSCA, 0u, 0u);
			printf("annibale-modem: SSGSCA(85) lookup registered (err=%d)\n", le);
		}
	}
#ifndef ANNIBALE_TZSC_HOST_TEST
	if (!svc_tzsc_worker_started) {
		thread_t th = THREAD_NULL;
		if (kernel_thread_start(svc_tzsc_worker, NULL, &th) == KERN_SUCCESS) {
			svc_tzsc_worker_started = true;
			thread_deallocate(th);
		}
	}
#endif
}

#endif /* _ANNIBALE_MODEM_TZSC_INC_ */
'''
    if not os.path.exists(tzsc_inc_path) or open(tzsc_inc_path, "r", encoding="utf-8").read() != tzsc_inc_content:
        with open(tzsc_inc_path, "w", encoding="utf-8") as f:
            f.write(tzsc_inc_content)
        print(f"  [write]  {tzsc_inc_path} (bixi-modem-tzsc-bridge)")
    else:
        print(f"  [cached] {tzsc_inc_path} (bixi-modem-tzsc-bridge)")

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_modem_svc.inc"),
        [
            (
                '#include "annibale_modem_qteels.inc"',
                '#include "annibale_modem_qteels.inc"\n'
                '#include "annibale_modem_tzsc.inc"',
            ),
            (
                '\tsvc_qteels_start();\n'
                '}',
                '\tsvc_qteels_start();\n'
                '\tsvc_tzsc_start();\n'
                '}',
            ),
        ],
        "bixi-modem-svc-wire-tzsc",
    )

    # 38. Stage 4.5: Record every unique MPSS (node 0) QRTR service ID ever announced in a sticky
    #     lock-free-readable array (immune to QRTR_BYE on crash) for the 4 KiB live blackbox.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_qrtr.c"),
        [
            (
                'static uint64_t qrtr_server_generation;',
                'static uint64_t qrtr_server_generation;\n'
                '#define QRTR_MPSS_SEEN_MAX 32u\n'
                'static uint32_t qrtr_mpss_seen_svcs[QRTR_MPSS_SEEN_MAX];\n'
                'static uint32_t qrtr_mpss_seen_cnt;',
            ),
            (
                '\t\t\tqrtr_servers[found].node = control->words[2];\n'
                '\t\t\tqrtr_servers[found].port = control->words[3];\n'
                '\t\t}\n'
                '\t\tlck_mtx_unlock(&qrtr_lock);',
                '\t\t\tqrtr_servers[found].node = control->words[2];\n'
                '\t\t\tqrtr_servers[found].port = control->words[3];\n'
                '\t\t}\n'
                '\t\tif (control->words[2] == 0u && control->words[0] != 0u) {\n'
                '\t\t\tuint32_t cnt = qrtr_mpss_seen_cnt;\n'
                '\t\t\tbool dup = false;\n'
                '\t\t\tfor (uint32_t s = 0; s < cnt && s < QRTR_MPSS_SEEN_MAX; s++) {\n'
                '\t\t\t\tif (qrtr_mpss_seen_svcs[s] == control->words[0]) {\n'
                '\t\t\t\t\tdup = true;\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t\tif (!dup && cnt < QRTR_MPSS_SEEN_MAX) {\n'
                '\t\t\t\tqrtr_mpss_seen_svcs[cnt] = control->words[0];\n'
                '\t\t\t\t__atomic_store_n(&qrtr_mpss_seen_cnt, cnt + 1u, __ATOMIC_RELEASE);\n'
                '\t\t\t}\n'
                '\t\t}\n'
                '\t\tlck_mtx_unlock(&qrtr_lock);',
            ),
            (
                '\tfor (unsigned i = 0; i < sizeof(qrtr_servers) / sizeof(qrtr_servers[0]); i++) {\n'
                '\t\tcounts->services += qrtr_servers[i].there;\n'
                '\t}\n'
                '\tlck_mtx_unlock(&qrtr_lock);\n'
                '}',
                '\tfor (unsigned i = 0; i < sizeof(qrtr_servers) / sizeof(qrtr_servers[0]); i++) {\n'
                '\t\tcounts->services += qrtr_servers[i].there;\n'
                '\t}\n'
                '\tlck_mtx_unlock(&qrtr_lock);\n'
                '}\n'
                '\n'
                'void annibale_qrtr_format_mpss_svcs(char *out, size_t cap);\n'
                'void\n'
                'annibale_qrtr_format_mpss_svcs(char *out, size_t cap)\n'
                '{\n'
                '\tif (out == NULL || cap == 0) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tuint32_t cnt = __atomic_load_n(&qrtr_mpss_seen_cnt, __ATOMIC_ACQUIRE);\n'
                '\tif (cnt > QRTR_MPSS_SEEN_MAX) {\n'
                '\t\tcnt = QRTR_MPSS_SEEN_MAX;\n'
                '\t}\n'
                '\tsize_t pos = 0;\n'
                '\tint w = snprintf(out, cap, "n=%u:", cnt);\n'
                '\tif (w <= 0) {\n'
                '\t\tout[0] = \'\\0\';\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tpos = ((size_t)w >= cap) ? (cap - 1u) : (size_t)w;\n'
                '\tfor (uint32_t i = 0; i < cnt && pos + 1u < cap; i++) {\n'
                '\t\tw = snprintf(out + pos, cap - pos, "%s%u", i ? "," : "", qrtr_mpss_seen_svcs[i]);\n'
                '\t\tif (w <= 0) {\n'
                '\t\t\tbreak;\n'
                '\t\t}\n'
                '\t\tpos = ((size_t)w >= cap - pos) ? (cap - 1u) : (pos + (size_t)w);\n'
                '\t}\n'
                '}',
            ),
        ],
        "bixi-qrtr-sticky-mpss-svcs",
    )

    # 39. Stage 4.6: Fix bixi power-off & SPMI reboot platform detection.
    #     K90's loader checked `SCREEN.base == platform_annibale.fb_base` (0xb8000000), which is
    #     always false on bixi (GOP inner OLED framebuffer sits at 0xfc800000). Consequently,
    #     loader_handle_poweroff() skipped PMK8550 pon_hlos@1300 PS_HOLD SHUTDOWN configuration,
    #     PSCI_SYSTEM_OFF failed, and the phone stalled forever in loader_poweroff_halt() (wfe).
    patch_file(
        os.path.join(k90, "xnuloader/loader_poweroff_private.h"),
        [
            (
                '\tif (SCREEN.base == platform_annibale.fb_base) {',
                '\tif (PLAT == &platform_annibale) {',
            ),
        ],
        "bixi-poweroff-platform-check",
    )

    patch_file(
        os.path.join(k90, "xnuloader/loader_spmi_reboot_private.h"),
        [
            (
                '\tif (SCREEN.base != platform_annibale.fb_base) return 0;',
                '\tif (PLAT != &platform_annibale) return 0;',
            ),
        ],
        "bixi-spmi-reboot-platform-check",
    )

    # 40. Stage 4.6: Suppress 2 MiB text console log dump on normal iOS power-off / restart.
    #     With ufs_native=1, kernel_resources_held is set on return, so write_logs() fell into
    #     the `bio == NULL` path and printed the entire 2 MiB == KERNEL LOG == onto the OLED
    #     screen on every shutdown. Set screen_quiet=1 immediately upon recognizing a clean
    #     LOADER_INTENT_POWEROFF / LOADER_INTENT_RESTART return, and skip screen log echo when
    #     screen_quiet is set (staged_data + native UFS blackbox remain 100% intact; panics and
    #     exceptions still print normally).
    patch_file(
        os.path.join(k90, "xnuloader/loader_05_layout_run_kernel.inc"),
        [
            (
                '\tuint64_t reason = loader_ctx[CTX_REASON];\n'
                '\tif (usb_handed_off) {',
                '\tuint64_t reason = loader_ctx[CTX_REASON];\n'
                '\tif ((reason == 0 || reason == LOADER_RETURN_DEVICE_HELD) &&\n'
                '\t    (loader_ctx[CTX_ELR] & ~0xffULL) == LOADER_INTENT_MAGIC) {\n'
                '\t\tuint64_t bixi_intent = loader_ctx[CTX_ELR] & 0xff;\n'
                '\t\tif (bixi_intent == LOADER_INTENT_POWEROFF || bixi_intent == LOADER_INTENT_RESTART) {\n'
                '\t\t\tscreen_quiet = 1;\n'
                '\t\t}\n'
                '\t}\n'
                '\tif (usb_handed_off) {',
            ),
        ],
        "bixi-quiet-clean-shutdown",
    )

    patch_file(
        os.path.join(k90, "xnuloader/loader_01_base_log_dt.inc"),
        [
            (
                '\t\tif (klog != NULL) {\n'
                '\t\t\tprint("\\n== KERNEL LOG ==\\n");',
                '\t\tif (klog != NULL && !screen_quiet) {\n'
                '\t\t\tprint("\\n== KERNEL LOG ==\\n");',
            ),
        ],
        "bixi-no-klog-screen-spam-when-quiet",
    )

    # 41. Stage 4.6: bixi internal microphone (DMIC0/1 enable pin).
    #     v0.6.5 on-device dmic pin probe showed dmic23dat (lpi gpio9) and dmic45dat (lpi gpio13)
    #     streaming live ~50% PDM while dmic01dat (lpi gpio7) stayed stuck at 0/2000 (causing
    #     DC rail -32768 / loudest sample 32768 on TX_CDC_DMA_TX_3 DEC1 DMIC0).
    #     bixi DTS cdc_dmic_enable_pinctrl binds cdc_dmic01_enable_active to TLMM gpio201
    #     (gpio182 = dmic23_en, gpio183 = dmic45_en). Drive gpio201 high alongside 182/183.
    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_mic.c"),
        [
            (
                '#define PIN_DMIC23_EN           182u\n'
                '#define PIN_DMIC01_EN           183u',
                '#define PIN_DMIC23_EN           182u\n'
                '#define PIN_DMIC01_EN           183u\n'
                '#define PIN_DMIC01_EN_BIXI      201u /* bixi DTS cdc_dmic01_enable_active */',
            ),
        ],
        "bixi-dmic01-gpio201-def",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_mic_hw.inc"),
        [
            (
                '\tstatic const unsigned en_pins[] = { PIN_DMIC23_EN, PIN_DMIC01_EN };',
                '\tstatic const unsigned en_pins[] = { PIN_DMIC23_EN, PIN_DMIC01_EN, PIN_DMIC01_EN_BIXI };',
            ),
            (
                '\t\t\tstatic const struct { unsigned pin; const char *name; } en_probes[] = {\n'
                '\t\t\t\t{ PIN_DMIC01_EN, "en-dmic01" }, { PIN_DMIC23_EN, "en-dmic23" },\n'
                '\t\t\t};',
                '\t\t\tstatic const struct { unsigned pin; const char *name; } en_probes[] = {\n'
                '\t\t\t\t{ PIN_DMIC01_EN, "en-dmic01" }, { PIN_DMIC23_EN, "en-dmic23" },\n'
                '\t\t\t\t{ PIN_DMIC01_EN_BIXI, "en-dmic01-bixi" },\n'
                '\t\t\t};',
            ),
        ],
        "bixi-dmic01-gpio201-drive",
    )

    # 42. Stage 4.6: Dual-SIM UIM read queue hardening (16 -> 64 slots) & lock-free per-sub
    #     activation/signal telemetry (zero PII: flags & RSRP only, never ICCID/IMSI digits).
    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/AnnibaleBasebandPolicy.inc"),
        [
            (
                'static struct {\n'
                '\tuint8_t used, qmux, cid, sim_slot;\n'
                '\tuint16_t txn, file;\n'
                '} bb_sim_reads[16];\n'
                'static uint32_t bb_sim_next;',
                '#define BB_SIM_READ_SLOTS 64u\n'
                'static struct {\n'
                '\tuint8_t used, qmux, cid, sim_slot;\n'
                '\tuint16_t txn, file;\n'
                '} bb_sim_reads[BB_SIM_READ_SLOTS];\n'
                'static uint32_t bb_sim_next;\n'
                'static uint32_t bb_sim_read_ok[BBA_SLOTS];\n'
                'static uint32_t bb_sim_absent_clears[BBA_SLOTS];\n'
                'static uint32_t bb_sim_unk_cnt;\n'
                'static int bb_sim_unk_last_sess = -1;',
            ),
            (
                '\tif (sim_slot >= 0 && sim_slot < (int)BBA_SLOTS) {\n'
                '\t\tbb_sim_reads[bb_sim_next++ % 16u] = {',
                '\tif (sim_slot >= 0 && sim_slot < (int)BBA_SLOTS) {\n'
                '\t\tbb_sim_reads[bb_sim_next++ % BB_SIM_READ_SLOTS] = {',
            ),
            (
                '\t\tconst uint8_t *sess = bbq_tlv(sdu + BBQ_SDU_HDR, bbq_rd16(sdu + 5), 0x01, &slen);\n'
                '\t\tif (logged_unknown++ < 8u) {\n'
                '\t\t\tIOLog("annibale-bb: UIM read file 0x%x ignored: unknown session_type=%d\\n", file,\n'
                '\t\t\t    sess != BBQ_NULL && slen >= 1u ? (int)sess[0] : -1);\n'
                '\t\t}',
                '\t\tconst uint8_t *sess = bbq_tlv(sdu + BBQ_SDU_HDR, bbq_rd16(sdu + 5), 0x01, &slen);\n'
                '\t\tint st = sess != BBQ_NULL && slen >= 1u ? (int)sess[0] : -1;\n'
                '\t\t__atomic_add_fetch(&bb_sim_unk_cnt, 1u, __ATOMIC_RELAXED);\n'
                '\t\t__atomic_store_n(&bb_sim_unk_last_sess, st, __ATOMIC_RELAXED);\n'
                '\t\tif (logged_unknown++ < 8u) {\n'
                '\t\t\tIOLog("annibale-bb: UIM read file 0x%x ignored: unknown session_type=%d\\n", file, st);\n'
                '\t\t}',
            ),
            (
                '\t\t\tif ((absent & (1u << s)) != 0 && (bb_act.slot[s].iccid_known || bb_act.slot[s].imsi_known)) {\n'
                '\t\t\t\tbb_act.slot[s].iccid_known = false;',
                '\t\t\tif ((absent & (1u << s)) != 0 && (bb_act.slot[s].iccid_known || bb_act.slot[s].imsi_known)) {\n'
                '\t\t\t\t__atomic_add_fetch(&bb_sim_absent_clears[s], 1u, __ATOMIC_RELAXED);\n'
                '\t\t\t\tbb_act.slot[s].iccid_known = false;',
            ),
            (
                '\t\tmemcpy(have, value, size);\n'
                '\t\t*known = true;\n'
                '\t\tbb_activation_indicate();',
                '\t\tmemcpy(have, value, size);\n'
                '\t\t*known = true;\n'
                '\t\t__atomic_add_fetch(&bb_sim_read_ok[q.sim_slot], 1u, __ATOMIC_RELAXED);\n'
                '\t\tbb_activation_indicate();',
            ),
            (
                '/* Record MPSS\'s own mode_pref (TLV 0x11) from successful NAS 0x34 responses so 4G/5G toggles preserve supported RAT bits. */',
                '/* Lock-free per-subscription LTE/NR RSRP snapshot from NAS 0x4f responses & 0x51 indications. */\n'
                'static int bb_sub_sig_lte[BBQ_NAS_SUBS];\n'
                'static int bb_sub_sig_nr[BBQ_NAS_SUBS];\n'
                'static uint32_t bb_sub_sig_cnt[BBQ_NAS_SUBS];\n'
                '\n'
                'static void\n'
                'bb_nas_observe_signal(unsigned sub, const uint8_t *sdu, uint32_t n)\n'
                '{\n'
                '\tif (sub >= BBQ_NAS_SUBS || n < BBQ_SDU_HDR) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tuint32_t tlen = bbq_rd16(sdu + 5);\n'
                '\tuint32_t msg = bbq_rd16(sdu + 3);\n'
                '\tif (BBQ_SDU_HDR + tlen != n) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tbool is_rsp = (sdu[0] == BBQ_RESPONSE && msg == 0x4fu);\n'
                '\tbool is_ind = (sdu[0] == BBQ_INDICATION && msg == 0x51u);\n'
                '\tif (!is_rsp && !is_ind) {\n'
                '\t\treturn;\n'
                '\t}\n'
                '\tconst uint8_t *tlvs = sdu + BBQ_SDU_HDR;\n'
                '\tuint32_t vlen = 0;\n'
                '\tif (is_rsp) {\n'
                '\t\tconst uint8_t *res = bbq_tlv(tlvs, tlen, 0x02u, &vlen);\n'
                '\t\tif (res == NULL || vlen != 4u || bbq_rd16(res) != 0u || bbq_rd16(res + 2) != 0u) {\n'
                '\t\t\treturn;\n'
                '\t\t}\n'
                '\t}\n'
                '\tconst uint8_t *lte = bbq_tlv(tlvs, tlen, 0x14u, &vlen);\n'
                '\tif (lte != NULL && vlen >= 6u) {\n'
                '\t\t__atomic_store_n(&bb_sub_sig_lte[sub], (int)(int16_t)bbq_rd16(lte + 2), __ATOMIC_RELAXED);\n'
                '\t}\n'
                '\tconst uint8_t *nr = bbq_tlv(tlvs, tlen, 0x17u, &vlen);\n'
                '\tif (nr != NULL && vlen >= 4u) {\n'
                '\t\t__atomic_store_n(&bb_sub_sig_nr[sub], (int)(int16_t)bbq_rd16(nr), __ATOMIC_RELAXED);\n'
                '\t}\n'
                '\t__atomic_add_fetch(&bb_sub_sig_cnt[sub], 1u, __ATOMIC_RELAXED);\n'
                '}\n'
                '\n'
                '/* Record MPSS\'s own mode_pref (TLV 0x11) from successful NAS 0x34 responses so 4G/5G toggles preserve supported RAT bits. */',
            ),
        ],
        "bixi-bb-dualsim-telemetry-and-queue64",
    )

    # 30. Stage 5.1: bixi (Xiaomi MIX Flip 2) full 3-camera pipeline alignment
    #     Hardware verified against denial/linux-perpetua sm8750-xiaomi-bixi.dts (9deb1c302),
    #     camcc-sm8750.c, cambistmclkcc-sm8750.c, ov32b40.c, ov50e40.c, s5kjn5.c, gt9764.c
    #     and on-device stock V5.5.1 modules:
    #       - Rear Wide OVX8000 (sensor=1, 0x5650 @ CCI0 M1 0x10): CSIPHY1 (0x0adab000, PHY_NUM_SEL=2, 3-trio C-PHY),
    #         CAMCC PHY1 (0x10024/0x1003c/0x10040), ldoi1=1.176V, ldom7=3.104V VAF (no mode reg),
    #         mode 19 (2560x1920@30 RAW10 + VC1 2560x480 PDAF), GT9764BER VCM (0x02=0x00/0x02, 0x06=0x40, 0x07=0x03).
    #       - Front OV32B40 (sensor=2, 0x3242 @ QUPv3 SE9 GPIO4/5 0x10): CSIPHY4 (0x0adb1000, PHY_NUM_SEL=5, 4-lane D-PHY),
    #         ldom1=1.104V, bobb2 allowed for front power sequence, mode 3 (3264x1836@30 RAW10 BGGR, VC=2 via reg 0x4813),
    #         integer-line exposure (NO << 4 shift; verified by ov32b40.c & stock FillExposureSettings disassembly).
    #       - Rear Ultra-Wide S5KJN5 (sensor=3, 0x38e5 @ QUPv3 SE8 GPIO0/1 0x3d, 16-bit data): CSIPHY2 (0x0adad000,
    #         PHY_NUM_SEL=3, 4-lane D-PHY), CAMCC PHY2 (0x10044/0x1005c/0x10060), MCLK2 (GPIO91 19.2MHz), RESET=GPIO3,
    #         ldom5=1.8V + ldom2=1.056V(HPM) + ldom6=2.2V(NONE) + ldom4=2.8V VAF(NONE), mode 5 (4096x3072@30 RAW10 GBRG,
    #         15.00 MiB inside 16 MiB CAMERA_SLOT_SIZE), GT9764V VCM (0x02=0x00/0x02, 0x06=0x40, 0x07=0x77, 0x08=0x00).
    patch_file(
        os.path.join(k90, "xnu/files/bsd/sys/annibale_camera.h"),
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
                "/* bixi-stage5.1-camera-hdr: OV32B40=9788 B, OVX8000=16184 B, S5KJN5=65672 B, cap 98304 B */\n"
                "#define ANNIBALE_CAMERA_FRONT_PROFILE_BYTES 9788u\n"
                "#define ANNIBALE_CAMERA_BACK_PROFILE_BYTES  16184u\n"
                "#define ANNIBALE_CAMERA_ULTRA_PROFILE_BYTES 65672u\n"
                "#define ANNIBALE_CAMERA_MAX_PROFILE_BYTES   98304u",
            ),
        ],
        "bixi-stage5.1-camera-hdr",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera_hw.inc"),
        [
            (
                "#define CSIPHY3_PHYS            0x0adaf000UL\n"
                "#define CSIPHY3_SIZE            0x00002000UL",
                "/* bixi-stage5.1-camera-hw: Wide=CSIPHY1 (0x0adab000), Ultra=CSIPHY2 (0x0adad000), Front=CSIPHY4 (0x0adb1000) */\n"
                "#define CSIPHY1_PHYS            0x0adab000UL\n"
                "#define CSIPHY1_SIZE            0x00002000UL\n"
                "#define CSIPHY2_PHYS            0x0adad000UL\n"
                "#define CSIPHY2_SIZE            0x00002000UL\n"
                "#define CSIPHY3_PHYS            0x0adaf000UL\n"
                "#define CSIPHY3_SIZE            0x00002000UL",
            ),
            (
                "#define CAMERA_SLOT_SIZE        0x00800000UL    /* 8 MB: one frame */",
                "#define CAMERA_SLOT_SIZE        0x01000000UL    /* 16 MB: fits S5KJN5 4096x3072 RAW10 (15.00 MiB) */",
            ),
            (
                "#define MCLKCC_MCLK1_CBCR               0x4034u\n"
                "#define MCLKCC_MCLK4_CMD_RCGR           0x4070u",
                "#define MCLKCC_MCLK1_CBCR               0x4034u\n"
                "#define MCLKCC_MCLK2_CMD_RCGR           0x4038u\n"
                "#define MCLKCC_MCLK2_CFG_RCGR           0x403cu\n"
                "#define MCLKCC_MCLK2_CBCR               0x4050u\n"
                "#define MCLKCC_MCLK4_CMD_RCGR           0x4070u",
            ),
            (
                "#define GPIO_SE9_I2C_SDA                4u      /* qupv3_se9_i2c: Front OV20B SDA */\n"
                "#define GPIO_SE9_I2C_SCL                5u      /* qupv3_se9_i2c: Front OV20B SCL */\n"
                "#define GPIO_WIDE_RESET                 6u      /* CAM_RESET1: Rear Wide OV50E */\n"
                "#define GPIO_FRONT_RESET                7u      /* CAM_RESET4: Front OV20B */\n"
                "#define GPIO_WIDE_MCLK1                 90u     /* cam_mclk (func 1): Rear Wide OV50E */\n"
                "#define GPIO_FRONT_MCLK4                93u     /* cam_asc_mclk4 (func 1): Front OV20B */",
                "#define GPIO_SE8_I2C_SDA                0u      /* qupv3_se8_i2c: Rear Ultra S5KJN5 SDA */\n"
                "#define GPIO_SE8_I2C_SCL                1u      /* qupv3_se8_i2c: Rear Ultra S5KJN5 SCL */\n"
                "#define GPIO_ULTRA_RESET                3u      /* CAM_RESET2: Rear Ultra S5KJN5 */\n"
                "#define GPIO_SE9_I2C_SDA                4u      /* qupv3_se9_i2c: Front OV32B40 SDA */\n"
                "#define GPIO_SE9_I2C_SCL                5u      /* qupv3_se9_i2c: Front OV32B40 SCL */\n"
                "#define GPIO_WIDE_RESET                 6u      /* CAM_RESET1: Rear Wide OVX8000 */\n"
                "#define GPIO_FRONT_RESET                7u      /* CAM_RESET4: Front OV32B40 */\n"
                "#define GPIO_WIDE_MCLK1                 90u     /* cam_mclk (func 1): Rear Wide OVX8000 */\n"
                "#define GPIO_ULTRA_MCLK2                91u     /* cam_aon_mclk2 (func 1): Rear Ultra S5KJN5 */\n"
                "#define GPIO_FRONT_MCLK4                93u     /* cam_aon_mclk4 (func 1): Front OV32B40 */",
            ),
            (
                "static uint16_t wide_chip_id = 0;\n"
                "static uint16_t front_chip_id = 0;\n"
                "static uint8_t wide_slave_addr = 0x36u;\n"
                "static uint8_t front_slave_addr = 0x10u;",
                "static uint16_t wide_chip_id = 0;\n"
                "static uint16_t front_chip_id = 0;\n"
                "static uint16_t ultra_chip_id = 0;\n"
                "static uint8_t wide_slave_addr = 0x36u;\n"
                "static uint8_t front_slave_addr = 0x10u;\n"
                "static uint8_t ultra_slave_addr = 0x3du;",
            ),
            (
                "static bool cam_vaf_powered = false;",
                "static bool cam_vaf_powered = false;\n"
                "static bool cam_ultra_vaf_powered = false;",
            ),
            (
                '\t{ "ldom1",  1200u, ANNIBALE_RPMH_MODE_HPM,  false }, /* pm8010m_l1: front OV20B DVDD (1.056..1.200 V) */\n'
                '\t{ "ldoi1",  1152u, ANNIBALE_RPMH_MODE_HPM,  false }, /* pm_v8i_l1: rear wide OV50E DVDD (1.152 V) */\n'
                '\t{ "ldom5",  1800u, ANNIBALE_RPMH_MODE_NONE, false }, /* pm8010m_l5: front OV20B DOVDD (1.8 V, no mode reg) */\n'
                '\t{ "ldob10", 1800u, ANNIBALE_RPMH_MODE_HPM,  false }, /* pm_humu_l10: rear wide OV50E DOVDD (1.8 V) */\n'
                '\t{ "ldom3",  2800u, ANNIBALE_RPMH_MODE_NONE, false }, /* pm8010m_l3: front OV20B AVDD (2.8 V, no mode reg) */\n'
                '\t{ "ldob8",  3104u, ANNIBALE_RPMH_MODE_HPM,  true  }, /* pm_humu_l8: rear wide VCM AF (3.104 V, enabled only by back sensor sequence) */',
                '\t{ "ldom1",  1104u, ANNIBALE_RPMH_MODE_HPM,  false }, /* pm8010m_l1: bixi front OV32B40 DVDD (1.104 V) */\n'
                '\t{ "ldom2",  1056u, ANNIBALE_RPMH_MODE_HPM,  false }, /* pm8010m_l2: bixi ultra S5KJN5 DVDD (1.056 V) */\n'
                '\t{ "ldoi1",  1176u, ANNIBALE_RPMH_MODE_HPM,  false }, /* pm_v8i_l1: bixi rear wide OVX8000 DVDD (1.176 V) */\n'
                '\t{ "ldom5",  1800u, ANNIBALE_RPMH_MODE_NONE, false }, /* pm8010m_l5: bixi front/ultra DOVDD (1.8 V, no mode reg) */\n'
                '\t{ "ldob10", 1800u, ANNIBALE_RPMH_MODE_HPM,  false }, /* pm_humu_l10: bixi rear wide OVX8000 DOVDD (1.8 V) */\n'
                '\t{ "ldom3",  2800u, ANNIBALE_RPMH_MODE_NONE, false }, /* pm8010m_l3: bixi front OV32B40 AVDD (2.8 V, no mode reg) */\n'
                '\t{ "ldom6",  2200u, ANNIBALE_RPMH_MODE_NONE, false }, /* pm8010m_l6: bixi ultra S5KJN5 AVDD (2.2 V, no mode reg) */\n'
                '\t{ "ldom7",  3104u, ANNIBALE_RPMH_MODE_NONE, true  }, /* pm8010m_l7: bixi rear wide GT9764BER VAF (3.104 V, no mode reg) */\n'
                '\t{ "ldom4",  2800u, ANNIBALE_RPMH_MODE_NONE, true  }, /* pm8010m_l4: bixi ultra GT9764V VAF (2.8 V, no mode reg) */',
            ),
            (
                "\t\treg_wr(mclkcc_base, MCLKCC_MCLK1_CBCR, reg_rd(mclkcc_base, MCLKCC_MCLK1_CBCR) & ~1u);\n"
                "\t\treg_wr(mclkcc_base, MCLKCC_MCLK4_CBCR, reg_rd(mclkcc_base, MCLKCC_MCLK4_CBCR) & ~1u);",
                "\t\treg_wr(mclkcc_base, MCLKCC_MCLK1_CBCR, reg_rd(mclkcc_base, MCLKCC_MCLK1_CBCR) & ~1u);\n"
                "\t\treg_wr(mclkcc_base, MCLKCC_MCLK2_CBCR, reg_rd(mclkcc_base, MCLKCC_MCLK2_CBCR) & ~1u);\n"
                "\t\treg_wr(mclkcc_base, MCLKCC_MCLK4_CBCR, reg_rd(mclkcc_base, MCLKCC_MCLK4_CBCR) & ~1u);",
            ),
            (
                "\t\tif (cam_vrm_rails[idx].on_demand) {\n"
                "\t\t\tif (enable || !cam_vaf_powered) {\n"
                "\t\t\t\tcontinue;\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t\tbool regulator_ok = annibale_rpmh_regulator(cam_vrm_rails[idx].name,\n"
                "\t\t    cam_vrm_rails[idx].mv, enable,\n"
                "\t\t    enable ? cam_vrm_rails[idx].mode : ANNIBALE_RPMH_MODE_NONE);\n"
                "\t\tif (cam_vrm_rails[idx].on_demand && !enable && regulator_ok) {\n"
                "\t\t\tcam_vaf_powered = false;\n"
                "\t\t}",
                "\t\tbool is_ultra_vaf = cam_vrm_rails[idx].on_demand && cam_vrm_rails[idx].mv == 2800u;\n"
                "\t\tif (cam_vrm_rails[idx].on_demand) {\n"
                "\t\t\tbool powered = is_ultra_vaf ? cam_ultra_vaf_powered : cam_vaf_powered;\n"
                "\t\t\tif (enable || !powered) {\n"
                "\t\t\t\tcontinue;\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t\tbool regulator_ok = annibale_rpmh_regulator(cam_vrm_rails[idx].name,\n"
                "\t\t    cam_vrm_rails[idx].mv, enable,\n"
                "\t\t    enable ? cam_vrm_rails[idx].mode : ANNIBALE_RPMH_MODE_NONE);\n"
                "\t\tif (cam_vrm_rails[idx].on_demand && !enable && regulator_ok) {\n"
                "\t\t\tif (is_ultra_vaf) {\n"
                "\t\t\t\tcam_ultra_vaf_powered = false;\n"
                "\t\t\t} else {\n"
                "\t\t\t\tcam_vaf_powered = false;\n"
                "\t\t\t}\n"
                "\t\t}",
            ),
            (
                "static void\n"
                "cam_mux_front_se9_od(void)\n"
                "{\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\ttlmm_config_pin(GPIO_SE9_I2C_SDA, 0, 3, 2, false, false);\n"
                "\t\ttlmm_config_pin(GPIO_SE9_I2C_SCL, 0, 3, 2, false, false);\n"
                "\t}\n"
                "}",
                "static void\n"
                "cam_mux_front_se9_od(void)\n"
                "{\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\ttlmm_config_pin(GPIO_SE9_I2C_SDA, 0, 3, 2, false, false);\n"
                "\t\ttlmm_config_pin(GPIO_SE9_I2C_SCL, 0, 3, 2, false, false);\n"
                "\t}\n"
                "}\n"
                "\n"
                "static void\n"
                "cam_mux_ultra_se8_od(void)\n"
                "{\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\ttlmm_config_pin(GPIO_SE8_I2C_SDA, 0, 3, 2, false, false);\n"
                "\t\ttlmm_config_pin(GPIO_SE8_I2C_SCL, 0, 3, 2, false, false);\n"
                "\t}\n"
                "}",
            ),
            (
                "static bool\n"
                "od_i2c_write_bytes(uint32_t sda_pin, uint32_t scl_pin, uint8_t slave7, uint8_t b0, uint8_t b1,\n"
                "    uint8_t b2, uint32_t len)\n"
                "{\n"
                "\tif (len < 2 || len > 3 || !od_i2c_start(sda_pin, scl_pin)) {\n"
                "\t\treturn false;\n"
                "\t}\n"
                "\tbool ok = od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)((slave7 << 1) | 0u)) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, b0) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, b1) &&\n"
                "\t    (len < 3 || od_i2c_tx_byte(sda_pin, scl_pin, b2));\n"
                "\tod_i2c_stop(sda_pin, scl_pin);\n"
                "\treturn ok;\n"
                "}",
                "static bool\n"
                "od_i2c_write_bytes(uint32_t sda_pin, uint32_t scl_pin, uint8_t slave7, uint8_t b0, uint8_t b1,\n"
                "    uint8_t b2, uint32_t len)\n"
                "{\n"
                "\tif (len < 2 || len > 3 || !od_i2c_start(sda_pin, scl_pin)) {\n"
                "\t\treturn false;\n"
                "\t}\n"
                "\tbool ok = od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)((slave7 << 1) | 0u)) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, b0) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, b1) &&\n"
                "\t    (len < 3 || od_i2c_tx_byte(sda_pin, scl_pin, b2));\n"
                "\tod_i2c_stop(sda_pin, scl_pin);\n"
                "\treturn ok;\n"
                "}\n"
                "\n"
                "static bool\n"
                "od_i2c_write_reg16_val16(uint32_t sda_pin, uint32_t scl_pin, uint8_t slave7, uint16_t reg, uint16_t val)\n"
                "{\n"
                "\tif (!od_i2c_start(sda_pin, scl_pin)) {\n"
                "\t\treturn false;\n"
                "\t}\n"
                "\tbool ok = od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)((slave7 << 1) | 0u)) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)(reg >> 8)) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)(reg & 0xffu)) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)(val >> 8)) &&\n"
                "\t    od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)(val & 0xffu));\n"
                "\tod_i2c_stop(sda_pin, scl_pin);\n"
                "\treturn ok;\n"
                "}\n"
                "\n"
                "static bool\n"
                "od_i2c_read_reg8(uint32_t sda_pin, uint32_t scl_pin, uint8_t slave7, uint8_t reg, uint8_t *out, uint32_t count)\n"
                "{\n"
                "\tif (out == NULL || count == 0 || !od_i2c_start(sda_pin, scl_pin)) {\n"
                "\t\treturn false;\n"
                "\t}\n"
                "\tif (!od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)((slave7 << 1) | 0u)) ||\n"
                "\t    !od_i2c_tx_byte(sda_pin, scl_pin, reg) ||\n"
                "\t    !od_i2c_start(sda_pin, scl_pin) ||\n"
                "\t    !od_i2c_tx_byte(sda_pin, scl_pin, (uint8_t)((slave7 << 1) | 1u))) {\n"
                "\t\tod_i2c_stop(sda_pin, scl_pin);\n"
                "\t\treturn false;\n"
                "\t}\n"
                "\tbool ok = true;\n"
                "\tfor (uint32_t i = 0; i < count; i++) {\n"
                "\t\tif (!od_i2c_rx_byte(sda_pin, scl_pin, i + 1u < count, &out[i])) {\n"
                "\t\t\tok = false;\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t}\n"
                "\tod_i2c_stop(sda_pin, scl_pin);\n"
                "\treturn ok;\n"
                "}",
            ),
            (
                "#define FRONT_SENSOR_ID_EXPECTED      0x2042u",
                "#define FRONT_SENSOR_ID_EXPECTED      0x3242u\n"
                "#define ULTRA_SLAVE7                  0x3du\n"
                "#define ULTRA_SENSOR_ID_REG           0x0000u\n"
                "#define ULTRA_SENSOR_ID_EXPECTED      0x38e5u\n"
                "#define ULTRA_SENSOR_ID_MASK          0x0000ffffu",
            ),
            (
                "\twide_chip_id = 0;\n"
                "\tfront_chip_id = 0;\n"
                "\twide_bus_mode = 0;",
                "\twide_chip_id = 0;\n"
                "\tfront_chip_id = 0;\n"
                "\tultra_chip_id = 0;\n"
                "\twide_bus_mode = 0;",
            ),
            (
                '\t\t} else {\n'
                '\t\t\tsay("QUPv3 SE9 I2C front probe NACK/mismatch (sda=%u scl=%u)\\n",\n'
                '\t\t\t    tlmm_get_in(GPIO_SE9_I2C_SDA) ? 1u : 0u,\n'
                '\t\t\t    tlmm_get_in(GPIO_SE9_I2C_SCL) ? 1u : 0u);\n'
                '\t\t}\n'
                '\t}\n'
                '}',
                '\t\t} else {\n'
                '\t\t\tsay("QUPv3 SE9 I2C front probe NACK/mismatch (sda=%u scl=%u)\\n",\n'
                '\t\t\t    tlmm_get_in(GPIO_SE9_I2C_SDA) ? 1u : 0u,\n'
                '\t\t\t    tlmm_get_in(GPIO_SE9_I2C_SCL) ? 1u : 0u);\n'
                '\t\t}\n'
                '\t\tcam_mux_ultra_se8_od();\n'
                '\t\tod_i2c_sda(GPIO_SE8_I2C_SDA, true);\n'
                '\t\t(void)od_i2c_scl_high(GPIO_SE8_I2C_SCL);\n'
                '\t\tdelay_for_interval(50, NSEC_PER_USEC);\n'
                '\t\tif (od_i2c_read16_reg16(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL,\n'
                '\t\t    ULTRA_SLAVE7, ULTRA_SENSOR_ID_REG, &id) &&\n'
                '\t\t    sensor_id_matches(id, ULTRA_SENSOR_ID_EXPECTED, ULTRA_SENSOR_ID_MASK)) {\n'
                '\t\t\tultra_chip_id = id;\n'
                '\t\t\tultra_slave_addr = ULTRA_SLAVE7;\n'
                '\t\t\tsay("QUPv3 SE8 I2C ultra-wide S5KJN5 matched at 0x%02x: chip_id=0x%04x\\n", ULTRA_SLAVE7, id);\n'
                '\t\t} else {\n'
                '\t\t\tsay("QUPv3 SE8 I2C ultra-wide probe NACK/mismatch (sda=%u scl=%u)\\n",\n'
                '\t\t\t    tlmm_get_in(GPIO_SE8_I2C_SDA) ? 1u : 0u,\n'
                '\t\t\t    tlmm_get_in(GPIO_SE8_I2C_SCL) ? 1u : 0u);\n'
                '\t\t}\n'
                '\t}\n'
                '}',
            ),
        ],
        "bixi-stage5.1-camera-hw",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera_clock.inc"),
        [
            (
                "#define CAMCC_PHY3_TIMER_CMD     0x10064u\n"
                "#define CAMCC_PHY3_TIMER_CBCR    0x1007cu\n"
                "#define CAMCC_PHY3_RX_CBCR       0x10080u",
                "/* bixi-stage5.10-camera-clock: Wide=CSIPHY1 (0x10024/3c/40), Ultra=CSIPHY2 (0x10044/5c/60, 400MHz), Front=CSIPHY4 */\n"
                "#define CAMCC_PHY1_TIMER_CMD     0x10024u\n"
                "#define CAMCC_PHY1_TIMER_CBCR    0x1003cu\n"
                "#define CAMCC_PHY1_RX_CBCR       0x10040u\n"
                "#define CAMCC_PHY2_TIMER_CMD     0x10044u\n"
                "#define CAMCC_PHY2_TIMER_CBCR    0x1005cu\n"
                "#define CAMCC_PHY2_RX_CBCR       0x10060u\n"
                "#define CAMCC_PHY3_TIMER_CMD     0x10064u\n"
                "#define CAMCC_PHY3_TIMER_CBCR    0x1007cu\n"
                "#define CAMCC_PHY3_RX_CBCR       0x10080u",
            ),
            (
                "static uint32_t\n"
                "cam_native_rx_level(void)\n"
                "{\n"
                "\tuint64_t previous = 0;\n"
                "\tfor (uint32_t level = 1; level <= 3; level++) {\n"
                "\t\tuint32_t offset = CAM_CRM_C + CAM_CRM_RX_VCD * CAM_CRM_VCD_STRIDE +\n"
                "\t\t    level * CAM_CRM_LEVEL_STRIDE;\n"
                "\t\tuint32_t config = reg_rd(cam_crm_base, offset + 0x150u);\n"
                "\t\tuint32_t packed = reg_rd(cam_crm_base, offset + 0x154u);\n"
                "\t\tuint32_t source = (config >> 8) & 7u;\n"
                "\t\tif (config == UINT32_MAX || packed == UINT32_MAX || source != 1u ||\n"
                "\t\t    (config & (3u << 12)) != 0) {\n"
                "\t\t\treturn 0;\n"
                "\t\t}\n"
                "\t\tuint32_t l = packed & 0xffu, alpha = packed >> 16;\n"
                "\t\tuint64_t parent = l != 0 ? 19200000ULL * l +\n"
                "\t\t    (19200000ULL * alpha >> 16) : 1200000000ULL;\n"
                "\t\tuint64_t rate = parent * 2u / ((config & 0x1fu) + 1u);\n"
                "\t\tif (rate <= previous) {\n"
                "\t\t\treturn 0;\n"
                "\t\t}\n"
                "\t\tif (rate >= 266666666ULL) {\n"
                "\t\t\treturn level;\n"
                "\t\t}\n"
                "\t\tprevious = rate;\n"
                "\t}\n"
                "\treturn 0;\n"
                "}",
                "static uint32_t\n"
                "cam_native_rx_level(void)\n"
                "{\n"
                "\tbool ultra = (cam_profile != NULL && cam_profile->sensor == 3u);\n"
                "\t/* S5KJN5 4-lane D-PHY runs at 2496 Mbps/lane (312 MHz byte_clk) -> needs 400 MHz cphy_rx. */\n"
                "\tuint64_t target = ultra ? 399000000ULL : 266666666ULL;\n"
                "\tuint64_t previous = 0;\n"
                "\tuint32_t best_level = 0;\n"
                "\tfor (uint32_t level = 1; level <= 3; level++) {\n"
                "\t\tuint32_t offset = CAM_CRM_C + CAM_CRM_RX_VCD * CAM_CRM_VCD_STRIDE +\n"
                "\t\t    level * CAM_CRM_LEVEL_STRIDE;\n"
                "\t\tuint32_t config = reg_rd(cam_crm_base, offset + 0x150u);\n"
                "\t\tuint32_t packed = reg_rd(cam_crm_base, offset + 0x154u);\n"
                "\t\tuint32_t source = (config >> 8) & 7u;\n"
                "\t\tif (config == UINT32_MAX || packed == UINT32_MAX || source != 1u ||\n"
                "\t\t    (config & (3u << 12)) != 0) {\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t\tuint32_t l = packed & 0xffu, alpha = packed >> 16;\n"
                "\t\tuint64_t parent = l != 0 ? 19200000ULL * l +\n"
                "\t\t    (19200000ULL * alpha >> 16) : 1200000000ULL;\n"
                "\t\tuint64_t rate = parent * 2u / ((config & 0x1fu) + 1u);\n"
                "\t\tif (rate <= previous) {\n"
                "\t\t\tbreak;\n"
                "\t\t}\n"
                "\t\tbest_level = level;\n"
                "\t\tif (rate >= target) {\n"
                "\t\t\tif (ultra) {\n"
                "\t\t\t\tsay(\"ultra cphy_rx CRM level=%u rate=%llu Hz\\n\",\n"
                "\t\t\t\t    level, (unsigned long long)rate);\n"
                "\t\t\t}\n"
                "\t\t\treturn level;\n"
                "\t\t}\n"
                "\t\tprevious = rate;\n"
                "\t}\n"
                "\tif (ultra && best_level != 0) {\n"
                "\t\tsay(\"ultra cphy_rx CRM fallback level=%u rate=%llu Hz\\n\",\n"
                "\t\t    best_level, (unsigned long long)previous);\n"
                "\t}\n"
                "\treturn best_level;\n"
                "}",
            ),
            (
                "\tbool back = cam_profile->sensor == 1u;\n"
                "\tcam_native_rcgs[4].command = back ? CAMCC_PHY3_TIMER_CMD : CAMCC_PHY4_TIMER_CMD;\n"
                "\tcam_native_branches[3] = back ? CAMCC_PHY3_TIMER_CBCR : CAMCC_PHY4_TIMER_CBCR;\n"
                "\tcam_native_branches[4] = back ? CAMCC_PHY3_RX_CBCR : CAMCC_PHY4_RX_CBCR;",
                "\tuint32_t s = cam_profile->sensor;\n"
                "\tuint32_t ife_div = (s == 3u) ? 5u : 8u; /* 400 MHz for S5KJN5 2496 Mbps/lane, 266.67 MHz for wide/front */\n"
                "\tcam_native_rcgs[2].config = (1u << 20) | (1u << 8) | ife_div;\n"
                "\tcam_native_rcgs[3].config = (1u << 20) | (1u << 8) | ife_div;\n"
                "\tcam_native_rcgs[4].command = s == 1u ? CAMCC_PHY1_TIMER_CMD : (s == 3u ? CAMCC_PHY2_TIMER_CMD : CAMCC_PHY4_TIMER_CMD);\n"
                "\tcam_native_branches[3] = s == 1u ? CAMCC_PHY1_TIMER_CBCR : (s == 3u ? CAMCC_PHY2_TIMER_CBCR : CAMCC_PHY4_TIMER_CBCR);\n"
                "\tcam_native_branches[4] = s == 1u ? CAMCC_PHY1_RX_CBCR : (s == 3u ? CAMCC_PHY2_RX_CBCR : CAMCC_PHY4_RX_CBCR);",
            ),
            (
                "\t/* camcc-sun's first CAMNOC RT rate is 200 MHz; BCM payload uses MHz and both valid/commit bits. */\n"
                "\tuint32_t rt_mhz = MIN(MAX(boot_cam_rt_mhz, 100u), 600u);",
                "\t/* camcc-sun's first CAMNOC RT rate is 200 MHz; bump ultra S5KJN5 (15 MiB @ 30fps) floor to 300 MHz. */\n"
                "\tuint32_t rt_mhz = MIN(MAX(boot_cam_rt_mhz, s == 3u ? 300u : 100u), 600u);",
            ),
            (
                'static bool\n'
                'cam_native_sensor_power(bool up)\n'
                '{\n'
                '\tbool back = cam_profile->sensor == 1u;\n'
                '\tconst struct annibale_camera_power *power = cam_profile_power(up);\n'
                '\tuint32_t count = up ? cam_profile->up_count : cam_profile->down_count;\n'
                '\tfor (uint32_t i = 0; i < count; i++) {\n'
                '\t\tbool ok;\n'
                '\t\tswitch (power[i].type) {\n'
                '\t\tcase 0: {\n'
                '\t\t\tuint32_t command = back ? MCLKCC_MCLK1_CMD_RCGR : MCLKCC_MCLK4_CMD_RCGR;\n'
                '\t\t\tuint32_t config = command + 4u;\n'
                '\t\t\tuint32_t branch = back ? MCLKCC_MCLK1_CBCR : MCLKCC_MCLK4_CBCR;\n'
                '\t\t\tok = power[i].value == 0 || power[i].value == 19200000u;\n'
                '\t\t\tif (ok && power[i].value != 0) {\n'
                '\t\t\t\tok = cam_native_rcg_write(mclkcc_base, command,\n'
                '\t\t\t\t    (reg_rd(mclkcc_base, config) & ~CAM_RCG_FIELDS) | 1u, 2u) &&\n'
                '\t\t\t\t    cbcr_enable(mclkcc_base, branch, true);\n'
                '\t\t\t} else if (ok) {\n'
                '\t\t\t\treg_wr(mclkcc_base, branch, reg_rd(mclkcc_base, branch) & ~1u);\n'
                '\t\t\t}\n'
                '\t\t\tbreak;\n'
                '\t\t}\n'
                '\t\tcase 1:\n'
                '\t\t\tif (back) {\n'
                '\t\t\t\ttlmm_config_pin(GPIO_WIDE_VANA, 0, 0, 2, true, power[i].value != 0);\n'
                '\t\t\t\tok = (reg_rd(tlmm_base, GPIO_WIDE_VANA * 0x1000u + 4u) & 2u) ==\n'
                '\t\t\t\t    (power[i].value != 0 ? 2u : 0);\n'
                '\t\t\t} else {\n'
                '\t\t\t\tok = annibale_rpmh_regulator("ldom3", 2800u, power[i].value != 0, ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\t}\n'
                '\t\t\tbreak;\n'
                '\t\tcase 2:\n'
                '\t\t\tok = power[i].value == 0 || power[i].value == (back ? 1u : 1200000u);\n'
                '\t\t\tok = ok && annibale_rpmh_regulator(back ? "ldoi1" : "ldom1", back ? 1152u : 1200u,\n'
                '\t\t\t    power[i].value != 0,\n'
                '\t\t\t    power[i].value != 0 ? ANNIBALE_RPMH_MODE_HPM : ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\tbreak;\n'
                '\t\tcase 3:\n'
                '\t\t\tok = annibale_rpmh_regulator(back ? "ldob10" : "ldom5", 1800u, power[i].value != 0,\n'
                '\t\t\t    back && power[i].value != 0 ? ANNIBALE_RPMH_MODE_HPM : ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\tbreak;\n'
                '\t\tcase 4:\n'
                '\t\t\tif (!back) {\n'
                '\t\t\t\tok = false;\n'
                '\t\t\t\tbreak;\n'
                '\t\t\t}\n'
                '\t\t\tif (power[i].value == 0 && !cam_vaf_powered) {\n'
                '\t\t\t\tok = true;\n'
                '\t\t\t\tbreak;\n'
                '\t\t\t}\n'
                '\t\t\tok = annibale_rpmh_regulator("ldob8", 3104u, power[i].value != 0,\n'
                '\t\t\t    power[i].value != 0 ? ANNIBALE_RPMH_MODE_HPM : ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\tif (ok) {\n'
                '\t\t\t\tcam_vaf_powered = power[i].value != 0;\n'
                '\t\t\t}\n'
                '\t\t\tbreak;\n'
                '\t\tcase 14:\n'
                '\t\t\tok = back && (power[i].value == 0 || power[i].value == 3296000u) &&\n'
                '\t\t\t    annibale_rpmh_regulator("bobb2", 3296u, power[i].value != 0,\n'
                '\t\t\t    power[i].value != 0 ? ANNIBALE_RPMH_MODE_AUTO : ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\tbreak;\n'
                '\t\tcase 8: {\n'
                '\t\t\tuint32_t pin = back ? GPIO_WIDE_RESET : GPIO_FRONT_RESET;\n'
                '\t\t\ttlmm_config_pin(pin, 0, 0, 2, true, power[i].value != 0);\n'
                '\t\t\tok = (reg_rd(tlmm_base, pin * 0x1000u + 4u) & 2u) ==\n'
                '\t\t\t    (power[i].value != 0 ? 2u : 0);\n'
                '\t\t\tbreak;\n'
                '\t\t}\n'
                '\t\tdefault:\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tif (!ok) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tdelay_for_interval(power[i].delay_ms, NSEC_PER_MSEC);\n'
                '\t}\n'
                '\tif (!back && up) {\n'
                '\t\tcam_mux_front_se9_od();\n'
                '\t\tcam_spmi_front_ldo_probe("front-seq-up");\n'
                '\t}\n'
                '\treturn true;\n'
                '}',
                'static bool\n'
                'cam_native_sensor_power(bool up)\n'
                '{\n'
                '\tuint32_t s = cam_profile->sensor;\n'
                '\tbool back = (s == 1u);\n'
                '\tbool ultra = (s == 3u);\n'
                '\tconst struct annibale_camera_power *power = cam_profile_power(up);\n'
                '\tuint32_t count = up ? cam_profile->up_count : cam_profile->down_count;\n'
                '\tfor (uint32_t i = 0; i < count; i++) {\n'
                '\t\tbool ok;\n'
                '\t\tswitch (power[i].type) {\n'
                '\t\tcase 0: {\n'
                '\t\t\tuint32_t command = back ? MCLKCC_MCLK1_CMD_RCGR : (ultra ? MCLKCC_MCLK2_CMD_RCGR : MCLKCC_MCLK4_CMD_RCGR);\n'
                '\t\t\tuint32_t config = command + 4u;\n'
                '\t\t\tuint32_t branch = back ? MCLKCC_MCLK1_CBCR : (ultra ? MCLKCC_MCLK2_CBCR : MCLKCC_MCLK4_CBCR);\n'
                '\t\t\tok = power[i].value == 0 || power[i].value == 19200000u;\n'
                '\t\t\tif (ok && power[i].value != 0) {\n'
                '\t\t\t\tok = cam_native_rcg_write(mclkcc_base, command,\n'
                '\t\t\t\t    (reg_rd(mclkcc_base, config) & ~CAM_RCG_FIELDS) | 1u, 2u) &&\n'
                '\t\t\t\t    cbcr_enable(mclkcc_base, branch, true);\n'
                '\t\t\t} else if (ok) {\n'
                '\t\t\t\treg_wr(mclkcc_base, branch, reg_rd(mclkcc_base, branch) & ~1u);\n'
                '\t\t\t}\n'
                '\t\t\tbreak;\n'
                '\t\t}\n'
                '\t\tcase 1:\n'
                '\t\t\tif (back) {\n'
                '\t\t\t\ttlmm_config_pin(GPIO_WIDE_VANA, 0, 0, 2, true, power[i].value != 0);\n'
                '\t\t\t\tok = (reg_rd(tlmm_base, GPIO_WIDE_VANA * 0x1000u + 4u) & 2u) ==\n'
                '\t\t\t\t    (power[i].value != 0 ? 2u : 0);\n'
                '\t\t\t} else if (ultra) {\n'
                '\t\t\t\tok = annibale_rpmh_regulator("ldom6", 2200u, power[i].value != 0, ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\t} else {\n'
                '\t\t\t\tok = annibale_rpmh_regulator("ldom3", 2800u, power[i].value != 0, ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\t}\n'
                '\t\t\tbreak;\n'
                '\t\tcase 2: {\n'
                '\t\t\tconst char *rail = back ? "ldoi1" : (ultra ? "ldom2" : "ldom1");\n'
                '\t\t\tuint32_t mv = back ? 1176u : (ultra ? 1056u : 1104u);\n'
                '\t\t\tok = power[i].value == 0 || power[i].value == 1u || power[i].value == mv * 1000u;\n'
                '\t\t\tok = ok && annibale_rpmh_regulator(rail, mv, power[i].value != 0,\n'
                '\t\t\t    power[i].value != 0 ? ANNIBALE_RPMH_MODE_HPM : ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\tbreak;\n'
                '\t\t}\n'
                '\t\tcase 3:\n'
                '\t\t\tok = annibale_rpmh_regulator(back ? "ldob10" : "ldom5", 1800u, power[i].value != 0,\n'
                '\t\t\t    back && power[i].value != 0 ? ANNIBALE_RPMH_MODE_HPM : ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\tbreak;\n'
                '\t\tcase 4:\n'
                '\t\t\tif (!back && !ultra) {\n'
                '\t\t\t\tok = false;\n'
                '\t\t\t\tbreak;\n'
                '\t\t\t}\n'
                '\t\t\tif (ultra) {\n'
                '\t\t\t\tif (power[i].value == 0 && !cam_ultra_vaf_powered) {\n'
                '\t\t\t\t\tok = true;\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tok = annibale_rpmh_regulator("ldom4", 2800u, power[i].value != 0, ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\t\tif (ok) {\n'
                '\t\t\t\t\tcam_ultra_vaf_powered = power[i].value != 0;\n'
                '\t\t\t\t}\n'
                '\t\t\t} else {\n'
                '\t\t\t\tif (power[i].value == 0 && !cam_vaf_powered) {\n'
                '\t\t\t\t\tok = true;\n'
                '\t\t\t\t\tbreak;\n'
                '\t\t\t\t}\n'
                '\t\t\t\tok = annibale_rpmh_regulator("ldom7", 3104u, power[i].value != 0, ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\t\tif (ok) {\n'
                '\t\t\t\t\tcam_vaf_powered = power[i].value != 0;\n'
                '\t\t\t\t}\n'
                '\t\t\t}\n'
                '\t\t\tbreak;\n'
                '\t\tcase 14:\n'
                '\t\t\t/* bixi front OV32B40 & ultra S5KJN5 also power PM8010M parent bobb2 (3.296 V). */\n'
                '\t\t\tok = (power[i].value == 0 || power[i].value == 3296000u) &&\n'
                '\t\t\t    annibale_rpmh_regulator("bobb2", 3296u, power[i].value != 0,\n'
                '\t\t\t    power[i].value != 0 ? ANNIBALE_RPMH_MODE_AUTO : ANNIBALE_RPMH_MODE_NONE);\n'
                '\t\t\tbreak;\n'
                '\t\tcase 8: {\n'
                '\t\t\tuint32_t pin = back ? GPIO_WIDE_RESET : (ultra ? GPIO_ULTRA_RESET : GPIO_FRONT_RESET);\n'
                '\t\t\ttlmm_config_pin(pin, 0, 0, 2, true, power[i].value != 0);\n'
                '\t\t\tok = (reg_rd(tlmm_base, pin * 0x1000u + 4u) & 2u) ==\n'
                '\t\t\t    (power[i].value != 0 ? 2u : 0);\n'
                '\t\t\tbreak;\n'
                '\t\t}\n'
                '\t\tdefault:\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tif (!ok) {\n'
                '\t\t\treturn false;\n'
                '\t\t}\n'
                '\t\tdelay_for_interval(power[i].delay_ms, NSEC_PER_MSEC);\n'
                '\t}\n'
                '\tif (up && s == 2u) {\n'
                '\t\tcam_mux_front_se9_od();\n'
                '\t\tcam_spmi_front_ldo_probe("front-seq-up");\n'
                '\t} else if (up && ultra) {\n'
                '\t\tcam_mux_ultra_se8_od();\n'
                '\t}\n'
                '\treturn true;\n'
                '}',
            ),
            (
                "static bool\n"
                "cam_native_apply_exposure_regs(bool force)\n"
                "{\n"
                "\tif (cam_native_exposure_lines == 0 || cam_native_gain == 0 ||\n"
                "\t    (!cam_native_is_ov20b_m4(cam_profile) && !cam_native_is_ovx8000_m24(cam_profile))) {\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\tuint32_t fll = cam_native_frame_lines;\n"
                "\tuint32_t lines = cam_native_exposure_lines;\n"
                "\tuint32_t gain = cam_native_gain;\n"
                "\tif (!force && fll == cam_native_applied_frame_lines &&\n"
                "\t    lines == cam_native_applied_exposure_lines &&\n"
                "\t    gain == cam_native_applied_gain) {\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\t/* OV20B40 0x3500..0x3502 stores integration lines in Q4 fixed-point ([3:0] fractional). */\n"
                "\tuint32_t raw_exp = cam_native_is_ov20b_m4(cam_profile) ? (lines << 4u) : lines;",
                "static bool\n"
                "cam_native_apply_exposure_regs(bool force)\n"
                "{\n"
                "\tif (cam_native_exposure_lines == 0 || cam_native_gain == 0 ||\n"
                "\t    (!cam_native_is_ov20b_m4(cam_profile) && !cam_native_is_ovx8000_m24(cam_profile) &&\n"
                "\t     !cam_native_is_s5kjn5_m5(cam_profile))) {\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\tuint32_t fll = cam_native_frame_lines;\n"
                "\tuint32_t lines = cam_native_exposure_lines;\n"
                "\tuint32_t gain = cam_native_gain;\n"
                "\tif (!force && fll == cam_native_applied_frame_lines &&\n"
                "\t    lines == cam_native_applied_exposure_lines &&\n"
                "\t    gain == cam_native_applied_gain) {\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\tif (cam_native_is_s5kjn5_m5(cam_profile)) {\n"
                "\t\t/* bixi S5KJN5 ultra-wide: 0x0104 group hold (1B), 0x0340 FLL (2B), 0x0202 CIT (2B), 0x0204 gain (2B, 1x=32) */\n"
                "\t\tbool ok = od_i2c_write_bytes(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, ultra_slave_addr, 0x01u, 0x04u, 0x01u, 3u) &&\n"
                "\t\t    od_i2c_write_reg16_val16(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, ultra_slave_addr, 0x0340u, (uint16_t)fll) &&\n"
                "\t\t    od_i2c_write_reg16_val16(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, ultra_slave_addr, 0x0202u, (uint16_t)lines) &&\n"
                "\t\t    od_i2c_write_reg16_val16(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, ultra_slave_addr, 0x0204u, (uint16_t)gain) &&\n"
                "\t\t    od_i2c_write_bytes(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, ultra_slave_addr, 0x01u, 0x04u, 0x00u, 3u);\n"
                "\t\tif (!ok) {\n"
                "\t\t\tsay(\"sensor 3 S5KJN5 exposure write failed\\n\");\n"
                "\t\t\treturn false;\n"
                "\t\t}\n"
                "\t\tcam_native_exp_writes += 5u;\n"
                "\t\tcam_native_applied_frame_lines = fll;\n"
                "\t\tcam_native_applied_exposure_lines = lines;\n"
                "\t\tcam_native_applied_gain = gain;\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\t/* bixi OV32B40 (sensor=2): stock segmented analog gain quantization + 0x3208 group hold (no 0x3506!) */\n"
                "\tif (cam_profile->sensor == 2u) {\n"
                "\t\tuint32_t qgain = gain;\n"
                "\t\tif (qgain > 2048u) qgain &= ~15u;\n"
                "\t\telse if (qgain > 1024u) qgain &= ~7u;\n"
                "\t\telse if (qgain > 512u) qgain &= ~3u;\n"
                "\t\telse qgain &= ~1u;\n"
                "\t\tif (qgain < 256u) qgain = 256u;\n"
                "\t\tconst struct { uint16_t reg; uint8_t val; } ov32_ops[] = {\n"
                "\t\t\t{ 0x3208u, 0x00u },\n"
                "\t\t\t{ 0x380eu, (uint8_t)((fll >> 8) & 0xffu) },\n"
                "\t\t\t{ 0x380fu, (uint8_t)(fll & 0xffu) },\n"
                "\t\t\t{ 0x3500u, (uint8_t)((lines >> 16) & 0xffu) },\n"
                "\t\t\t{ 0x3501u, (uint8_t)((lines >> 8) & 0xffu) },\n"
                "\t\t\t{ 0x3502u, (uint8_t)(lines & 0xffu) },\n"
                "\t\t\t{ 0x3508u, (uint8_t)((qgain >> 8) & 0x7fu) },\n"
                "\t\t\t{ 0x3509u, (uint8_t)(qgain & 0xffu) },\n"
                "\t\t\t{ 0x3208u, 0x10u },\n"
                "\t\t\t{ 0x3208u, 0xa0u },\n"
                "\t\t};\n"
                "\t\tfor (size_t k = 0; k < sizeof(ov32_ops) / sizeof(ov32_ops[0]); k++) {\n"
                "\t\t\tif (!od_i2c_write_bytes(GPIO_SE9_I2C_SDA, GPIO_SE9_I2C_SCL, front_slave_addr,\n"
                "\t\t\t    (uint8_t)(ov32_ops[k].reg >> 8), (uint8_t)ov32_ops[k].reg, ov32_ops[k].val, 3u)) {\n"
                "\t\t\t\tsay(\"sensor 2 OV32B40 exposure register %#x failed\\n\", ov32_ops[k].reg);\n"
                "\t\t\t\treturn false;\n"
                "\t\t\t}\n"
                "\t\t\tcam_native_exp_writes++;\n"
                "\t\t}\n"
                "\t\tcam_native_applied_frame_lines = fll;\n"
                "\t\tcam_native_applied_exposure_lines = lines;\n"
                "\t\tcam_native_applied_gain = gain;\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\t/* bixi OVX8000 (sensor=1) stores integer integration lines directly in 0x3500..0x3502 (no << 4). */\n"
                "\tuint32_t raw_exp = lines;",
            ),
            (
                "\t\tif (!wide_bus_write(OVX8000_LENS_SLAVE, 0x03u, (uint8_t)(next >> 8), (uint8_t)next, 3u)) {",
                "\t\tbool ultra_lens = (cam_profile != NULL && cam_profile->sensor == 3u);\n"
                "\t\tbool lens_ok = ultra_lens ?\n"
                "\t\t    od_i2c_write_bytes(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, OVX8000_LENS_SLAVE, 0x03u, (uint8_t)(next >> 8), (uint8_t)next, 3u) :\n"
                "\t\t    wide_bus_write(OVX8000_LENS_SLAVE, 0x03u, (uint8_t)(next >> 8), (uint8_t)next, 3u);\n"
                "\t\tif (!lens_ok) {",
            ),
            (
                "static uint32_t\n"
                "cam_native_lens_read(uint8_t reg, uint32_t count)\n"
                "{\n"
                "\tuint8_t raw[2] = { 0, 0 };\n"
                "\n"
                "\tif (wide_bus_mode != 1u) {\n"
                "\t\treturn UINT32_MAX;\n"
                "\t}\n"
                "\tif (!cci0_m1_read_bytes(OVX8000_LENS_SLAVE, reg, 1u, raw, count)) {\n"
                "\t\tif (!cci_ready) {\n"
                "\t\t\t(void)cci0_m1_init();\n"
                "\t\t}\n"
                "\t\treturn UINT32_MAX;\n"
                "\t}\n"
                "\treturn count == 2u ? ((uint32_t)raw[0] << 8) | raw[1] : raw[0];\n"
                "}",
                "static uint32_t\n"
                "cam_native_lens_read(uint8_t reg, uint32_t count)\n"
                "{\n"
                "\tuint8_t raw[2] = { 0, 0 };\n"
                "\tif (cam_profile != NULL && cam_profile->sensor == 3u) {\n"
                "\t\tif (!od_i2c_read_reg8(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, OVX8000_LENS_SLAVE, reg, raw, count)) {\n"
                "\t\t\treturn UINT32_MAX;\n"
                "\t\t}\n"
                "\t\treturn count == 2u ? ((uint32_t)raw[0] << 8) | raw[1] : raw[0];\n"
                "\t}\n"
                "\tif (wide_bus_mode != 1u) {\n"
                "\t\treturn UINT32_MAX;\n"
                "\t}\n"
                "\tif (!cci0_m1_read_bytes(OVX8000_LENS_SLAVE, reg, 1u, raw, count)) {\n"
                "\t\tif (!cci_ready) {\n"
                "\t\t\t(void)cci0_m1_init();\n"
                "\t\t}\n"
                "\t\treturn UINT32_MAX;\n"
                "\t}\n"
                "\treturn count == 2u ? ((uint32_t)raw[0] << 8) | raw[1] : raw[0];\n"
                "}",
            ),
            (
                "\tstatic const uint8_t setup[][2] = { { 0x02u, 0x02u }, { 0x06u, 0x40u }, { 0x07u, 0x07u }, { 0x0bu, 0x03u } };\n"
                "\n"
                "\tif (!cam_native_is_ovx8000_m24(cam_profile)) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\tuint32_t found_control = cam_native_lens_read(0x02u, 1u);\n"
                "\tuint32_t found_position = cam_native_lens_read(0x03u, 2u);\n"
                "\tcam_native_lens_ready = true;\n"
                "\tfor (size_t i = 0; cam_native_lens_ready && i < sizeof(setup) / sizeof(setup[0]); i++) {\n"
                "\t\tcam_native_lens_ready = wide_bus_write(OVX8000_LENS_SLAVE, setup[i][0], setup[i][1], 0, 2u);\n"
                "\t}",
                "\t/* bixi GT9764BER (wide, 0x07=0x03) & GT9764V (ultra, 0x07=0x77, 0x08=0x00) verified from denial gt9764.c */\n"
                "\tstatic const struct { uint8_t reg, val; uint16_t delay_us; } wide_setup[] = {\n"
                "\t\t{ 0x02u, 0x00u, 1000u },\n"
                "\t\t{ 0x02u, 0x02u,  100u },\n"
                "\t\t{ 0x06u, 0x40u,  100u },\n"
                "\t\t{ 0x07u, 0x03u,  100u },\n"
                "\t};\n"
                "\tstatic const struct { uint8_t reg, val; uint16_t delay_us; } ultra_setup[] = {\n"
                "\t\t{ 0x02u, 0x00u, 1000u },\n"
                "\t\t{ 0x02u, 0x02u,  100u },\n"
                "\t\t{ 0x06u, 0x40u,  100u },\n"
                "\t\t{ 0x07u, 0x77u,  100u },\n"
                "\t\t{ 0x08u, 0x00u,  100u },\n"
                "\t};\n"
                "\tbool ultra_lens = cam_native_is_s5kjn5_m5(cam_profile);\n"
                "\tif (!cam_native_is_ovx8000_m24(cam_profile) && !ultra_lens) {\n"
                "\t\treturn;\n"
                "\t}\n"
                "\tuint32_t found_control = cam_native_lens_read(0x02u, 1u);\n"
                "\tuint32_t found_position = cam_native_lens_read(0x03u, 2u);\n"
                "\tcam_native_lens_ready = true;\n"
                "\tsize_t nsetup = ultra_lens ? (sizeof(ultra_setup) / sizeof(ultra_setup[0])) : (sizeof(wide_setup) / sizeof(wide_setup[0]));\n"
                "\tfor (size_t i = 0; cam_native_lens_ready && i < nsetup; i++) {\n"
                "\t\tuint8_t r = ultra_lens ? ultra_setup[i].reg : wide_setup[i].reg;\n"
                "\t\tuint8_t v = ultra_lens ? ultra_setup[i].val : wide_setup[i].val;\n"
                "\t\tuint16_t d = ultra_lens ? ultra_setup[i].delay_us : wide_setup[i].delay_us;\n"
                "\t\tcam_native_lens_ready = ultra_lens ?\n"
                "\t\t    od_i2c_write_bytes(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, OVX8000_LENS_SLAVE, r, v, 0, 2u) :\n"
                "\t\t    wide_bus_write(OVX8000_LENS_SLAVE, r, v, 0, 2u);\n"
                "\t\tif (cam_native_lens_ready && d != 0) {\n"
                "\t\t\tdelay_for_interval(d, NSEC_PER_USEC);\n"
                "\t\t}\n"
                "\t}",
            ),
            (
                "\tif (cam_native_lens_ready && wide_bus_write(OVX8000_LENS_SLAVE, 0x02u, 0x01u, 0, 2u)) {",
                "\tbool ultra_lens = (cam_profile != NULL && cam_profile->sensor == 3u);\n"
                "\tif (cam_native_lens_ready && (ultra_lens ?\n"
                "\t    od_i2c_write_bytes(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, OVX8000_LENS_SLAVE, 0x02u, 0x01u, 0, 2u) :\n"
                "\t    wide_bus_write(OVX8000_LENS_SLAVE, 0x02u, 0x01u, 0, 2u))) {",
            ),
            (
                "\tfor (uint32_t i = 0; i < count; i++) {\n"
                "\t\tbool ok = cam_profile->sensor == 1u ?\n"
                "\t\t    wide_bus_write(wide_slave_addr, (uint8_t)(entries[i].address >> 8),\n"
                "\t\t    (uint8_t)entries[i].address, (uint8_t)entries[i].value, 3u) :\n"
                "\t\t    od_i2c_write_bytes(GPIO_SE9_I2C_SDA, GPIO_SE9_I2C_SCL, front_slave_addr,\n"
                "\t\t    (uint8_t)(entries[i].address >> 8), (uint8_t)entries[i].address,\n"
                "\t\t    (uint8_t)entries[i].value, 3u);",
                "\tfor (uint32_t i = 0; i < count; i++) {\n"
                "\t\tbool ok;\n"
                "\t\tif (cam_profile->sensor == 1u) {\n"
                "\t\t\tok = wide_bus_write(wide_slave_addr, (uint8_t)(entries[i].address >> 8),\n"
                "\t\t\t    (uint8_t)entries[i].address, (uint8_t)entries[i].value, 3u);\n"
                "\t\t} else if (cam_profile->sensor == 3u) {\n"
                "\t\t\tok = entries[i].data_bytes == 2u ?\n"
                "\t\t\t    od_i2c_write_reg16_val16(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, ultra_slave_addr,\n"
                "\t\t\t        entries[i].address, entries[i].value) :\n"
                "\t\t\t    od_i2c_write_bytes(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL, ultra_slave_addr,\n"
                "\t\t\t        (uint8_t)(entries[i].address >> 8), (uint8_t)entries[i].address,\n"
                "\t\t\t        (uint8_t)entries[i].value, 3u);\n"
                "\t\t} else {\n"
                "\t\t\tok = od_i2c_write_bytes(GPIO_SE9_I2C_SDA, GPIO_SE9_I2C_SCL, front_slave_addr,\n"
                "\t\t\t    (uint8_t)(entries[i].address >> 8), (uint8_t)entries[i].address,\n"
                "\t\t\t    (uint8_t)entries[i].value, 3u);\n"
                "\t\t}",
            ),
        ],
        "bixi-stage5.10-camera-clock",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera_phy.inc"),
        [
            (
                "static vm_offset_t cam_phy3_base, cam_phy4_base;",
                "static vm_offset_t cam_phy2_base, cam_phy3_base, cam_phy4_base;",
            ),
            (
                "static void\n"
                "cam_native_phy_registers(vm_offset_t base, const struct cam_phy_register *table, size_t count)\n"
                "{\n"
                "\tfor (size_t i = 0; i < count; i++) {\n"
                "\t\tconst struct cam_phy_register *entry = &table[i];\n"
                "\t\tuint32_t value = entry->parameter == 4u ? cam_profile->settle_count & 0xffu :\n"
                "\t\t    (entry->parameter == 8u ? cam_profile->settle_count >> 8 :\n"
                "\t\t    (entry->parameter == 64u ? 0 : entry->value));\n"
                "\t\treg_wr(base, entry->offset, value);\n"
                "\t\tdelay_for_interval(entry->delay_us, NSEC_PER_USEC);\n"
                "\t}\n"
                "}",
                "static void\n"
                "cam_native_phy_registers(vm_offset_t base, const struct cam_phy_register *table, size_t count)\n"
                "{\n"
                "\t/* S5KJN5 ultra-wide (sensor=3) runs 4-lane D-PHY at 2496 Mbps/lane:\n"
                "\t * match verified SM8750 2.5Gbps lane_regs_x1e80100 (keep 0x0094..0x0c94=0x07 by skipping\n"
                "\t * parameter==64 SKEW_CAL clobber, and use 0x8e on data lane CTRL0 0x0000/0x0400/0x0800/0x0c00).\n"
                "\t */\n"
                "\tbool ultra_2p5g = (cam_profile != NULL && cam_profile->sensor == 3u);\n"
                "\tfor (size_t i = 0; i < count; i++) {\n"
                "\t\tconst struct cam_phy_register *entry = &table[i];\n"
                "\t\tif (ultra_2p5g && entry->parameter == 64u) {\n"
                "\t\t\tcontinue;\n"
                "\t\t}\n"
                "\t\tuint32_t value = entry->parameter == 4u ? cam_profile->settle_count & 0xffu :\n"
                "\t\t    (entry->parameter == 8u ? cam_profile->settle_count >> 8 :\n"
                "\t\t    (entry->parameter == 64u ? 0 : entry->value));\n"
                "\t\tif (ultra_2p5g && entry->value == 0x8cu &&\n"
                "\t\t    (entry->offset == 0x0000u || entry->offset == 0x0400u ||\n"
                "\t\t     entry->offset == 0x0800u || entry->offset == 0x0c00u)) {\n"
                "\t\t\tvalue = 0x8eu;\n"
                "\t\t}\n"
                "\t\treg_wr(base, entry->offset, value);\n"
                "\t\tdelay_for_interval(entry->delay_us, NSEC_PER_USEC);\n"
                "\t}\n"
                "}",
            ),
            (
                "\tvm_offset_t *mapping = cphy ? &cam_phy3_base : &cam_phy4_base;\n"
                "\tif (*mapping == 0) {\n"
                "\t\t*mapping = ml_io_map(cphy ? CSIPHY3_PHYS : CSIPHY4_PHYS,\n"
                "\t\t    cphy ? CSIPHY3_SIZE : CSIPHY4_SIZE);\n"
                "\t}",
                "\t/* bixi-stage5.10-camera-phy: Wide=CSIPHY1 (C-PHY, ldof1+ldog3), Ultra=CSIPHY2 (2.5G D-PHY, ldoi3+ldog3), Front=CSIPHY4 (D-PHY, ldoi3+ldog3) */\n"
                "\tbool ultra = cam_profile->sensor == 3u;\n"
                "\tvm_offset_t *mapping = cphy ? &cam_phy3_base : (ultra ? &cam_phy2_base : &cam_phy4_base);\n"
                "\tif (*mapping == 0) {\n"
                "\t\t*mapping = ml_io_map(cphy ? CSIPHY1_PHYS : (ultra ? CSIPHY2_PHYS : CSIPHY4_PHYS),\n"
                "\t\t    cphy ? CSIPHY1_SIZE : (ultra ? CSIPHY2_SIZE : CSIPHY4_SIZE));\n"
                "\t}",
            ),
            (
                "\tbool cphy = cam_profile != NULL && cam_profile->sensor == 1u;\n"
                "\tvm_offset_t base = cphy ? cam_phy3_base : cam_phy4_base;",
                "\tbool cphy = cam_profile != NULL && cam_profile->sensor == 1u;\n"
                "\tbool ultra = cam_profile != NULL && cam_profile->sensor == 3u;\n"
                "\tvm_offset_t base = cphy ? cam_phy3_base : (ultra ? cam_phy2_base : cam_phy4_base);",
            ),
        ],
        "bixi-stage5.10-camera-phy",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera_native.inc"),
        [
            (
                "static bool\n"
                "cam_native_back_mode24(void)\n"
                "{\n"
                "\treturn cam_hw_mmio != 0 && wide_chip_id == WIDE_SENSOR_ID_EXPECTED &&\n"
                "\t       cached_csid_ver == 0x30000004u && cached_ife_ver == 0x20050000u;\n"
                "}",
                "static bool\n"
                "cam_native_back_mode24(void)\n"
                "{\n"
                "\treturn cam_hw_mmio != 0 && wide_chip_id == WIDE_SENSOR_ID_EXPECTED &&\n"
                "\t       cached_csid_ver == 0x30000004u && cached_ife_ver == 0x20050000u;\n"
                "}\n"
                "\n"
                "static bool\n"
                "cam_native_ultra_mode5(void)\n"
                "{\n"
                "\treturn cam_hw_mmio != 0 && ultra_chip_id == ULTRA_SENSOR_ID_EXPECTED &&\n"
                "\t       cached_csid_ver == 0x30000004u && cached_ife_ver == 0x20050000u;\n"
                "}",
            ),
            (
                "\tbool back = cam_profile->sensor == 1u;\n"
                "\tif (back ? !cam_native_back_mode24() : !cam_native_front_mode4()) {\n"
                "\t\treturn ENXIO;\n"
                "\t}",
                "\tuint32_t s = cam_profile->sensor;\n"
                "\tbool back = (s == 1u);\n"
                "\tbool ultra = (s == 3u);\n"
                "\tif (back ? !cam_native_back_mode24() : (ultra ? !cam_native_ultra_mode5() : !cam_native_front_mode4())) {\n"
                "\t\treturn ENXIO;\n"
                "\t}",
            ),
            (
                "\tbool identified = back ?\n"
                "\t    (wide_bus_mode == 1u ? cci0_m1_read16(wide_slave_addr, WIDE_SENSOR_ID_REG, &id) :\n"
                "\t    (wide_bus_mode == 2u && od_i2c_read16_reg16(GPIO_CCI0_M1_SDA, GPIO_CCI0_M1_SCL,\n"
                "\t    wide_slave_addr, WIDE_SENSOR_ID_REG, &id))) :\n"
                "\t    od_i2c_read16_reg16(GPIO_SE9_I2C_SDA, GPIO_SE9_I2C_SCL,\n"
                "\t    front_slave_addr, FRONT_SENSOR_ID_REG, &id);\n"
                "\tif (!identified || id != (back ? WIDE_SENSOR_ID_EXPECTED : FRONT_SENSOR_ID_EXPECTED)) {\n"
                "\t\treturn ENXIO;\n"
                "\t}",
                "\tbool identified = back ?\n"
                "\t    (wide_bus_mode == 1u ? cci0_m1_read16(wide_slave_addr, WIDE_SENSOR_ID_REG, &id) :\n"
                "\t    (wide_bus_mode == 2u && od_i2c_read16_reg16(GPIO_CCI0_M1_SDA, GPIO_CCI0_M1_SCL,\n"
                "\t    wide_slave_addr, WIDE_SENSOR_ID_REG, &id))) :\n"
                "\t    (ultra ? od_i2c_read16_reg16(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL,\n"
                "\t    ultra_slave_addr, ULTRA_SENSOR_ID_REG, &id) :\n"
                "\t    od_i2c_read16_reg16(GPIO_SE9_I2C_SDA, GPIO_SE9_I2C_SCL,\n"
                "\t    front_slave_addr, FRONT_SENSOR_ID_REG, &id));\n"
                "\tuint16_t want_id = back ? WIDE_SENSOR_ID_EXPECTED : (ultra ? ULTRA_SENSOR_ID_EXPECTED : FRONT_SENSOR_ID_EXPECTED);\n"
                "\tif (!identified || id != want_id) {\n"
                "\t\treturn ENXIO;\n"
                "\t}",
            ),
            (
                "\tuint32_t receive = (cam_profile->lane_count - 1u) | (cam_profile->lane_assign << 4) |\n"
                "\t    ((back ? 4u : 5u) << 20) | (back ? 1u << 24 : 0);",
                "\t/* bixi-stage5.1-camera-native: CSID980 PHY_NUM_SEL = phy_idx + 1 -> CSIPHY1=2u (wide), CSIPHY2=3u (ultra), CSIPHY4=5u (front) */\n"
                "\tuint32_t phy_sel = back ? 2u : (cam_profile->sensor == 3u ? 3u : 5u);\n"
                "\tuint32_t receive = (cam_profile->lane_count - 1u) | (cam_profile->lane_assign << 4) |\n"
                "\t    (phy_sel << 20) | (back ? 1u << 24 : 0);",
            ),
        ],
        "bixi-stage5.1-camera-native",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera_exposure.inc"),
        [
            (
                "#define OV20B_M4_FLL_MIN        3333u\n"
                "#define OV20B_M4_FLL_MAX        6666u\n"
                "#define OV20B_M4_MARGIN         4u\n"
                "#define OV20B_M4_LINE_NS        10000u\n"
                "#define OV20B_M4_GAIN_UNITY     256u\n"
                "#define OV20B_M4_GAIN_DEFAULT   1024u\n"
                "#define OV20B_M4_GAIN_MAX       4088u\n"
                "#define OV20B_M4_BLACK_10BIT    64u",
                "/* bixi-stage5.8-camera-exp: front OV32B40 mode 1 (3264x2448@30, 4:3 full-FOV) + ultra S5KJN5 mode 5 (4096x3072@30) */\n"
                "#define OV20B_M4_FLL_MIN        5324u\n"
                "#define OV20B_M4_FLL_MAX        10648u\n"
                "#define OV20B_M4_MARGIN         32u\n"
                "#define OV20B_M4_LINE_NS        6261u\n"
                "#define OV20B_M4_GAIN_UNITY     256u\n"
                "#define OV20B_M4_GAIN_DEFAULT   512u\n"
                "#define OV20B_M4_GAIN_MAX       3072u\n"
                "#define OV20B_M4_BLACK_10BIT    64u\n"
                "#define S5KJN5_M5_FLL_MIN       5588u\n"
                "#define S5KJN5_M5_FLL_MAX       11176u\n"
                "#define S5KJN5_M5_MARGIN        16u\n"
                "#define S5KJN5_M5_LINE_NS       5965u\n"
                "#define S5KJN5_M5_GAIN_UNITY    32u\n"
                "#define S5KJN5_M5_GAIN_DEFAULT  64u\n"
                "#define S5KJN5_M5_GAIN_MAX      512u    /* 16x analog gain cap for clean software-ISP noise floor */\n"
                "#define S5KJN5_M5_BLACK_10BIT   64u",
            ),
            (
                "static bool\n"
                "cam_native_is_ov20b_m4(const struct annibale_camera_profile *p)\n"
                "{\n"
                "\treturn p != NULL && p->sensor == 2u && p->mode == 4u &&\n"
                "\t       p->width == 2592u && p->height == 1458u;\n"
                "}\n"
                "\n"
                "static bool\n"
                "cam_native_is_ovx8000_m24(const struct annibale_camera_profile *p)\n"
                "{\n"
                "\treturn p != NULL && p->sensor == 1u && p->mode == 24u &&\n"
                "\t       p->width == 2560u && p->height == 1920u;\n"
                "}",
                "static bool\n"
                "cam_native_is_ov20b_m4(const struct annibale_camera_profile *p)\n"
                "{\n"
                "\treturn p != NULL && p->sensor == 2u && p->width == 3264u &&\n"
                "\t       ((p->mode == 1u && p->height == 2448u) || (p->mode == 3u && p->height == 1836u));\n"
                "}\n"
                "\n"
                "static bool\n"
                "cam_native_is_ovx8000_m24(const struct annibale_camera_profile *p)\n"
                "{\n"
                "\treturn p != NULL && p->sensor == 1u && p->mode == 19u &&\n"
                "\t       p->width == 2560u && p->height == 1920u;\n"
                "}\n"
                "\n"
                "static bool\n"
                "cam_native_is_s5kjn5_m5(const struct annibale_camera_profile *p)\n"
                "{\n"
                "\treturn p != NULL && p->sensor == 3u && p->mode == 5u &&\n"
                "\t       p->width == 4096u && p->height == 3072u;\n"
                "}",
            ),
            (
                "\t} else if (cam_native_is_ovx8000_m24(p)) {\n"
                "\t\tcam_native_frame_lines = OVX8000_M24_FLL_MIN;\n"
                "\t\tcam_native_exposure_lines = OVX8000_M24_FLL_MIN - OVX8000_M24_MARGIN;\n"
                "\t\tcam_native_gain = OVX8000_M24_GAIN_UNITY;\n"
                "\t\tcam_native_focus = OVX8000_FOCUS_DEFAULT;\n"
                "\t} else {",
                "\t} else if (cam_native_is_ovx8000_m24(p)) {\n"
                "\t\tcam_native_frame_lines = OVX8000_M24_FLL_MIN;\n"
                "\t\tcam_native_exposure_lines = OVX8000_M24_FLL_MIN - OVX8000_M24_MARGIN;\n"
                "\t\tcam_native_gain = OVX8000_M24_GAIN_UNITY;\n"
                "\t\tcam_native_focus = OVX8000_FOCUS_DEFAULT;\n"
                "\t} else if (cam_native_is_s5kjn5_m5(p)) {\n"
                "\t\tcam_native_frame_lines = S5KJN5_M5_FLL_MIN;\n"
                "\t\tcam_native_exposure_lines = S5KJN5_M5_FLL_MIN - S5KJN5_M5_MARGIN;\n"
                "\t\tcam_native_gain = S5KJN5_M5_GAIN_DEFAULT;\n"
                "\t\tcam_native_focus = OVX8000_FOCUS_DEFAULT;\n"
                "\t} else {",
            ),
            (
                "\tif (cam_native_is_ovx8000_m24(p)) {\n"
                "\t\tuint32_t fll = frame_lines >= OVX8000_M24_FLL_MIN ?\n"
                "\t\t    MIN(frame_lines, OVX8000_M24_FLL_MAX) : OVX8000_M24_FLL_MIN;\n"
                "\t\tuint32_t max_lines = fll - OVX8000_M24_MARGIN;\n"
                "\t\tcam_native_frame_lines = fll;\n"
                "\t\tcam_native_exposure_lines = MIN(MAX(lines, 8u), max_lines);\n"
                "\t\tcam_native_gain = MIN(MAX(gain, OVX8000_M24_GAIN_UNITY), OVX8000_M24_GAIN_MAX);\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\treturn false;",
                "\tif (cam_native_is_ovx8000_m24(p)) {\n"
                "\t\tuint32_t fll = frame_lines >= OVX8000_M24_FLL_MIN ?\n"
                "\t\t    MIN(frame_lines, OVX8000_M24_FLL_MAX) : OVX8000_M24_FLL_MIN;\n"
                "\t\tuint32_t max_lines = fll - OVX8000_M24_MARGIN;\n"
                "\t\tcam_native_frame_lines = fll;\n"
                "\t\tcam_native_exposure_lines = MIN(MAX(lines, 8u), max_lines);\n"
                "\t\tcam_native_gain = MIN(MAX(gain, OVX8000_M24_GAIN_UNITY), OVX8000_M24_GAIN_MAX);\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\tif (cam_native_is_s5kjn5_m5(p)) {\n"
                "\t\tuint32_t fll = frame_lines >= S5KJN5_M5_FLL_MIN ?\n"
                "\t\t    MIN(frame_lines, S5KJN5_M5_FLL_MAX) : S5KJN5_M5_FLL_MIN;\n"
                "\t\tuint32_t max_lines = fll - S5KJN5_M5_MARGIN;\n"
                "\t\tcam_native_frame_lines = fll;\n"
                "\t\tcam_native_exposure_lines = MIN(MAX(lines, 4u), max_lines);\n"
                "\t\tcam_native_gain = MIN(MAX(gain, S5KJN5_M5_GAIN_UNITY), S5KJN5_M5_GAIN_MAX);\n"
                "\t\treturn true;\n"
                "\t}\n"
                "\treturn false;",
            ),
            (
                "\tif (!cam_native_is_ovx8000_m24(p)) {",
                "\tif (!cam_native_is_ovx8000_m24(p) && !cam_native_is_s5kjn5_m5(p)) {",
            ),
            (
                "\t\tf->margin = OVX8000_M24_MARGIN;\n"
                "\t\tf->focus = cam_native_shown[1][3];\n"
                "\t}",
                "\t\tf->margin = OVX8000_M24_MARGIN;\n"
                "\t\tf->focus = cam_native_shown[1][3];\n"
                "\t} else if (cam_native_is_s5kjn5_m5(p)) {\n"
                "\t\tf->black = S5KJN5_M5_BLACK_10BIT;\n"
                "\t\tf->exposure_lines = lines;\n"
                "\t\tf->line_ns = S5KJN5_M5_LINE_NS;\n"
                "\t\tf->gain = gain;\n"
                "\t\tf->gain_unity = S5KJN5_M5_GAIN_UNITY;\n"
                "\t\tf->gain_max = S5KJN5_M5_GAIN_MAX;\n"
                "\t\tf->frame_lines = frame_lines;\n"
                "\t\tf->frame_lines_min = S5KJN5_M5_FLL_MIN;\n"
                "\t\tf->frame_lines_max = S5KJN5_M5_FLL_MAX;\n"
                "\t\tf->margin = S5KJN5_M5_MARGIN;\n"
                "\t\tf->focus = cam_native_shown[1][3];\n"
                "\t}",
            ),
        ],
        "bixi-stage5.8-camera-exp",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera_pdaf.inc"),
        [
            (
                "\treturn boot_cam_pdaf != 0 && cam_profile != NULL &&\n"
                "\t       cam_profile->sensor == 1u && cam_profile->mode == 24u;",
                "\t/* bixi-stage5-camera-pdaf: OVX8000 2560x1920+PDAF is mode 19 on bixi */\n"
                "\treturn boot_cam_pdaf != 0 && cam_profile != NULL &&\n"
                "\t       cam_profile->sensor == 1u && cam_profile->mode == 19u;",
            ),
            (
                "\t\t    cam_eeprom_u16_be(0x126du), cam_eeprom_u16_be(0x1713u));",
                "\t\t    cam_eeprom_u16_be(0x126du), cam_eeprom_u16_be(cam_eeprom_cache[0x0001u] == 0x10u ? 0x1713u : 0x1714u));",
            ),
        ],
        "bixi-stage5-camera-pdaf",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera_profile.inc"),
        [
            (
                "static int\n"
                "cam_profile_validate(const void *data, size_t bytes)\n"
                "{\n"
                "\tstatic const uint8_t expected[SHA256_DIGEST_LENGTH] = {\n"
                "\t\t0xc8, 0xe1, 0x07, 0xdf, 0xc7, 0x59, 0x91, 0x28,\n"
                "\t\t0xb2, 0xb1, 0xe1, 0xef, 0x96, 0x61, 0xcf, 0x62,\n"
                "\t\t0x93, 0xf6, 0xf7, 0xc7, 0xb5, 0xd3, 0x09, 0x84,\n"
                "\t\t0x08, 0x7e, 0x98, 0x6f, 0xd0, 0xae, 0x1f, 0x08,\n"
                "\t};\n"
                "\tstatic const uint8_t expected_back[SHA256_DIGEST_LENGTH] = {\n"
                "\t\t0x83, 0x27, 0x35, 0x46, 0x2b, 0xe3, 0xfe, 0x12,\n"
                "\t\t0x26, 0xa2, 0x36, 0x01, 0xb4, 0x1c, 0xe7, 0xdd,\n"
                "\t\t0x53, 0x25, 0x27, 0x49, 0x62, 0xff, 0x9b, 0x17,\n"
                "\t\t0xe6, 0x90, 0xc3, 0x9f, 0xa3, 0xd4, 0xaf, 0x9e,\n"
                "\t};\n"
                "\tconst struct annibale_camera_profile *profile = data;\n"
                "\tuint8_t digest[SHA256_DIGEST_LENGTH];\n"
                "\tSHA256_CTX context;\n"
                "\n"
                "\tif (data == NULL || (bytes != CAM_NATIVE_PROFILE_BYTES && bytes != CAM_BACK_PROFILE_BYTES) ||\n"
                "\t    profile->bytes != bytes ||\n"
                "\t    memcmp(profile->magic, ANNIBALE_CAMERA_PROFILE_MAGIC, sizeof(profile->magic)) != 0) {\n"
                "\t\treturn EINVAL;\n"
                "\t}\n"
                "\t/* Includes mode geometry, all operations/delays, power sequences and the source-module hash. */\n"
                "\tSHA256_Init(&context);\n"
                "\tSHA256_Update(&context, data, bytes);\n"
                "\tSHA256_Final(digest, &context);\n"
                "\tconst uint8_t *selected = profile->sensor == 1u ? expected_back : expected;\n"
                "\treturn memcmp(digest, selected, sizeof(digest)) == 0 ? 0 : EINVAL;\n"
                "}",
                "/* bixi-stage5.8-camera-profile: strict structural, geometry (incl. front mode 1 3264x2448), power-rail, and 8/16-bit register validation for 3 sensors */\n"
                "static int\n"
                "cam_profile_validate(const void *data, size_t bytes)\n"
                "{\n"
                "\tconst struct annibale_camera_profile *profile = data;\n"
                "\tif (data == NULL || bytes < sizeof(*profile) || bytes > ANNIBALE_CAMERA_MAX_PROFILE_BYTES ||\n"
                "\t    profile->bytes != bytes ||\n"
                "\t    memcmp(profile->magic, ANNIBALE_CAMERA_PROFILE_MAGIC, sizeof(profile->magic)) != 0) {\n"
                "\t\treturn EINVAL;\n"
                "\t}\n"
                "\tif (profile->up_count > 16u || profile->down_count > 16u ||\n"
                "\t    profile->init_count > 6144u || profile->mode_count > 1024u ||\n"
                "\t    profile->on_count > 64u || profile->off_count > 64u ||\n"
                "\t    profile->on_count == 0u || profile->off_count == 0u) {\n"
                "\t\treturn EINVAL;\n"
                "\t}\n"
                "\tsize_t power_n = (size_t)profile->up_count + (size_t)profile->down_count;\n"
                "\tsize_t reg_n = (size_t)profile->init_count + (size_t)profile->mode_count +\n"
                "\t    (size_t)profile->on_count + (size_t)profile->off_count;\n"
                "\tsize_t expected_bytes = sizeof(*profile) +\n"
                "\t    power_n * sizeof(struct annibale_camera_power) +\n"
                "\t    reg_n * sizeof(struct annibale_camera_register);\n"
                "\tif (expected_bytes != bytes) {\n"
                "\t\treturn EINVAL;\n"
                "\t}\n"
                "\tbool ok_geom = false;\n"
                "\tif (profile->sensor == 1u) {\n"
                "\t\tok_geom = (profile->mode == 19u && profile->width == 2560u && profile->height == 1920u &&\n"
                "\t\t    profile->stride == 3200u && profile->bayer == 0u && profile->lane_count == 3u &&\n"
                "\t\t    profile->lane_assign == 0x210u && profile->virtual_channel == 0u &&\n"
                "\t\t    profile->data_type == 0x2bu);\n"
                "\t} else if (profile->sensor == 2u) {\n"
                "\t\tok_geom = (profile->width == 3264u &&\n"
                "\t\t    ((profile->mode == 1u && profile->height == 2448u) || (profile->mode == 3u && profile->height == 1836u)) &&\n"
                "\t\t    profile->stride == 4080u && profile->bayer == 3u && profile->lane_count == 4u &&\n"
                "\t\t    profile->lane_assign == 0x3210u && profile->virtual_channel <= 3u &&\n"
                "\t\t    profile->data_type == 0x2bu);\n"
                "\t} else if (profile->sensor == 3u) {\n"
                "\t\tok_geom = (profile->mode == 5u && profile->width == 4096u && profile->height == 3072u &&\n"
                "\t\t    profile->stride == 5120u && profile->bayer == 2u && profile->lane_count == 4u &&\n"
                "\t\t    profile->lane_assign == 0x3210u && profile->virtual_channel == 0u &&\n"
                "\t\t    profile->data_type == 0x2bu);\n"
                "\t}\n"
                "\tif (!ok_geom || (uint64_t)profile->stride * (uint64_t)profile->height > CAMERA_SLOT_SIZE) {\n"
                "\t\treturn EINVAL;\n"
                "\t}\n"
                "\tconst struct annibale_camera_power *pw = (const void *)(profile + 1);\n"
                "\tfor (size_t i = 0; i < power_n; i++) {\n"
                "\t\tif (pw[i].delay_ms > 500u) {\n"
                "\t\t\treturn EINVAL;\n"
                "\t\t}\n"
                "\t\tswitch (pw[i].type) {\n"
                "\t\tcase 0u:\n"
                "\t\t\tif (pw[i].value != 0u && pw[i].value != 19200000u) {\n"
                "\t\t\t\treturn EINVAL;\n"
                "\t\t\t}\n"
                "\t\t\tbreak;\n"
                "\t\tcase 1u: case 2u: case 3u: case 8u: case 14u:\n"
                "\t\t\tbreak;\n"
                "\t\tcase 4u:\n"
                "\t\t\tif (profile->sensor != 1u && profile->sensor != 3u) {\n"
                "\t\t\t\treturn EINVAL;\n"
                "\t\t\t}\n"
                "\t\t\tbreak;\n"
                "\t\tdefault:\n"
                "\t\t\treturn EINVAL;\n"
                "\t\t}\n"
                "\t}\n"
                "\tconst struct annibale_camera_register *regs = (const void *)(pw + power_n);\n"
                "\tbool allow_16bit = (profile->sensor == 3u);\n"
                "\tfor (size_t i = 0; i < reg_n; i++) {\n"
                "\t\tbool dt_ok = (regs[i].data_bytes == 1u) || (allow_16bit && regs[i].data_bytes == 2u);\n"
                "\t\tif (regs[i].address_bytes != 2u || !dt_ok ||\n"
                "\t\t    regs[i].operation != 0u || regs[i].delay_us > 20000u) {\n"
                "\t\t\treturn EINVAL;\n"
                "\t\t}\n"
                "\t}\n"
                "\treturn 0;\n"
                "}",
            ),
        ],
        "bixi-stage5.8-camera-profile",
    )

    patch_file(
        os.path.join(k90, "xnu/files/bsd/dev/annibale/annibale_camera.c"),
        [
            (
                "\t\ttlmm_config_pin(GPIO_WIDE_RESET, 0, 0, 2, true, false);\n"
                "\t\ttlmm_config_pin(GPIO_FRONT_RESET, 0, 0, 2, true, false);\n"
                "\t\ttlmm_config_pin(GPIO_WIDE_MCLK1, 1, 0, 2, false, false);\n"
                "\t\ttlmm_config_pin(GPIO_FRONT_MCLK4, 1, 0, 2, false, false);\n"
                "\t}\n"
                "\tif (mclkcc_base != 0 && gcc_mclk_ahb_ok) {\n"
                "\t\trcgr_enable_xo(mclkcc_base, MCLKCC_SLEEP_CMD_RCGR, MCLKCC_SLEEP_CFG_RCGR);\n"
                "\t\t(void)cbcr_enable(mclkcc_base, MCLKCC_SLEEP_CBCR, true);\n"
                "\t\trcgr_enable_xo(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR, MCLKCC_MCLK1_CFG_RCGR);\n"
                "\t\t(void)cbcr_enable(mclkcc_base, MCLKCC_MCLK1_CBCR, true);\n"
                "\t\trcgr_enable_xo(mclkcc_base, MCLKCC_MCLK4_CMD_RCGR, MCLKCC_MCLK4_CFG_RCGR);\n"
                "\t\t(void)cbcr_enable(mclkcc_base, MCLKCC_MCLK4_CBCR, true);\n"
                "\t}\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\tdelay_for_interval(2, NSEC_PER_MSEC);\n"
                "\t\ttlmm_set_out(GPIO_WIDE_RESET, true);\n"
                "\t\ttlmm_set_out(GPIO_FRONT_RESET, true);\n"
                "\t\tdelay_for_interval(5, NSEC_PER_MSEC);\n"
                "\t}",
                "\t\ttlmm_config_pin(GPIO_WIDE_RESET, 0, 0, 2, true, false);\n"
                "\t\ttlmm_config_pin(GPIO_ULTRA_RESET, 0, 0, 2, true, false);\n"
                "\t\ttlmm_config_pin(GPIO_FRONT_RESET, 0, 0, 2, true, false);\n"
                "\t\ttlmm_config_pin(GPIO_WIDE_MCLK1, 1, 0, 2, false, false);\n"
                "\t\ttlmm_config_pin(GPIO_ULTRA_MCLK2, 1, 0, 2, false, false);\n"
                "\t\ttlmm_config_pin(GPIO_FRONT_MCLK4, 1, 0, 2, false, false);\n"
                "\t}\n"
                "\tif (mclkcc_base != 0 && gcc_mclk_ahb_ok) {\n"
                "\t\trcgr_enable_xo(mclkcc_base, MCLKCC_SLEEP_CMD_RCGR, MCLKCC_SLEEP_CFG_RCGR);\n"
                "\t\t(void)cbcr_enable(mclkcc_base, MCLKCC_SLEEP_CBCR, true);\n"
                "\t\trcgr_enable_xo(mclkcc_base, MCLKCC_MCLK1_CMD_RCGR, MCLKCC_MCLK1_CFG_RCGR);\n"
                "\t\t(void)cbcr_enable(mclkcc_base, MCLKCC_MCLK1_CBCR, true);\n"
                "\t\trcgr_enable_xo(mclkcc_base, MCLKCC_MCLK2_CMD_RCGR, MCLKCC_MCLK2_CFG_RCGR);\n"
                "\t\t(void)cbcr_enable(mclkcc_base, MCLKCC_MCLK2_CBCR, true);\n"
                "\t\trcgr_enable_xo(mclkcc_base, MCLKCC_MCLK4_CMD_RCGR, MCLKCC_MCLK4_CFG_RCGR);\n"
                "\t\t(void)cbcr_enable(mclkcc_base, MCLKCC_MCLK4_CBCR, true);\n"
                "\t}\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\tdelay_for_interval(2, NSEC_PER_MSEC);\n"
                "\t\ttlmm_set_out(GPIO_WIDE_RESET, true);\n"
                "\t\ttlmm_set_out(GPIO_ULTRA_RESET, true);\n"
                "\t\ttlmm_set_out(GPIO_FRONT_RESET, true);\n"
                "\t\tdelay_for_interval(8, NSEC_PER_MSEC);\n"
                "\t}",
            ),
            (
                '\tsay("CPAS=0x%08x/0x%08x titan_top=%u smmu=%u wide=0x%04x@0x%02x(bus=%u) front=0x%04x@0x%02x ready\\n",\n'
                '\t    cached_cpas_ver, cached_cpas_cap, titan_top_on ? 1u : 0u, cam_smmu_slot,\n'
                '\t    wide_chip_id, wide_slave_addr, wide_bus_mode, front_chip_id, front_slave_addr);',
                '\tsay("CPAS=0x%08x/0x%08x titan_top=%u smmu=%u wide=0x%04x@0x%02x(bus=%u) ultra=0x%04x@0x%02x front=0x%04x@0x%02x ready\\n",\n'
                '\t    cached_cpas_ver, cached_cpas_cap, titan_top_on ? 1u : 0u, cam_smmu_slot,\n'
                '\t    wide_chip_id, wide_slave_addr, wide_bus_mode, ultra_chip_id, ultra_slave_addr, front_chip_id, front_slave_addr);',
            ),
            (
                "\tcsid_lite_hardware_stop();\n\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\ttlmm_set_out(GPIO_WIDE_RESET, false);\n"
                "\t\ttlmm_set_out(GPIO_FRONT_RESET, false);",
                "\tcsid_lite_hardware_stop();\n\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\ttlmm_set_out(GPIO_WIDE_RESET, false);\n"
                "\t\ttlmm_set_out(GPIO_ULTRA_RESET, false);\n"
                "\t\ttlmm_set_out(GPIO_FRONT_RESET, false);",
            ),
            (
                "\tcam_return_lens_park();\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\ttlmm_set_out(GPIO_WIDE_RESET, false);\n"
                "\t\ttlmm_set_out(GPIO_FRONT_RESET, false);",
                "\tcam_return_lens_park();\n"
                "\tif (tlmm_base != 0) {\n"
                "\t\ttlmm_set_out(GPIO_WIDE_RESET, false);\n"
                "\t\ttlmm_set_out(GPIO_ULTRA_RESET, false);\n"
                "\t\ttlmm_set_out(GPIO_FRONT_RESET, false);",
            ),
            (
                "\t\t\tif ((cmd.bytes != CAM_NATIVE_PROFILE_BYTES && cmd.bytes != CAM_BACK_PROFILE_BYTES) ||\n"
                "\t\t\t    cmd.a || cmd.b || cmd.c || cmd.d ||\n"
                "\t\t\t    uio_resid(uio) != (user_ssize_t)cmd.bytes) {\n"
                "\t\t\t\treturn EINVAL;\n"
                "\t\t\t}",
                "\t\t\t/* bixi-stage5.1-camera-c: bounded flexible RWCTAB03 size validated by cam_profile_validate() */\n"
                "\t\t\tif (cmd.bytes < sizeof(struct annibale_camera_profile) ||\n"
                "\t\t\t    cmd.bytes > ANNIBALE_CAMERA_MAX_PROFILE_BYTES ||\n"
                "\t\t\t    cmd.a || cmd.b || cmd.c || cmd.d ||\n"
                "\t\t\t    uio_resid(uio) != (user_ssize_t)cmd.bytes) {\n"
                "\t\t\t\treturn EINVAL;\n"
                "\t\t\t}",
            ),
            (
                "\t\tif (cam_native_back_mode24()) {\n"
                "\t\t\tfl |= ANNIBALE_CAM_INFO_FLAG_BACK_MODE24;\n"
                "\t\t}",
                "\t\tif (cam_native_back_mode24()) {\n"
                "\t\t\tfl |= ANNIBALE_CAM_INFO_FLAG_BACK_MODE24;\n"
                "\t\t}\n"
                "\t\tif (ultra_chip_id != 0) {\n"
                "\t\t\tfl |= ANNIBALE_CAM_INFO_FLAG_ULTRA_DETECTED;\n"
                "\t\t}\n"
                "\t\tif (cam_native_ultra_mode5()) {\n"
                "\t\t\tfl |= ANNIBALE_CAM_INFO_FLAG_ULTRA_MODE5;\n"
                "\t\t}",
            ),
        ],
        "bixi-stage5.1-camera-c",
    )

    if args.build_loader:
        print("=== Building loader-bixi.efi (clang + lld-link) ===")
        env = os.environ.copy()
        env["EXTRA_CFLAGS"] = "-DDIRECT_PHONE_PLAT -DBIXI_DISABLE_SLOT_WRITE"
        env["LOADER_VERSION"] = "bixi-stage5.1"
        env["BUILD_ID"] = EXPECTED_COMMIT
        subprocess.check_call(["bash", "build.sh"], cwd=os.path.join(k90, "xnuloader"), env=env)
        src_efi = os.path.join(k90, "xnuloader/loader-phone.efi")
        os.makedirs(args.out_dir, exist_ok=True)
        dst_efi = os.path.join(args.out_dir, "loader-bixi.efi")
        shutil.copy2(src_efi, dst_efi)
        verify_efi_pe_arm64(dst_efi)


if __name__ == "__main__":
    main()
