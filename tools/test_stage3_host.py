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

CS35L43_AMP_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define BIXI_CS35L43_HOST_TEST 1

typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int lck_grp_t;
typedef int lck_mtx_t;
#define LCK_GRP_ATTR_NULL NULL
#define LCK_ATTR_NULL NULL
#define NSEC_PER_USEC 1000u
#define NSEC_PER_MSEC 1000000u
#define ANNIBALE_RPMH_MODE_HPM 7u
#define ANNIBALE_AUDIO_ROUTE_SPEAKER 0u
#define ANNIBALE_AUDIO_ROUTE_RECEIVER 1u

static int mock_grp_obj, mock_mtx_obj;
static lck_grp_t *lck_grp_alloc_init(const char *n, void *a) { (void)n; (void)a; return &mock_grp_obj; }
static lck_mtx_t *lck_mtx_alloc_init(lck_grp_t *g, void *a) { (void)g; (void)a; return &mock_mtx_obj; }
static void lck_mtx_lock(lck_mtx_t *m) { (void)m; }
static void lck_mtx_unlock(lck_mtx_t *m) { (void)m; }
static void delay_for_interval(uint32_t v, uint32_t u) { (void)v; (void)u; }
static bool mock_ldo_ok = true;
static int mock_ldo_calls = 0;
static int mock_guard_calls = 0;
static bool mock_boot_arg_set = false;
static uint32_t mock_boot_arg_gain = 13u;

static bool annibale_rpmh_regulator(const char *name, uint32_t mv, bool en, uint32_t mode) {
    assert(strcmp(name, "ldob15") == 0);
    assert(mv == 1800u && en && mode == ANNIBALE_RPMH_MODE_HPM);
    mock_ldo_calls++;
    return mock_ldo_ok;
}
static void annibale_guard_pcm_volume(void) { mock_guard_calls++; }
static bool PE_parse_boot_argn(const char *name, void *dst, size_t sz) {
    if (strcmp(name, "cs35l43_gain") == 0 && mock_boot_arg_set && sz == sizeof(uint32_t)) {
        memcpy(dst, &mock_boot_arg_gain, sz);
        return true;
    }
    return false;
}
static vm_offset_t ml_io_map(vm_offset_t p, vm_size_t s) { (void)s; return p; }

/* Full open-drain bit-bang I2C bus simulator + 3x CS35L43 32-bit BE register models */
struct mock_reg { uint32_t reg; uint32_t val; };
struct mock_chip {
    uint8_t addr;
    unsigned rst_gpio;
    bool enabled_in_sim;
    bool saw_reset_low;
    bool reset_high;
    int pup_patch_hits;
    int pdn_patch_hits;
    int pll_seq_step;
    int pll_seq_ok;
    struct mock_reg regs[64];
    int nregs;
};
static struct mock_chip chips[3];

static uint32_t chip_get_reg(struct mock_chip *c, uint32_t reg) {
    for (int i = 0; i < c->nregs; i++) {
        if (c->regs[i].reg == reg) return c->regs[i].val;
    }
    if (reg == 0x00000000u) return 0x00035a43u; /* DEVID */
    if (reg == 0x00000004u) return 0x000000b2u; /* REVID */
    if (reg == 0x00002018u) return 0x00000020u; /* BLOCK_ENABLES default BST_EN=2 */
    if (reg == 0x00010094u) return 0x00000001u; /* IRQ1_STS_2: PLL_LOCK=1 */
    return 0u;
}
static void chip_set_reg(struct mock_chip *c, uint32_t reg, uint32_t val) {
    if (reg == 0x00002084u && val == 0x000f1aa0u) c->pup_patch_hits++;
    if (reg == 0x00002084u && val == 0x000f1aa3u) c->pdn_patch_hits++;
    if (reg == 0x00002c04u) {
        /* Track 6-step PLL config order */
        if (c->pll_seq_step == 0 && (val & 0x800u)) c->pll_seq_step = 1;
        else if (c->pll_seq_step == 1 && ((val >> 5) & 0x3fu) == 0x21u) c->pll_seq_step = 2;
        else if (c->pll_seq_step == 2 && (val & 0x10u) == 0) c->pll_seq_step = 3;
        else if (c->pll_seq_step == 3 && (val & 0x7u) == 0) c->pll_seq_step = 4;
        else if (c->pll_seq_step == 4 && (val & 0x800u) == 0) c->pll_seq_step = 5;
        else if (c->pll_seq_step == 5 && (val & 0x10u) != 0) { c->pll_seq_step = 6; c->pll_seq_ok++; }
    }
    for (int i = 0; i < c->nregs; i++) {
        if (c->regs[i].reg == reg) { c->regs[i].val = val; return; }
    }
    assert(c->nregs < 64);
    c->regs[c->nregs++] = (struct mock_reg){ reg, val };
}

static uint32_t mock_gpio_cfg[256];
static uint32_t mock_gpio_out[256];
static bool bus_sda = true, bus_scl = true;
static bool slave_sda_low = false;

enum i2c_state { I2C_IDLE, I2C_ADDR, I2C_ADDR_ACK, I2C_WBYTE, I2C_WACK, I2C_RBYTE, I2C_RACK };
static enum i2c_state i2c_st = I2C_IDLE;
static int i2c_bit = 0;
static uint8_t i2c_shift = 0;
static struct mock_chip *active_chip = NULL;
static bool i2c_rw = false;
static uint8_t i2c_rxbuf[16];
static int i2c_rxlen = 0;
static uint8_t i2c_txbuf[4];
static int i2c_txpos = 0;

