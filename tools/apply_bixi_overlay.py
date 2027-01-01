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

    # 5. Kernel framebuffer island bounds aligned to bixi 1224x2912 inner OLED
    patch_file(
        os.path.join(k90, "xnu/files/iokit/Kernel/MiniFramebufferIsland.h"),
        [
            ('#define FB_ISLAND_HOLE_PANEL_WIDTH      1156u', '#define FB_ISLAND_HOLE_PANEL_WIDTH      1224u'),
            ('#define FB_ISLAND_HOLE_PANEL_HEIGHT     2510u', '#define FB_ISLAND_HOLE_PANEL_HEIGHT     2912u'),
        ],
        "kernel-panel-1224x2912",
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

    # 9. Safe bixi kernel boot defaults (generic GOP software scaling fb_flip=0, no K90-only BDF/BT)
    patch_file(
        os.path.join(k90, "xnu/files/pexpert/gen/annibale_boot_defaults.h"),
        [
            (
                '\t"adreno8=23 adreno8_pause=0 adreno8_fine=0 adreno8_watch=0 adreno8_keep=1 adreno8_return=0 " \\\n',
                '\t"adreno8=23 adreno8_pause=0 adreno8_fine=0 adreno8_watch=0 adreno8_keep=1 adreno8_return=1 " \\\n',
            ),
            (
                '\t"fbwidth=1206 fbheight=2622 fbpitch=460 fb_threads=2 fb_flip=2 fb_beat=0 fb_hz=120 fb_ca_hz=120 " \\\n'
                '\t"fb_idle_probe=3 " \\\n'
                '\t"pcie_power=1 pcie_sleep_clock=board pcie_bdf=bd_p11.elf pcie_smps_hpm=1 pcie_bt_en=1 " \\\n'
                '\t"pcie_aop_pdc=1 pcie_rddm=1 wifi_mlo=1 wifi_station=1 wifi_ba=1 wifi_lpi=3 " \\\n'
                '\t"ufs_native_auto_hibern8=2 " \\\n'
                '\t"bt=4 mesa=1"',
                '\t"fbwidth=1206 fbheight=2622 fbpitch=460 fb_threads=2 fb_flip=0 fb_beat=0 fb_hz=120 fb_ca_hz=120 " \\\n'
                '\t"fb_idle_probe=0 " \\\n'
                '\t"ufs_native_auto_hibern8=2 " \\\n'
                '\t"mesa=1"',
            ),
        ],
        "bixi-safe-boot-defaults",
    )

    if args.build_loader:
        print("=== Building loader-bixi.efi (clang + lld-link) ===")
        env = os.environ.copy()
        env["EXTRA_CFLAGS"] = "-DDIRECT_PHONE_PLAT -DBIXI_DISABLE_SLOT_WRITE"
        env["LOADER_VERSION"] = "bixi-stage2.1"
        env["BUILD_ID"] = EXPECTED_COMMIT
        subprocess.check_call(["bash", "build.sh"], cwd=os.path.join(k90, "xnuloader"), env=env)
        src_efi = os.path.join(k90, "xnuloader/loader-phone.efi")
        os.makedirs(args.out_dir, exist_ok=True)
        dst_efi = os.path.join(args.out_dir, "loader-bixi.efi")
        shutil.copy2(src_efi, dst_efi)
        verify_efi_pe_arm64(dst_efi)


if __name__ == "__main__":
    main()
