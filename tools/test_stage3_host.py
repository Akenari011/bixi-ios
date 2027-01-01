#!/usr/bin/env python3
"""Host ASan+UBSan regression tests for Xiaomi MIX Flip 2 (bixi) Stage 3.1 overlay patches:
  1. DPU 12.0 QSEED3LITE upscaling (1206x2622 -> 1224x2912, dual-VIG 612+612)
  2. bixi live-DT 10-band mca_buckchg_jeita charger safety table (5165 mAh dual-cell)
  3. PMIH010X HV-Haptics LRA 5882 us (170 Hz) / 1600 mV constants
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

DPU_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define FB_DPU_SCALE_HOST_TEST 1
#define FLIP_MDP                0x1000u
#define FLIP_SSPP_SRC_SIZE      0x00u
#define FLIP_SSPP_SRC_XY        0x08u
#define FLIP_SSPP_OUT_SIZE      0x0cu
#define FLIP_SSPP_OUT_XY        0x10u
#define FLIP_SSPP_SRC0_ADDR     0x14u
#define FLIP_SSPP_YSTRIDE0      0x24u
#define FLIP_SSPP_SRC_FORMAT    0x30u
#define FLIP_SSPP_OP_MODE       0x38u
#define FLIP_PIPES              2u

static const struct {
    const char *name;
    uint32_t base;
    uint32_t flush;
} flipPipe[FLIP_PIPES] = {
    { "vig0", 0x4000u, 1u << 0 },
    { "vig1", 0x6000u, 1u << 1 },
};

static struct {
    uint32_t pipes;
    uint32_t offset[FLIP_PIPES];
    uint8_t *va[2];
    uint32_t bytes, slot_bytes, rows;
    int shown;
    bool ready, drew;
    int32_t band0, band1;
} flip;

static uint32_t gDpuScale = 0, gFbDirect = 1;
#define MOCK_MMIO_WORDS (0x10000u / 4u)
static uint32_t gMmio[MOCK_MMIO_WORDS];
static uint32_t gWrites = 0;

static uint32_t flip_rd(uint32_t off) {
    assert((off & 3u) == 0 && (off / 4u) < MOCK_MMIO_WORDS);
    return gMmio[off / 4u];
}
static void flip_wr(uint32_t off, uint32_t val) {
    assert((off & 3u) == 0 && (off / 4u) < MOCK_MMIO_WORDS);
    gMmio[off / 4u] = val;
    gWrites++;
}
static void loader_set_scanout_mode(uint64_t pa, uint32_t w, uint32_t h, uint32_t stride, uint32_t fmt) {
    (void)pa; (void)w; (void)h; (void)stride; (void)fmt;
}
static void loader_set_scanout_pa(uint64_t pa) { (void)pa; }

#include "MiniFramebufferDpuScale.inc"

int main(void) {
    memset(gMmio, 0, sizeof(gMmio));
    const uint32_t sz_bixi_half = (2912u << 16) | 612u;
    for (unsigned p = 0; p < 2; p++) {
        uint32_t b = FLIP_MDP + flipPipe[p].base;
        uint32_t q = b + FLIP_QSEED3_OFFSET;
        gMmio[(b + FLIP_SSPP_SRC_SIZE) / 4u] = sz_bixi_half;
        gMmio[(b + FLIP_SSPP_SRC_XY) / 4u] = (p == 0) ? 0u : 612u;
        gMmio[(b + FLIP_SSPP_OUT_SIZE) / 4u] = sz_bixi_half;
        gMmio[(b + FLIP_SSPP_OUT_XY) / 4u] = (p == 0) ? 0u : 612u;
        gMmio[(b + FLIP_SSPP_YSTRIDE0) / 4u] = 1224u * 4u;
        gMmio[(b + FLIP_SSPP_SRC_FORMAT) / 4u] = 0x000237ffu;
        gMmio[(b + FLIP_SSPP_SRC_UNPACK_PATTERN) / 4u] = 0x03020001u;
        gMmio[(b + FLIP_SSPP_OP_MODE) / 4u] = 0x80000000u;
        gMmio[(b + FLIP_SSPP_SW_PIX_EXT_C0_REQ) / 4u] = sz_bixi_half;
        gMmio[(b + FLIP_SSPP_SW_PIX_EXT_C1C2_REQ) / 4u] = sz_bixi_half;
        gMmio[(b + FLIP_SSPP_SW_PIX_EXT_C3_REQ) / 4u] = sz_bixi_half;
        gMmio[(q + FLIP_QSEED3_OP_MODE) / 4u] = 0x00004400u;
    }
    uint32_t boot_snap[MOCK_MMIO_WORDS];
    memcpy(boot_snap, gMmio, sizeof(boot_snap));

    memset(&flip, 0, sizeof(flip));
    flip.pipes = 0x3u;
    flip.bytes = 1224u * 4u * 2912u;
    flip.slot_bytes = FLIP_DPU_SCALE_SLOT_BYTES;
    flip.rows = 2912u;
    flip.ready = true;

    dpu_scale_init();
    assert(dpuScale.capable);
    assert(dpuScale.dst_w[0] == 612 && dpuScale.dst_w[1] == 612 && dpuScale.dst_h == 2912);

    /* 1. bixi 1206x2622 BGRA -> 1224x2912 (612+612) upscale */
    assert(flip_config_scale(1206, 2622, 4864, FLIP_FOURCC_BGRA));
    assert(dpuScale.active);

    uint32_t exp_step_h = (uint32_t)(((uint64_t)1206 << 21) / 1224); /* 2066311 = 0x1f87a7 */
    uint32_t exp_step_v = (uint32_t)(((uint64_t)2622 << 21) / 2912); /* 1888301 = 0x1cd02d */

    /* Left pipe needs 604 px (0..603) so x=611 bilinear tap (602.0145) reads [602, 603] cleanly. */
    uint32_t b0 = FLIP_MDP + flipPipe[0].base;
    uint32_t q0 = b0 + FLIP_QSEED3_OFFSET;
    uint32_t b1 = FLIP_MDP + flipPipe[1].base;
    uint32_t q1 = b1 + FLIP_QSEED3_OFFSET;

    assert(flip_rd(b0 + FLIP_SSPP_SRC_SIZE) == ((2622u << 16) | 604u));
    assert(flip_rd(b0 + FLIP_SSPP_SRC_XY) == 0u);
    assert(flip_rd(b0 + FLIP_SSPP_OUT_SIZE) == sz_bixi_half);
    assert(flip_rd(b0 + FLIP_SSPP_OUT_XY) == 0u);
    assert(flip_rd(b0 + FLIP_SSPP_OP_MODE) == 0x80000000u);
    assert(flip_rd(q0 + FLIP_QSEED3_PHASE_STEP_Y_H) == exp_step_h);
    assert(flip_rd(q0 + FLIP_QSEED3_PHASE_STEP_Y_V) == exp_step_v);
    assert(flip_rd(q0 + FLIP_QSEED3_PHASE_INIT_Y_H) == 0u);
    assert(flip_rd(q0 + FLIP_QSEED3_PRELOAD) == 0x02040204u);
    assert(flip_rd(q0 + FLIP_QSEED3_OP_MODE) == 0xa0034401u);

    assert(flip_rd(b1 + FLIP_SSPP_SRC_SIZE) == ((2622u << 16) | 603u));
    assert(flip_rd(b1 + FLIP_SSPP_SRC_XY) == 603u);
    assert(flip_rd(b1 + FLIP_SSPP_OUT_SIZE) == sz_bixi_half);
    assert(flip_rd(b1 + FLIP_SSPP_OUT_XY) == 612u);
    assert(flip_rd(b1 + FLIP_SSPP_OP_MODE) == 0x80000010u);
    assert(flip_rd(q1 + FLIP_QSEED3_PHASE_INIT_Y_H) == 0u);
    assert(flip_rd(q1 + FLIP_QSEED3_OP_MODE) == 0xa0034401u);

    /* Seam continuity check across x=611 -> x=612 must be < 1/1024 px */
    int64_t left_last = 611LL * (int64_t)exp_step_h;
    int64_t right_first = 603LL << 21;
    int64_t seam_err = right_first - left_last - (int64_t)exp_step_h;
    assert(seam_err >= -2048 && seam_err <= 2048);

    /* 2. Switch to l10r 10-bit BGR10A2 */
    assert(flip_config_scale(1206, 2622, 4864, FLIP_FOURCC_L10R));
    assert(flip_rd(b0 + FLIP_SSPP_SRC_FORMAT) == 0x000277ffu);
    assert(flip_rd(q0 + FLIP_QSEED3_OP_MODE) == 0xa0030401u);

    /* 3. Out-of-range upscale (>4x) and zero dimension must still be rejected */
    struct dpu_scale_plan_t bad;
    assert(!dpu_scale_plan(200, 2622, 612, 612, 2912, 800, FLIP_FOURCC_BGRA, 0x237ff, 0x3020001, 0, 0, &bad));
    assert(!dpu_scale_plan(1206, 500, 612, 612, 2912, 4864, FLIP_FOURCC_BGRA, 0x237ff, 0x3020001, 0, 0, &bad));
    assert(!dpu_scale_plan(0, 2622, 612, 612, 2912, 4864, FLIP_FOURCC_BGRA, 0x237ff, 0x3020001, 0, 0, &bad));

    /* 4. Exact boot register restore */
    flip_restore_boot_scale();
    assert(!dpuScale.active);
    assert(memcmp(boot_snap, gMmio, sizeof(boot_snap)) == 0);

    printf("[PASS] DPU QSEED3LITE bixi 1206x2622 -> 1224x2912 upscale (BGRA + l10r, seam_err=%lld/2097152 px)\n",
           (long long)seam_err);
    return 0;
}
'''

CHARGER_HAPTIC_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "annibale_charger_policy.inc"
#include "annibale_haptic_data.h"

int main(void) {
    /* 1. Verify bixi haptic constants */
    assert(LRA_PERIOD_US == 5882);
    assert(VIB_CAL_F0_DECIDHZ == 1700);
    assert(VMAX_MV == 1600);
    assert(WF_VMAX_MV == 3600);
    assert(CUSTOM_VMAX_MV == 8300);
    assert(brake_samples[0] == 0xff && brake_samples[1] == 0x3f && brake_samples[2] == 0x1f);

    /* 2. Verify bixi 10-band JEITA charger table */
    assert(CHARGE_BANDS == 10);
    assert(CHARGE_BAND_MIDDLE == 5);

    struct charge_latch latch = { .band = -1 };
    struct charge_limits lim;

    /* Freezing (-12C): stop charging */
    charge_limits_for(-1200, 3900, XM_PD, 3000, &latch, &lim);
    assert(!lim.enable && lim.ichg_ma == 0);

    /* Cold 0C below 4200 mV -> 660 mA; above 4200 mV -> 395 mA */
    latch = (struct charge_latch){ .band = -1 };
    charge_limits_for(0, 3900, XM_PD, 3000, &latch, &lim);
    assert(lim.enable && lim.ichg_ma == 660 && lim.fv_mv == 4500 && lim.iterm_ma == 248);
    charge_limits_for(0, 4250, XM_PD, 3000, &latch, &lim);
    assert(lim.enable && lim.ichg_ma == 395);

    /* Normal 25C: capped by PD 3000 mA input limit (JEITA band max 5940 mA, FV 4500 mV) */
    latch = (struct charge_latch){ .band = -1 };
    charge_limits_for(2500, 4000, XM_PD, 3000, &latch, &lim);
    assert(lim.enable && lim.ichg_ma <= 5940 && lim.fv_mv == 4500 && lim.iterm_ma == 248);

    /* Warm 50C (48..55C): 2475 mA max, 4060 mV FV; stops when VBAT >= 4040 mV */
    latch = (struct charge_latch){ .band = -1 };
    charge_limits_for(5000, 3900, XM_PD, 3000, &latch, &lim);
    assert(lim.enable && lim.ichg_ma <= 2475 && lim.fv_mv == 4060);
    charge_limits_for(5000, 4050, XM_PD, 3000, &latch, &lim);
    assert(!lim.enable);

    /* Overheat 56C: stop charging */
    latch = (struct charge_latch){ .band = -1 };
    charge_limits_for(5600, 3900, XM_PD, 3000, &latch, &lim);
    assert(!lim.enable && lim.ichg_ma == 0);

    /* Software VBAT OVP (>4545 mV): stop charging */
    latch = (struct charge_latch){ .band = -1 };
    charge_limits_for(2500, 4550, XM_PD, 3000, &latch, &lim);
    assert(!lim.enable);

    printf("[PASS] bixi 10-band JEITA charger table + 170 Hz / 5882 us haptic constants\n");
    return 0;
}
'''


def compile_and_run(src_code: str, inc_dir: Path, label: str, td: Path) -> None:
    c_file = td / f"{label}.c"
    bin_file = td / label
    c_file.write_text(src_code, encoding="utf-8")
    cc = "gcc" if subprocess.run(["which", "gcc"], capture_output=True).returncode == 0 else "clang"
    cmd = [
        cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
        f"-I{inc_dir}", str(c_file), "-o", str(bin_file),
    ]
    subprocess.run(cmd, check=True)
    subprocess.run([str(bin_file)], check=True)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--k90-dir", required=True, help="Patched hackios-xnu-kernel tree")
    args = ap.parse_args()
    k90 = Path(args.k90_dir).resolve()

    with tempfile.TemporaryDirectory(prefix="bixi_s3_test_") as td_str:
        td = Path(td_str)
        compile_and_run(DPU_TEST_C, k90 / "xnu/files/iokit/Kernel", "test_dpu_upscale", td)
        compile_and_run(CHARGER_HAPTIC_TEST_C, k90 / "xnu/files/bsd/dev/annibale", "test_charger_haptic", td)


if __name__ == "__main__":
    main()