static struct mock_chip *find_chip(uint8_t addr) {
    for (int i = 0; i < 3; i++) {
        if (chips[i].addr == addr && chips[i].enabled_in_sim && chips[i].reset_high) {
            return &chips[i];
        }
    }
    return NULL;
}

static void i2c_update(void) {
    bool m_sda = ((mock_gpio_cfg[64] & (1u << 9)) == 0) || ((mock_gpio_out[64] & 2u) != 0);
    bool m_scl = ((mock_gpio_cfg[65] & (1u << 9)) == 0) || ((mock_gpio_out[65] & 2u) != 0);
    bool new_sda = m_sda && !slave_sda_low;
    bool new_scl = m_scl;

    /* START / Repeated START: SDA falls while SCL high */
    if (bus_scl && new_scl && bus_sda && !new_sda) {
        i2c_st = I2C_ADDR;
        i2c_bit = 0;
        i2c_shift = 0;
        slave_sda_low = false;
    } else if (bus_scl && new_scl && !bus_sda && new_sda) {
        /* STOP: SDA rises while SCL high */
        if (active_chip && !i2c_rw && i2c_rxlen == 8) {
            uint32_t reg = ((uint32_t)i2c_rxbuf[0] << 24) | ((uint32_t)i2c_rxbuf[1] << 16) |
                           ((uint32_t)i2c_rxbuf[2] << 8) | i2c_rxbuf[3];
            uint32_t val = ((uint32_t)i2c_rxbuf[4] << 24) | ((uint32_t)i2c_rxbuf[5] << 16) |
                           ((uint32_t)i2c_rxbuf[6] << 8) | i2c_rxbuf[7];
            chip_set_reg(active_chip, reg, val);
        }
        i2c_st = I2C_IDLE;
        active_chip = NULL;
        i2c_rxlen = 0;
        slave_sda_low = false;
    } else if (!bus_scl && new_scl) {
        /* SCL rising edge: sample master bit */
        if (i2c_st == I2C_ADDR || i2c_st == I2C_WBYTE) {
            i2c_shift = (uint8_t)((i2c_shift << 1) | (new_sda ? 1u : 0u));
            i2c_bit++;
        } else if (i2c_st == I2C_RACK) {
            /* Master ACK = SDA low, NACK = SDA high */
            if (new_sda) i2c_st = I2C_IDLE;
        }
    } else if (bus_scl && !new_scl) {
        /* SCL falling edge: advance state & drive slave SDA */
        if (i2c_st == I2C_ADDR && i2c_bit == 8) {
            uint8_t addr = i2c_shift >> 1;
            bool rw = (i2c_shift & 1u) != 0;
            active_chip = find_chip(addr);
            i2c_rw = rw;
            if (active_chip) {
                slave_sda_low = true;
                if (rw && i2c_rxlen == 4) {
                    uint32_t reg = ((uint32_t)i2c_rxbuf[0] << 24) | ((uint32_t)i2c_rxbuf[1] << 16) |
                                   ((uint32_t)i2c_rxbuf[2] << 8) | i2c_rxbuf[3];
                    uint32_t val = chip_get_reg(active_chip, reg);
                    i2c_txbuf[0] = (uint8_t)(val >> 24);
                    i2c_txbuf[1] = (uint8_t)(val >> 16);
                    i2c_txbuf[2] = (uint8_t)(val >> 8);
                    i2c_txbuf[3] = (uint8_t)(val & 0xffu);
                    i2c_txpos = 0;
                } else if (!rw) {
                    i2c_rxlen = 0;
                }
            } else {
                slave_sda_low = false;
            }
            i2c_st = I2C_ADDR_ACK;
        } else if (i2c_st == I2C_ADDR_ACK) {
            if (!active_chip) {
                slave_sda_low = false;
                i2c_st = I2C_IDLE;
            } else if (i2c_rw) {
                i2c_st = I2C_RBYTE;
                i2c_bit = 0;
                slave_sda_low = ((i2c_txbuf[i2c_txpos] >> 7) & 1u) == 0;
            } else {
                slave_sda_low = false;
                i2c_st = I2C_WBYTE;
                i2c_bit = 0;
                i2c_shift = 0;
            }
        } else if (i2c_st == I2C_WBYTE && i2c_bit == 8) {
            if (i2c_rxlen < (int)sizeof(i2c_rxbuf)) i2c_rxbuf[i2c_rxlen++] = i2c_shift;
            slave_sda_low = (active_chip != NULL);
            i2c_st = I2C_WACK;
        } else if (i2c_st == I2C_WACK) {
            slave_sda_low = false;
            i2c_st = I2C_WBYTE;
            i2c_bit = 0;
            i2c_shift = 0;
        } else if (i2c_st == I2C_RBYTE) {
            i2c_bit++;
            if (i2c_bit < 8) {
                slave_sda_low = ((i2c_txbuf[i2c_txpos] >> (7 - i2c_bit)) & 1u) == 0;
            } else {
                slave_sda_low = false;
                i2c_txpos = (i2c_txpos + 1) & 3;
                i2c_st = I2C_RACK;
            }
        } else if (i2c_st == I2C_RACK) {
            i2c_st = I2C_RBYTE;
            i2c_bit = 0;
            slave_sda_low = ((i2c_txbuf[i2c_txpos] >> 7) & 1u) == 0;
        }
    }
    bus_sda = m_sda && !slave_sda_low;
    bus_scl = m_scl;
}

static uint32_t tlmm_rd(vm_offset_t reg) {
    unsigned pin = (unsigned)((reg - 0x0f100000UL) / 0x1000UL);
    unsigned off = (unsigned)((reg - 0x0f100000UL) % 0x1000UL);
    assert(pin < 256);
    if (off == 0) return mock_gpio_cfg[pin];
    if (pin == 64) return (mock_gpio_out[64] & 2u) | (bus_sda ? 1u : 0u);
    if (pin == 65) return (mock_gpio_out[65] & 2u) | (bus_scl ? 1u : 0u);
    return mock_gpio_out[pin];
}

static void tlmm_wr(vm_offset_t reg, uint32_t val) {
    unsigned pin = (unsigned)((reg - 0x0f100000UL) / 0x1000UL);
    unsigned off = (unsigned)((reg - 0x0f100000UL) % 0x1000UL);
    assert(pin < 256);
    if (off == 0) mock_gpio_cfg[pin] = val;
    else mock_gpio_out[pin] = val;

    for (int i = 0; i < 3; i++) {
        if (pin == chips[i].rst_gpio && (mock_gpio_cfg[pin] & (1u << 9))) {
            bool hi = (mock_gpio_out[pin] & 2u) != 0;
            if (!hi) chips[i].saw_reset_low = true;
            chips[i].reset_high = hi;
        }
    }
    if (pin == 64 || pin == 65) i2c_update();
}

#include "annibale_audio_amp.c"

static void init_sim(bool enable_tb) {
    memset(chips, 0, sizeof(chips));
    chips[0] = (struct mock_chip){ .addr = 0x40u, .rst_gpio = 83u,  .enabled_in_sim = true };
    chips[1] = (struct mock_chip){ .addr = 0x41u, .rst_gpio = 107u, .enabled_in_sim = true };
    chips[2] = (struct mock_chip){ .addr = 0x42u, .rst_gpio = 118u, .enabled_in_sim = enable_tb };
    memset(mock_gpio_cfg, 0, sizeof(mock_gpio_cfg));
    memset(mock_gpio_out, 0, sizeof(mock_gpio_out));
    bus_sda = true; bus_scl = true; slave_sda_low = false;
    i2c_st = I2C_IDLE; active_chip = NULL;
    tlmm_base = 0; amp_ldo_voted = false; power_state = AMP_POWER_UNKNOWN;
    amp_bus_online = false; amp_route = ANNIBALE_AUDIO_ROUTE_SPEAKER;
    current_muted = false; amp_route_repower = false;
    amp_gain_step = CS35L43_AMP_GAIN_DEFAULT_STEP;
    mock_ldo_calls = 0; mock_guard_calls = 0;
}

int main(void) {
    /* 1. Full 3-amp probe + init verification (with gain ceiling clamp check) */
    mock_boot_arg_set = true;
    mock_boot_arg_gain = 25u; /* Above 18 -> must clamp to 18 (+18.5 dB) */
    init_sim(true);
    assert(annibale_audio_amp_probe());
    assert(mock_ldo_calls == 1 && mock_guard_calls == 1);
    assert(amp_gain_step == CS35L43_AMP_GAIN_MAX_STEP);
    for (int i = 0; i < 3; i++) {
        assert(chips[i].saw_reset_low && chips[i].reset_high);
        assert(amp_present[i] && amp_devid[i] == 0x00035a43u);
        assert(chip_get_reg(&chips[i], CS35L43_TST_DAC_MSM_CONFIG) == 0x11330000u);
        assert(chip_get_reg(&chips[i], CS35L43_BST_RSVD_1) == 0x50000802u);
        assert((chip_get_reg(&chips[i], CS35L43_BST_IPK_CTL) & 0x7fu) == 0x40u);
        assert((chip_get_reg(&chips[i], CS35L43_ASP_CONTROL3) & 3u) == 3u);
        assert((chip_get_reg(&chips[i], CS35L43_GLOBAL_SAMPLE_RATE) & 0x1fu) == 3u);
        assert((chip_get_reg(&chips[i], CS35L43_ASP_CONTROL2) & CS35L43_ASP_CTRL2_MASK) == CS35L43_ASP_CTRL2_I2S_32B);
        assert((chip_get_reg(&chips[i], CS35L43_ASP_DATA_CONTROL5) & 0x3fu) == 32u);
        assert((chip_get_reg(&chips[i], CS35L43_ASP_FRAME_CONTROL5) & 0x707u) == 0x100u);
        assert((chip_get_reg(&chips[i], CS35L43_ASP_ENABLES1) & CS35L43_ASP_ENABLES_MASK) == 0x30000u);
        assert(chips[i].pll_seq_ok == 1);
        assert(chip_get_reg(&chips[i], CS35L43_FS_MON_0) == CS35L43_FS_MON_3072K);
        assert(chip_get_reg(&chips[i], CS35L43_GLOBAL_ENABLES) == 0u);
    }
    /* Channel mapping: B=R (ASPRX2=0x09), TF=L (ASPRX1=0x08), TB=L (ASPRX1=0x08) */
    assert((chip_get_reg(&chips[0], CS35L43_DACPCM1_INPUT) & 0x3fu) == 0x09u);
    assert((chip_get_reg(&chips[1], CS35L43_DACPCM1_INPUT) & 0x3fu) == 0x08u);
    assert((chip_get_reg(&chips[2], CS35L43_DACPCM1_INPUT) & 0x3fu) == 0x08u);

    /* 2. Speaker power-on: all 3 amps powered with BST_EN=2 preserved & AMP_EN=1 */
    assert(annibale_audio_amp_power(true));
    for (int i = 0; i < 3; i++) {
        assert(chips[i].pup_patch_hits == 1);
        assert(chip_get_reg(&chips[i], CS35L43_GLOBAL_ENABLES) == 1u);
        assert((chip_get_reg(&chips[i], CS35L43_BLOCK_ENABLES) & 0x31u) == 0x21u);
    }

    /* 3. Live mute & unmute */
    annibale_audio_amp_set_volume(18u * 8u, true);
    for (int i = 0; i < 3; i++) {
        assert(((chip_get_reg(&chips[i], CS35L43_AMP_CTRL) >> 3) & 0x7ffu) == CS35L43_AMP_VOL_MUTE);
        assert((chip_get_reg(&chips[i], CS35L43_BLOCK_ENABLES) & 1u) == 0u);
    }
    annibale_audio_amp_set_volume(12u * 8u, false);
    for (int i = 0; i < 3; i++) {
        assert(((chip_get_reg(&chips[i], CS35L43_AMP_CTRL) >> 3) & 0x7ffu) == CS35L43_AMP_VOL_0DB);
        assert((chip_get_reg(&chips[i], CS35L43_BLOCK_ENABLES) & 0x31u) == 0x21u);
    }

    /* 4. Live route switch to RECEIVER: only TF (0x41) active, B (0x40) & TB (0x42) powered down */
    assert(annibale_audio_amp_set_route(ANNIBALE_AUDIO_ROUTE_RECEIVER));
    assert(chip_get_reg(&chips[0], CS35L43_GLOBAL_ENABLES) == 0u);
    assert(chip_get_reg(&chips[1], CS35L43_GLOBAL_ENABLES) == 1u);
    assert((chip_get_reg(&chips[1], CS35L43_BLOCK_ENABLES) & 0x31u) == 0x21u);
    assert(chip_get_reg(&chips[2], CS35L43_GLOBAL_ENABLES) == 0u);

    /* 5. Power off: all 3 cleanly powered down with pdn_patch */
    assert(annibale_audio_amp_power(false));
    for (int i = 0; i < 3; i++) {
        assert(chips[i].pdn_patch_hits >= 1);
        assert(chip_get_reg(&chips[i], CS35L43_GLOBAL_ENABLES) == 0u);
        assert((chip_get_reg(&chips[i], CS35L43_BLOCK_ENABLES) & 1u) == 0u);
    }

    /* 6. Partial-amp fault tolerance: TB (0x42) absent -> B & TF still probe and power on */
    mock_boot_arg_set = false;
    init_sim(false);
    assert(annibale_audio_amp_probe());
    assert(amp_present[0] && amp_present[1] && !amp_present[2]);
    assert(amp_gain_step == CS35L43_AMP_GAIN_DEFAULT_STEP);
    assert(annibale_audio_amp_power(true));
    assert(chip_get_reg(&chips[0], CS35L43_GLOBAL_ENABLES) == 1u);
    assert(chip_get_reg(&chips[1], CS35L43_GLOBAL_ENABLES) == 1u);
    assert(annibale_audio_amp_power(false));
    annibale_audio_amp_status("host-test");

    printf("[PASS] bixi 3x CS35L43 bit-bang I2C, PLL 3.072 MHz, routing, muting & fault tolerance\n");
    return 0;
}
'''


ISLAND_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "MiniFramebufferIsland.h"

int main(void) {
    /* 1. Verify bixi native 1224x2910 defaults */
    assert(FB_ISLAND_DISPLAY_WIDTH == 1224u);
    assert(FB_ISLAND_DISPLAY_HEIGHT == 2910u);
    assert(FB_ISLAND_DEF_X == 424);
    assert(FB_ISLAND_DEF_Y == 44);
    assert(FB_ISLAND_DEF_W == 376);
    assert(FB_ISLAND_DEF_H == 107);
    assert(FB_ISLAND_HOLE_PANEL_WIDTH == 1224u);
    assert(FB_ISLAND_HOLE_PANEL_HEIGHT == 2912u);

    struct fb_island_config cfg = FB_ISLAND_CONFIG_INIT;
    struct fb_island_shape shape;
    int32_t x0, y0, w, h;

    /* 2. Native 1224x2910 (default): centered at x=424..800 (mid 612) */
    assert(fb_island_display_supported(1224u, 2910u));
    assert(fb_island_shape_for_config(1224u, 2910u, &cfg, &shape));
    assert(shape.island.l == 424LL * FB_ISLAND_Q);
    assert(shape.island.r == 800LL * FB_ISLAND_Q);
    assert(shape.island.t == 44LL * FB_ISLAND_Q);
    assert(shape.island.b == 151LL * FB_ISLAND_Q);
    assert(fb_island_box(&shape, 1224u, 2910u, 1224u, 2912u, &x0, &y0, &w, &h));
    assert(x0 == 424 && w == 376 && y0 >= 43 && y0 <= 45 && h >= 106 && h <= 109);

    /* Build actual mask bitmap on 1224x2912 panel grid and verify center is opaque black (255) & corners clear */
    uint64_t bytes = fb_island_bytes(w, h);
    uint8_t *store = (uint8_t *)calloc(1, (size_t)bytes + 8u);
    assert(store != NULL);
    struct fb_island_mask mask;
    fb_island_build(&mask, &shape, 1224u, 2910u, 1224u, 2912u, x0, y0, w, h, store);
    assert(mask.cover[(h / 2) * w + (w / 2)] == 255u);
    assert(mask.cover[0] == 0u);
    assert(mask.cover[w - 1] == 0u);
    free(store);

    /* 3. Native 1224x2912 also supported */
    assert(fb_island_display_supported(1224u, 2912u));
    assert(fb_island_shape_for_config(1224u, 2912u, &cfg, &shape));
    assert(shape.island.l == 424LL * FB_ISLAND_Q);

    /* 4. Legacy 1206x2622 auto-recenters default config to x=415..791 (mid 603) */
    assert(fb_island_display_supported(1206u, 2622u));
    assert(fb_island_shape_for_config(1206u, 2622u, &cfg, &shape));
    assert(shape.island.l == 415LL * FB_ISLAND_Q);
    assert(shape.island.r == 791LL * FB_ISLAND_Q);

    /* 5. Non-island display (1125x2436 notch) stays disabled */
    assert(!fb_island_display_supported(1125u, 2436u));
    assert(!fb_island_shape_for_config(1125u, 2436u, &cfg, &shape));

    /* 6. Custom sysctl rect parsing & bounds check */
    struct fb_island_config custom = FB_ISLAND_CONFIG_INIT;
    assert(fb_island_parse_rect("400,48,420,110,55", &custom));
    assert(custom.x == 400 && custom.w == 420 && custom.r == 55);
    assert(fb_island_shape_for_config(1224u, 2910u, &custom, &shape));
    assert(shape.island.l == 400LL * FB_ISLAND_Q && shape.island.r == 820LL * FB_ISLAND_Q);
    assert(fb_island_parse_rect("default", &custom));
    assert(custom.x == 424 && custom.w == 376);
    /* Out-of-width custom rect rejected */
    assert(!fb_island_parse_rect("1000,44,376,107,54", &custom));

    printf("[PASS] bixi Dynamic Island adaptive geometry (1224x2910, 1224x2912, 1206x2622 + mask build)\n");
    return 0;
}
'''


BT_WCN7860_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* ---- Minimal XNU kernel stubs to include annibale_bt_hci.c verbatim ---- */
typedef void *thread_t;
typedef int kern_return_t;
typedef int wait_result_t;
#define KERN_SUCCESS 0
#define NSEC_PER_MSEC 1000000ULL
#define NSEC_PER_USEC 1000ULL
#define NSEC_PER_SEC  1000000000ULL
#define __unused __attribute__((unused))
#define __printflike(a, b) __attribute__((format(printf, a, b)))
#define SYSCTL_DECL(x)
#define SYSCTL_UINT(parent, nbr, name, access, ptr, val, descr)
#define ANNIBALE_BUSY_BLUETOOTH 1

static uint64_t mock_time_ns = 1000000ULL;
static uint32_t mock_bt_no_ibs = 0;
static uint32_t mock_bt_baud = 3000000u;
static bool mock_has_gng = true;

static uint64_t mach_absolute_time(void) { mock_time_ns += 1000ULL; return mock_time_ns; }
static void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *res) { *res = ns; }
static void delay_for_interval(uint32_t interval, uint32_t scale) { mock_time_ns += (uint64_t)interval * scale; }
static void annibale_busy(int id, bool busy) { (void)id; (void)busy; }
static thread_t current_thread(void) { return NULL; }
static kern_return_t thread_terminate(thread_t t) { (void)t; return KERN_SUCCESS; }
static kern_return_t kernel_thread_start(void (*fn)(void *, wait_result_t), void *p, thread_t *out) {
    (void)fn; (void)p; if (out) *out = NULL; return KERN_SUCCESS;
}
static void thread_deallocate(thread_t t) { (void)t; }

static bool PE_parse_boot_argn(const char *arg, void *ptr, int max_len) {
    (void)max_len;
    if (strcmp(arg, "bt_no_ibs") == 0) { *(uint32_t *)ptr = mock_bt_no_ibs; return true; }
    if (strcmp(arg, "bt_baud") == 0) { *(uint32_t *)ptr = mock_bt_baud; return true; }
    if (strcmp(arg, "bt") == 0) { *(uint32_t *)ptr = 4u; return true; }
    return false;
}

static size_t strlcpy_host(char *dst, const char *src, size_t siz) {
    size_t n = strlen(src);
    if (siz > 0) {
        size_t copy = n >= siz ? siz - 1 : n;
        memcpy(dst, src, copy);
        dst[copy] = '\0';
    }
    return n;
}
#define strlcpy strlcpy_host

/* Mock UART & HCI responder */
static uint8_t rx_fifo[4096];
static uint32_t rx_fifo_len = 0;
static uint32_t tx_total_cmds = 0;
static uint32_t tx_edl_pieces = 0;
static uint32_t tx_edl_acked_pieces = 0;
static uint8_t captured_nvm[256];
static uint32_t captured_nvm_len = 0;
static bool capturing_nvm = false;

static void push_rx(const uint8_t *buf, uint32_t n) {
    assert(rx_fifo_len + n <= sizeof(rx_fifo));
    memcpy(rx_fifo + rx_fifo_len, buf, n);
    rx_fifo_len += n;
}

bool annibale_bt_chip_sends = false;
int mhi_pcie_say(const char *fmt, ...) { (void)fmt; return 0; }
int annibale_bt_say(const char *fmt, ...) { (void)fmt; return 0; }
bool annibale_bt_uart_open(void) { return true; }
bool annibale_bt_uart_config(uint32_t ovs) { (void)ovs; return true; }
bool annibale_bt_uart_reset(void) { return true; }
bool annibale_bt_uart_set_baud(uint32_t baud) { mock_bt_baud = baud; return true; }
uint32_t annibale_bt_uart_get_baud(void) { return mock_bt_baud; }
void annibale_bt_uart_flow_control(bool en) { (void)en; }
uint32_t annibale_bt_uart_poll(void) { return 0; }
const uint8_t *annibale_bt_uart_rx(uint32_t *len) { *len = rx_fifo_len; return rx_fifo; }
void annibale_bt_uart_take(uint32_t len) {
    assert(len <= rx_fifo_len);
    memmove(rx_fifo, rx_fifo + len, rx_fifo_len - len);
    rx_fifo_len -= len;
}
void annibale_bt_uart_status(const char *when) { (void)when; }
void annibale_bt_hex(const char *what, const uint8_t *data, uint32_t len) { (void)what; (void)data; (void)len; }
void annibale_bt_ios_early(void) {}
void annibale_bt_ios_serve(const uint8_t addr[6]) { (void)addr; }
void annibale_bt_ios_ended(void) {}
void AnnibaleBTGetAddress(uint8_t out[6]) {
    const uint8_t mac[6] = { 0x20, 0x99, 0x52, 0xaa, 0xbb, 0xcc };
    memcpy(out, mac, 6);
}

/* Mock firmware images */
static uint8_t mock_gng_mbn[500];
static uint8_t mock_hmt_tlv[300];
static uint8_t mock_nvm_bin[64];
static uint32_t mock_nvm_len = 0;

static void build_mock_firmwares(void) {
    memset(mock_gng_mbn, 0x5a, sizeof(mock_gng_mbn));
    mock_gng_mbn[0] = 0x7f; mock_gng_mbn[1] = 'E'; mock_gng_mbn[2] = 'L'; mock_gng_mbn[3] = 'F';

    memset(mock_hmt_tlv, 0x33, sizeof(mock_hmt_tlv));
    mock_hmt_tlv[0] = 1;    /* TLV_TYPE_PATCH */
    mock_hmt_tlv[14] = 3;   /* download_mode = skip per-piece */

    /* Build valid type-2 NVM TLV containing tag 17 (len 6), tag 27 (len 14), tag 2 (len 6) */
    uint8_t *p = mock_nvm_bin + 4;
    /* Tag 17: HCI transport */
    p[0] = 17; p[1] = 0; p[2] = 6; p[3] = 0;
    memset(p + 4, 0, 8);
    p[12] = 0x05; p[13] = 0x00; /* data[0]=0x05, data[1]=baud */
    p += 12 + 6;
    /* Tag 27: Deep sleep */
    p[0] = 27; p[1] = 0; p[2] = 2; p[3] = 0;
    memset(p + 4, 0, 8);
    p[12] = 0x00; p[13] = 0x00;
    p += 12 + 2;
    /* Tag 2: BD_ADDR */
    p[0] = 2; p[1] = 0; p[2] = 6; p[3] = 0;
    memset(p + 4, 0, 8);
    memset(p + 12, 0x11, 6);
    p += 12 + 6;

    uint32_t body = (uint32_t)(p - (mock_nvm_bin + 4));
    uint32_t hdr = (body << 8) | 2u;
    mock_nvm_bin[0] = (uint8_t)(hdr & 0xff);
    mock_nvm_bin[1] = (uint8_t)((hdr >> 8) & 0xff);
    mock_nvm_bin[2] = (uint8_t)((hdr >> 16) & 0xff);
    mock_nvm_bin[3] = (uint8_t)((hdr >> 24) & 0xff);
    mock_nvm_len = 4 + body;
}

const uint8_t *annibale_image_file(const char *dir, const char *name, uint64_t *size, int *disk_out) {
    assert(strcmp(dir, "fw") == 0);
    if (disk_out) *disk_out = 0;
    if (mock_has_gng) {
        if (strcmp(name, "gngbtfw20.mbn") == 0) { *size = sizeof(mock_gng_mbn); return mock_gng_mbn; }
        if (strcmp(name, "gngbtnv20.b2e") == 0) { *size = mock_nvm_len; return mock_nvm_bin; }
        if (strcmp(name, "gngbtnv20.bin") == 0) { *size = mock_nvm_len; return mock_nvm_bin; }
    } else {
        if (strcmp(name, "hmtbtfw20.tlv") == 0) { *size = sizeof(mock_hmt_tlv); return mock_hmt_tlv; }
        if (strcmp(name, "hmtnv20.bin") == 0) { *size = mock_nvm_len; return mock_nvm_bin; }
    }
    return NULL;
}

bool annibale_bt_uart_write(const uint8_t *data, uint32_t len) {
    assert(len >= 4 && data[0] == 0x01);
    uint16_t op = (uint16_t)(data[1] | (data[2] << 8));
    tx_total_cmds++;
    if (op == 0xfc00 && len >= 6 && data[4] == 0x1e) {
        uint8_t plen = data[5];
        tx_edl_pieces++;
        if (capturing_nvm) {
            memcpy(captured_nvm + captured_nvm_len, data + 6, plen);
            captured_nvm_len += plen;
            uint8_t cc[8] = { 0x04, 0x0e, 0x05, 0x01, 0x00, 0xfc, 0x00, 0x1e };
            push_rx(cc, sizeof(cc));
            tx_edl_acked_pieces++;
        } else if (mock_has_gng) {
            /* WCN7860 ELF_TYPE_PATCH: only ack the final (<243B or 3rd) piece */
            if (plen < 243) {
                uint8_t cc[8] = { 0x04, 0x0e, 0x05, 0x01, 0x00, 0xfc, 0x00, 0x1e };
                push_rx(cc, sizeof(cc));
                tx_edl_acked_pieces++;
            }
        }
    }
    return true;
}

/* Provide dummy headers for XNU includes inside annibale_bt_hci.c */
#include "annibale_bt_hci.c"

int main(void) {
    build_mock_firmwares();

    /* 1. WCN7860 ELF/MBN download (500 bytes = 243 + 243 + 14 -> 3 pieces, only last waits CC) */
    mock_has_gng = true;
    bt_use_gng = true;
    chip.rom_ver = 0x20;
    chip.board = 0x2e;
    tx_edl_pieces = 0; tx_edl_acked_pieces = 0; rx_fifo_len = 0;
    capturing_nvm = false;
    assert(download("gngbtfw20.mbn", false));
    assert(tx_edl_pieces == 3);
    assert(tx_edl_acked_pieces == 1);

    /* 2. WCN7860 board-specific NVM (gngbtnv20.b2e) with IBS + 3Mbps + BD_ADDR patching */
    mock_bt_no_ibs = 0;
    mock_bt_baud = 3000000u;
    capturing_nvm = true; captured_nvm_len = 0;
    char used[32] = "";
    assert(nvm(used, sizeof(used)));
    assert(strcmp(used, "gngbtnv20.b2e") == 0);
    assert(captured_nvm_len == mock_nvm_len);
    /* Tag 17 data at offset 4 + 12 = 16: IBS bit7 set (0x85), baud=0x0e (3Mbps) */
    assert(captured_nvm[16] == 0x85 && captured_nvm[17] == QCA_BAUDRATE_3000000);
    /* Tag 27 data at offset 4 + 18 + 12 = 34: deep sleep bit0 set (0x01) */
    assert(captured_nvm[34] == 0x01);
    /* Tag 2 BD_ADDR reversed at offset 4 + 18 + 14 + 12 = 48: cc:bb:aa:52:99:20 */
    assert(captured_nvm[48] == 0xcc && captured_nvm[53] == 0x20);

    /* 3. Optional bt_no_ibs=1 clears IBS & deep sleep bits cleanly */
    mock_bt_no_ibs = 1;
    captured_nvm_len = 0;
    chip.board = 0xffff; /* 0xffff -> fall back to gngbtnv20.bin */
    assert(nvm(used, sizeof(used)));
    assert(strcmp(used, "gngbtnv20.bin") == 0);
    assert((captured_nvm[16] & 0x80) == 0 && captured_nvm[17] == QCA_BAUDRATE_3000000);
    assert((captured_nvm[34] & 0x01) == 0);

    /* 4. K90 WCN7850 hmtbtfw20.tlv + hmtnv20.bin fallback still intact */
    mock_has_gng = false;
    bt_use_gng = false;
    capturing_nvm = false;
    tx_edl_pieces = 0; rx_fifo_len = 0;
    assert(download("hmtbtfw20.tlv", false));
    assert(tx_edl_pieces == 2);
    capturing_nvm = true; captured_nvm_len = 0;
    chip.board = 0;
    assert(nvm(used, sizeof(used)));
    assert(strcmp(used, "hmtnv20.bin") == 0);

    printf("[PASS] bixi WCN7860 Bluetooth ELF/MBN download, board NVM & IBS/no-IBS tag edits + K90 fallback\n");
    return 0;
}
'''


def verify_wcn7860_overlay(k90: Path) -> None:
    import re

    pwr = (k90 / "xnu/files/bsd/dev/mhi/mhi_pcie_power.c").read_text(encoding="utf-8")
    m_sup = re.search(r"supplies\[\]\s*=\s*\{(.*?)\};", pwr, re.S)
    assert m_sup, "supplies[] not found in mhi_pcie_power.c"
    rows = re.findall(r'\{\s*"([^"]+)",\s*"[^"]+",\s*(\d+),\s*(\d+),\s*(\d+),\s*(true|false)\s*\}', m_sup.group(1))
    names = [r[0] for r in rows]
    assert len(rows) == 9, f"Expected 9 bixi WCN7860 supplies, got {len(rows)}: {names}"
    assert "smpd1" not in names, "K90-only smpd1 must not appear in bixi supplies[]"
    for name, mv_s, lo_s, hi_s, _ldo in rows:
        mv, lo, hi = int(mv_s), int(lo_s), int(hi_s)
        assert lo <= mv * 1000 <= hi, f"Rail {name}: {mv} mV outside [{lo}, {hi}] uV"

    m_pdc = re.search(r"pdc_messages\[\]\s*=\s*\{(.*?)\};", pwr, re.S)
    assert m_pdc, "pdc_messages[] not found in mhi_pcie_power.c"
    msgs = re.findall(r'"([^"]+)"', m_pdc.group(1))
    assert len(msgs) == 4, f"Expected 4 bixi PDC messages, got {len(msgs)}"
    assert all("s5f" in m and "s1d" not in m for m in msgs), f"Unexpected PDC messages: {msgs}"

    pcie_c = (k90 / "xnu/files/bsd/dev/mhi/mhi_pcie.c").read_text(encoding="utf-8")
    assert "0x110e" in pcie_c and "aux_ucode20.elf" in pcie_c and "bd_o8.elf" in pcie_c and "bdwlan.elf" in pcie_c

    fw_c = (k90 / "xnu/files/bsd/dev/mhi/mhi_pcie_fw.c").read_text(encoding="utf-8")
    assert "#define WINDOW_REG                0x3278" in fw_c
    assert "#define GCC_PCIE_HOT_RST          0x1e65304" in fw_c

    lx_pci = (k90 / "wifi/lx/ath12k/lx_pci.c").read_text(encoding="utf-8")
    assert "0x3278" in lx_pci and "0x110e" in lx_pci and "ATH12K_HW_QCC2072_HW10" in lx_pci

    p0015 = k90 / "wifi/lx/ath12k/patches/0015-bixi-wcn7860.patch"
    assert p0015.is_file() and "wcn7860 hw2.0" in p0015.read_text(encoding="utf-8")

    bt_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_bt_hci.c").read_text(encoding="utf-8")
    assert "gngbtfw%02x.mbn" in bt_c and "gngbtnv" in bt_c and "bt_no_ibs" in bt_c

    defs_h = (k90 / "xnu/files/pexpert/gen/annibale_boot_defaults.h").read_text(encoding="utf-8")
    assert "bt=4" in defs_h and "fbwidth=1224 fbheight=2910" in defs_h

    esp_inc = (k90 / "xnuloader/bixi_esp_ext.inc").read_text(encoding="utf-8")
    assert "0x100000000ULL" in esp_inc and "278528ULL" in esp_inc
    print("[PASS] bixi WCN7860 Wi-Fi 7 + BT overlay, >4GiB payload window & 272KiB head log verified")


def compile_and_run(src_code: str, inc_dir: Path, label: str, td: Path, extra_inc: Path | None = None) -> None:
    c_file = td / f"{label}.c"
    bin_file = td / label
    c_file.write_text(src_code, encoding="utf-8")
    cc = "gcc" if subprocess.run(["which", "gcc"], capture_output=True).returncode == 0 else "clang"
    cmd = [
        cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
        f"-I{inc_dir}",
    ]
    if extra_inc is not None:
        cmd.append(f"-I{extra_inc}")
    cmd.extend([str(c_file), "-o", str(bin_file)])
    subprocess.run(cmd, check=True)
    subprocess.run([str(bin_file)], check=True)


def create_xnu_header_stubs(stub_dir: Path) -> None:
    stubs = {
        "kern/clock.h": "/* host stub */\n",
        "kern/thread.h": "/* host stub */\n",
        "libkern/libkern.h": "/* host stub */\n",
        "mach/mach_types.h": "#include <stdint.h>\ntypedef uintptr_t vm_offset_t;\n",
        "pexpert/pexpert.h": "/* host stub */\n",
        "sys/annibale_rest.h": "/* host stub */\n",
        "sys/sysctl.h": "/* host stub */\n",
    }
    for rel, content in stubs.items():
        p = stub_dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--k90-dir", required=True, help="Patched hackios-xnu-kernel tree")
    args = ap.parse_args()
    k90 = Path(args.k90_dir).resolve()

    with tempfile.TemporaryDirectory(prefix="bixi_s3_test_") as td_str:
        td = Path(td_str)
        stub_dir = td / "xnu_stubs"
        create_xnu_header_stubs(stub_dir)
        compile_and_run(DPU_TEST_C, k90 / "xnu/files/iokit/Kernel", "test_dpu_upscale", td)
        compile_and_run(ISLAND_TEST_C, k90 / "xnu/files/iokit/Kernel", "test_island_adaptive", td)
        compile_and_run(CHARGER_HAPTIC_TEST_C, k90 / "xnu/files/bsd/dev/annibale", "test_charger_haptic", td)
        compile_and_run(CS35L43_AMP_TEST_C, k90 / "xnu/files/bsd/dev/annibale", "test_cs35l43_amp", td)
        compile_and_run(BT_WCN7860_TEST_C, k90 / "xnu/files/bsd/dev/annibale", "test_bt_wcn7860", td, extra_inc=stub_dir)
        verify_wcn7860_overlay(k90)


if __name__ == "__main__":
    main()
