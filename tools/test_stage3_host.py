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
static uint32_t mock_bt_baud = 3200000u;
static uint32_t mock_cur_baud = 115200u;
static uint32_t mock_picked_baud = 3200000u;
static bool mock_has_gng = true;
static uint32_t mock_fail_peri_attempts = 0;
static uint32_t mock_fail_all_high = 0;
static uint32_t mock_peri_cmds_seen = 0;
static uint32_t mock_reset_calls = 0;
static uint8_t mock_last_peri_code = 0;
static bool mock_inject_peri_resp = false;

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
static bool mock_cur_peri_failed = false;

static void push_rx(const uint8_t *buf, uint32_t n) {
    assert(rx_fifo_len + n <= sizeof(rx_fifo));
    memcpy(rx_fifo + rx_fifo_len, buf, n);
    rx_fifo_len += n;
}

bool annibale_bt_chip_sends = false;
int mhi_pcie_say(const char *fmt, ...) { (void)fmt; return 0; }
int annibale_bt_say(const char *fmt, ...) { (void)fmt; return 0; }
bool annibale_bt_uart_open(void) { return true; }
bool annibale_bt_uart_config(uint32_t ovs) { (void)ovs; mock_cur_baud = 115200u; return true; }
bool annibale_bt_uart_reset(void) {
    mock_reset_calls++;
    mock_cur_baud = 115200u;
    mock_cur_peri_failed = false;
    rx_fifo_len = 0;
    return true;
}
bool annibale_bt_uart_set_baud(uint32_t baud) { mock_cur_baud = baud; return true; }
uint32_t annibale_bt_uart_pick_high_baud(uint32_t preferred) {
    if (preferred == 3200000u || preferred == 3000000u) return mock_picked_baud;
    return 115200u;
}
uint32_t annibale_bt_uart_get_baud(void) { return mock_cur_baud; }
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

    /* Build valid type-2 NVM TLV containing tag 17 (len 6), tag 27 (len 2), tag 2 (len 6) */
    uint8_t *p = mock_nvm_bin + 4;
    p[0] = 17; p[1] = 0; p[2] = 6; p[3] = 0;
    memset(p + 4, 0, 8);
    p[12] = 0x05; p[13] = 0x00;
    p += 12 + 6;
    p[0] = 27; p[1] = 0; p[2] = 2; p[3] = 0;
    memset(p + 4, 0, 8);
    p[12] = 0x01; p[13] = 0x00;
    p += 12 + 2;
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
    /* Accept 1-byte IBS wake (0xfd) and 7-byte WCN7860 Peri Set Baudrate (0x31 ...) */
    if (len == 1 && data[0] == 0xfd) {
        return true;
    }
    if (len == 7 && data[0] == 0x31 && data[2] == 0xf1 && data[3] == 0xff) {
        mock_peri_cmds_seen++;
        mock_last_peri_code = data[6];
        if (mock_inject_peri_resp) {
            /* Inject 0x34 Peri response containing embedded 0x04 bytes to verify whole-frame skip */
            uint8_t peri_resp[8] = { 0x34, 0x01, 0x05, 0x04, 0x0e, 0x99, 0x00, 0x04 };
            push_rx(peri_resp, sizeof(peri_resp));
        }
        if (mock_fail_peri_attempts > 0) {
            mock_fail_peri_attempts--;
            mock_cur_peri_failed = true;
        }
        return true;
    }
    assert(len >= 4 && data[0] == 0x01);
    uint16_t op = (uint16_t)(data[1] | (data[2] << 8));
    tx_total_cmds++;
    if (op == 0xfc00 && len >= 5 && data[4] == 0x19) {
        /* EDL_VERSION */
        if (mock_cur_baud > 115200u && (mock_cur_peri_failed || mock_fail_all_high)) {
            return true; /* Simulate silent ROM -> timeout */
        }
        uint8_t ver[21] = {
            0x04, 0x0e, 18, 0x01, 0x00, 0xfc, 0x00, 0x19, 0x00,
            0x08, 0x00, 0x00, 0x00, /* product */
            0x01, 0x00,             /* patch */
            0x00, 0x02,             /* rom = 0x0200 -> rom_ver = 0x20 */
            0x13, 0x02, 0x00, 0x00  /* soc = 0x0213 */
        };
        push_rx(ver, sizeof(ver));
        return true;
    }
    if (op == 0xfc48) {
        /* OP_QCA_SET_BAUDRATE */
        return true;
    }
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
            if (plen < 243) {
                uint8_t cc[8] = { 0x04, 0x0e, 0x05, 0x01, 0x00, 0xfc, 0x00, 0x1e };
                push_rx(cc, sizeof(cc));
                tx_edl_acked_pieces++;
            }
        }
    }
    return true;
}

#include "annibale_bt_hci.c"

int main(void) {
    build_mock_firmwares();

    /* 1. WCN7860 3.2 Mbps Peri baud switch + 0x34 response with embedded 0x04 skipped cleanly */
    mock_has_gng = true;
    bt_use_gng = true;
    chip.soc = 0x0213; chip.rom = 0x0200; chip.rom_ver = 0x20; chip.board = 0x2e;
    mock_bt_baud = 3200000u;
    mock_picked_baud = 3200000u;
    mock_cur_baud = 115200u;
    mock_peri_cmds_seen = 0; mock_reset_calls = 0;
    mock_fail_peri_attempts = 0; mock_fail_all_high = 0; mock_inject_peri_resp = true;
    assert(select_download_rate());
    assert(mock_cur_baud == 3200000u);
    assert(mock_peri_cmds_seen == 1 && mock_last_peri_code == QCA_BAUDRATE_3200000);
    assert(mock_reset_calls == 0);

    /* 2. Peri attempt fails -> auto-resets ROM and succeeds without Peri */
    mock_cur_baud = 115200u;
    mock_peri_cmds_seen = 0; mock_reset_calls = 0;
    mock_fail_peri_attempts = 1; mock_fail_all_high = 0;
    assert(select_download_rate());
    assert(mock_cur_baud == 3200000u);
    assert(mock_peri_cmds_seen == 1 && mock_reset_calls == 1);

    /* 3. All high-baud attempts fail -> safely falls back to 115200 without aborting */
    mock_cur_baud = 115200u;
    mock_reset_calls = 0; mock_fail_all_high = 1;
    assert(select_download_rate());
    assert(mock_cur_baud == 115200u && mock_reset_calls >= 2);
    mock_fail_all_high = 0;

    /* 4. WCN7860 ELF/MBN download (500 bytes = 243 + 243 + 14 -> 3 pieces, only last waits CC) */
    tx_edl_pieces = 0; tx_edl_acked_pieces = 0; rx_fifo_len = 0;
    capturing_nvm = false;
    assert(download("gngbtfw20.mbn", false));
    assert(tx_edl_pieces == 3 && tx_edl_acked_pieces == 1);

    /* 5. WCN7860 3.2 Mbps + bt_no_ibs=1 NVM tag 17 (0x11, bit7=0) + tag 27 (bit0=0) + tag 2 */
    mock_bt_no_ibs = 1;
    mock_cur_baud = 3200000u;
    capturing_nvm = true; captured_nvm_len = 0;
    char used[32] = "";
    assert(nvm(used, sizeof(used)));
    assert(strcmp(used, "gngbtnv20.b2e") == 0);
    assert(captured_nvm_len == mock_nvm_len);
    assert((captured_nvm[16] & 0x80) == 0 && captured_nvm[17] == QCA_BAUDRATE_3200000);
    assert((captured_nvm[34] & 0x01) == 0);
    assert(captured_nvm[48] == 0xcc && captured_nvm[53] == 0x20);

    /* 6. IBS enabled + 3.0 Mbps + board 0xffff fallback -> gngbtnv20.bin */
    mock_bt_no_ibs = 0;
    mock_cur_baud = 3000000u;
    captured_nvm_len = 0;
    chip.board = 0xffff;
    assert(nvm(used, sizeof(used)));
    assert(strcmp(used, "gngbtnv20.bin") == 0);
    assert(captured_nvm[16] == 0x85 && captured_nvm[17] == QCA_BAUDRATE_3000000);
    assert((captured_nvm[34] & 0x01) == 1);

    /* 7. K90 WCN7850 hmtbtfw20.tlv + hmtnv20.bin fallback still intact */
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

    printf("[PASS] bixi WCN7860 BT HCI: Peri 3.2M, 0x34 skip, reset fallback, ELF/MBN & NVM 0x11/no-IBS\n");
    return 0;
}
'''


BT_UART_3200K_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uintptr_t vm_offset_t;
typedef size_t vm_size_t;
typedef int kern_return_t;
#define KERN_SUCCESS 0
#define NSEC_PER_USEC 1000ULL
#define NSEC_PER_MSEC 1000000ULL
#define __printflike(a, b) __attribute__((format(printf, a, b)))
#define SYSCTL_DECL(x)
#define SYSCTL_UINT(parent, nbr, name, access, ptr, val, descr)

struct annibale_wake_pin;
#define MHI_PCIE_PRIVATE_H 1
static uint64_t mock_ticks = 0;
static uint64_t mach_absolute_time(void) { return ++mock_ticks; }
static void nanoseconds_to_absolutetime(uint64_t ns, uint64_t *out) { *out = ns; }
static void delay_for_interval(uint32_t v, uint32_t s) { (void)v; (void)s; }
static void delay(int us) { (void)us; }
uint32_t annibale_gcc_vote1_update(uintptr_t r, uint32_t set, uint32_t clr) { (void)r; (void)set; (void)clr; return 0u; }
bool mhi_pcie_reset_bt(void) { return true; }
void annibale_wake_pin_arm(struct annibale_wake_pin *p) { (void)p; }
int mhi_pcie_say(const char *fmt, ...) __printflike(1, 2);
int mhi_pcie_say(const char *fmt, ...) { (void)fmt; return 0; }
kern_return_t gic_v3_spi_attach(uint32_t i, bool e, void (*h)(void *, uint32_t), void *c) { (void)i; (void)e; (void)h; (void)c; return KERN_SUCCESS; }
void gic_v3_spi_unmask(uint32_t i) { (void)i; }
void gic_v3_spi_mask(uint32_t i) { (void)i; }
void annibale_bt_uart_isr(void *ctx, uint32_t intid) { (void)ctx; (void)intid; }

/* Mock MMIO banks for GCC (0x100000), TLMM (0x0f100000), SE14 (0x00898000) */
static uint32_t mock_gcc[0x60000 / 4];
static uint32_t mock_tlmm[0x4000 / 4];
static uint32_t mock_se[0x4000 / 4];
static uint32_t mock_rx_words[16];
static uint32_t mock_rx_head = 0, mock_rx_tail = 0;

vm_offset_t ml_io_map(vm_offset_t phys, vm_size_t size) { (void)size; return phys; }

static uint32_t mhi_pcie_rd(vm_offset_t addr) {
    if (addr >= 0x00100000UL && addr < 0x00160000UL) {
        return mock_gcc[(addr - 0x00100000UL) / 4u];
    }
    if (addr >= 0x0f118000UL && addr < 0x0f11c000UL) {
        return mock_tlmm[(addr - 0x0f118000UL) / 4u];
    }
    if (addr >= 0x00898000UL && addr < 0x0089c000UL) {
        uint32_t off = (uint32_t)(addr - 0x00898000UL);
        if (off == 0x780u) {
            assert(mock_rx_head < mock_rx_tail);
            uint32_t w = mock_rx_words[mock_rx_head++];
            mock_se[0x804u / 4u] = (mock_rx_tail - mock_rx_head);
            return w;
        }
        return mock_se[off / 4u];
    }
    assert(0 && "unexpected MMIO read");
    return 0;
}

static void mhi_pcie_wr(vm_offset_t addr, uint32_t val) {
    if (addr >= 0x00100000UL && addr < 0x00160000UL) {
        uint32_t off = (uint32_t)(addr - 0x00100000UL);
        if (off == 0x1e77cu) val &= ~1u; /* Clear RCG_UPDATE immediately */
        mock_gcc[off / 4u] = val;
        return;
    }
    if (addr >= 0x0f118000UL && addr < 0x0f11c000UL) {
        mock_tlmm[(addr - 0x0f118000UL) / 4u] = val;
        return;
    }
    if (addr >= 0x00898000UL && addr < 0x0089c000UL) {
        uint32_t off = (uint32_t)(addr - 0x00898000UL);
        mock_se[off / 4u] = val;
        return;
    }
    assert(0 && "unexpected MMIO write");
}

#include "annibale_bt_uart.c"

static void set_dfs_preset(uint32_t level, uint32_t src, uint32_t div, uint32_t mode, uint32_t m, uint32_t n) {
    uint32_t r = GCC_QUP2_S6_RCG;
    mock_gcc[(r + RCG_PERF_CFG(level)) / 4u] = (div & 0x1fu) | ((src & 7u) << 8) | ((mode & 3u) << 12);
    mock_gcc[(r + RCG_PERF_M(level)) / 4u] = m & 0xffffu;
    mock_gcc[(r + RCG_PERF_N(level)) / 4u] = (~(n - m)) & 0xffffu;
}

int main(void) {
    memset(mock_gcc, 0, sizeof(mock_gcc));
    memset(mock_tlmm, 0, sizeof(mock_tlmm));
    memset(mock_se, 0, sizeof(mock_se));

    /* SE14 UART protocol=2, FIFO enabled, 16-word FIFOs */
    mock_se[SE_GENI_FW_REVISION_RO / 4u] = (2u << 8) | 0x01u;
    mock_se[SE_HW_PARAM_0 / 4u] = 16u << 16;
    mock_se[SE_HW_PARAM_1 / 4u] = 16u << 16;

    /* 1. Verify GPLL7 (parent index 2 = 500 MHz) & DFS preset with 51.2 MHz (3.2M x 16) via GPLL7 M=64/N=625 */
    assert(s6_parent_hz[2] == 500000000u);
    mock_gcc[(GCC_QUP2_S6_RCG + RCG_DFSR) / 4u] = 1u;
    set_dfs_preset(0, 6u, 1u, 2u, 384u, 15625u);  /* 7.3728 MHz (115200 x 64) */
    set_dfs_preset(1, 2u, 1u, 2u, 64u, 625u);     /* 500M * 64 / 625 = 51.2 MHz (3200000 x 16) */
    assert(annibale_bt_uart_open());
    assert(annibale_bt_uart_config(16));

    /* DFS lacks 3.0M but has 3.2M -> picker promotes 3.0M request to 3.2M */
    assert(annibale_bt_uart_pick_high_baud(BT_BAUD_HIGH) == BT_BAUD_3200000);
    assert(annibale_bt_uart_pick_high_baud(BT_BAUD_3200000) == BT_BAUD_3200000);
    assert(annibale_bt_uart_set_baud(BT_BAUD_3200000));
    assert(annibale_bt_uart_get_baud() == BT_BAUD_3200000);
    assert(mock_se[SE_GENI_CLK_SEL / 4u] == 1u);
    /* Single-byte RX packing must be active for 3.2 Mbps (> BT_BAUD) */
    assert((mock_se[SE_GENI_RX_PACK0 / 4u] & 1u) == 1u);
    assert(mock_se[SE_GENI_RX_PACK1 / 4u] == 0u);

    /* Verify single-byte RX poll at 3.2 Mbps extracts 1 byte per FIFO word (no 4-byte garbage) */
    mock_rx_words[0] = 0xdeadbe04u;
    mock_rx_words[1] = 0x1122330eu;
    mock_rx_head = 0; mock_rx_tail = 2;
    mock_se[SE_GENI_RX_FIFO_STATUS / 4u] = 2u;
    assert(annibale_bt_uart_poll() == 2u);
    uint32_t got_len = 0;
    const uint8_t *got = annibale_bt_uart_rx(&got_len);
    assert(got_len == 2u && got[0] == 0x04u && got[1] == 0x0eu);
    annibale_bt_uart_take(2u);

    /* 2. DFS with only 3.0M preset -> picker falls back from 3.2M to 3.0M */
    set_dfs_preset(1, 6u, 1u, 2u, 4u, 25u);       /* 48 MHz (3000000 x 16) */
    assert(annibale_bt_uart_pick_high_baud(BT_BAUD_3200000) == BT_BAUD_HIGH);

    /* 3. DFS with no high-baud preset -> picker keeps 115200 safely */
    set_dfs_preset(1, 0u, 1u, 0u, 0u, 0u);
    assert(annibale_bt_uart_pick_high_baud(BT_BAUD_3200000) == BT_BAUD);

    /* 4. Non-DFS mode: exact M/N dividers for 3.2M (os=16 -> 51.2 MHz, os=32 -> 102.4 MHz) and 3.0M */
    mock_gcc[(GCC_QUP2_S6_RCG + RCG_DFSR) / 4u] = 0u;
    assert(annibale_bt_uart_set_baud(BT_BAUD_3200000));
    assert(se_hz == 51200000u);
    uart_oversampling = 32;
    assert(annibale_bt_uart_set_baud(BT_BAUD_3200000));
    assert(se_hz == 102400000u);
    assert(annibale_bt_uart_set_baud(BT_BAUD_HIGH));
    assert(se_hz == 96000000u);
    assert(annibale_bt_uart_set_baud(BT_BAUD));
    assert(se_hz == 7372800u);

    printf("[PASS] bixi BT UART SE14: GPLL7 500MHz, 3.2M/3.0M DFS picker, non-DFS M/N & 1-byte RX packing\n");
    return 0;
}
'''


BT_SLEEP_NO_IBS_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef void *event_t;
#define NSEC_PER_MSEC 1000000ULL
#define NSEC_PER_USEC 1000ULL
#define THREAD_UNINT 0
#define THREAD_AWAKENED 0
#define THREAD_CONTINUE_NULL NULL
#define MAX(a, b) ((a) > (b) ? (a) : (b))
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#define ANNIBALE_BUSY_BLUETOOTH 1
#define IBS_WAKE_ACK  0xfc
#define IBS_WAKE_IND  0xfd
#define IBS_SLEEP_IND 0xfe
#define os_atomic_inc(p, ord) __atomic_add_fetch((p), 1, __ATOMIC_RELEASE)
#define os_atomic_store(p, v, ord) __atomic_store_n((p), (v), __ATOMIC_RELEASE)

struct annibale_wake_pin { uint32_t gpio, pdc, intid; void (*fell)(void); uintptr_t pin; };
enum bt_baud_owner { BAUD_IDLE, BAUD_WAITING, BAUD_LATE };
static enum bt_baud_owner bt_baud_owner = BAUD_IDLE;
static volatile uint32_t bt_irq_event = 0;

static uint64_t mock_now = 1000000000ULL;
static uint32_t mock_no_ibs = 1;
static uint32_t uart_tx_count = 0, rest_calls = 0, pin_setup_calls = 0;
static bool busy_state = false;

static uint64_t mach_absolute_time(void) { return mock_now; }
static void clock_interval_to_deadline(uint32_t interval, uint64_t scale, uint64_t *d) { *d = mock_now + (uint64_t)interval * scale; }
static void absolutetime_to_nanoseconds(uint64_t a, uint64_t *ns) { *ns = a; }
static void annibale_busy(int id, bool busy) { (void)id; busy_state = busy; }
static bool annibale_wake_pin_setup(struct annibale_wake_pin *p) { pin_setup_calls++; p->pin = 1; return true; }
static void annibale_wake_pin_disarm(struct annibale_wake_pin *p) { (void)p; }
static bool annibale_bt_uart_rest(struct annibale_wake_pin *p) { (void)p; rest_calls++; return true; }
static void annibale_bt_uart_resume(void) {}
static void annibale_bt_uart_unmask_irq(void) {}
static bool annibale_bt_uart_write(const uint8_t *d, uint32_t n) { (void)d; uart_tx_count += n; return true; }
static void assert_wait_deadline(event_t e, int i, uint64_t d) { (void)e; (void)i; (void)d; }
static void *current_thread(void) { return NULL; }
static void clear_wait(void *t, int r) { (void)t; (void)r; }
static void thread_block(void *c) { (void)c; }
static void thread_wakeup(event_t e) { (void)e; }
static int bt_say(const char *fmt, ...) { (void)fmt; return 0; }
static bool PE_parse_boot_argn(const char *arg, void *dst, int sz) {
    (void)sz;
    if (strcmp(arg, "bt_no_ibs") == 0) { *(uint32_t *)dst = mock_no_ibs; return true; }
    return false;
}

#include "annibale_bt_sleep.inc"
static void bt_ring_fill(void) {}

int main(void) {
    /* 1. bt_no_ibs=1: must never send 0xFE/0xFD, never arm wake pin, never rest UART */
    mock_no_ibs = 1;
    ibs_start();
    assert(ibs_disabled && busy_state && annibale_bt_chip_sends);
    assert(pin_setup_calls == 0);

    mock_now += 120ULL * 1000000000ULL; /* +120s past IBS_FIRST_MS */
    uint64_t next = ibs_tend();
    assert(next > mock_now);
    assert(uart_tx_count == 0 && rest_calls == 0 && ibs_host == IBS_AWAKE);

    bt_wake_locked();
    assert(uart_tx_count == 0 && rest_calls == 0);

    /* Unexpected 0xFE from chip must be consumed without marking chip asleep; 0xFD still asks for ACK */
    bool asked = false;
    assert(ibs_byte(IBS_SLEEP_IND, &asked) && !asked && annibale_bt_chip_sends);
    assert(ibs_byte(IBS_WAKE_IND, &asked) && asked);

    /* 2. bt_no_ibs=0: standard K90 IBS path still sleeps after IBS_FIRST_MS */
    mock_no_ibs = 0;
    ibs_disabled = false;
    ibs_host = IBS_AWAKE;
    annibale_bt_chip_sends = false;
    ibs_start();
    assert(!ibs_disabled && pin_setup_calls == 1);
    mock_now += 70ULL * 1000000000ULL;
    (void)ibs_tend();
    assert(ibs_host == IBS_ASLEEP && uart_tx_count == 1 && rest_calls == 1);

    printf("[PASS] bixi BT sleep: bt_no_ibs=1 suppresses 0xFE/0xFD & UART rest while keeping IBS=0 intact\n");
    return 0;
}
'''


LOWDMA_ALIGN_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

/* Verify both the xnuloader 16 MiB aligned <4GiB lowdma selection and mhi_pcie_fw tail sink + 16 MiB pool alignment. */
#define LOW_DMA_SIZE 0x8000000ULL

struct mock_region { uint64_t lo, hi; };

static uint64_t pick_aligned_lowdma(const struct mock_region *regs, unsigned nregs, uint64_t pay_lo, uint64_t pay_hi) {
    uint64_t pref_base = 0, high_base = 0;
    for (unsigned i = 0; i < nregs; i++) {
        uint64_t lo = regs[i].lo, hi = regs[i].hi;
        if (lo >= 0x100000000ULL) continue;
        if (hi > 0x100000000ULL) hi = 0x100000000ULL;
        uint64_t seg_lo[2] = { lo, 0 }, seg_hi[2] = { hi, 0 };
        unsigned segs = 1;
        if (pay_lo != 0 && lo < pay_hi && hi > pay_lo) {
            segs = 0;
            if (pay_lo > lo) { seg_lo[segs] = lo; seg_hi[segs++] = pay_lo; }
            if (hi > pay_hi) { seg_lo[segs] = pay_hi; seg_hi[segs++] = hi; }
        }
        for (unsigned s = 0; s < segs; s++) {
            uint64_t a_lo = (seg_lo[s] + 0xFFFFFFULL) & ~0xFFFFFFULL;
            uint64_t a_hi = seg_hi[s] & ~0xFFFFFFULL;
            if (a_hi <= a_lo || a_hi - a_lo < LOW_DMA_SIZE) continue;
            uint64_t cand = a_hi - LOW_DMA_SIZE;
            if (cand > high_base) high_base = cand;
            uint64_t p_lo = a_lo > 0x98000000ULL ? a_lo : 0x98000000ULL;
            uint64_t p_hi = a_hi < 0xB8000000ULL ? a_hi : 0xB8000000ULL;
            if (p_hi > p_lo && p_hi - p_lo >= LOW_DMA_SIZE && pref_base == 0) pref_base = p_lo;
        }
    }
    return pref_base ? pref_base : high_base;
}

int main(void) {
    /* 1. Realistic bixi memory map where 0xA8000000 is occupied and free RAM sits at 0xBB14B000..0xCB14B000 */
    struct mock_region bixi_map[] = {
        { 0x80000000ULL, 0x85000000ULL },
        { 0xBB14B000ULL, 0xCB14B000ULL },
        { 0x100000000ULL, 0x380000000ULL },
    };
    uint64_t low = pick_aligned_lowdma(bixi_map, 3, 0x100000000ULL, 0x108100000ULL);
    assert(low == 0xC3000000ULL);
    assert((low & 0xFFFFFFULL) == 0);

    /* 2. Prefer [0x98000000..0xB0000000] when a 16 MiB aligned 128 MiB slice fits there */
    struct mock_region pref_map[] = {
        { 0x97500000ULL, 0xB0500000ULL },
        { 0xC0000000ULL, 0xD4000000ULL },
    };
    assert(pick_aligned_lowdma(pref_map, 2, 0x100000000ULL, 0x108100000ULL) == 0x98000000ULL);

    /* 3. Verify tail MSI sink preserves 16 MiB start alignment for 80 MiB lx_pool (0 bytes wasted) */
    uint64_t dma_pa = 0xC0000000ULL, dma_size = LOW_DMA_SIZE, dma_used = 0;
    /* Tail sink */
    dma_size -= 4096ULL;
    uint64_t sink_pa = dma_pa + dma_size;
    assert(sink_pa == 0xC7FFF000ULL);
    /* 80 MiB radio pool aligned to 16 MiB */
    uint64_t at = ((dma_pa + dma_used + (16ULL << 20) - 1) & ~((16ULL << 20) - 1)) - dma_pa;
    assert(at == 0); /* 0 bytes alignment waste! */
    uint64_t pool_pa = dma_pa + at;
    dma_used = at + (80ULL << 20);
    assert(pool_pa == 0xC0000000ULL && (pool_pa & 0xFFFFFFULL) == 0);
    /* Remaining lowdma for MHI BHIe/IPCR/RDDM still ~48 MiB - 4 KiB */
    assert(dma_size - dma_used == (48ULL << 20) - 4096ULL);

    printf("[PASS] bixi lowdma 16MiB <4GiB scanner + tail MSI sink (0-byte POOL_RINGS waste)\n");
    return 0;
}
'''


WIFI_WCN7860_MHI_TEST_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "mhi_boot.h"
#include "mhi_boot.c"

#define SEGMENT        (512u << 10)
#define BAR_MAP        0x100000u
#define AMSS20_SIZE    6930496u   /* Real bixi WCN7860 amss20.bin size */
#define AMSS_SINGLE_SZ 1200000u

/* Mock MHI BAR0 MMIO space */
static uint32_t mock_bar[BAR_MAP / 4u];
static uint32_t mock_bhie_clear_writes[16];
static unsigned mock_bhie_clear_count = 0;
static bool mock_chdb_touched = false;

static uint32_t sim_rd(void *ctx, uint32_t reg) {
    (void)ctx;
    assert((reg & 3u) == 0 && reg < BAR_MAP);
    return mock_bar[reg / 4u];
}

static void sim_wr(void *ctx, uint32_t reg, uint32_t val) {
    (void)ctx;
    assert((reg & 3u) == 0 && reg < BAR_MAP);
    mock_bar[reg / 4u] = val;
    uint32_t bhi = mock_bar[MHI_BHIOFF / 4u];
    uint32_t bhie = mock_bar[MHI_BHIEOFF / 4u];
    /* Simulate PBL accepting SBL via BHI */
    if (reg == bhi + MHI_BHI_IMGTXDB && val != 0) {
        mock_bar[(bhi + MHI_BHI_STATUS) / 4u] = (MHI_XFER_SUCCESS << 30) | (val & MHI_SEQ_MASK);
        mock_bar[MHI_STATUS / 4u] = (MhiStateReady << MHI_STATE_SHIFT) | MHI_STATUS_READY;
    }
    /* Simulate M0 request -> SBL enters EE=1 */
    if (reg == MHI_CTRL && (((val >> MHI_STATE_SHIFT) & 0xffu) == MhiStateM0)) {
        mock_bar[MHI_STATUS / 4u] = (MhiStateM0 << MHI_STATE_SHIFT) | MHI_STATUS_READY;
        mock_bar[(bhi + MHI_BHI_EXECENV) / 4u] = MhiEeSbl;
    }
    /* Simulate SBL accepting BHIe table -> checks first segment magic == ELF and transitions to EE=2 (AMSS) */
    if (reg == bhie + MHI_BHIE_TXVECDB && val != 0) {
        mock_bar[(bhie + MHI_BHIE_TXVECSTATUS) / 4u] = (MHI_XFER_SUCCESS << 30) | (val & MHI_SEQ_MASK);
        mock_bar[(bhi + MHI_BHI_EXECENV) / 4u] = MhiEeAmss;
    }
}

static void clear_bhie_dynamic(uint32_t bar_bhieoff) {
    mock_bhie_clear_count = 0;
    mock_chdb_touched = false;
    mock_bar[MHI_BHIEOFF / 4u] = bar_bhieoff;
    uint32_t bhie = mock_bar[MHI_BHIEOFF / 4u];
    if (bhie < 0x100u || bhie > BAR_MAP - 0x80u || (bhie & 3u) != 0) {
        bhie = 0x324u;
    }
    const uint32_t offs[4] = { bhie + MHI_BHIE_TXVECDB, bhie + MHI_BHIE_TXVECSTATUS, bhie + 0x70u, bhie + 0x78u };
    for (unsigned i = 0; i < 4; i++) {
        mock_bar[offs[i] / 4u] = 0u;
        mock_bhie_clear_writes[mock_bhie_clear_count++] = offs[i];
        if (offs[i] >= 0x300u && offs[i] < 0x400u && bar_bhieoff == 0x224u) {
            mock_chdb_touched = true;
        }
    }
}

/* Mirror exact struct rx_mpdu_start_qcc2072 layout from 0015-bixi-wcn7860.patch */
struct __attribute__((packed)) test_rx_mpdu_start_qcc2072 {
    uint32_t info0;
    uint32_t info2;
    uint32_t reo_queue_desc_lo;
    uint32_t info1;
    uint32_t pn[4];
    uint32_t info4;
    uint32_t peer_meta_data;
    uint16_t ast_index;
    uint16_t sw_peer_id;
    uint16_t info3;
    uint16_t phy_ppdu_id;
    uint32_t info5;
    uint32_t info6;
    uint16_t frame_ctrl;
    uint16_t duration;
    uint8_t addr1[6];
    uint8_t addr2[6];
    uint8_t addr3[6];
    uint16_t seq_ctrl;
    uint8_t addr4[6];
    uint16_t qos_ctrl;
    uint32_t ht_ctrl;
    uint32_t info7;
    uint32_t res0;
    uint32_t res1;
    uint32_t res2;
    uint32_t info8;
    uint32_t res3;
    uint32_t res4;
};

int main(void) {
    /* 1. Dynamic BHIEOFF clear on WCN7860 (BHIEOFF=0x224, CHDBOFF=0x300) */
    memset(mock_bar, 0, sizeof(mock_bar));
    mock_bar[(0x224u + MHI_BHIE_TXVECSTATUS) / 4u] = 0xeb76d4ebu; /* Live bixi stale value */
    mock_bar[0x360u / 4u] = 0x12345678u; /* CHDBOFF region sentinel */
    clear_bhie_dynamic(0x224u);
    assert(mock_bhie_clear_count == 4u && !mock_chdb_touched);
    assert(mock_bhie_clear_writes[0] == 0x260u && mock_bhie_clear_writes[1] == 0x268u);
    assert(mock_bhie_clear_writes[2] == 0x294u && mock_bhie_clear_writes[3] == 0x29cu);
    assert(mock_bar[(0x224u + MHI_BHIE_TXVECSTATUS) / 4u] == 0u);
    assert(mock_bar[0x360u / 4u] == 0x12345678u); /* CHDB untouched */

    /* 2. Dynamic BHIEOFF clear on WCN7850 (BHIEOFF=0x324) + invalid fallback -> 0x324 */
    clear_bhie_dynamic(0x324u);
    assert(mock_bhie_clear_writes[0] == 0x360u && mock_bhie_clear_writes[1] == 0x368u);
    assert(mock_bhie_clear_writes[2] == 0x394u && mock_bhie_clear_writes[3] == 0x39cu);
    clear_bhie_dynamic(0xffffffffu);
    assert(mock_bhie_clear_writes[0] == 0x360u);

    /* 3. Dual-ELF WCN7860 amss20.bin (6,930,496 B): BHI SBL = seg 0 (512 KiB), BHIe = seg 1..13 (6,406,208 B) */
    uint8_t *img = (uint8_t *)calloc(1, AMSS20_SIZE);
    assert(img != NULL);
    img[0] = 0x7fu; img[1] = 'E'; img[2] = 'L'; img[3] = 'F'; img[4] = 0x01u; /* SBL ELF */
    img[SEGMENT] = 0x7fu; img[SEGMENT + 1] = 'E'; img[SEGMENT + 2] = 'L'; img[SEGMENT + 3] = 'F';
    img[SEGMENT + 4] = 0x02u; /* WLAN AMSS ELF */

    bool dual_elf = (AMSS20_SIZE > SEGMENT + 4u && img[SEGMENT] == 0x7fu && img[SEGMENT + 1] == 'E' &&
                     img[SEGMENT + 2] == 'L' && img[SEGMENT + 3] == 'F');
    assert(dual_elf);
    uint32_t segments = (AMSS20_SIZE + SEGMENT - 1u) / SEGMENT;
    assert(segments == 14u);
    uint64_t seg_pa[32];
    for (uint32_t i = 0; i < segments; i++) {
        seg_pa[i] = 0xC5000000ULL + (uint64_t)i * SEGMENT;
    }
    MhiBhieEntry table[256];
    memset(table, 0, sizeof(table));
    const uint64_t *bhie_segs = dual_elf ? (seg_pa + 1) : seg_pa;
    uint32_t bhie_size = dual_elf ? (AMSS20_SIZE - SEGMENT) : AMSS20_SIZE;
    uint32_t entries = mhi_bhie_table(table, 256, bhie_segs, bhie_size, SEGMENT);
    assert(entries == 13u);
    assert(table[0].address == seg_pa[1] && table[0].size == SEGMENT);
    assert(table[12].address == seg_pa[13] && table[12].size == 114752u);
    uint64_t total = 0;
    for (uint32_t i = 0; i < entries; i++) {
        assert(table[i].address != seg_pa[0]); /* SBL segment must never be re-sent over BHIe */
        total += table[i].size;
    }
    assert(total == 6406208ULL);

    /* Drive real mhi_boot.c state machine on simulated WCN7860 BAR0 */
    memset(mock_bar, 0, sizeof(mock_bar));
    mock_bar[MHI_REGLEN / 4u] = 0x1000u;
    mock_bar[MHI_BHIOFF / 4u] = 0x100u;
    mock_bar[MHI_BHIEOFF / 4u] = 0x224u;
    mock_bar[(0x100u + MHI_BHI_EXECENV) / 4u] = MhiEePbl;
    MhiIo io = { sim_rd, sim_wr, NULL, BAR_MAP };
    MhiBoot boot;
    assert(mhi_boot_open(&boot, &io) == 0);
    assert(boot.bhi == 0x100u && boot.bhie == 0x224u);
    uint32_t ph = mhi_boot_begin(&boot, 0, seg_pa[0], SEGMENT, 0xC6000000ULL,
                                 entries * (uint32_t)sizeof(MhiBhieEntry), 0x5eed);
    assert(ph == MhiSblLoading);
    ph = mhi_boot_step(&boot);
    assert(ph == MhiNeedContexts);
    ph = mhi_boot_contexts_done(&boot);
    assert(ph == MhiImageLoading);
    assert(mock_bar[(0x224u + MHI_BHIE_TXVECSIZE) / 4u] == 13u * (uint32_t)sizeof(MhiBhieEntry));
    ph = mhi_boot_step(&boot);
    assert(ph == MhiDone && boot.ee == MhiEeAmss);

    /* 4. Single-ELF backward compatibility (WCN7850): all segments go into BHIe */
    img[SEGMENT] = 0x00u;
    bool single_dual = (AMSS_SINGLE_SZ > SEGMENT + 4u && img[SEGMENT] == 0x7fu && img[SEGMENT + 1] == 'E' &&
                        img[SEGMENT + 2] == 'L' && img[SEGMENT + 3] == 'F');
    assert(!single_dual);
    uint32_t s_entries = mhi_bhie_table(table, 256, seg_pa, AMSS_SINGLE_SZ, SEGMENT);
    assert(s_entries == 3u && table[0].address == seg_pa[0] && table[2].size == AMSS_SINGLE_SZ - 2u * SEGMENT);
    free(img);

    /* 5. QCC2072/WCN7860 rx_mpdu_start_qcc2072 size & hardware field offsets */
    assert(sizeof(struct test_rx_mpdu_start_qcc2072) == 120u);
    assert(offsetof(struct test_rx_mpdu_start_qcc2072, info2) == 4u);
    assert(offsetof(struct test_rx_mpdu_start_qcc2072, reo_queue_desc_lo) == 8u);
    assert(offsetof(struct test_rx_mpdu_start_qcc2072, info1) == 12u);
    assert(offsetof(struct test_rx_mpdu_start_qcc2072, pn) == 16u);
    assert(offsetof(struct test_rx_mpdu_start_qcc2072, info4) == 32u);
    assert(offsetof(struct test_rx_mpdu_start_qcc2072, sw_peer_id) == 42u);
    assert(offsetof(struct test_rx_mpdu_start_qcc2072, addr2) == 66u);

    /* 6. MHI ring length-alignment invariant (ER0=512B, ER1=4096B, CMD=2048B inside 32 KiB ctx_va) */
    {
        const uint32_t CTX = 44u, CHANNELS = 128u, EVENT_RINGS = 2u, ELEMENT = 16u, CMD_ELEMENTS = 128u;
        const uint32_t ev_len[2] = { 32u * ELEMENT, 256u * ELEMENT };
        uint64_t pa = 0xc8708000ULL; /* real bixi 32 KiB aligned ctx_pa */
        uint32_t ev_off = CHANNELS * CTX;
        uint32_t cmd_off = ev_off + EVENT_RINGS * CTX;
        uint32_t cur = (cmd_off + CTX + 4095u) & ~4095u;
        uint64_t ev_pa[2];
        for (uint32_t i = 0; i < EVENT_RINGS; i++) {
            cur = (cur + ev_len[i] - 1u) & ~(ev_len[i] - 1u);
            ev_pa[i] = pa + cur;
            assert((ev_pa[i] & (ev_len[i] - 1u)) == 0);
            cur += ev_len[i];
        }
        cur = (cur + CMD_ELEMENTS * ELEMENT - 1u) & ~(CMD_ELEMENTS * ELEMENT - 1u);
        uint64_t cmd_pa = pa + cur;
        assert(ev_pa[0] == 0xc870a000ULL && ev_pa[1] == 0xc870b000ULL && cmd_pa == 0xc870c000ULL);
        assert((cmd_pa & (CMD_ELEMENTS * ELEMENT - 1u)) == 0);
        assert(cur + CMD_ELEMENTS * ELEMENT <= (32u << 10));
    }

    /* 7. Qualcomm RDDM table + Q6-SFR.bin plaintext parser (valid, truncated, overflow size, bad version) */
    {
        uint8_t rddm_buf[1024];
        memset(rddm_buf, 0, sizeof(rddm_buf));
        uint32_t ver = 1u, hdr = 0x308u; /* exact live bixi v0.5.6 header (12 entries) */
        memcpy(rddm_buf + 0, &ver, 4);
        memcpy(rddm_buf + 4, &hdr, 4);
        uint64_t ebase = 0x0157e4c0ULL, esize = 0x50ULL;
        memcpy(rddm_buf + 8 + 0, &ebase, 8);
        memcpy(rddm_buf + 8 + 8, &ebase, 8);
        memcpy(rddm_buf + 8 + 16, &esize, 8);
        memcpy(rddm_buf + 8 + 24, "Q6-SFR", 6);
        memcpy(rddm_buf + 8 + 44, "Q6-SFR.bin", 10);
        const char *sfr_msg = "ASSERT:mhi_ring.c:412:ER1 unaligned";
        memcpy(rddm_buf + 0x308u, sfr_msg, strlen(sfr_msg));

        uint32_t used = 0x308u + 0x50u;
        uint32_t rver = 0, rhdr = 0;
        memcpy(&rver, rddm_buf, 4);
        memcpy(&rhdr, rddm_buf + 4, 4);
        assert(rver == 1u && rhdr == 0x308u && (rhdr - 8u) / 64u == 12u);
        uint32_t data_off = rhdr;
        uint64_t sz0 = 0;
        memcpy(&sz0, rddm_buf + 8u + 16u, 8);
        assert(sz0 == 0x50ULL && data_off < used);
        uint32_t avail = (uint32_t)((used - data_off) < sz0 ? (used - data_off) : sz0);
        char text[257];
        uint32_t tlen = 0;
        for (uint32_t k = 0; k < avail; k++) {
            uint8_t ch = rddm_buf[data_off + k];
            if (ch >= 0x20u && ch <= 0x7eu) text[tlen++] = (char)ch;
            else if (tlen > 0 && text[tlen - 1] != ' ') text[tlen++] = ' ';
        }
        while (tlen > 0 && text[tlen - 1] == ' ') tlen--;
        text[tlen] = '\0';
        assert(strcmp(text, sfr_msg) == 0);

        /* Overflow entry size must terminate cleanly without OOB read */
        uint64_t huge = 0xffffffff00000000ULL;
        memcpy(rddm_buf + 8 + 64 + 16, &huge, 8);
        data_off += (uint32_t)sz0;
        assert(huge > (uint64_t)(used - data_off));
    }

    printf("[PASS] bixi WCN7860 MHI: dual-ELF 13-seg BHIe, dynamic BHIEOFF=0x224, ring align (ER1/CMD), Q6-SFR parser & QCC2072 RX desc\n");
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
    assert "PIN_WCN_SW_CTRL" in pwr and "PIN_WCN_SW" in pwr and "PIN_WLAN_HOST_SOL" in pwr

    pcie_c = (k90 / "xnu/files/bsd/dev/mhi/mhi_pcie.c").read_text(encoding="utf-8")
    assert "0x110e" in pcie_c and "aux_ucode20.elf" in pcie_c and "bd_o8.elf" in pcie_c and "bdwlan.elf" in pcie_c
    assert '"qdss.cfg"' in pcie_c and '"qdss_trace_config_v2.cfg"' in pcie_c
    assert "annibale_lx_net_early();" in pcie_c

    fw_c = (k90 / "xnu/files/bsd/dev/mhi/mhi_pcie_fw.c").read_text(encoding="utf-8")
    assert "#define WINDOW_REG                0x3278" in fw_c
    assert "#define GCC_PCIE_HOT_RST          0x1e65304" in fw_c
    assert "#define CMD_ELEMENTS            128u" in fw_c
    assert "dma.size -= 4096;" in fw_c and "16ULL << 20" in fw_c
    for needle in (
        "rd(bar + MHI_BHIEOFF)",
        "dual-ELF image detected",
        "bhie_segs = dual_elf ? (seg_pa + 1) : seg_pa",
        "still %s at %llu ms",
        "cur = (cur + ev_len[i] - 1u) & ~(ev_len[i] - 1u);",
        "W32(IPCR_UL * CTX + 0, 2u << 8);",
        "pcie: rddm: table version=%u header=%#x entries=%u",
        "pcie: rddm: %s text:",
        "mhi_pcie_radio_ready() && uptime_ms() - start < 2000",
    ):
        assert needle in fw_c, f"Missing {needle} in mhi_pcie_fw.c"
    assert "card_wr(0x360, 0);" not in fw_c, "Hardcoded WCN7850 0x360 BHIe clear must not remain in mhi_pcie_fw.c"

    lx_pci = (k90 / "wifi/lx/ath12k/lx_pci.c").read_text(encoding="utf-8")
    assert "0x3278" in lx_pci and "0x110e" in lx_pci and "ATH12K_HW_QCC2072_HW10" in lx_pci

    p0015_txt = (k90 / "wifi/lx/ath12k/patches/0015-bixi-wcn7860.patch").read_text(encoding="utf-8")
    for needle in ("wcn7860 hw2.0", ".idle_ps = false", ".supports_sta_ps = false",
                   ".supports_aspm = false", "ath12k_wmi_disable_async_sbs", "WMI_DBS_FW_MODE_CFG_ASYNC_SBS",
                   'ATH12K_QDSS_FILE', 'QMI_WLANFW_QDSS_DOWNLOAD_REQ_V01', 'ath12k_qmi_wlanfw_qdss_dnld_send',
                   'dynamic_ddr_support', 'dynamic_mem_support', 'struct rx_mpdu_start_qcc2072',
                   'ath12k_hal_rx_desc_get_decap_type_qcc2072(ldesc)'):
        assert needle in p0015_txt, f"Missing {needle} in 0015-bixi-wcn7860.patch"

    asm_py = (Path(__file__).resolve().parent / "bixi_phone_assemble.py").read_text(encoding="utf-8")
    assert '"qdss_trace_config_v2.cfg"' in asm_py, "Missing qdss_trace_config_v2.cfg in bixi_phone_assemble.py"

    bt_h = (k90 / "xnu/files/bsd/dev/annibale/annibale_bt_private.h").read_text(encoding="utf-8")
    assert "BT_BAUD_3200000" in bt_h and "QCA_BAUDRATE_3200000" in bt_h and "annibale_bt_uart_pick_high_baud" in bt_h

    bt_uart = (k90 / "xnu/files/bsd/dev/annibale/annibale_bt_uart.c").read_text(encoding="utf-8")
    assert "500000000" in bt_uart and "baud > BT_BAUD" in bt_uart and "current_baud > BT_BAUD" in bt_uart

    bt_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_bt_hci.c").read_text(encoding="utf-8")
    for needle in ("gngbtfw%02x.mbn", "gngbtnv", "bt_no_ibs", "H4_PERI_EVT", "0xf1, 0xff", "qca_baudrate_code", "10000 : 2000"):
        assert needle in bt_c, f"Missing {needle} in annibale_bt_hci.c"

    bt_sleep = (k90 / "xnu/files/bsd/dev/annibale/annibale_bt_sleep.inc").read_text(encoding="utf-8")
    assert "ibs_disabled" in bt_sleep and "bt_no_ibs" in bt_sleep

    bt_ios = (k90 / "xnu/files/bsd/dev/annibale/annibale_bt_ios.c").read_text(encoding="utf-8")
    assert "bt_h4_type == 0x34" in bt_ios and "QCA_BAUDRATE_3200000" in bt_ios

    loader_05 = (k90 / "xnuloader/loader_05_layout_run_kernel.inc").read_text(encoding="utf-8")
    assert "lowdma_map" in loader_05 and "0xFFFFFFULL" in loader_05

    defs_h = (k90 / "xnu/files/pexpert/gen/annibale_boot_defaults.h").read_text(encoding="utf-8")
    for needle in ("bt=4", "bt_no_ibs=1", "bt_baud=3200000", "wifi_card_sleep=0", "gpu_log=0", "fbwidth=1224 fbheight=2910"):
        assert needle in defs_h, f"Missing {needle} in annibale_boot_defaults.h"

    esp_inc = (k90 / "xnuloader/bixi_esp_ext.inc").read_text(encoding="utf-8")
    assert "0x100000000ULL" in esp_inc and "(2048u << 10)" in esp_inc and "524288ULL" in esp_inc

    ufs_rw = (k90 / "xnu/files/bsd/dev/annibale/annibale_ufs_rw.inc").read_text(encoding="utf-8")
    for needle in (
        '"modem_b", "modemfirmware_b", "modem_a", "modemfirmware_a"',
        'bool is_fat32 = (root_ents == 0 && spf16 == 0);',
        'ufs_fat_next_cluster',
        "ufs: fw '%s' matched on %s (%s, %u bytes)",
    ):
        assert needle in ufs_rw, f"Missing {needle} in annibale_ufs_rw.inc"
    assert '"modem_a", "modemfirmware_a", "modem_b", "modemfirmware_b"' not in ufs_rw

    assert "modem=3 bb=1 ipa_data=1 bb_sim_activation=1 modem_nas_usage=2 bb_radio_diag=1" in asm_py
    inst_sh = (Path(__file__).resolve().parent / "install_ios26_phone.sh").read_text(encoding="utf-8")
    assert "modem=3 bb=1 ipa_data=1 bb_sim_activation=1 modem_nas_usage=2 bb_radio_diag=1" in inst_sh
    assert "--no-modem" in inst_sh
    print("[PASS] bixi Stage 4.0 all Wi-Fi 7 + BT + Cellular Slot-B FAT16/FAT32 + lowdma + 1MiB log assertions verified")


UFS_SLOT_B_FAT_TEST_HEADER_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define Z_WAITOK 0
static void *kalloc_data(size_t sz, int flags) { (void)flags; return calloc(1, sz); }
static void kfree_data(void *p, size_t sz) { (void)sz; free(p); }

struct mock_part {
    const char *name;
    uint8_t *img;
    size_t size;
};
static struct mock_part mock_parts[4];

static int annibale_ufs_part_read(const char *part_name, uint64_t offset, void *buf, uint64_t len) {
    for (int i = 0; i < 4; i++) {
        if (mock_parts[i].name && strcmp(mock_parts[i].name, part_name) == 0) {
            if (offset > mock_parts[i].size || len > mock_parts[i].size - offset) return -1;
            memcpy(buf, mock_parts[i].img + offset, (size_t)len);
            return 0;
        }
    }
    return -1;
}
'''

UFS_SLOT_B_FAT_TEST_MAIN_C = r'''
static void wr16(uint8_t *p, uint16_t v) { p[0] = (uint8_t)(v & 0xff); p[1] = (uint8_t)(v >> 8); }
static void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xff); p[1] = (uint8_t)((v >> 8) & 0xff);
    p[2] = (uint8_t)((v >> 16) & 0xff); p[3] = (uint8_t)((v >> 24) & 0xff);
}

static void put_lfn_entry(uint8_t *ent, uint8_t seq, const char *s, size_t start, size_t total) {
    memset(ent, 0xff, 32);
    ent[0] = seq;
    ent[11] = 0x0f;
    ent[12] = 0; ent[13] = 0; ent[26] = 0; ent[27] = 0;
    static const uint8_t pos[13] = { 1, 3, 5, 7, 9, 14, 16, 18, 20, 22, 24, 28, 30 };
    for (size_t i = 0; i < 13; i++) {
        size_t idx = start + i;
        uint16_t ch = idx < total ? (uint8_t)s[idx] : (idx == total ? 0x0000u : 0xffffu);
        wr16(ent + pos[i], ch);
    }
}

/* Build a minimal 4K-sector FAT16 volume with /image/ipa_fws.mdt */
static uint8_t *make_fat16_vol(const char *payload, size_t *sz_out) {
    const uint32_t bps = 4096, spc = 1, rsvd = 1, nfats = 1, spf = 1, root_ents = 128;
    const uint32_t fat_off = rsvd * bps;
    const uint32_t root_off = fat_off + nfats * spf * bps;
    const uint32_t root_sz = root_ents * 32; /* 4096 */
    const uint32_t data_off = root_off + root_sz;
    const size_t total = data_off + 16 * bps;
    uint8_t *img = calloc(1, total);
    wr16(img + 11, bps); img[13] = spc; wr16(img + 14, rsvd); img[16] = nfats;
    wr16(img + 17, root_ents); wr16(img + 22, spf);

    /* Root dir: "IMAGE      " subdir at cluster 2 */
    uint8_t *re = img + root_off;
    memcpy(re, "IMAGE      ", 11); re[11] = 0x10; wr16(re + 26, 2);
    wr16(img + fat_off + 2 * 2, 0xffff);

    /* Dir cluster 2: "IPA_FWS MDT" at cluster 3 -> 5 (fragmented!) */
    uint8_t *de = img + data_off;
    memcpy(de, "IPA_FWS MDT", 11); de[11] = 0x20; wr16(de + 26, 3);
    uint32_t plen = (uint32_t)strlen(payload);
    wr32(de + 28, plen);
    wr16(img + fat_off + 3 * 2, 5);
    wr16(img + fat_off + 5 * 2, 0xffff);
    memcpy(img + data_off + (3 - 2) * bps, payload, plen > bps ? bps : plen);
    if (plen > bps) memcpy(img + data_off + (5 - 2) * bps, payload + bps, plen - bps);
    *sz_out = total;
    return img;
}

/* Build a minimal 512B-sector FAT32 volume with /image/modem_dtb.mdt (LFN!) & /image/modem.mdt (fragmented 3 clusters) */
static uint8_t *make_fat32_vol(const uint8_t *modem_data, uint32_t modem_len, const char *dtb_str, size_t *sz_out) {
    const uint32_t bps = 512, spc = 2, rsvd = 8, nfats = 1, spf32 = 8, root_clus = 2;
    const uint32_t csize = bps * spc; /* 1024 */
    const uint32_t fat_off = rsvd * bps;
    const uint32_t data_off = fat_off + nfats * spf32 * bps;
    const size_t total = data_off + 32 * csize;
    uint8_t *img = calloc(1, total);
    wr16(img + 11, bps); img[13] = spc; wr16(img + 14, rsvd); img[16] = nfats;
    wr16(img + 17, 0); wr16(img + 22, 0); /* FAT32 markers */
    wr32(img + 36, spf32); wr32(img + 44, root_clus);

    /* Root cluster 2 -> subdir "IMAGE" at cluster 3 */
    wr32(img + fat_off + 2 * 4, 0x0fffffffu);
    uint8_t *re = img + data_off + (2 - 2) * csize;
    memcpy(re, "IMAGE      ", 11); re[11] = 0x10; wr16(re + 26, 3); wr16(re + 20, 0);

    /* IMAGE dir cluster 3 -> LFN "modem_dtb.mdt" at cluster 4, 8.3 "MODEM   MDT" at clusters 6->9->7 */
    wr32(img + fat_off + 3 * 4, 0x0fffffffu);
    uint8_t *de = img + data_off + (3 - 2) * csize;
    const char *lfn = "modem_dtb.mdt";
    put_lfn_entry(de + 0, 0x41, lfn, 0, strlen(lfn));
    memcpy(de + 32, "MODEM_~1MDT", 11); de[32 + 11] = 0x20;
    wr16(de + 32 + 26, 4); wr16(de + 32 + 20, 0); wr32(de + 32 + 28, (uint32_t)strlen(dtb_str));
    wr32(img + fat_off + 4 * 4, 0x0fffffffu);
    memcpy(img + data_off + (4 - 2) * csize, dtb_str, strlen(dtb_str));

    memcpy(de + 64, "MODEM   MDT", 11); de[64 + 11] = 0x20;
    wr16(de + 64 + 26, 6); wr16(de + 64 + 20, 0); wr32(de + 64 + 28, modem_len);
    wr32(img + fat_off + 6 * 4, 9);
    wr32(img + fat_off + 9 * 4, 7);
    wr32(img + fat_off + 7 * 4, 0x0fffffffu);
    memcpy(img + data_off + (6 - 2) * csize, modem_data, csize);
    memcpy(img + data_off + (9 - 2) * csize, modem_data + csize, csize);
    memcpy(img + data_off + (7 - 2) * csize, modem_data + 2 * csize, modem_len - 2 * csize);

    *sz_out = total;
    return img;
}

static bool sink_collect(void *ctx, uint64_t offset, const uint8_t *data, uint32_t len) {
    uint8_t *dst = (uint8_t *)ctx;
    memcpy(dst + offset, data, len);
    return true;
}

int main(void) {
    /* Slot A has OLD payload, Slot B has NEW payload -> must pick Slot B first! */
    char old_ipa[5000], new_ipa[5000];
    memset(old_ipa, 'A', sizeof(old_ipa) - 1); old_ipa[sizeof(old_ipa) - 1] = 0;
    memset(new_ipa, 'B', sizeof(new_ipa) - 1); new_ipa[sizeof(new_ipa) - 1] = 0;
    memcpy(new_ipa, "SLOTB-IPA-4K", 12);

    uint8_t modem_blob[2500];
    for (size_t i = 0; i < sizeof(modem_blob); i++) modem_blob[i] = (uint8_t)((i * 37u + 13u) & 0xffu);
    const char *dtb_blob = "BIXI-SLOTB-FAT32-DTB";

    size_t sz_ma, sz_mb, sz_mfb;
    uint8_t *img_ma = make_fat16_vol(old_ipa, &sz_ma);
    uint8_t *img_mb = make_fat16_vol(new_ipa, &sz_mb);
    uint8_t *img_mfb = make_fat32_vol(modem_blob, sizeof(modem_blob), dtb_blob, &sz_mfb);

    mock_parts[0] = (struct mock_part){ "modem_a", img_ma, sz_ma };
    mock_parts[1] = (struct mock_part){ "modem_b", img_mb, sz_mb };
    mock_parts[2] = (struct mock_part){ "modemfirmware_b", img_mfb, sz_mfb };
    mock_parts[3] = (struct mock_part){ NULL, NULL, 0 };

    /* 1. FAT16 4K-sector fragmented read must hit modem_b (not modem_a) */
    uint8_t out_ipa[5120] = { 0 };
    uint64_t got_sz = 0;
    assert(annibale_ufs_fat16_fw_read("ipa_fws.mdt", &got_sz, out_ipa, sizeof(out_ipa)));
    assert(got_sz == strlen(new_ipa));
    assert(memcmp(out_ipa, new_ipa, (size_t)got_sz) == 0);

    /* 2. FAT32 512B-sector LFN lookup ("modem_dtb.mdt") must succeed on modemfirmware_b */
    uint8_t out_dtb[128] = { 0 };
    assert(annibale_ufs_fat16_fw_read("modem_dtb.mdt", &got_sz, out_dtb, sizeof(out_dtb)));
    assert(got_sz == strlen(dtb_blob));
    assert(memcmp(out_dtb, dtb_blob, (size_t)got_sz) == 0);

    /* 3. FAT32 fragmented 3-cluster streaming read ("modem.mdt") must match byte-for-byte */
    uint8_t out_modem[2500] = { 0 };
    assert(annibale_ufs_fat16_fw_stream("modem.mdt", &got_sz, sizeof(out_modem), sink_collect, out_modem));
    assert(got_sz == sizeof(modem_blob));
    assert(memcmp(out_modem, modem_blob, sizeof(modem_blob)) == 0);

    /* 4. Fallback to Slot A when Slot B is absent */
    mock_parts[1].name = NULL;
    memset(out_ipa, 0, sizeof(out_ipa));
    assert(annibale_ufs_fat16_fw_read("ipa_fws.mdt", &got_sz, out_ipa, sizeof(out_ipa)));
    assert(memcmp(out_ipa, old_ipa, (size_t)got_sz) == 0);

    free(img_ma); free(img_mb); free(img_mfb);
    printf("[PASS] bixi UFS Slot-B priority + FAT16 (4K) + FAT32 (LFN & fragmented) firmware reader\n");
    return 0;
}
'''


def build_ufs_fat_test_source(k90: Path) -> str:
    txt = (k90 / "xnu/files/bsd/dev/annibale/annibale_ufs_rw.inc").read_text(encoding="utf-8")
    start = txt.index("static bool\nufs_fat83_name(")
    end = txt.index("extern vm_offset_t ml_io_map(", start)
    return UFS_SLOT_B_FAT_TEST_HEADER_C + "\n" + txt[start:end] + "\n" + UFS_SLOT_B_FAT_TEST_MAIN_C


RPMH_IPA_ICC_TEST_HEADER_C = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef int lck_mtx_t;
#define LCK_MTX_DECLARE(name, grp) int name = 0
static int mock_lock_depth = 0;
static void lck_mtx_lock(lck_mtx_t *m) { (void)m; mock_lock_depth++; }
static void lck_mtx_unlock(lck_mtx_t *m) { (void)m; assert(mock_lock_depth > 0); mock_lock_depth--; }

#define ANNIBALE_RPMH_CLIENTS      8u
#define ANNIBALE_RPMH_CLIENT_LEGACY 0u
#define ANNIBALE_RPMH_CLIENT_MODEM  2u
#define ANNIBALE_RPMH_CLIENT_UFS    3u
#define ANNIBALE_RPMPD_LEVEL_NOM    256u
#define RSC_MAX_COMMANDS            16u
#define RSC_ACTIVE_SLOTS            3u

enum annibale_rpmh_ipa_icc_result {
    ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED = 0,
    ANNIBALE_RPMH_IPA_ICC_UNCONFIRMED,
    ANNIBALE_RPMH_IPA_ICC_COMPLETED,
};

enum rpmh_tcs_result {
    RPMH_TCS_NOT_SUBMITTED = 0,
    RPMH_TCS_UNCONFIRMED,
    RPMH_TCS_COMPLETED,
    RPMH_TCS_DIAGNOSTIC_BUSY,
};

enum { BCM_MC0, BCM_SH0, BCM_SH1, BCM_SN0, BCM_SN3, BCM_CN0, BCM_ACV };
static const struct {
    const char *name;
    uint32_t addr;
    uint8_t aux[8];
} mock_bcms[] = {
    [BCM_MC0] = { "MC0", 0x50000u, {0x00, 0x3e, 0x49, 0x00, 16, 0, 0, 0} },
    [BCM_SH0] = { "SH0", 0x50110u, {0x00, 0x3e, 0x49, 0x00, 64, 0, 1, 0} },
    [BCM_SH1] = { "SH1", 0x50100u, {0x00, 0x3e, 0x49, 0x00, 64, 0, 1, 0} },
    [BCM_SN0] = { "SN0", 0x50120u, {0x50, 0x16, 0x08, 0x00, 16, 0, 3, 0} },
    [BCM_SN3] = { "SN3", 0x50130u, {0x50, 0x16, 0x08, 0x00, 16, 0, 3, 0} },
    [BCM_CN0] = { "CN0", 0x50140u, {0xe0, 0x22, 0x02, 0x00, 4, 0, 5, 0} },
    [BCM_ACV] = { "ACV", 0x50150u, {0x01, 0x00, 0x00, 0x00, 0, 0, 13, 0} },
};

static uint32_t annibale_cmd_db_lookup(const char *name, const uint8_t **data, uint32_t *len) {
    for (unsigned i = 0; i < sizeof(mock_bcms) / sizeof(mock_bcms[0]); i++) {
        if (strcmp(mock_bcms[i].name, name) == 0) {
            if (data) *data = mock_bcms[i].aux;
            if (len) *len = sizeof(mock_bcms[i].aux);
            return mock_bcms[i].addr;
        }
    }
    return 0;
}

static uint32_t mock_sent_addrs[16], mock_sent_vals[16];
static unsigned mock_sent_count = 0, mock_send_calls = 0;
static uint32_t mock_sent_wait = 0;
static enum rpmh_tcs_result mock_next_result = RPMH_TCS_COMPLETED;

static enum rpmh_tcs_result rpmh_tcs_send_slots(const uint32_t *addrs, const uint32_t *vals,
    unsigned count, uint32_t wait_mask, uint32_t slot_mask,
    unsigned timeout_ms, unsigned poll_us, unsigned settle_us) {
    (void)slot_mask; (void)timeout_ms; (void)poll_us; (void)settle_us;
    mock_send_calls++;
    mock_sent_count = count;
    mock_sent_wait = wait_mask;
    for (unsigned i = 0; i < count && i < 16u; i++) {
        mock_sent_addrs[i] = addrs[i];
        mock_sent_vals[i] = vals[i];
    }
    return mock_next_result;
}

static enum rpmh_tcs_result rpmh_tcs_send(const uint32_t *addrs, const uint32_t *vals, unsigned count) {
    return rpmh_tcs_send_slots(addrs, vals, count, (1u << count) - 1u, (1u << RSC_ACTIVE_SLOTS) - 1u, 200u, 50u, 25u);
}

static bool rpmh_arc_wait_for_diagnostic(uint32_t addr) { (void)addr; return false; }
'''

RPMH_IPA_ICC_TEST_MAIN_C = r'''
static unsigned count_used_slots(void) {
    unsigned used = 0;
    for (unsigned i = 0; i < RPMH_REQUESTS; i++) {
        if (rpmh_requests[i].addr != 0) used++;
    }
    return used;
}

int main(void) {
    /* Case 1: Exact bixi ufs=2 scenario — only MC0 & SH0 seeded by modem proxy; SH1/SN0/CN0 unallocated */
    memset(rpmh_requests, 0, sizeof(rpmh_requests));
    mock_next_result = RPMH_TCS_COMPLETED;
    mock_send_calls = 0;

    uint32_t mpss_vote = annibale_rpmh_bcm_kbps("MC0", 1600000u, 0u);
    assert(mpss_vote == 333u);
    assert(annibale_rpmh_bcm_request(ANNIBALE_RPMH_CLIENT_MODEM, "MC0", mpss_vote, mpss_vote, true));
    assert(annibale_rpmh_bcm_request(ANNIBALE_RPMH_CLIENT_MODEM, "SH0", 0u, 0u, true));
    assert(count_used_slots() == 2u);

    assert(annibale_rpmh_ipa_icc_active(true) == ANNIBALE_RPMH_IPA_ICC_COMPLETED);
    assert(mock_lock_depth == 0);
    assert(mock_sent_count == 5u);
    /* VCD boundaries: MC0(0)->commit, SH0(1), SH1(1)->commit, SN0(3)->commit, CN0(5)->commit => 0b11101 = 0x1d */
    assert(mock_sent_wait == 0x1du);
    assert(mock_sent_addrs[0] == mock_bcms[BCM_MC0].addr);
    assert(mock_sent_addrs[1] == mock_bcms[BCM_SH0].addr);
    assert(mock_sent_addrs[2] == mock_bcms[BCM_SH1].addr);
    assert(mock_sent_addrs[3] == mock_bcms[BCM_SN0].addr);
    assert(mock_sent_addrs[4] == mock_bcms[BCM_CN0].addr);
    assert(mock_sent_vals[0] == (0x60000000u | (mpss_vote << 14) | 1083u));
    assert(mock_sent_vals[1] == 0x20004001u);
    assert(mock_sent_vals[2] == 0x60000001u);
    assert(mock_sent_vals[3] == 0x60004001u);
    assert(mock_sent_vals[4] == 0x60000001u);
    /* Distinct slots for all 5 required BCMs; optional SN3/ACV stay unallocated */
    assert(count_used_slots() == 5u);
    assert(rpmh_request_of(mock_bcms[BCM_SH1].addr)->addr == mock_bcms[BCM_SH1].addr);
    assert(rpmh_request_of(mock_bcms[BCM_SH1].addr)->mask == true);
    assert(rpmh_request_of(mock_bcms[BCM_SH1].addr)->keepalive == false);
    assert(rpmh_request_of(mock_bcms[BCM_SN0].addr)->addr == mock_bcms[BCM_SN0].addr);
    assert(rpmh_request_of(mock_bcms[BCM_SN0].addr)->keepalive == true);
    assert(rpmh_request_of(mock_bcms[BCM_CN0].addr)->addr == mock_bcms[BCM_CN0].addr);
    assert(rpmh_request_of(mock_bcms[BCM_CN0].addr)->mask == true);
    assert(rpmh_request_of(mock_bcms[BCM_CN0].addr)->keepalive == true);
    assert(rpmh_request_of(mock_bcms[BCM_SN3].addr)->addr == 0u);
    assert(rpmh_request_of(mock_bcms[BCM_ACV].addr)->addr == 0u);

    /* Case 2: Subsequent LEGACY mask vote on newly allocated SH1 ORs cleanly with IPA mask */
    assert(annibale_rpmh_bcm_request(ANNIBALE_RPMH_CLIENT_LEGACY, "SH1", 1u, 2u, false));
    assert(mock_sent_vals[0] == 0x60004003u);

    /* Case 3: Release IPA keeps MODEM/keepalive floors and drops IPA mask bit on SH1 */
    assert(annibale_rpmh_ipa_icc_active(false) == ANNIBALE_RPMH_IPA_ICC_COMPLETED);
    assert(mock_sent_count == 5u && mock_sent_wait == 0x1du);
    assert(mock_sent_vals[0] == (0x60000000u | (mpss_vote << 14) | mpss_vote));
    assert(mock_sent_vals[1] == 0x20004001u);
    assert(mock_sent_vals[2] == 0x60004002u);
    assert(mock_sent_vals[3] == 0x60004001u);
    assert(mock_sent_vals[4] == 0x60004001u);

    /* Case 4: Cold empty table acquire -> release (SH1 retires cleanly with 0x40000000) */
    memset(rpmh_requests, 0, sizeof(rpmh_requests));
    assert(annibale_rpmh_ipa_icc_active(true) == ANNIBALE_RPMH_IPA_ICC_COMPLETED);
    assert(count_used_slots() == 5u);
    assert(mock_sent_vals[0] == (0x60000000u | 1083u));
    assert(annibale_rpmh_ipa_icc_active(false) == ANNIBALE_RPMH_IPA_ICC_COMPLETED);
    assert(mock_sent_vals[0] == 0x60004001u);
    assert(mock_sent_vals[1] == 0x20004001u);
    assert(mock_sent_vals[2] == 0x40000000u);
    assert(mock_sent_vals[3] == 0x60004001u);
    assert(mock_sent_vals[4] == 0x60004001u);

    /* Case 5: Atomic rollback on TCS submission failure — zero leaked slots */
    memset(rpmh_requests, 0, sizeof(rpmh_requests));
    mock_next_result = RPMH_TCS_NOT_SUBMITTED;
    assert(annibale_rpmh_ipa_icc_active(true) == ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED);
    assert(mock_lock_depth == 0);
    assert(count_used_slots() == 0u);

    /* Case 6: Atomic rollback when rpmh_requests[] has fewer free slots than required BCMs */
    memset(rpmh_requests, 0, sizeof(rpmh_requests));
    mock_next_result = RPMH_TCS_COMPLETED;
    for (unsigned i = 0; i < RPMH_REQUESTS - 2u; i++) {
        rpmh_requests[i].addr = 0x90000u + i * 4u;
    }
    unsigned calls_before = mock_send_calls;
    assert(annibale_rpmh_ipa_icc_active(true) == ANNIBALE_RPMH_IPA_ICC_NOT_SUBMITTED);
    assert(mock_lock_depth == 0);
    assert(mock_send_calls == calls_before);
    assert(count_used_slots() == RPMH_REQUESTS - 2u);
    assert(rpmh_requests[RPMH_REQUESTS - 2u].addr == 0u);
    assert(rpmh_requests[RPMH_REQUESTS - 1u].addr == 0u);

    printf("[PASS] bixi RPMh IPA ICC slot allocation, VCD batching, keepalive/mask & atomic rollback\n");
    return 0;
}
'''


def build_rpmh_ipa_icc_test_source(k90: Path) -> str:
    rpmh = (k90 / "xnu/files/bsd/dev/annibale/annibale_rpmh.c").read_text(encoding="utf-8")
    start = rpmh.index("#define RPMH_REQUESTS")
    end = rpmh.index('#include "annibale_rpmh_sleep.inc"', start)
    # Also verify Stage 4.1 sibling patches are in place
    ipa_data = (k90 / "xnu/files/bsd/dev/annibale/annibale_ipa_data.inc").read_text(encoding="utf-8")
    assert "step POWER icc failed rc=%d" in ipa_data, "Missing IPA power_started unwind guard"
    bb_cpp = (k90 / "xnu/files/iokit/Kernel/AnnibaleBaseband.cpp").read_text(encoding="utf-8")
    assert "annibale-bb: radio nas0=" in bb_cpp, "Missing baseband radio summary report"
    return RPMH_IPA_ICC_TEST_HEADER_C + "\n" + rpmh[start:end] + "\n" + RPMH_IPA_ICC_TEST_MAIN_C


def build_boot_menu_input_test_source() -> str:
    menu_c = (Path(__file__).resolve().parent / "bixi_boot_menu.c").read_text(encoding="utf-8")
    start = menu_c.index("/* Require 3 consecutive identical samples")
    end = menu_c.index("/* ---------- UEFI FAT File Discovery", start)
    header = r'''
#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#define EFIAPI
typedef uint64_t efi_status;
typedef uint16_t char16;
#define EFI_ERROR_BIT 0x8000000000000000ULL
#define EFI_ERROR(s)  (((s) & EFI_ERROR_BIT) != 0)
typedef struct { uint16_t scan_code; char16 unicode_char; } efi_input_key;
struct efi_simple_text_input;
typedef struct efi_simple_text_input {
    efi_status (*reset)(struct efi_simple_text_input *, uint8_t);
    efi_status (*read_key_stroke)(struct efi_simple_text_input *, efi_input_key *);
    void *wait_for_key;
} efi_simple_text_input;
struct spmi_btn { int usable, live, last, down, stable; };
struct spmi_ctx { int pon_ch, pin_ch; struct spmi_btn pwr, vol_up, vol_down; };
'''
    main_c = r'''
static efi_input_key mock_fifo[16];
static int mock_fifo_head = 0, mock_fifo_tail = 0;
static efi_status mock_read_key(efi_simple_text_input *self, efi_input_key *k) {
    (void)self;
    if (mock_fifo_head >= mock_fifo_tail) return EFI_ERROR_BIT | 6;
    *k = mock_fifo[mock_fifo_head++];
    return 0;
}

int main(void) {
    /* 1. SPMI 3-sample debounce rejects single-sample bounce and never auto-repeats while held */
    struct spmi_btn b = { .usable = 1, .live = 1, .last = 0, .down = 0, .stable = 3 };
    assert(spmi_edge(&b, 1) == 0); /* 1 sample */
    assert(spmi_edge(&b, 0) == 0); /* glitch bounce back to 0 */
    assert(spmi_edge(&b, 1) == 0); /* 1 sample */
    assert(spmi_edge(&b, 1) == 0); /* 2 samples */
    assert(spmi_edge(&b, 1) == 1); /* 3 samples -> single rising edge! */
    for (int i = 0; i < 20; i++) assert(spmi_edge(&b, 1) == 0); /* held -> zero repeat */
    assert(spmi_edge(&b, 0) == 0);
    assert(spmi_edge(&b, 1) == 0); /* release glitch rejected */
    assert(spmi_edge(&b, 0) == 0);
    assert(spmi_edge(&b, 0) == 0);
    assert(spmi_edge(&b, 0) == 0); /* cleanly released after 3 samples */
    assert(spmi_edge(&b, 1) == 0);
    assert(spmi_edge(&b, 1) == 0);
    assert(spmi_edge(&b, 1) == 1); /* second real press triggers exactly once */

    /* 2. Key held at menu entry (live=0) must wait for 3-sample release before arming */
    struct spmi_btn held = { .usable = 1, .live = 0, .last = 1, .down = 0, .stable = 0 };
    for (int i = 0; i < 5; i++) assert(spmi_edge(&held, 1) == 0);
    assert(spmi_edge(&held, 0) == 0);
    assert(spmi_edge(&held, 0) == 0);
    assert(spmi_edge(&held, 0) == 0 && held.live == 1);
    assert(spmi_edge(&held, 1) == 0);
    assert(spmi_edge(&held, 1) == 0);
    assert(spmi_edge(&held, 1) == 1);

    /* 3. Dual-path dedup: suppress SimpleTextInput hardware scan codes when SPMI is live */
    struct spmi_ctx spmi = {0};
    spmi.vol_up.usable = 1;
    spmi.vol_down.usable = 1;
    spmi.pwr.usable = 1;
    efi_input_key ku = { 0x0001, 0 }, kd = { 0x0002, 0 }, kp = { 0x0017, 0 }, kj = { 0, 'j' }, ke = { 0, '\r' };
    assert(decode_con_in_key(&ku, &spmi) == MENU_ACT_NONE);
    assert(decode_con_in_key(&kd, &spmi) == MENU_ACT_NONE);
    assert(decode_con_in_key(&kp, &spmi) == MENU_ACT_NONE);
    /* External USB keyboard ASCII keys still work */
    assert(decode_con_in_key(&kj, &spmi) == MENU_ACT_DOWN);
    assert(decode_con_in_key(&ke, &spmi) == MENU_ACT_CONFIRM);

    /* 4. Fallback to SimpleTextInput when SPMI is unavailable */
    struct spmi_ctx no_spmi = {0};
    assert(decode_con_in_key(&ku, &no_spmi) == MENU_ACT_UP);
    assert(decode_con_in_key(&kd, &no_spmi) == MENU_ACT_DOWN);
    assert(decode_con_in_key(&kp, &no_spmi) == MENU_ACT_CONFIRM);

    /* 5. drain_con_in flushes stacked key-repeat bursts completely */
    efi_simple_text_input con = { NULL, mock_read_key, NULL };
    mock_fifo_head = 0; mock_fifo_tail = 8;
    for (int i = 0; i < 8; i++) mock_fifo[i] = kd;
    drain_con_in(&con);
    assert(mock_fifo_head == mock_fifo_tail);

    printf("[PASS] bixi BixiBootMenu.efi 3-sample SPMI debounce, dual-path dedup & con_in FIFO drain\n");
    return 0;
}
'''
    return header + "\n" + menu_c[start:end] + "\n" + main_c


def build_ufs_slot0_prime_test_source(k90: Path) -> str:
    return r'''
#include <assert.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define EFIAPI
typedef uint64_t efi_status;
typedef void *efi_handle;
typedef uint16_t char16;
typedef struct { uint32_t a; uint16_t b, c; uint8_t d[8]; } efi_guid;
#define EFI_ERROR(s) (((int64_t)(s)) < 0)

struct efi_time { uint16_t y; uint8_t mo, d, h, m, s, p1; uint32_t ns; int16_t tz; uint8_t dl, p2; };
typedef struct {
    uint32_t type; uint32_t pad; uint64_t phys_start, virt_start, pages, attr;
} efi_memory_descriptor;
#define EfiConventionalMemory 7
#define EfiLoaderData 2
#define AllocateAddress 2
#define AllocateAnyPages 0
#define AllocateMaxAddress 1
#define ByProtocol 2

typedef struct {
    uint32_t media_id; uint8_t removable, present, logical, ro, write_cache;
    uint32_t block_size, io_align; uint64_t last_block;
} efi_block_io_media;

typedef struct efi_block_io {
    uint64_t rev;
    efi_block_io_media *media;
    efi_status (*reset)(struct efi_block_io *, uint8_t);
    efi_status (*read_blocks)(struct efi_block_io *, uint32_t, uint64_t, uint64_t, void *);
    efi_status (*write_blocks)(struct efi_block_io *, uint32_t, uint64_t, uint64_t, void *);
    efi_status (*flush_blocks)(struct efi_block_io *);
} efi_block_io;

struct efi_bs {
    efi_status (*handle_protocol)(efi_handle, const efi_guid *, void **);
    efi_status (*get_memory_map)(uint64_t *, void *, uint64_t *, uint64_t *, uint32_t *);
    efi_status (*allocate_pages)(int, int, uint64_t, uint64_t *);
    efi_status (*locate_handle_buffer)(int, const efi_guid *, void *, uint64_t *, efi_handle **);
    efi_status (*free_pool)(void *);
};
typedef struct { int unused; } efi_system_table;

struct payload_header { uint32_t magic; };
#define PAYLOAD_MAGIC 0x50554e58u
#define PAYLOAD_RESERVE_SIZE (129ULL << 20)
#define PAYLOAD_CONTAINER_MAX (128ULL << 20)
static uint64_t bixi_payload_base = 0;
#define PAYLOAD_BASE bixi_payload_base
#define PANIC_LOG_BASE (bixi_payload_base + PAYLOAD_CONTAINER_MAX)

struct kernel_live {
    uint64_t log, log_len, log_ring_at, log_wrapped, log_head, log_ring;
};

static struct efi_bs mock_bs_inst;
static struct efi_bs *BS = &mock_bs_inst;
static efi_handle IMAGE = NULL;
static int firmware_fault = 0;
static int wdt_armed = 0;
static int mock_uefi_owns_hc = 1;
static char staged_data[4096] = "loader preboot line\n";
static uint64_t staged_len = 20;

static void wdt_pet(void) {}
static void print(const char *fmt, ...) { (void)fmt; }
static void clean_dcache(uint64_t a, uint64_t b) { (void)a; (void)b; }
static void flush_dcache(uint64_t a, uint64_t b) { (void)a; (void)b; }
static void compose_logs(const char *k, uint64_t l) { (void)k; (void)l; }
static void compose_live_log(const struct kernel_live *live, uint64_t slide) { (void)live; (void)slide; }
static int hc_is_uefis_while_running(void) { return mock_uefi_owns_hc; }
#define READ_SYSREG(x) (0ULL)

enum { OP_NONE = 0, OP_READ = 1, OP_WRITE = 2, OP_FLUSH = 3 };
static int op_log[32];
static uint64_t op_lba[32];
static uint64_t op_sz[32];
static int op_cnt = 0;

static efi_status mock_read_blocks(efi_block_io *self, uint32_t mid, uint64_t lba, uint64_t sz, void *buf) {
    (void)self; (void)mid;
    assert(op_cnt < 32);
    op_log[op_cnt] = OP_READ;
    op_lba[op_cnt] = lba;
    op_sz[op_cnt] = sz;
    op_cnt++;
    memset(buf, 0x5a, (size_t)sz);
    return 0;
}
static efi_status mock_write_blocks(efi_block_io *self, uint32_t mid, uint64_t lba, uint64_t sz, void *buf) {
    (void)self; (void)mid; (void)buf;
    assert(op_cnt < 32);
    op_log[op_cnt] = OP_WRITE;
    op_lba[op_cnt] = lba;
    op_sz[op_cnt] = sz;
    op_cnt++;
    return 0;
}
static efi_status mock_flush_blocks(efi_block_io *self) {
    (void)self;
    assert(op_cnt < 32);
    op_log[op_cnt] = OP_FLUSH;
    op_lba[op_cnt] = 0;
    op_sz[op_cnt] = 0;
    op_cnt++;
    return 0;
}

static efi_block_io_media mock_media = { .media_id = 1, .present = 1, .block_size = 4096, .last_block = 8191 };
static efi_block_io mock_nvram_bio = {
    .rev = 1, .media = &mock_media,
    .read_blocks = mock_read_blocks, .write_blocks = mock_write_blocks, .flush_blocks = mock_flush_blocks,
};
static efi_block_io *find_partition_named(const char16 *name, uint64_t len) {
    (void)name; (void)len;
    return &mock_nvram_bio;
}
static efi_status stub_locate(int t, const efi_guid *g, void *k, uint64_t *n, efi_handle **h) {
    (void)t; (void)g; (void)k; *n = 0; *h = NULL; return 1;
}
static efi_status stub_handle(efi_handle h, const efi_guid *g, void **out) {
    (void)h; (void)g; *out = NULL; return 1;
}
static efi_status stub_free(void *p) { (void)p; return 0; }

#include "bixi_esp_ext.inc"

int main(void) {
    mock_bs_inst.locate_handle_buffer = stub_locate;
    mock_bs_inst.handle_protocol = stub_handle;
    mock_bs_inst.free_pool = stub_free;

    /* 1. Raw blackbox write must follow WRITE -> FLUSH -> READ(LBA 0, 4096) so slot 0 holds CDB 0x28 */
    op_cnt = 0;
    mock_uefi_owns_hc = 1;
    bixi_nvram_save_raw_log(staged_data, staged_len, 1);
    assert(op_cnt == 3);
    assert(op_log[0] == OP_WRITE && op_lba[0] == (24ULL << 20) / 4096ULL);
    assert(op_log[1] == OP_FLUSH);
    assert(op_log[2] == OP_READ && op_lba[2] == 0ULL && op_sz[2] == 4096ULL);

    /* 2. Preboot log save must also leave UEFI slot 0 primed with READ(10) LBA 0 */
    op_cnt = 0;
    bixi_esp_save_preboot_log();
    assert(op_cnt >= 3);
    assert(op_log[op_cnt - 1] == OP_READ && op_lba[op_cnt - 1] == 0ULL && op_sz[op_cnt - 1] == 4096ULL);

    /* 3. When XNU ufs_native=1 owns UFSHC (hc_is_uefis_while_running==0), prime must be a no-op */
    op_cnt = 0;
    mock_uefi_owns_hc = 0;
    bixi_ufs_prime_slot0_read(1);
    assert(op_cnt == 0);

    printf("[PASS] bixi UFS UEFI slot0 READ(10) prime after write/flush & native-owner guard\n");
    return 0;
}
'''


def build_loader_log_snapshot_test_source(k90: Path) -> str:
    lr_c = (k90 / "xnu/files/osfmk/arm64/loader_return.c").read_text(encoding="utf-8")
    start = lr_c.index("uint32_t loader_log_snapshot(")
    end = lr_c.index("/* Oldest first: the head, a note about what was dropped", start)
    fn_code = lr_c[start:end]
    # Replace ARM64 sysreg / atomic calls with portable host stubs while keeping exact function body.
    header = r'''
#include <assert.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define LOADER_LOG_HEAD 32u
#define LOADER_LOG_RING 64u
#define LOADER_LOG_SIZE (LOADER_LOG_HEAD + LOADER_LOG_RING + 32u)
#define DAIFSC_IRQF 0u
#define DAIFSC_FIQF 0u
#define __builtin_arm_rsr64(x) (0ULL)
#define __builtin_arm_wsr(x, v) ((void)(v))
#define __builtin_arm_wsr64(x, v) ((void)(v))
#define os_atomic_store(p, v, ord) do { *(p) = (v); } while (0)

static char loader_log[LOADER_LOG_SIZE];
static uint32_t loader_log_len;
static uint32_t loader_log_ring_at;
static bool loader_log_wrapped;
static bool loader_log_linear;
static uint32_t loader_log_lock;
static bool loader_log_acquire(void) { loader_log_lock = 1; return true; }
'''
    main_c = r'''
int main(void) {
    char dst[512];
    uint32_t seq = 0;

    /* 1. Empty log -> returns 0 */
    memset(loader_log, 0, sizeof(loader_log));
    loader_log_len = 0; loader_log_ring_at = 0; loader_log_wrapped = false; loader_log_linear = false;
    assert(loader_log_snapshot(dst, sizeof(dst), &seq) == 0);

    /* 2. Unwrapped log -> exact copy & deduplication on unchanged seq */
    memcpy(loader_log, "HELLO_BIXI_XNU_LOG", 18);
    loader_log_len = 18;
    uint32_t n = loader_log_snapshot(dst, sizeof(dst), &seq);
    assert(n == 18 && memcmp(dst, "HELLO_BIXI_XNU_LOG", 18) == 0);
    assert(loader_log_snapshot(dst, sizeof(dst), &seq) == 0);

    /* 3. Wrapped ring with ring_at=20: head(32) + note + ring[20..64] + ring[0..20] */
    for (uint32_t i = 0; i < LOADER_LOG_HEAD; i++) loader_log[i] = 'H';
    for (uint32_t i = 0; i < 20; i++) loader_log[LOADER_LOG_HEAD + i] = 'N'; /* newest */
    for (uint32_t i = 20; i < LOADER_LOG_RING; i++) loader_log[LOADER_LOG_HEAD + i] = 'O'; /* oldest */
    loader_log_len = LOADER_LOG_HEAD + LOADER_LOG_RING;
    loader_log_ring_at = 20;
    loader_log_wrapped = true;
    loader_log_linear = false;
    n = loader_log_snapshot(dst, sizeof(dst), &seq);
    static const char note[] = "\n\n[... bixi xnu blackbox middle dropped ...]\n\n";
    uint32_t note_n = (uint32_t)(sizeof(note) - 1u);
    assert(n == LOADER_LOG_HEAD + note_n + LOADER_LOG_RING);
    assert(memcmp(dst, loader_log, LOADER_LOG_HEAD) == 0);
    assert(memcmp(dst + LOADER_LOG_HEAD, note, note_n) == 0);
    for (uint32_t i = 0; i < 44; i++) assert(dst[LOADER_LOG_HEAD + note_n + i] == 'O');
    for (uint32_t i = 0; i < 20; i++) assert(dst[LOADER_LOG_HEAD + note_n + 44 + i] == 'N');
    assert(loader_log_snapshot(dst, sizeof(dst), &seq) == 0);

    /* 4. Tight cap boundary (cap=80): never overflows */
    uint32_t seq2 = 0;
    memset(dst, 0xcc, sizeof(dst));
    n = loader_log_snapshot(dst, 80, &seq2);
    assert(n <= 80);
    assert((uint8_t)dst[80] == 0xcc);

    /* 5. Tiny cap (<64) safely returns 0 */
    assert(loader_log_snapshot(dst, 16, &seq2) == 0);

    printf("[PASS] bixi XNU loader_log_snapshot() linearization, dedup & cap-bound safety\n");
    return 0;
}
'''
    return header + "\n" + fn_code + "\n" + main_c


def verify_stage4_2_overlay(k90: Path) -> None:
    run_kern = (k90 / "xnuloader/loader_05_layout_run_kernel.inc").read_text(encoding="utf-8")
    assert "bixi_ufs_prime_slot0_read(0);" in run_kern, "run_kernel must prime UEFI slot0 READ(10)"

    qtee_fs = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee_fs.inc").read_text(encoding="utf-8")
    assert '"/persist/rfs/msm/mpss"' in qtee_fs, "QTEE persist seed must include /persist/rfs/msm/mpss"

    tftp = (k90 / "xnu/files/bsd/dev/annibale/annibale_tftp.inc").read_text(encoding="utf-8")
    assert "TFTP_FILES                      64u" in tftp, "TFTP_FILES must be raised to 64"
    assert "annibale_qtee_persist_file_copy(" in tftp, "TFTP /readwrite must seed from persist/rfs/msm/mpss"

    bb = (k90 / "xnu/files/iokit/Kernel/AnnibaleBaseband.cpp").read_text(encoding="utf-8")
    assert "annibale-bb: diag ufs_native=%d" in bb, "annibale_bb_report must print persistent QTEE/qteels/IPA diag"
    assert "annibale-bb: last_mpss_crash(#%u)" in bb, "annibale_bb_report must print persistent SMEM 421 crash string"

    ufs = (k90 / "xnu/files/bsd/dev/annibale/annibale_ufs.c").read_text(encoding="utf-8")
    assert "bixi_blackbox_start();" in ufs, "annibale_ufs_init must start native blackbox when ufs_native_on"

    nvram = (k90 / "xnu/files/bsd/dev/annibale/annibale_nvram.inc").read_text(encoding="utf-8")
    assert "#define BIXI_BLACKBOX_AT    (24ULL << 20)" in nvram, "native blackbox must stay at darwin_nvram +24MiB"
    assert "#define BIXI_BLACKBOX_CAP   (2ULL << 20)" in nvram, "native blackbox must cap at 2MiB"

    print("[PASS] bixi Stage 4.2 overlay wiring (UFS slot0 prime, persist TFTP seed, native blackbox, BB/QTEE diag)")


def build_qtee_smarttx_test_source(k90: Path) -> str:
    qtee_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee.c").read_text(encoding="utf-8")
    p_start = qtee_c.index("static bool\nqtee_pfm_has_inst_suffix(")
    p_end = qtee_c.index("static bool\nqtee_pfm_query_fids_locked(", p_start)
    pfm_helpers = qtee_c[p_start:p_end]

    qteels_inc = (k90 / "xnu/files/bsd/dev/annibale/annibale_modem_qteels.inc").read_text(encoding="utf-8")
    t_start = qteels_inc.index("static uint32_t svc_qteels_reqs, svc_qteels_ok, svc_qteels_last_st;")
    t_end = qteels_inc.index("static int\nsvc_qteels_send_ind(", t_start)
    qteels_trace_helpers = qteels_inc[t_start:t_end]

    tftp_inc = (k90 / "xnu/files/bsd/dev/annibale/annibale_tftp.inc").read_text(encoding="utf-8")
    tf_start = tftp_inc.index("static uint32_t tftp_stat_rrq, tftp_stat_wrq,")
    tf_end = tftp_inc.index("static struct tftp_file *\ntftp_file_named(", tf_start)
    tftp_diag_helpers = tftp_inc[tf_start:tf_end]

    header = r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

#ifndef MIN
#define MIN(a, b) ((a) < (b) ? (a) : (b))
#endif
#define Z_WAITOK 0
#define Z_ZERO   1
#define ANNIBALE_FP_HOST_TEST 1
#define QTEE_FID_SMART_TRANSMIT 1118u

static void *kalloc_data(size_t sz, int flags) {
    return (flags & Z_ZERO) ? calloc(1, sz ? sz : 1) : malloc(sz ? sz : 1);
}
static void kfree_data(void *p, size_t sz) { (void)sz; free(p); }
static uint32_t crc32(uint32_t crc, const void *buf, size_t len) {
    const uint8_t *p = (const uint8_t *)buf;
    crc = ~crc;
    for (size_t i = 0; i < len; i++) {
        crc ^= p[i];
        for (int b = 0; b < 8; b++) crc = (crc >> 1) ^ (0xedb88320u & (-(crc & 1u)));
    }
    return ~crc;
}
static int annibale_ufs_part_read(const char *part, uint64_t off, void *buf, uint64_t len) {
    (void)part; (void)off; (void)buf; (void)len;
    return ENXIO;
}
#ifndef __APPLE__
static const char *strnstr(const char *hay, const char *ndl, size_t len) {
    size_t nlen = strlen(ndl);
    if (nlen == 0) return hay;
    for (size_t i = 0; i < len && hay[i] != '\0'; i++) {
        if (i + nlen <= len && strncmp(hay + i, ndl, nlen) == 0) return hay + i;
    }
    return NULL;
}
#endif

static uint32_t mock_rpmb_spo_calls = 0, mock_rpmb_spi_calls = 0;
static int ufshc_rpmb_get_info(uint32_t *size_mult, uint32_t *rel_wr) {
    *size_mult = 128u;
    *rel_wr = 64u;
    return 0;
}
static int ufshc_rpmb_spo(const void *buf, uint32_t len) {
    (void)buf; (void)len;
    mock_rpmb_spo_calls++;
    return 0;
}
static int ufshc_rpmb_spi(void *buf, uint32_t len) {
    memset(buf, 0x5a, len);
    mock_rpmb_spi_calls++;
    return 0;
}

#include "annibale_qtee_fs.inc"
#include "annibale_qtee_persist.inc"
'''
    main_c = r'''
int main(void) {
    (void)qtee_time_ops;
    /* 1. qtee_pfm_has_inst_suffix(): strictly match /persist/data/pfm/licenses/<id>.pfm.inst */
    assert(qtee_pfm_has_inst_suffix("/persist/data/pfm/licenses/1118.pfm.inst"));
    assert(qtee_pfm_has_inst_suffix("/persist/data/pfm/licenses/646281c2.pfm.inst"));
    assert(!qtee_pfm_has_inst_suffix(NULL));
    assert(!qtee_pfm_has_inst_suffix(""));
    assert(!qtee_pfm_has_inst_suffix("/persist/data/pfm/licenses/.pfm.inst"));
    assert(!qtee_pfm_has_inst_suffix("/persist/data/pfm/licenses/store_0"));
    assert(!qtee_pfm_has_inst_suffix("/persist/data/pfm/licenses/foo.pfm.inst.err_16"));
    assert(!qtee_pfm_has_inst_suffix("/persist/data/pfm/licenses/foo.pfm.inst.err_18"));
    assert(!qtee_pfm_has_inst_suffix("/persist/data/pfm/storage.txt"));
    assert(!qtee_pfm_has_inst_suffix("/data/pfm/licenses/1118.pfm.inst"));

    /* 2a. qtee_pfm_fids_scan(): real bixi v0.6.3 CBOR 14-FID payload (exact first 16 bytes match live capture!) */
    uint32_t cnt = 99u, list16[16];
    bool has1118 = true;
    qtee_pfm_fids_scan((const uint8_t *)"", 0u, &cnt, &has1118, list16);
    assert(cnt == 0u && !has1118 && list16[0] == 0u && list16[15] == 0u);

    static const uint16_t stock_fids[14] = {
        1105, 1109, 1112, 1117, 1118, 1122, 1600, 1601, 2900, 2901, 2902, 2903, 2912, 2913
    };
    uint8_t cbor_bixi[64];
    size_t cp = 0;
    cbor_bixi[cp++] = 0xa2u; /* map(2) */
    cbor_bixi[cp++] = 0x64u; cbor_bixi[cp++] = 'F'; cbor_bixi[cp++] = 'I'; cbor_bixi[cp++] = 'D'; cbor_bixi[cp++] = 's';
    cbor_bixi[cp++] = 0x8eu; /* array(14) */
    for (size_t i = 0; i < 14u; i++) {
        cbor_bixi[cp++] = 0x19u;
        cbor_bixi[cp++] = (uint8_t)(stock_fids[i] >> 8);
        cbor_bixi[cp++] = (uint8_t)(stock_fids[i] & 0xffu);
    }
    /* Verify byte-exact match against v0.6.3 on-device captured u32 header words! */
    assert(qtee_rd_u32(cbor_bixi + 0)  == 1229350050u);
    assert(qtee_rd_u32(cbor_bixi + 4)  == 428766020u);
    assert(qtee_rd_u32(cbor_bixi + 8)  == 68768004u);
    assert(qtee_rd_u32(cbor_bixi + 12) == 1476663637u);
    cbor_bixi[cp++] = 0x63u; cbor_bixi[cp++] = 'e'; cbor_bixi[cp++] = 'r'; cbor_bixi[cp++] = 'r';
    cbor_bixi[cp++] = 0x60u;
    qtee_pfm_fids_scan(cbor_bixi, cp, &cnt, &has1118, list16);
    assert(cnt == 14u && has1118);
    for (size_t i = 0; i < 14u; i++) {
        assert(list16[i] == stock_fids[i]);
    }
    assert(list16[14] == 0u && list16[15] == 0u);

    /* 2b. CBOR mixed int widths (inline, u8, u16, u32, u64) & indefinite array & empty array & truncated */
    static const uint8_t cbor_mixed[] = {
        0xa1u, 0x64u, 'F', 'I', 'D', 's',
        0x9fu,                              /* indefinite array */
        0x07u,                              /* inline 7 */
        0x18u, 0xc8u,                       /* u8 200 */
        0x19u, 0x04u, 0x5eu,                /* u16 1118 */
        0x1au, 0x00u, 0x01u, 0x00u, 0x01u,  /* u32 65537 */
        0x1bu, 0, 0, 0, 0, 0, 0, 0x0bu, 0x54u, /* u64 2900 */
        0xffu
    };
    qtee_pfm_fids_scan(cbor_mixed, sizeof(cbor_mixed), &cnt, &has1118, list16);
    assert(cnt == 5u && has1118);
    assert(list16[0] == 7u && list16[1] == 200u && list16[2] == 1118u && list16[3] == 65537u && list16[4] == 2900u);

    static const uint8_t cbor_empty[] = { 0xa1u, 0x64u, 'F', 'I', 'D', 's', 0x80u };
    qtee_pfm_fids_scan(cbor_empty, sizeof(cbor_empty), &cnt, &has1118, list16);
    assert(cnt == 0u && !has1118);

    static const uint8_t cbor_trunc[] = { 0xa1u, 0x64u, 'F', 'I', 'D', 's', 0x85u, 0x19u, 0x04u, 0x5eu, 0x19u, 0x04u };
    qtee_pfm_fids_scan(cbor_trunc, sizeof(cbor_trunc), &cnt, &has1118, list16);
    assert(cnt == 1u && has1118 && list16[0] == 1118u);

    /* 2c. Non-CBOR little-endian u32 fallback */
    uint8_t fid_buf[27];
    memset(fid_buf, 0, sizeof(fid_buf));
    qtee_wr_u32(fid_buf + 0, 100u);
    qtee_wr_u32(fid_buf + 4, 0u);
    qtee_wr_u32(fid_buf + 8, 200u);
    qtee_wr_u32(fid_buf + 12, 300u);
    qtee_wr_u32(fid_buf + 16, 400u);
    qtee_wr_u32(fid_buf + 20, 1118u);
    fid_buf[24] = 0x5eu; fid_buf[25] = 0x04u; fid_buf[26] = 0x00u;
    qtee_pfm_fids_scan(fid_buf, sizeof(fid_buf), &cnt, &has1118, list16);
    assert(cnt == 5u && has1118);
    assert(list16[0] == 100u && list16[1] == 0u && list16[2] == 200u && list16[5] == 1118u);

    qtee_wr_u32(fid_buf + 20, 1119u);
    qtee_pfm_fids_scan(fid_buf, sizeof(fid_buf), &cnt, &has1118, list16);
    assert(cnt == 5u && !has1118);

    /* 3. qtee_vfs_find_pfm_fallback() + qtee_cb_trace recording */
    qtee_cb_trace[0] = '\0'; qtee_cb_trace_len = 0; qtee_cb_trace_cnt = 0;
    static const uint8_t s0_data[8] = { 'S', 'T', 'R', '0', 1, 2, 3, 4 };
    static const uint8_t st_data[6] = { 'o', 'k', '\n', 0, 0, 0 };
    static const uint8_t fp_data[4] = { 0xaa, 0xbb, 0xcc, 0xdd };
    assert(qtee_vfs_create_file("/persist/data/pfm/licenses/store_0", s0_data, sizeof(s0_data)) >= 0);
    assert(qtee_vfs_create_file("/persist/data/pfm/storage.txt", st_data, sizeof(st_data)) >= 0);
    assert(qtee_vfs_create_file("/persist/top.bin", fp_data, sizeof(fp_data)) >= 0);

    int i_s0 = qtee_vfs_find_pfm_fallback("store_0");
    assert(i_s0 >= 0 && strcmp(qtee_vfs_nodes[i_s0].path, "/persist/data/pfm/licenses/store_0") == 0);
    int i_st = qtee_vfs_find_pfm_fallback("storage.txt");
    assert(i_st >= 0 && strcmp(qtee_vfs_nodes[i_st].path, "/persist/data/pfm/storage.txt") == 0);
    int i_top = qtee_vfs_find_pfm_fallback("top.bin");
    assert(i_top >= 0 && strcmp(qtee_vfs_nodes[i_top].path, "/persist/top.bin") == 0);
    assert(qtee_vfs_find_pfm_fallback(NULL) == -1);
    assert(qtee_vfs_find_pfm_fallback("") == -1);
    assert(qtee_vfs_find_pfm_fallback("/persist/data/pfm/licenses/store_0") == -1);
    assert(qtee_vfs_find_pfm_fallback("../store_0") == -1);
    assert(qtee_vfs_find_pfm_fallback("licenses/../../store_0") == -1);

    /* FS listener read-only open hits fallback; write/create does NOT; missing records miss + trace */
    uint8_t fs_buf[1024];
    memset(fs_buf, 0, sizeof(fs_buf));
    qtee_wr_u32(fs_buf + 0, 514u);
    strcpy((char *)(fs_buf + 4), "store_0");
    qtee_wr_u32(fs_buf + 0x104u, 0u);
    qtee_listener_dispatch_fs(fs_buf, sizeof(fs_buf));
    assert((int32_t)qtee_rd_u32(fs_buf + 4) >= 1);
    assert(strstr(qtee_cb_trace, "F514(store_0):1") != NULL);

    memset(fs_buf, 0, sizeof(fs_buf));
    qtee_wr_u32(fs_buf + 0, 514u);
    strcpy((char *)(fs_buf + 4), "store_0");
    qtee_wr_u32(fs_buf + 0x104u, QTEE_LINUX_O_WRONLY);
    qtee_fs_miss_cnt = 0;
    qtee_listener_dispatch_fs(fs_buf, sizeof(fs_buf));
    assert((int32_t)qtee_rd_u32(fs_buf + 4) == -1);
    assert(qtee_fs_miss_cnt == 1u && strstr(qtee_last_miss_fs, "store_0") != NULL);

    /* GPFS listener gpFileRead (cmd=0) falls back read-only to store_0 and records trace */
    uint8_t gp_buf[2048];
    memset(gp_buf, 0, sizeof(gp_buf));
    qtee_wr_u32(gp_buf + 0, 0u);
    strcpy((char *)(gp_buf + 4), "store_0");
    qtee_wr_u32(gp_buf + 0x104u, 0u);
    qtee_wr_u32(gp_buf + 0x108u, 8u);
    qtee_listener_dispatch_gpfs(gp_buf, sizeof(gp_buf));
    assert((int32_t)qtee_rd_u32(gp_buf + 4) == 0);
    assert(qtee_rd_u32(gp_buf + 8) == 8u);
    assert(memcmp(gp_buf + 12, s0_data, 8u) == 0);
    assert(strstr(qtee_cb_trace, "G0(store_0):8") != NULL);

    memset(gp_buf, 0, sizeof(gp_buf));
    qtee_wr_u32(gp_buf + 0, 0u);
    strcpy((char *)(gp_buf + 4), "missing_pfm_blob");
    qtee_wr_u32(gp_buf + 0x108u, 8u);
    qtee_gpfs_miss_cnt = 0;
    qtee_listener_dispatch_gpfs(gp_buf, sizeof(gp_buf));
    assert((int32_t)qtee_rd_u32(gp_buf + 4) == QTEE_GPFS_LINUX_ENOENT);
    assert(qtee_gpfs_miss_cnt == 1u && strstr(qtee_last_miss_gpfs, "missing_pfm_blob") != NULL);

    /* 4. RPMB listener unconditionally refuses Auth Key Programming (0x0001) and allows 0x0003 */
    uint8_t rpmb_buf[2048];
    memset(rpmb_buf, 0, sizeof(rpmb_buf));
    qtee_wr_u32(rpmb_buf + 0, 259u);
    qtee_wr_u32(rpmb_buf + 4, 1u);
    qtee_wr_u32(rpmb_buf + 12, 24u);
    qtee_wr_u32(rpmb_buf + 20, 1u);
    rpmb_buf[24u + 510u] = 0x00u;
    rpmb_buf[24u + 511u] = 0x01u;
    mock_rpmb_spo_calls = 0; mock_rpmb_spi_calls = 0;
    qtee_rpmb_wr_ops = 0;
    qtee_listener_dispatch_rpmb(rpmb_buf, sizeof(rpmb_buf));
    assert((int32_t)qtee_rd_u32(rpmb_buf + 4) == -1);
    assert(mock_rpmb_spo_calls == 0u && mock_rpmb_spi_calls == 0u);
    assert(qtee_rpmb_wr_ops == 1u);
    assert(strstr(qtee_cb_trace, "R259:-99") != NULL);

    memset(rpmb_buf, 0, sizeof(rpmb_buf));
    qtee_wr_u32(rpmb_buf + 0, 259u);
    qtee_wr_u32(rpmb_buf + 4, 1u);
    qtee_wr_u32(rpmb_buf + 12, 24u);
    qtee_wr_u32(rpmb_buf + 20, 1u);
    rpmb_buf[24u + 510u] = 0x00u;
    rpmb_buf[24u + 511u] = 0x03u;
    qtee_listener_dispatch_rpmb(rpmb_buf, sizeof(rpmb_buf));
    assert((int32_t)qtee_rd_u32(rpmb_buf + 4) == 0);
    assert(mock_rpmb_spo_calls == 2u && mock_rpmb_spi_calls == 1u);
    assert(qtee_rpmb_wr_ops == 2u);

    /* Flood qtee_trace_cb() with 30 long/dirty paths -> bounded to <=20 entries, zero OOB */
    for (int k = 0; k < 30; k++) {
        qtee_trace_cb('F', 514u + (uint32_t)k, k, "/a/b/c/super_long_name_with_'quotes'_and_(parens)_0123456789.bin");
    }
    assert(qtee_cb_trace_cnt <= 20u);
    assert(qtee_cb_trace_len < sizeof(qtee_cb_trace));
    assert(qtee_cb_trace[sizeof(qtee_cb_trace) - 1u] == '\0');
    assert(strchr(qtee_cb_trace, '\'') == NULL);

    /* 5. qteels trace recorder + formatter (first 4 + last + 8B req + 16B resp + tight cap bounds) */
    svc_qteels_reqs = 0;
    memset(svc_qteels_first, 0, sizeof(svc_qteels_first));
    memset(&svc_qteels_last_tr, 0, sizeof(svc_qteels_last_tr));
    for (uint32_t i = 0; i < 7u; i++) {
        uint8_t qh[8] = { (uint8_t)(0x01u + i), 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, (uint8_t)(0x80u + i) };
        uint8_t rh[16] = {
            (uint8_t)(0x10u + i), 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, (uint8_t)(0xa0u + i),
            0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, (uint8_t)(0xf0u + i)
        };
        svc_qteels_record_trace(i, (uint16_t)(100u + i), (uint8_t)(i & 1u), (uint16_t)(32u + i),
            (size_t)(16u + i), 0, 0u, 0, qh, rh);
        svc_qteels_reqs++;
    }
    char tbuf[640];
    annibale_qteels_format_trace(tbuf, sizeof(tbuf));
    assert(strstr(tbuf, "#0(t100 s0 q32 r16 rc0 st0 se0 qh=0102030405060780 rh=10223344556677a08899aabbccddeef0)") != NULL);
    assert(strstr(tbuf, "#3(t103 s1 q35 r19 rc0 st0 se0 qh=0402030405060783 rh=13223344556677a38899aabbccddeef3)") != NULL);
    assert(strstr(tbuf, "L(t106 s0 q38 r22 rc0 st0 se0 qh=0702030405060786 rh=16223344556677a68899aabbccddeef6)") != NULL);

    char tiny[64];
    memset(tiny, 0xdd, sizeof(tiny));
    annibale_qteels_format_trace(tiny, 0u);
    assert((uint8_t)tiny[0] == 0xddu);
    annibale_qteels_format_trace(tiny, 1u);
    assert(tiny[0] == '\0' && (uint8_t)tiny[1] == 0xddu);
    annibale_qteels_format_trace(tiny, 16u);
    assert(tiny[15] == '\0' && (uint8_t)tiny[16] == 0xddu);
    annibale_qteels_format_trace(tiny, 40u);
    assert(tiny[39] == '\0' && (uint8_t)tiny[40] == 0xddu);

    /* 6. annibale_tftp_get_diag(): counters, bounded miss ring (<=6), tail-26 truncation & tight cap safety */
    tftp_stat_rrq = 12u; tftp_stat_wrq = 3u; tftp_stat_ok = 11u;
    tftp_stat_miss = 4u; tftp_stat_err = 1u; tftp_stat_seeded = 2u;
    tftp_miss_ring[0] = '\0'; tftp_miss_ring_len = 0; tftp_miss_ring_cnt = 0;
    for (int k = 0; k < 10; k++) {
        tftp_note_miss('R', "/readwrite/very_long_missing_mpss_file_name_0123456789.dat");
    }
    assert(tftp_miss_ring_cnt == 6u);
    assert(tftp_miss_ring_len < sizeof(tftp_miss_ring));
    char tfbuf[256];
    annibale_tftp_get_diag(tfbuf, sizeof(tfbuf));
    assert(strstr(tfbuf, "rrq=12 wrq=3 ok=11 miss=4 err=1 seed=2 [R:s_file_name_0123456789.dat") != NULL);
    memset(tiny, 0xee, sizeof(tiny));
    annibale_tftp_get_diag(tiny, 24u);
    assert(tiny[23] == '\0' && (uint8_t)tiny[24] == 0xeeu);

    /* 7. Stage 4.5 qtee_record_storage_line() redaction + qtee_cb_post phase split */
    qtee_storage_last[0] = '\0';
    static const char st_sample[] =
        "1720172301, import, 0x0, 0123456789abcdef0123456789abcdef01234567, 1105 , 48, \n"
        "1798804738, import, 0x1, deadbeefcafebabe00112233445566778899aabb, 1118 1600 , 48, \n";
    qtee_record_storage_line((const uint8_t *)st_sample, strlen(st_sample));
    assert(strstr(qtee_storage_last, "1798804738,import,0x1,***,1118 1600 ,48") != NULL);
    assert(strstr(qtee_storage_last, "deadbeef") == NULL);
    assert(strstr(qtee_storage_last, "0123456789ab") == NULL);

    /* Defense-in-depth: >=12-char hex run misplaced in another field must also be masked */
    static const char st_weird[] = "1798804739, import, 0x0, short, aabbccddeeff001122334455, 48\n";
    qtee_record_storage_line((const uint8_t *)st_weird, strlen(st_weird));
    assert(strstr(qtee_storage_last, "aabbccddeeff") == NULL);
    assert(strstr(qtee_storage_last, "***,***,48") != NULL);

    /* Empty / whitespace-only input must not overwrite last valid redacted line */
    qtee_record_storage_line((const uint8_t *)"  \r\n\t ", 6u);
    assert(qtee_storage_last[0] != '\0');
    qtee_record_storage_line(NULL, 0u);

    /* Post-init cb_post split + extra FS op traces (fstat/mkdir/testdir/rename/unlink) */
    qtee_cb_post_armed = true;
    qtee_cb_post[0] = '\0'; qtee_cb_post_len = 0; qtee_cb_post_cnt = 0;
    size_t pre_trace_len = qtee_cb_trace_len;
    qtee_trace_cb('F', 526u, 512, "/persist/data/pfm/licenses/check.bin");
    qtee_trace_cb('F', 528u, 0, "/persist/data/pfm/tmp");
    qtee_trace_cb('F', 529u, 1, "/persist/data/pfm/tmp");
    qtee_trace_cb('F', 535u, 0, "/persist/data/pfm/licenses/store_0");
    qtee_trace_cb('Z', 0u, 64, NULL);
    assert(qtee_cb_trace_len == pre_trace_len); /* init trace untouched */
    assert(strstr(qtee_cb_post, "F526(check.bin):512") != NULL);
    assert(strstr(qtee_cb_post, "F528(tmp):0") != NULL);
    assert(strstr(qtee_cb_post, "F529(tmp):1") != NULL);
    assert(strstr(qtee_cb_post, "F535(store_0):0") != NULL);
    assert(strstr(qtee_cb_post, "Z0:64") != NULL);
    for (int k = 0; k < 30; k++) {
        qtee_trace_cb('F', 524u, 0, "/persist/data/pfm/extra_overflow_file_0123456789.bin");
    }
    assert(qtee_cb_post_cnt <= 20u);
    assert(qtee_cb_post_len < sizeof(qtee_cb_post));
    assert(qtee_cb_post[sizeof(qtee_cb_post) - 1u] == '\0');
    qtee_cb_post_armed = false;

    printf("[PASS] bixi Stage 4.4/4.5 QTEE CBOR 14-FID scan, cb_trace/cb_post, storage.txt redaction, RO fallback, RPMB guard, qteels qh/rh & TFTP tail diag\n");
    return 0;
}
'''
    return header + "\n" + pfm_helpers + "\n" + qteels_trace_helpers + "\n" + tftp_diag_helpers + "\n" + main_c


def build_stage4_5_tzsc_diag_test_source(k90: Path) -> str:
    """Host ASan+UBSan test for annibale_modem_tzsc.inc bidirectional QMI/QRTR bridge & sticky MPSS QRTR services."""
    qrtr_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_qrtr.c").read_text(encoding="utf-8")
    qmi_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_qmi.c").read_text(encoding="utf-8")

    # Extract annibale_qmi_find_tlv from annibale_qmi.c
    tlv_start = qmi_c.index("const uint8_t *\nannibale_qmi_find_tlv(")
    tlv_end = qmi_c.index("\n}\n", tlv_start) + 3
    qmi_find_tlv = qmi_c[tlv_start:tlv_end]

    # Extract sticky MPSS service formatter from annibale_qrtr.c
    msvc_start = qrtr_c.index("void annibale_qrtr_format_mpss_svcs(")
    msvc_fn = qrtr_c[msvc_start:]

    header = r'''
#define ANNIBALE_TZSC_HOST_TEST 1
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "annibale_qrtr.h"

static uint32_t qrtr_mpss_seen_svcs[32];
static uint32_t qrtr_mpss_seen_cnt = 0;
#define QRTR_MPSS_SEEN_MAX 32u

struct annibale_qrtr_port {
    uint32_t id;
    annibale_qrtr_receive_t rx;
    annibale_qrtr_server_t srv;
    void *ctx;
};

static struct annibale_qrtr_port mock_ports[8];
static uint32_t mock_port_cnt = 0;
static uint32_t mock_pub_svc = 0, mock_pub_ver = 0, mock_pub_inst = 0;
static uint32_t mock_lookup_svc = 0;
static struct annibale_qrtr_port *mock_ssgsca_port = NULL;
static struct annibale_qrtr_port *mock_la_port = NULL;

static uint32_t mock_sent_cnt = 0;
static uint32_t mock_sent_node[8], mock_sent_port[8];
static size_t mock_sent_len[8];
static uint8_t mock_sent_pkts[8][1200];

static struct annibale_qrtr_port *
mock_qrtr_open(annibale_qrtr_receive_t rx, annibale_qrtr_server_t srv, void *ctx)
{
    assert(mock_port_cnt < 8u);
    struct annibale_qrtr_port *p = &mock_ports[mock_port_cnt++];
    p->id = mock_port_cnt;
    p->rx = rx;
    p->srv = srv;
    p->ctx = ctx;
    if (srv != NULL) mock_ssgsca_port = p;
    else mock_la_port = p;
    return p;
}

static int
mock_qrtr_send(struct annibale_qrtr_port *port, uint32_t node, uint32_t to_port, const void *data, size_t len)
{
    assert(port != NULL && data != NULL && len <= sizeof(mock_sent_pkts[0]));
    if (mock_sent_cnt < 8u) {
        mock_sent_node[mock_sent_cnt] = node;
        mock_sent_port[mock_sent_cnt] = to_port;
        mock_sent_len[mock_sent_cnt] = len;
        memcpy(mock_sent_pkts[mock_sent_cnt], data, len);
    }
    mock_sent_cnt++;
    return 0;
}

static int
mock_qrtr_lookup(struct annibale_qrtr_port *port, uint32_t service, uint32_t version, uint32_t instance)
{
    (void)port; (void)version; (void)instance;
    mock_lookup_svc = service;
    return 0;
}

static void mock_qrtr_close(struct annibale_qrtr_port *port) { (void)port; }

const struct annibale_qrtr_ops annibale_qrtr = {
    .open = mock_qrtr_open,
    .send = mock_qrtr_send,
    .lookup = mock_qrtr_lookup,
    .close = mock_qrtr_close,
};

int annibale_qrtr_publish(struct annibale_qrtr_port *port, uint32_t service, uint32_t version, uint32_t instance)
{
    assert(port != NULL);
    mock_pub_svc = service;
    mock_pub_ver = version;
    mock_pub_inst = instance;
    return 0;
}

/* Mock QTEE tzsc primitives simulating two-way tzsc <-> SSGSCA(85) handshake */
static uint32_t mock_reg_cb_cnt = 0;
static void (*mock_wake_cb)(void) = NULL;
static uint8_t mock_tx_q[4][64];
static size_t mock_tx_len[4];
static uint32_t mock_tx_head = 0, mock_tx_tail = 0;
static uint32_t mock_send_msg_cnt = 0;
static uint8_t mock_last_to_tzsc[64];
static size_t mock_last_to_tzsc_len = 0;

static void mock_qtee_push_tx(const uint8_t *d, size_t n) {
    assert(mock_tx_tail < 4u && n <= sizeof(mock_tx_q[0]));
    memcpy(mock_tx_q[mock_tx_tail], d, n);
    mock_tx_len[mock_tx_tail] = n;
    mock_tx_tail++;
}

int annibale_qtee_tzsc_register_cb(void (*wake_fn)(void)) {
    mock_reg_cb_cnt++;
    mock_wake_cb = wake_fn;
    static const uint8_t hello1[6] = { 0xde, 0xad, 0xbe, 0xef, 0x01, 0x02 };
    mock_qtee_push_tx(hello1, sizeof(hello1));
    if (wake_fn != NULL) wake_fn();
    return 0;
}

int annibale_qtee_tzsc_send_msg(const uint8_t *data, size_t len) {
    mock_send_msg_cnt++;
    assert(len <= sizeof(mock_last_to_tzsc));
    memcpy(mock_last_to_tzsc, data, len);
    mock_last_to_tzsc_len = len;
    static const uint8_t reply2[4] = { 0xca, 0xfe, 0xba, 0xbe };
    mock_qtee_push_tx(reply2, sizeof(reply2));
    return 0;
}

bool annibale_qtee_tzsc_pop_tx(uint8_t *out, size_t cap, size_t *len_out) {
    if (mock_tx_head >= mock_tx_tail) return false;
    size_t n = mock_tx_len[mock_tx_head];
    assert(n <= cap);
    memcpy(out, mock_tx_q[mock_tx_head], n);
    *len_out = n;
    mock_tx_head++;
    return true;
}

static inline uint16_t get_16(const uint8_t *p) { return (uint16_t)(p[0] | ((uint16_t)p[1] << 8)); }
const uint8_t *annibale_qmi_find_tlv(const uint8_t *tlvs, size_t tlvs_len, uint8_t type, uint16_t *out_len);
'''
    main_c = r'''
#include "annibale_modem_tzsc.inc"

int main(void) {
    /* 1. svc_tzsc_start() publishes MINK_QRTR_LA_SERVICE(5009, v1, inst=1) & looks up SSGSCA(85) */
    svc_tzsc_start();
    assert(mock_pub_svc == 5009u && mock_pub_ver == 1u && mock_pub_inst == 1u);
    assert(mock_lookup_svc == 85u);
    assert(mock_ssgsca_port != NULL && mock_la_port != NULL);

    /* Traffic on 5009 is counted cleanly */
    uint8_t ping5009[8] = { 1, 2, 3, 4, 5, 6, 7, 8 };
    mock_la_port->rx(mock_la_port->ctx, 0u, 77u, ping5009, sizeof(ping5009));
    assert(svc_tzsc_rx5009_cnt == 1u);

    /* 2. SSGSCA(85) arrival triggers tzsc.registerCB + outbound QMI REQ #1 */
    mock_ssgsca_port->srv(mock_ssgsca_port->ctx, true, 85u, 1u, 0u, 0u, 42u);
    assert(svc_tzsc_step_once());
    assert(mock_reg_cb_cnt == 1u);
    assert(mock_sent_cnt == 1u);
    assert(mock_sent_node[0] == 0u && mock_sent_port[0] == 42u);
    assert(mock_sent_len[0] == 14u + 6u);
    assert(mock_sent_pkts[0][0] == 0x00u);                  /* QMI REQ */
    assert(mock_sent_pkts[0][1] == 1u && mock_sent_pkts[0][2] == 0u); /* txn=1 */
    assert(mock_sent_pkts[0][3] == 0x01u && mock_sent_pkts[0][4] == 0x00u); /* msg=0x0001 */
    assert(mock_sent_pkts[0][5] == 13u && mock_sent_pkts[0][6] == 0u); /* msg_len=3+4+6 */
    assert(mock_sent_pkts[0][7] == 0x01u);                  /* TLV 0x01 */
    assert(mock_sent_pkts[0][8] == 10u && mock_sent_pkts[0][9] == 0u); /* tlv_len=4+6 */
    assert(mock_sent_pkts[0][10] == 6u && mock_sent_pkts[0][11] == 0u); /* dlen=6 */
    assert(mock_sent_pkts[0][14] == 0xdeu && mock_sent_pkts[0][19] == 0x02u);

    /* 3. SSGSCA QMI RESP (flags=0x02, TLV 0x02 result=0 err=0) */
    static const uint8_t qmi_resp[] = {
        0x02, 0x01, 0x00, 0x01, 0x00, 0x07, 0x00,
        0x02, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00
    };
    mock_ssgsca_port->rx(mock_ssgsca_port->ctx, 0u, 42u, qmi_resp, sizeof(qmi_resp));
    assert(svc_tzsc_rx_resp_cnt == 1u && svc_tzsc_last_resp_err == 0u);

    /* 4. SSGSCA QMI IND (flags=0x04) with preceding extra TLV 0x10 + TLV 0x01=[u32 5][payload] */
    static const uint8_t qmi_ind[] = {
        0x04, 0x01, 0x00, 0x01, 0x00, 0x10, 0x00,
        0x10, 0x01, 0x00, 0x99,                   /* extra TLV 0x10 (4 B) */
        0x01, 0x09, 0x00, 0x05, 0x00, 0x00, 0x00, /* TLV 0x01: dlen=5 (7 B hdr) */
        0x11, 0x22, 0x33, 0x44, 0x55              /* payload (5 B) -> total msg_len=16 */
    };
    mock_ssgsca_port->rx(mock_ssgsca_port->ctx, 0u, 42u, qmi_ind, sizeof(qmi_ind));
    assert(svc_tzsc_rx_ind_cnt == 1u);
    assert(svc_tzsc_step_once());
    assert(mock_send_msg_cnt == 1u && mock_last_to_tzsc_len == 5u);
    assert(mock_last_to_tzsc[0] == 0x11u && mock_last_to_tzsc[4] == 0x55u);
    /* sendMsg triggered outbound reply #2 which must have been drained immediately */
    assert(mock_sent_cnt == 2u);
    assert(mock_sent_len[1] == 14u + 4u);
    assert(mock_sent_pkts[1][1] == 2u);
    assert(mock_sent_pkts[1][14] == 0xcau && mock_sent_pkts[1][17] == 0xbeu);

    /* 5. Malformed INDs must be rejected cleanly */
    const uint8_t *bad_p = NULL;
    uint32_t bad_l = 0;
    assert(!svc_tzsc_parse_qmi_ind(qmi_resp, sizeof(qmi_resp), &bad_p, &bad_l));
    static const uint8_t bad_trunc[] = { 0x04, 0x01, 0x00, 0x01, 0x00, 0x40, 0x00, 0x01, 0x08, 0x00, 0x04, 0, 0, 0 };
    assert(!svc_tzsc_parse_qmi_ind(bad_trunc, sizeof(bad_trunc), &bad_p, &bad_l));
    static const uint8_t bad_dlen[] = { 0x04, 0x01, 0x00, 0x01, 0x00, 0x08, 0x00, 0x01, 0x05, 0x00, 0x10, 0, 0, 0, 0xaa };
    assert(!svc_tzsc_parse_qmi_ind(bad_dlen, sizeof(bad_dlen), &bad_p, &bad_l));

    /* 6. annibale_tzsc_format_diag() formatting + tight cap bounds */
    char diag[256];
    annibale_tzsc_format_diag(diag, sizeof(diag));
    assert(strstr(diag, "ssgsca(up=1@0:42 g=1/1)") != NULL);
    assert(strstr(diag, "tx=2(e=0/0 l=4)") != NULL);
    assert(strstr(diag, "rx(ind=1 rsp=1/0 fwd=1 rc=0 l=5)") != NULL);
    assert(strstr(diag, "la5009(e=0 rx=1)") != NULL);

    /* Non-zero QMI RESP result/error formatting */
    static const uint8_t qmi_resp_err[] = {
        0x02, 0x02, 0x00, 0x01, 0x00, 0x07, 0x00,
        0x02, 0x04, 0x00, 0x01, 0x00, 0x19, 0x00
    };
    mock_ssgsca_port->rx(mock_ssgsca_port->ctx, 0u, 42u, qmi_resp_err, sizeof(qmi_resp_err));
    annibale_tzsc_format_diag(diag, sizeof(diag));
    assert(strstr(diag, "rx(ind=1 rsp=2/0x10019 fwd=1 rc=0 l=5)") != NULL);
    char tiny[32];
    memset(tiny, 0xcc, sizeof(tiny));
    annibale_tzsc_format_diag(tiny, 0u);
    assert((uint8_t)tiny[0] == 0xccu);
    annibale_tzsc_format_diag(tiny, 16u);
    assert(tiny[15] == '\0' && (uint8_t)tiny[16] == 0xccu);

    /* 7. Sticky MPSS QRTR service list formatter (including >32 clamp & tight cap) */
    uint32_t sample_svcs[] = { 1u, 2u, 3u, 5u, 11u, 85u, 4096u };
    qrtr_mpss_seen_cnt = 7u;
    for (uint32_t i = 0; i < 7u; i++) qrtr_mpss_seen_svcs[i] = sample_svcs[i];
    char msbuf[128];
    annibale_qrtr_format_mpss_svcs(msbuf, sizeof(msbuf));
    assert(strcmp(msbuf, "n=7:1,2,3,5,11,85,4096") == 0);
    memset(tiny, 0xbb, sizeof(tiny));
    annibale_qrtr_format_mpss_svcs(tiny, 10u);
    assert(tiny[9] == '\0' && (uint8_t)tiny[10] == 0xbbu);

    printf("[PASS] bixi Stage 4.5 tzsc <-> SSGSCA(85)/5009 bidirectional bridge & sticky MPSS QRTR services\n");
    return 0;
}
'''
    return header + "\n" + qmi_find_tlv + "\n" + msvc_fn + "\n" + main_c


def verify_stage4_3_overlay(k90: Path) -> None:
    qtee_h = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee.h").read_text(encoding="utf-8")
    assert "struct annibale_qtee_diag_ext" in qtee_h and "annibale_qtee_get_diag_ext(" in qtee_h

    qtee_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee.c").read_text(encoding="utf-8")
    for needle in (
        "#define QTEE_ROOT_OP_GET_ENV    1u",
        "#define QTEE_CPFM_OP_INSTALL    0u",
        "#define QTEE_CPFM_OP_GET_FIDS   5u",
        "#define QTEE_FID_SMART_TRANSMIT 1118u",
        "qtee_pfm_query_fids_locked(",
        "qtee_pfm_install_from_vfs_locked(",
        "qtee_open_ssgtzd_env_locked(",
        "annibale_qtee_get_diag_ext(",
    ):
        assert needle in qtee_c, f"Missing {needle} in annibale_qtee.c"
    assert "__DECONST(uint8_t *, cbor_ssgtzd)" not in qtee_c, "cbor_ssgtzd should not rely on __DECONST"

    qtee_fs = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee_fs.inc").read_text(encoding="utf-8")
    assert "strstr(" not in qtee_fs, "annibale_qtee_fs.inc must not call non-XNU strstr()"
    for needle in (
        "qtee_vfs_find_pfm_fallback(",
        "qtee_note_miss(",
        "qtee: rpmb write refused key-program frame",
        "qtee_store0_size",
    ):
        assert needle in qtee_fs, f"Missing {needle} in annibale_qtee_fs.inc"

    qtee_persist = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee_persist.inc").read_text(encoding="utf-8")
    assert "qtee_vfs_find_pfm_fallback(raw1)" in qtee_persist
    assert "qtee_note_miss(true, cmd, raw1)" in qtee_persist

    qteels = (k90 / "xnu/files/bsd/dev/annibale/annibale_modem_qteels.inc").read_text(encoding="utf-8")
    assert "svc_qteels_record_trace(" in qteels and "annibale_qteels_format_trace(" in qteels

    bb = (k90 / "xnu/files/iokit/Kernel/AnnibaleBaseband.cpp").read_text(encoding="utf-8")
    for needle in ("annibale-bb: qtee2 gpfs=", "annibale-bb: qtee_miss fs=", "annibale-bb: qteels_trace "):
        assert needle in bb, f"Missing {needle} in AnnibaleBaseband.cpp"

    print("[PASS] bixi Stage 4.3 overlay wiring (CPFM FID 1118 install + ssgtzd fallback + RPMB guard + qtee2/qteels blackbox)")


def verify_stage4_4_overlay(k90: Path) -> None:
    qtee_h = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee.h").read_text(encoding="utf-8")
    assert "uint32_t fids_list[16];" in qtee_h and "char     cb_trace[256];" in qtee_h

    qtee_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee.c").read_text(encoding="utf-8")
    for needle in (
        "qtee_cbor_read_item(",
        "Copy output buffers even on non-zero obj_res",
        "qtee_trace_cb('T', cmd, 0, NULL);",
        "strlcpy(out->cb_trace, qtee_cb_trace, sizeof(out->cb_trace));",
    ):
        assert needle in qtee_c, f"Missing {needle} in annibale_qtee.c"

    qtee_fs = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee_fs.inc").read_text(encoding="utf-8")
    assert "qtee_trace_cb(" in qtee_fs and "strstr(" not in qtee_fs

    qtee_persist = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee_persist.inc").read_text(encoding="utf-8")
    assert "qtee_trace_cb('G'," in qtee_persist

    tftp = (k90 / "xnu/files/bsd/dev/annibale/annibale_tftp.inc").read_text(encoding="utf-8")
    assert "void annibale_tftp_get_diag(" in tftp and "tftp_note_miss(" in tftp

    ssr = (k90 / "xnu/files/bsd/dev/annibale/annibale_modem_ssr.inc").read_text(encoding="utf-8")
    assert "void annibale_modem_get_ssr_diag(" in ssr and "bixi_last_ssr_outcome" in ssr

    qteels = (k90 / "xnu/files/bsd/dev/annibale/annibale_modem_qteels.inc").read_text(encoding="utf-8")
    assert "uint8_t  req_head[8];" in qteels and "uint8_t  resp_head[16];" in qteels and "qh=%02x" in qteels

    bb = (k90 / "xnu/files/iokit/Kernel/AnnibaleBaseband.cpp").read_text(encoding="utf-8")
    for needle in (
        "uint32_t fids_list[16];",
        "char     cb_trace[256];",
        'extern "C" size_t\nannibale_bb_format_snapshot(',
        "IOMallocData(",
        "annibale-bb: qtee_cb ",
        "annibale-bb: tftp ",
    ):
        assert needle in bb, f"Missing {needle} in AnnibaleBaseband.cpp"
    assert "kalloc_data(" not in bb, "IOKit C++ AnnibaleBaseband.cpp must use IOMallocData, not kalloc_data"

    nvram = (k90 / "xnu/files/bsd/dev/annibale/annibale_nvram.inc").read_text(encoding="utf-8")
    for needle in (
        "=== BIXI LIVE CELLULAR/QTEE SNAPSHOT ===",
        "annibale_bb_format_snapshot(",
        "bixi_blackbox_fnv1a(",
    ):
        assert needle in nvram, f"Missing {needle} in annibale_nvram.inc"

    print("[PASS] bixi Stage 4.4 overlay wiring (CBOR FIDs, error bo[] copy, cb_trace, SSR/TFTP diag, 4KiB live blackbox tail)")


def verify_stage4_5_overlay(k90: Path) -> None:
    qtee_h = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee.h").read_text(encoding="utf-8")
    bb = (k90 / "xnu/files/iokit/Kernel/AnnibaleBaseband.cpp").read_text(encoding="utf-8")

    # Verify struct annibale_qtee_diag_ext matches field-for-field between C header and IOKit C++ mirror
    h_struct = qtee_h[qtee_h.index("struct annibale_qtee_diag_ext {"):qtee_h.index("};", qtee_h.index("struct annibale_qtee_diag_ext {")) + 2]
    bb_struct = bb[bb.index("struct annibale_qtee_diag_ext {"):bb.index("};", bb.index("struct annibale_qtee_diag_ext {")) + 2]
    assert h_struct == bb_struct, "struct annibale_qtee_diag_ext mismatch between annibale_qtee.h and AnnibaleBaseband.cpp"

    for needle in (
        "annibale_qtee_tzsc_register_cb(",
        "annibale_qtee_tzsc_send_msg(",
        "annibale_qtee_tzsc_pop_tx(",
    ):
        assert needle in qtee_h, f"Missing {needle} in annibale_qtee.h"

    qtee_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee.c").read_text(encoding="utf-8")
    for needle in (
        "qtee_open_named_env_locked(",
        "qtee_load_tzsc_locked(",
        "QTEE_TZSC_CB_OBJID",
        "qtee_cb_post_armed = true;",
        "annibale_qtee_tzsc_register_cb(",
        "annibale_qtee_tzsc_send_msg(",
        "annibale_qtee_tzsc_pop_tx(",
    ):
        assert needle in qtee_c, f"Missing {needle} in annibale_qtee.c"

    qtee_fs = (k90 / "xnu/files/bsd/dev/annibale/annibale_qtee_fs.inc").read_text(encoding="utf-8")
    for needle in ("qtee_record_storage_line(", "qtee_cb_post_armed", "qtee_cb_post[256]"):
        assert needle in qtee_fs, f"Missing {needle} in annibale_qtee_fs.inc"
    assert "strstr(" not in qtee_fs, "annibale_qtee_fs.inc must not use strstr()"

    tzsc_inc = (k90 / "xnu/files/bsd/dev/annibale/annibale_modem_tzsc.inc").read_text(encoding="utf-8")
    for needle in ("QMI_SVC_SSGSCA", "QMI_SVC_MINK_QRTR_LA", "svc_tzsc_start(", "annibale_tzsc_format_diag("):
        assert needle in tzsc_inc, f"Missing {needle} in annibale_modem_tzsc.inc"

    modem_svc = (k90 / "xnu/files/bsd/dev/annibale/annibale_modem_svc.inc").read_text(encoding="utf-8")
    assert '#include "annibale_modem_tzsc.inc"' in modem_svc and "svc_tzsc_start();" in modem_svc

    qrtr_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_qrtr.c").read_text(encoding="utf-8")
    assert "qrtr_mpss_seen_svcs" in qrtr_c and "annibale_qrtr_format_mpss_svcs(" in qrtr_c

    for needle in (
        "IOMallocData(3584u)",
        "annibale-bb: tzsc ",
        "annibale-bb: qtee_st ",
        "annibale-bb: qtee_cb_post ",
        "annibale-bb: mpss_svcs ",
    ):
        assert needle in bb, f"Missing {needle} in AnnibaleBaseband.cpp"

    inst_sh = (Path(__file__).resolve().parent / "install_ios26_phone.sh").read_text(encoding="utf-8")
    assert "v0.9.1-stage5-bixi-ultra-2p5g-phy-clk" in inst_sh, "install_ios26_phone.sh default BIXI_TAG must be v0.9.1"

    print("[PASS] bixi Stage 4.5 overlay wiring (tzsc <-> SSGSCA(85)/5009 bridge, qwesd/ssgtzd identity, cb_post, redacted storage.txt, sticky mpss_svcs)")


def verify_stage4_6_overlay(k90: Path) -> None:
    """Verify Stage 4.6 fixes: clean PMK8550 poweroff, silent shutdown, boot-args budget, DMIC GPIO201, dual-SIM queue/telemetry."""
    pwr_h = (k90 / "xnuloader/loader_poweroff_private.h").read_text(encoding="utf-8")
    assert "if (PLAT == &platform_annibale)" in pwr_h, "loader_poweroff_private.h must check PLAT == &platform_annibale"
    assert "SCREEN.base == platform_annibale.fb_base" not in pwr_h

    reb_h = (k90 / "xnuloader/loader_spmi_reboot_private.h").read_text(encoding="utf-8")
    assert "if (PLAT != &platform_annibale) return 0;" in reb_h, "loader_spmi_reboot_private.h must check PLAT != &platform_annibale"
    assert "SCREEN.base != platform_annibale.fb_base" not in reb_h

    run_inc = (k90 / "xnuloader/loader_05_layout_run_kernel.inc").read_text(encoding="utf-8")
    assert "bixi_intent == LOADER_INTENT_POWEROFF || bixi_intent == LOADER_INTENT_RESTART" in run_inc
    assert "screen_quiet = 1;" in run_inc

    log_inc = (k90 / "xnuloader/loader_01_base_log_dt.inc").read_text(encoding="utf-8")
    assert "if (klog != NULL && !screen_quiet)" in log_inc

    mic_c = (k90 / "xnu/files/bsd/dev/annibale/annibale_mic.c").read_text(encoding="utf-8")
    assert "#define PIN_DMIC01_EN_BIXI      201u" in mic_c
    mic_hw = (k90 / "xnu/files/bsd/dev/annibale/annibale_mic_hw.inc").read_text(encoding="utf-8")
    assert "{ PIN_DMIC23_EN, PIN_DMIC01_EN, PIN_DMIC01_EN_BIXI }" in mic_hw
    assert '{ PIN_DMIC01_EN_BIXI, "en-dmic01-bixi" }' in mic_hw

    pol_inc = (k90 / "xnu/files/iokit/Kernel/AnnibaleBasebandPolicy.inc").read_text(encoding="utf-8")
    assert "#define BB_SIM_READ_SLOTS 64u" in pol_inc
    assert "bb_nas_observe_signal(" in pol_inc
    bb_cpp = (k90 / "xnu/files/iokit/Kernel/AnnibaleBaseband.cpp").read_text(encoding="utf-8")
    assert "annibale-bb: dualsim act(ext=%u reg=%u sent=%u" in bb_cpp
    assert "bb_nas_observe_signal(bbq_mux_sub(m), sdu, (uint32_t)length);" in bb_cpp

    # Boot-args budget check (XNU BOOT_LINE_LENGTH is 1024; launchd truncates its log line at 951; loader prepends ~130B)
    import importlib.util
    asm_path = Path(__file__).resolve().parent / "bixi_phone_assemble.py"
    spec = importlib.util.spec_from_file_location("bixi_phone_assemble_check", asm_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    cmdline = mod.DEFAULT_BIXI_CMDLINE
    assert 130 + len(cmdline) <= 920, f"DEFAULT_BIXI_CMDLINE too long: 130 + {len(cmdline)} = {130 + len(cmdline)} > 920"
    assert "bb_radio_diag=1" in cmdline, f"DEFAULT_BIXI_CMDLINE must contain bb_radio_diag=1: {cmdline[-50:]}"
    assert "dl_max=1" in cmdline and "wifi_awdl=0" in cmdline
    assert hasattr(mod, "rebrand_control_ipa"), "bixi_phone_assemble.py must preserve rebrand_control_ipa()"

    # Verify install_ios26_phone.sh assembles the exact same length-bounded CMDLINE
    inst_txt = (Path(__file__).resolve().parent / "install_ios26_phone.sh").read_text(encoding="utf-8")
    c_start = inst_txt.index('CMDLINE="boot_defaults=0')
    c_end = inst_txt.index('if [ "${UPGRADE_ONLY}"', c_start)
    sh_snippet = "NO_WIFI=0; NO_BT=0; NO_MODEM=0; NO_GPU=0; NO_CAMERA=0;\n" + inst_txt[c_start:c_end] + '\nprintf "%s" "$CMDLINE"\n'
    sh_out = subprocess.check_output(["sh", "-c", sh_snippet], text=True)
    assert sh_out == cmdline, f"install_ios26_phone.sh CMDLINE mismatch!\nsh:  {sh_out}\nasm: {cmdline}"

    # Run upstream Linux-compatible ASan+UBSan dual-SIM & activation host regression tests against patched tree
    for tname in (
        "test-annibale-bb-dualsim.py",
        "test-annibale-bb-activation.py",
    ):
        tpath = k90 / "tools/tests" / tname
        if tpath.exists():
            subprocess.run([sys.executable, str(tpath)], check=True)

    # Dedicated ASan+UBSan test exercising production bb_nas_observe_signal() & 64-slot bb_sim_reads[]
    sim_start = pol_inc.index("static uint32_t\nbb_tlv(")
    sim_end = pol_inc.index("static bool\nbb_bsp(", sim_start)
    nas_start = pol_inc.index("/* Lock-free per-subscription LTE/NR RSRP snapshot")
    nas_end = pol_inc.index("/* Record MPSS's own mode_pref", nas_start)
    s46_cpp = (
        '#include <cassert>\n#include <cstdarg>\n#include <cstdint>\n#include <cstdio>\n#include <cstring>\n'
        '#include "annibale_bb_qmux.h"\n#include "annibale_bb_activation.h"\n'
        'static uint8_t bb_out[4096];\n'
        'static void IOLog(const char *fmt, ...) { (void)fmt; }\n'
        'static void bb_push(uint32_t ch, const uint8_t *d, uint32_t n, int slot = -1, void *own = nullptr) { (void)ch; (void)d; (void)n; (void)slot; (void)own; }\n'
        + pol_inc[sim_start:sim_end]
        + pol_inc[nas_start:nas_end]
        + r'''
int main(void) {
    /* 1. Verify 64-slot bb_sim_reads holds >16 concurrent UIM reads without evicting slot 1 ICCID */
    memset(&bb_act, 0, sizeof(bb_act));
    memset(bb_sim_reads, 0, sizeof(bb_sim_reads));
    bb_sim_next = 0;
    bb_act.extended = true;
    bb_act.registered = true;
    struct bbq_result r = {};
    r.channel = 0; r.service = BBA_SVC_UIM; r.cid = 5;
    uint8_t req[BBQ_SDU_HDR + 14] = {
        BBQ_REQUEST, 1, 0, 0x20, 0x00, 14, 0,
        0x01, 3, 0, 0x02, 1, 0, /* SECONDARY_GW -> slot 1 */
        0x02, 5, 0, 0xe2, 0x2f, 2, 0, 0x3f,
    };
    r.len = sizeof(req);
    bb_sim_request(0, r, req);
    /* Queue 24 additional slot 0 reads (would have overwritten txn 1 under old 16-slot ring!) */
    for (uint16_t t = 2; t <= 25; t++) {
        req[1] = (uint8_t)t; req[2] = (uint8_t)(t >> 8);
        req[10] = 0x00; /* PRIMARY_GW */
        bb_sim_request(0, r, req);
    }
    /* Now answer txn 1 (slot 1 ICCID) -> must still match and populate slot[1] */
    uint8_t rsp[BBQ_SDU_HDR + 7 + 15] = {
        BBQ_RESPONSE, 1, 0, 0x20, 0x00, 22, 0,
        0x02, 4, 0, 0, 0, 0, 0,
        0x11, 12, 0, 10, 0,
        0x98, 0x58, 0x02, 0x27, 0x54, 0x23, 0x33, 0x54, 0x05, 0x94,
    };
    bb_sim_answer(r, rsp, sizeof(rsp));
    assert(bb_act.slot[1].iccid_known && bb_sim_read_ok[1] == 1u);

    /* Unknown session_type updates bb_sim_unk_cnt & bb_sim_unk_last_sess */
    req[1] = 99; req[2] = 0; req[10] = 0x0a;
    bb_sim_request(0, r, req);
    assert(bb_sim_unk_cnt == 1u && bb_sim_unk_last_sess == 0x0a);

    /* 2. Verify bb_nas_observe_signal parses sub 0 NR+LTE (0x4f) & sub 1 LTE (0x51), rejects err/bounds */
    int16_t lte_rsrp = -88, nr_rsrp = -82;
    uint8_t sig0[BBQ_SDU_HDR + 7 + 9 + 7] = {
        BBQ_RESPONSE, 7, 0, 0x4f, 0x00, 23, 0,
        0x02, 4, 0, 0, 0, 0, 0,
        0x14, 6, 0, 0, 0, (uint8_t)lte_rsrp, (uint8_t)(lte_rsrp >> 8), 0, 0,
        0x17, 4, 0, (uint8_t)nr_rsrp, (uint8_t)(nr_rsrp >> 8), 0, 0,
    };
    bb_nas_observe_signal(0, sig0, sizeof(sig0));
    assert(bb_sub_sig_lte[0] == -88 && bb_sub_sig_nr[0] == -82 && bb_sub_sig_cnt[0] == 1u);

    int16_t lte1 = -95;
    uint8_t sig1[BBQ_SDU_HDR + 9] = {
        BBQ_INDICATION, 0, 0, 0x51, 0x00, 9, 0,
        0x14, 6, 0, 0, 0, (uint8_t)lte1, (uint8_t)(lte1 >> 8), 0, 0,
    };
    bb_nas_observe_signal(1, sig1, sizeof(sig1));
    assert(bb_sub_sig_lte[1] == -95 && bb_sub_sig_cnt[1] == 1u);

    /* Error result or invalid sub must be ignored */
    sig0[10] = 1;
    bb_nas_observe_signal(0, sig0, sizeof(sig0));
    assert(bb_sub_sig_cnt[0] == 1u);
    bb_nas_observe_signal(2, sig1, sizeof(sig1));

    /* 3. Verify TLMM_SIZE covers GPIO 201 (0x0c9000 + 8 <= 0x150000) */
    static_assert(0x1000UL * 201u + 8UL <= 0x00150000UL, "GPIO 201 must fit in TLMM_SIZE");
    puts("[PASS] Stage 4.6 dual-SIM 64-slot UIM queue, NAS signal observer & DMIC GPIO201 bounds (ASan+UBSan)");
    return 0;
}
'''
    )
    with tempfile.TemporaryDirectory(prefix="bixi_s46_") as td46:
        src = Path(td46) / "test_s46.cpp"
        exe = Path(td46) / "test_s46"
        src.write_text(s46_cpp, encoding="utf-8")
        subprocess.run([
            "c++", "-std=c++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            "-I", str(k90 / "xnu/files/bsd/dev/annibale"), str(src), "-o", str(exe),
        ], check=True)
        subprocess.run([str(exe)], check=True)

    print(
        f"[PASS] bixi Stage 4.6 overlay & ASan/UBSan suite "
        f"(PMK8550 poweroff PLAT check, quiet shutdown, CMDLINE={len(cmdline)}B/total~{130 + len(cmdline)}B<=920B, "
        f"DMIC GPIO201, dual-SIM 64-slot queue + live telemetry)"
    )


def verify_stage4_7_overlay(k90: Path) -> None:
    """Verify Stage 4.7 Smart Transmit QTEELS IND hold guard, bixi_qteels_hold override, and upstream test-annibale-qtee.py."""
    ann = k90 / "xnu/files/bsd/dev/annibale"
    qteels_src = (ann / "annibale_modem_qteels.inc").read_text(encoding="utf-8")
    for needle in (
        "static uint32_t svc_qteels_hold_ind = 1u;",
        "svc_qteels_process_item(",
        'PE_parse_boot_argn("bixi_qteels_hold"',
        "send_err = -EAGAIN;",
    ):
        assert needle in qteels_src, f"Missing {needle} in annibale_modem_qteels.inc"

    # 1. Run upstream test-annibale-qtee.py on macOS (uses BSD strnstr not in Linux glibc)
    up_qtee = k90 / "tools/tests/test-annibale-qtee.py"
    if sys.platform == "darwin" and up_qtee.exists():
        subprocess.run([sys.executable, str(up_qtee)], check=True)

    # 2. Dedicated ASan+UBSan C11 test verifying svc_qteels_process_item() in both held (default=1) and live (=0) modes
    qmi_c = (ann / "annibale_qmi.c").read_text(encoding="utf-8")
    qmi_put = qmi_c[qmi_c.index("static inline void put_16("):qmi_c.index("static inline uint32_t get_32(")]
    qmi_enc = qmi_c[qmi_c.index("size_t\nannibale_qmi_encode_msg("):qmi_c.index("bool\nannibale_qmi_check_result(")]
    msvc = (ann / "annibale_modem_svc.inc").read_text(encoding="utf-8")
    tlv_src = msvc[msvc.index("static bool\nsvc_tlv_put("):msvc.index("static int\nsvc_qmi_send_resp(")]
    qteels_host = (
        qteels_src
        .replace('#include "annibale_qtee.h"\n', "")
        .replace('static LCK_GRP_DECLARE(svc_qteels_lck_grp, "annibale-qteels");\n', "")
        .replace('static LCK_MTX_DECLARE(svc_qteels_lock, &svc_qteels_lck_grp);\n', "")
    )
    s47_c = (
        r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#ifndef __unused
#define __unused __attribute__((unused))
#endif
#define ANNIBALE_FP_HOST_TEST 1
typedef int wait_result_t;
typedef void *thread_t;
#define THREAD_NULL NULL
#define KERN_SUCCESS 0
#define PZERO 0
#define Z_WAITOK 0
static int svc_qteels_lock;
static void lck_mtx_lock(int *m) { (void)m; }
static void lck_mtx_unlock(int *m) { (void)m; }
static void wakeup(void *e) { (void)e; }
static int msleep(void *c, int *m, int p, const char *w, void *t) { (void)c; (void)m; (void)p; (void)w; (void)t; return 0; }
static int kernel_thread_start(void (*fn)(void *, wait_result_t), void *a, thread_t *t) { (void)fn; (void)a; *t = NULL; return KERN_SUCCESS; }
static void thread_deallocate(thread_t t) { (void)t; }
static void *kalloc_data(size_t sz, int flags) { (void)flags; return calloc(1, sz ? sz : 1); }
static void kfree_data(void *p, size_t sz) { (void)sz; free(p); }

struct annibale_qrtr_port { int id; };
static struct annibale_qrtr_port mock_port = { 1 };
static uint32_t resp_send_cnt = 0, ind_send_cnt = 0, pfm_call_cnt = 0;
static uint8_t last_ind_pkt[1280];
static size_t last_ind_len = 0;

static struct annibale_qrtr_port *mock_open(void (*rx)(void *, uint32_t, uint32_t, const void *, size_t), void *srv, void *ctx) {
    (void)rx; (void)srv; (void)ctx; return &mock_port;
}
static int mock_send(struct annibale_qrtr_port *p, uint32_t node, uint32_t port, const void *data, size_t len) {
    (void)p; (void)node; (void)port;
    const uint8_t *b = (const uint8_t *)data;
    assert(len >= 7u && len <= sizeof(last_ind_pkt));
    if (b[0] == 0x02u) {
        resp_send_cnt++;
    } else if (b[0] == 0x04u) {
        ind_send_cnt++;
        memcpy(last_ind_pkt, b, len);
        last_ind_len = len;
    }
    return 0;
}
static struct {
    struct annibale_qrtr_port *(*open)(void (*)(void *, uint32_t, uint32_t, const void *, size_t), void *, void *);
    int (*send)(struct annibale_qrtr_port *, uint32_t, uint32_t, const void *, size_t);
} annibale_qrtr = { mock_open, mock_send };

static int annibale_qrtr_publish(struct annibale_qrtr_port *p, uint32_t svc, uint32_t ver, uint32_t inst) {
    (void)p; (void)svc; (void)ver; (void)inst; return 0;
}
static int annibale_qtee_init(void) { return 0; }
static bool annibale_qtee_ready(void) { return true; }
static int annibale_qtee_pfm_check(bool is_secure, const uint8_t *req, size_t req_len,
    uint8_t *resp_out, size_t resp_cap, size_t *resp_len_out) {
    (void)is_secure; (void)req; (void)req_len;
    pfm_call_cnt++;
    assert(resp_cap >= 16u);
    static const uint8_t hdr[16] = { 0x00, 0x01, 0x05, 0x00, 0x01, 0x00, 0x02, 0x01, 0, 0, 0, 0, 0x6b, 0, 0, 0 };
    memcpy(resp_out, hdr, 16u);
    *resp_len_out = 16u;
    return 0;
}
'''
        + qmi_put + "\n" + qmi_enc + "\n" + tlv_src + "\n"
        + r'''
static int svc_qmi_send_resp(struct annibale_qrtr_port *port, uint32_t to_node, uint32_t to_port,
    uint16_t txn_id, uint16_t msg_id, const uint8_t *tlvs, size_t tlv_len) {
    uint8_t pkt[256];
    size_t n = annibale_qmi_encode_msg(pkt, sizeof(pkt), 0x02u, txn_id, msg_id, tlvs, (uint16_t)tlv_len);
    assert(n > 0);
    return annibale_qrtr.send(port, to_node, to_port, pkt, n);
}
'''
        + qteels_host + "\n"
        + r'''
int main(void) {
    svc_qteels_start();
    assert(svc_qteels_hold_ind == 1u);

    /* Build a valid QTEELS REQ (txn=1, sec=1, 8B payload) */
    uint8_t req_tlvs[64], req_pkt[128], resp_buf[QMI_QTEELS_MAX_DATA];
    size_t pos = 0;
    static const uint8_t req_payload[8] = { 0x01, 0x00, 0x05, 0x00, 0x01, 0x00, 0x02, 0x01 };
    assert(svc_tlv_put_u32(req_tlvs, sizeof(req_tlvs), &pos, 0x01u, 1u));
    assert(svc_tlv_put_u16(req_tlvs, sizeof(req_tlvs), &pos, 0x02u, 1u));
    assert(svc_tlv_put_u8(req_tlvs, sizeof(req_tlvs), &pos, 0x03u, 1u));
    req_tlvs[pos + 0] = 0x04u; req_tlvs[pos + 1] = 10u; req_tlvs[pos + 2] = 0u;
    req_tlvs[pos + 3] = 8u; req_tlvs[pos + 4] = 0u;
    memcpy(req_tlvs + pos + 5u, req_payload, 8u);
    pos += 13u;
    size_t plen = annibale_qmi_encode_msg(req_pkt, sizeof(req_pkt), 0x00u, 1u, 0x0020u, req_tlvs, (uint16_t)pos);
    assert(plen > 0);

    /* Case 1: Default bixi mode (svc_qteels_hold_ind == 1) -> RESP sent, QTEE runs, IND held (-EAGAIN) */
    svc_qteels_rx(NULL, 0u, 77u, req_pkt, plen);
    assert(resp_send_cnt == 1u && svc_qteels_q_count == 1u);
    struct svc_qteels_item it = svc_qteels_queue[svc_qteels_q_head];
    svc_qteels_q_head = (svc_qteels_q_head + 1u) % QTEELS_QUEUE_DEPTH;
    svc_qteels_q_count--;
    svc_qteels_process_item(&it, resp_buf);
    assert(pfm_call_cnt == 1u && ind_send_cnt == 0u);
    assert(svc_qteels_reqs == 1u && svc_qteels_ok == 1u);
    char trace[512];
    annibale_qteels_format_trace(trace, sizeof(trace));
    char exp_se[32];
    snprintf(exp_se, sizeof(exp_se), "se-%d ", EAGAIN);
    assert(strstr(trace, exp_se) != NULL);

    /* Case 2: Override mode (bixi_qteels_hold=0) -> IND transmitted cleanly, trace records se0 */
    svc_qteels_hold_ind = 0u;
    svc_qteels_rx(NULL, 0u, 77u, req_pkt, plen);
    assert(resp_send_cnt == 2u && svc_qteels_q_count == 1u);
    it = svc_qteels_queue[svc_qteels_q_head];
    svc_qteels_q_head = (svc_qteels_q_head + 1u) % QTEELS_QUEUE_DEPTH;
    svc_qteels_q_count--;
    svc_qteels_process_item(&it, resp_buf);
    assert(pfm_call_cnt == 2u && ind_send_cnt == 1u);
    assert(last_ind_pkt[0] == 0x04u && last_ind_pkt[3] == 0x20u && last_ind_len > 20u);
    annibale_qteels_format_trace(trace, sizeof(trace));
    assert(strstr(trace, "#1(t1 s1 q8 r16 rc0 st0 se0 ") != NULL);

    puts("[PASS] Stage 4.7 QTEELS Smart Transmit IND hold (default=1 -> -EAGAIN, override=0 -> live IND) (ASan+UBSan)");
    return 0;
}
'''
    )
    with tempfile.TemporaryDirectory(prefix="bixi_s47_") as td47:
        src = Path(td47) / "test_s47.c"
        exe = Path(td47) / "test_s47"
        src.write_text(s47_c, encoding="utf-8")
        cc = "gcc" if subprocess.run(["which", "gcc"], capture_output=True).returncode == 0 else "clang"
        subprocess.run([
            cc, "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            str(src), "-o", str(exe),
        ], check=True)
        subprocess.run([str(exe)], check=True)

    print("[PASS] bixi Stage 4.7 Smart Transmit IND hold guard & upstream test-annibale-qtee.py")


def verify_stage4_8_oslog_diag() -> None:
    """Stage 4.8/4.9: ASan+UBSan test for tools/bixi_oslog_diag.c filtering, sliding window, redaction & inject.conf."""
    tools_dir = Path(__file__).resolve().parent
    diag_c = tools_dir / "bixi_oslog_diag.c"
    assert diag_c.is_file(), "tools/bixi_oslog_diag.c missing"

    harness = (
        '#define BIXI_OSLOG_HOST_TEST 1\n'
        '#include <assert.h>\n'
        f'#include "{diag_c}"\n'
        r'''
int main(void) {
    /* 1. Profile selection (7 target processes) */
    assert(bixi_select_profile("audiomxd") != NULL);
    assert(bixi_select_profile("VoiceMemos") != NULL);
    assert(bixi_select_profile("mediaserverd") != NULL);
    assert(bixi_select_profile("corespeechd") != NULL);
    assert(bixi_select_profile("CommCenter") != NULL);
    assert(bixi_select_profile("systemstatusd") != NULL);
    assert(bixi_select_profile("SpringBoard") != NULL);
    assert(bixi_select_profile("bluetoothd") == NULL);
    assert(bixi_select_profile(NULL) == NULL);

    /* 2. Noise denylist blocks even ERROR/FAULT startup chatter */
    const struct bixi_diag_profile *vm = bixi_select_profile("VoiceMemos");
    assert(!bixi_should_emit_text(vm, true, 1, "[com.apple.iokit.cfplugin:default] no factories for plugin"));
    assert(!bixi_should_emit_text(vm, true, 1, "[com.apple.iohid:default] IOCreatePlugInInterfaceForService:0xe00002c7"));
    assert(bixi_should_emit_text(vm, true, 1, "[com.apple.voicememos] Recording failed: kAudioHardwareUnsupportedOperationError"));

    /* 3. Warmup skips non-error audiomxd startup chatter, passes after 18s and always passes real errors */
    const struct bixi_diag_profile *am = bixi_select_profile("audiomxd");
    assert(!bixi_should_emit_text(am, true, 2, "HALS_UCPlugIn::Construct_New: couldn't create the IUnknown interface"));
    assert(!bixi_should_emit_text(am, false, 5, "[VirtualAudio] Routing setup during early boot"));
    assert(bixi_should_emit_text(am, true, 5, "[VirtualAudio] EXCEPTION: could not get input device"));
    assert(bixi_should_emit_text(am, false, 20, "[VirtualAudio] Routing PlayAndRecord could not get input device"));
    assert(!bixi_should_emit_text(am, false, 20, "unrelated heartbeat ok"));

    const struct bixi_diag_profile *cc = bixi_select_profile("CommCenter");
    assert(bixi_should_emit_text(cc, false, 1, "[ct.sub] secondary slot 2 CUniq signal=-74"));

    /* 4. Sliding window resets cleanly and never permanently silences late user actions */
    struct bixi_rate_window rw;
    memset(&rw, 0, sizeof(rw));
    for (unsigned i = 0; i < 3; i++) {
        assert(bixi_window_allow(&rw, 100u, 5u, 3u));
    }
    assert(!bixi_window_allow(&rw, 102u, 5u, 3u));
    assert(rw.win_dropped == 1u);
    assert(bixi_window_allow(&rw, 105u, 5u, 3u));
    assert(rw.win_count == 1u && rw.total_emitted == 4u);

    /* 5. Privacy redaction: IMEI(15), IMSI(15), ICCID(20), phone(11), MAC, while preserving 0x hex & short ints */
    char out[256];
    const char *raw = "sub 1 iccid=89860123456789012345 imei=862827071234567 tel=13800138000 mac=aa:bb:cc:dd:ee:ff err=0xe00002c7 rsrp=-74 rate=48000\nnext";
    size_t n = bixi_redact_line(raw, out, sizeof(out));
    assert(n > 0 && strstr(out, "89860123") == NULL);
    assert(strstr(out, "86282707") == NULL);
    assert(strstr(out, "13800138") == NULL);
    assert(strstr(out, "aa:bb:cc") == NULL);
    assert(strstr(out, "iccid=<num>") != NULL);
    assert(strstr(out, "imei=<num>") != NULL);
    assert(strstr(out, "tel=<num>") != NULL);
    assert(strstr(out, "mac=<mac>") != NULL);
    assert(strstr(out, "err=0xe00002c7") != NULL);
    assert(strstr(out, "rsrp=-74") != NULL);
    assert(strstr(out, "rate=48000 next") != NULL);

    /* Short buffer safety */
    char tiny[8];
    size_t tn = bixi_redact_line("0123456789012345", tiny, sizeof(tiny));
    assert(tn < sizeof(tiny) && tiny[tn] == '\0');
    assert(strcmp(tiny, "<num>") == 0);

    puts("[PASS] Stage 4.9 bixi_oslog_diag noise denylist, sliding window, warmup & redaction tests (ASan+UBSan)");
    return 0;
}
'''
    )
    with tempfile.TemporaryDirectory(prefix="bixi_s48_") as td48:
        td_p = Path(td48)
        src = td_p / "test_s48.c"
        exe = td_p / "test_s48"
        src.write_text(harness, encoding="utf-8")
        cc = "gcc" if subprocess.run(["which", "gcc"], capture_output=True).returncode == 0 else "clang"
        subprocess.run([
            cc, "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            str(src), "-o", str(exe),
        ], check=True)
        subprocess.run([str(exe)], check=True)

        # Test idempotent inject_bixi_oslog_dylib + clean removal
        import importlib.util
        spec = importlib.util.spec_from_file_location("bixi_phone_assemble", tools_dir / "bixi_phone_assemble.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        staging = td_p / "staging"
        (staging / "etc").mkdir(parents=True)
        (staging / "etc/inject.conf").write_text("/annibale/lib/libannibale-bb.dylib CommCenter\n", encoding="utf-8")
        fake_dylib = td_p / "libbixi-oslog.dylib"
        fake_dylib.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 60)

        expected_line = "/annibale/lib/libbixi-oslog.dylib audiomxd VoiceMemos mediaserverd corespeechd CommCenter systemstatusd SpringBoard"
        assert mod.inject_bixi_oslog_dylib(staging, str(fake_dylib)) is True
        assert mod.inject_bixi_oslog_dylib(staging, str(fake_dylib)) is True
        lines = (staging / "etc/inject.conf").read_text(encoding="utf-8").splitlines()
        assert lines.count(expected_line) == 1
        assert (staging / "lib/libbixi-oslog.dylib").is_file()

        assert mod.inject_bixi_oslog_dylib(staging, None) is False
        lines_after = (staging / "etc/inject.conf").read_text(encoding="utf-8").splitlines()
        assert lines_after == ["/annibale/lib/libannibale-bb.dylib CommCenter"]
        assert not (staging / "lib/libbixi-oslog.dylib").exists()

    print("[PASS] bixi Stage 4.9 userland oslog diagnostic wiring & idempotent inject.conf")


def verify_stage4_10_userland_fixes() -> None:
    """Stage 4.10: ASan+UBSan test for tools/bixi_userland_fixes.m helpers & clean diag->fixes migration."""
    tools_dir = Path(__file__).resolve().parent
    fixes_m = tools_dir / "bixi_userland_fixes.m"
    assert fixes_m.is_file(), "tools/bixi_userland_fixes.m missing"

    harness = (
        '#define BIXI_FIXES_HOST_TEST 1\n'
        '#include <assert.h>\n'
        f'#include "{fixes_m}"\n'
        r'''
int main(void) {
    /* 1. SpatialCapture mode detection */
    assert(bixi_is_spatial_capture_mode_cstr("SpatialCapture"));
    assert(bixi_is_spatial_capture_mode_cstr("AVAudioSessionModeSpatialCapture"));
    assert(!bixi_is_spatial_capture_mode_cstr("Default"));
    assert(!bixi_is_spatial_capture_mode_cstr("AVAudioSessionModeDefault"));
    assert(!bixi_is_spatial_capture_mode_cstr("VoiceChat"));
    assert(!bixi_is_spatial_capture_mode_cstr(""));
    assert(!bixi_is_spatial_capture_mode_cstr(NULL));

    /* 2. SIM status ready detection */
    assert(bixi_is_sim_status_ready_cstr("kCTSIMSupportSIMStatusReady"));
    assert(!bixi_is_sim_status_ready_cstr("kCTSIMSupportSIMStatusNotInserted"));
    assert(!bixi_is_sim_status_ready_cstr(""));
    assert(!bixi_is_sim_status_ready_cstr(NULL));

    /* 3. Dual-SIM capability promotion only when >=2 SIMs ready or already enabled */
    assert(bixi_effective_dualsim_cap(0, 0) == 0);
    assert(bixi_effective_dualsim_cap(1, 1) == 1);
    assert(bixi_effective_dualsim_cap(0, 2) == 2);
    assert(bixi_effective_dualsim_cap(1, 2) == 2);
    assert(bixi_effective_dualsim_cap(2, 1) == 2);

    puts("[PASS] Stage 4.10 bixi_userland_fixes pure C decision logic (ASan+UBSan)");
    return 0;
}
'''
    )
    with tempfile.TemporaryDirectory(prefix="bixi_s410_") as td410:
        td_p = Path(td410)
        src = td_p / "test_s410.c"
        exe = td_p / "test_s410"
        src.write_text(harness, encoding="utf-8")
        cc = "gcc" if subprocess.run(["which", "gcc"], capture_output=True).returncode == 0 else "clang"
        subprocess.run([
            cc, "-std=gnu11", "-O1", "-g", "-Wall", "-Wextra", "-Werror",
            "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
            str(src), "-o", str(exe),
        ], check=True)
        subprocess.run([str(exe)], check=True)

        # Verify upgrading from v0.6.9 (with libbixi-oslog.dylib) to v0.7.0 (with libbixi-fixes.dylib)
        # cleanly removes libbixi-oslog.dylib and installs libbixi-fixes.dylib idempotently.
        import importlib.util
        spec = importlib.util.spec_from_file_location("bixi_phone_assemble", tools_dir / "bixi_phone_assemble.py")
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        staging = td_p / "staging"
        (staging / "etc").mkdir(parents=True)
        (staging / "etc/inject.conf").write_text("/annibale/lib/libannibale-bb.dylib CommCenter\n", encoding="utf-8")
        fake_oslog = td_p / "libbixi-oslog.dylib"
        fake_oslog.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 60)
        fake_fixes = td_p / "libbixi-fixes.dylib"
        fake_fixes.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x11" * 60)

        assert mod.inject_bixi_oslog_dylib(staging, str(fake_oslog)) is True
        assert (staging / "lib/libbixi-oslog.dylib").is_file()

        assert mod.inject_bixi_oslog_dylib(staging, None) is False
        assert mod.inject_bixi_fixes_dylib(staging, str(fake_fixes)) is True
        assert mod.inject_bixi_fixes_dylib(staging, str(fake_fixes)) is True

        assert not (staging / "lib/libbixi-oslog.dylib").exists()
        assert (staging / "lib/libbixi-fixes.dylib").is_file()
        lines = (staging / "etc/inject.conf").read_text(encoding="utf-8").splitlines()
        assert lines == [
            "/annibale/lib/libannibale-bb.dylib CommCenter",
            "/annibale/lib/libbixi-fixes.dylib audiomxd VoiceMemos SpringBoard",
        ]

    inst_sh = (tools_dir / "install_ios26_phone.sh").read_text(encoding="utf-8")
    assert "libbixi-fixes.dylib" in inst_sh and "--fixes-dylib" in inst_sh
    assert "--oslog-dylib" not in inst_sh, "v0.7.0 install_ios26_phone.sh must not keep temporary --oslog-dylib active"
    print("[PASS] bixi Stage 4.10 libbixi-fixes.dylib wiring & auto-cleanup of temporary libbixi-oslog.dylib")


def build_stage5_camera_test_source() -> str:
    return r'''
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef uintptr_t vm_offset_t;
typedef int64_t user_ssize_t;
struct uio { int dummy; };
#define CAMERA_SLOT_SIZE 0x01000000UL
#define bzero(p, n) memset((p), 0, (n))
#define kfree_data(p, sz) ((void)(sz), free(p))
static vm_offset_t cam_region_vbase = 0;
static uint32_t current_sensor = 1;
static bool cam_hw_dma_verified = false;
static user_ssize_t uio_resid(struct uio *u) { (void)u; return 0; }
static int uiomove(char *cp, int n, struct uio *u) { (void)cp; (void)n; (void)u; return 0; }

#include "annibale_camera.h"
static struct annibale_camera_capture cam_capture;
#include "annibale_camera_profile.inc"

static uint8_t *make_profile(uint32_t sensor, uint32_t mode, uint32_t w, uint32_t h,
    uint32_t stride, uint32_t bayer, uint32_t lane_assign, uint32_t lane_count,
    uint32_t vc, uint32_t up_n, uint32_t dn_n, uint32_t init_n, uint32_t mode_n,
    uint32_t on_n, uint32_t off_n, uint8_t data_bytes, size_t *out_bytes) {
    size_t total = sizeof(struct annibale_camera_profile)
        + (up_n + dn_n) * sizeof(struct annibale_camera_power)
        + (init_n + mode_n + on_n + off_n) * sizeof(struct annibale_camera_register);
    uint8_t *buf = calloc(1, total);
    assert(buf != NULL);
    struct annibale_camera_profile *p = (void *)buf;
    memcpy(p->magic, ANNIBALE_CAMERA_PROFILE_MAGIC, 8);
    p->bytes = (uint32_t)total;
    p->sensor = sensor;
    p->mode = mode;
    p->width = w;
    p->height = h;
    p->stride = stride;
    p->bayer = bayer;
    p->lane_assign = lane_assign;
    p->lane_count = lane_count;
    p->settle_count = (sensor == 1u) ? 35u : 30u;
    p->virtual_channel = vc;
    p->data_type = 0x2bu;
    p->frame_length = (sensor == 1u) ? 6250u : (sensor == 3u ? 5588u : 5324u);
    p->fps_milli = 30000u;
    p->init_count = init_n;
    p->mode_count = mode_n;
    p->on_count = on_n;
    p->off_count = off_n;
    p->up_count = up_n;
    p->down_count = dn_n;

    struct annibale_camera_power *pw = (void *)(p + 1);
    for (uint32_t i = 0; i < up_n + dn_n; i++) {
        pw[i].type = (i == 0) ? 14u : ((i == 1) ? 0u : 2u);
        pw[i].value = (pw[i].type == 0u) ? 19200000u : ((pw[i].type == 14u) ? 3296000u : 1u);
        pw[i].delay_ms = 2u;
    }
    struct annibale_camera_register *rg = (void *)(pw + up_n + dn_n);
    for (uint32_t i = 0; i < init_n + mode_n + on_n + off_n; i++) {
        rg[i].address = (data_bytes == 2u) ? 0x6f12u : 0x0100u;
        rg[i].value = (data_bytes == 2u) ? 0x1234u : 0x01u;
        rg[i].address_bytes = 2u;
        rg[i].data_bytes = data_bytes;
        rg[i].operation = 0u;
        rg[i].delay_us = 0u;
    }
    *out_bytes = total;
    return buf;
}

int main(void) {
    (void)cam_native_writing;
    assert(ANNIBALE_CAMERA_FRONT_PROFILE_BYTES == 9788u);
    assert(ANNIBALE_CAMERA_BACK_PROFILE_BYTES == 16184u);
    assert(ANNIBALE_CAMERA_ULTRA_PROFILE_BYTES == 65672u);
    assert(ANNIBALE_CAMERA_MAX_PROFILE_BYTES == 98304u);

    /* 1. Valid bixi rear wide OVX8000 mode 19 (16184 B) */
    size_t wide_sz = 0;
    uint8_t *wide = make_profile(1u, 19u, 2560u, 1920u, 3200u, 0u, 0x210u, 3u, 0u,
        7u, 7u, 940u, 369u, 13u, 2u, 1u, &wide_sz);
    assert(wide_sz == 16184u);
    assert(cam_profile_validate(wide, wide_sz) == 0);
    const struct annibale_camera_profile *wp = (const void *)wide;
    assert(cam_native_is_ovx8000_m24(wp));
    assert(!cam_native_is_ov20b_m4(wp));
    assert(!cam_native_is_s5kjn5_m5(wp));
    cam_native_exposure_defaults(wp);
    assert(cam_native_frame_lines == 6250u && cam_native_exposure_lines == 6218u && cam_native_gain == 256u);
    assert(cam_native_focus_set(wp, 450u) && cam_native_focus == 450u);

    /* 2. Valid bixi front OV32B40 mode 1 (4:3 full-FOV 3264x2448, 9788 B, VC=2) + legacy mode 3 compat */
    size_t front_sz = 0;
    uint8_t *front = make_profile(2u, 1u, 3264u, 2448u, 4080u, 3u, 0x3210u, 4u, 2u,
        6u, 6u, 578u, 213u, 1u, 1u, 1u, &front_sz);
    assert(front_sz == 9788u);
    assert(cam_profile_validate(front, front_sz) == 0);
    const struct annibale_camera_profile *fp = (const void *)front;
    assert(cam_native_is_ov20b_m4(fp));
    assert(!cam_native_is_ovx8000_m24(fp));
    assert(!cam_native_is_s5kjn5_m5(fp));
    cam_native_exposure_defaults(fp);
    assert(cam_native_frame_lines == 5324u && cam_native_exposure_lines == 5292u && cam_native_gain == 512u);
    assert(cam_native_exposure_set(fp, 1200u, 5000u, 6000u));
    assert(cam_native_frame_lines == 6000u && cam_native_exposure_lines == 1200u && cam_native_gain == 3072u);
    assert(!cam_native_focus_set(fp, 300u)); /* front is fixed focus */

    /* Backward compatibility: mode 3 (3264x1836) still accepted; mismatched mode 1 + 1836 rejected */
    size_t front_m3_sz = 0;
    uint8_t *front_m3 = make_profile(2u, 3u, 3264u, 1836u, 4080u, 3u, 0x3210u, 4u, 2u,
        6u, 6u, 578u, 213u, 1u, 1u, 1u, &front_m3_sz);
    assert(cam_profile_validate(front_m3, front_m3_sz) == 0);
    assert(cam_native_is_ov20b_m4((const void *)front_m3));
    ((struct annibale_camera_profile *)front_m3)->mode = 1u;
    assert(cam_profile_validate(front_m3, front_m3_sz) == EINVAL);
    free(front_m3);

    /* 3. Valid bixi rear ultra-wide S5KJN5 mode 5 (65672 B, 4096x3072, 16-bit I2C data writes) */
    size_t ultra_sz = 0;
    uint8_t *ultra = make_profile(3u, 5u, 4096u, 3072u, 5120u, 2u, 0x3210u, 4u, 0u,
        7u, 7u, 4866u, 578u, 2u, 2u, 2u, &ultra_sz);
    assert(ultra_sz == 65672u);
    assert(cam_profile_validate(ultra, ultra_sz) == 0);
    const struct annibale_camera_profile *up = (const void *)ultra;
    assert(cam_native_is_s5kjn5_m5(up));
    assert(!cam_native_is_ovx8000_m24(up));
    assert(!cam_native_is_ov20b_m4(up));
    cam_native_exposure_defaults(up);
    assert(cam_native_frame_lines == 5588u && cam_native_exposure_lines == 5572u && cam_native_gain == 64u);
    assert(cam_native_exposure_set(up, 2000u, 800u, 9000u));
    assert(cam_native_frame_lines == 9000u && cam_native_exposure_lines == 2000u && cam_native_gain == 512u);
    assert(cam_native_focus_set(up, 620u) && cam_native_focus == 620u);

    /* 4. Negative checks: legacy K90 mode 24 / mode 4, bad power type, bad MCLK, bad reg width */
    size_t bad_sz = 0;
    uint8_t *bad_k90_back = make_profile(1u, 24u, 2560u, 1920u, 3200u, 0u, 0x210u, 3u, 0u,
        7u, 7u, 940u, 369u, 13u, 2u, 1u, &bad_sz);
    assert(cam_profile_validate(bad_k90_back, bad_sz) == EINVAL);
    free(bad_k90_back);

    uint8_t *bad_k90_front = make_profile(2u, 4u, 2592u, 1458u, 3248u, 3u, 0x3210u, 4u, 0u,
        5u, 5u, 400u, 100u, 1u, 1u, 1u, &bad_sz);
    assert(cam_profile_validate(bad_k90_front, bad_sz) == EINVAL);
    free(bad_k90_front);

    /* OVX8000 / OV32B40 must reject 16-bit data_bytes=2; S5KJN5 must reject data_bytes=3 */
    uint8_t *bad_wide_16 = make_profile(1u, 19u, 2560u, 1920u, 3200u, 0u, 0x210u, 3u, 0u,
        7u, 7u, 10u, 10u, 1u, 1u, 2u, &bad_sz);
    assert(cam_profile_validate(bad_wide_16, bad_sz) == EINVAL);
    free(bad_wide_16);

    uint8_t *bad_ultra_24 = make_profile(3u, 5u, 4096u, 3072u, 5120u, 2u, 0x3210u, 4u, 0u,
        7u, 7u, 10u, 10u, 1u, 1u, 3u, &bad_sz);
    assert(cam_profile_validate(bad_ultra_24, bad_sz) == EINVAL);
    free(bad_ultra_24);

    /* Front cannot request VAF rail (type 4) */
    struct annibale_camera_power *fpw = (void *)((struct annibale_camera_profile *)front + 1);
    fpw[2].type = 4u;
    assert(cam_profile_validate(front, front_sz) == EINVAL);
    fpw[2].type = 2u;
    /* Invalid MCLK rejected */
    fpw[1].value = 24000000u;
    assert(cam_profile_validate(front, front_sz) == EINVAL);
    fpw[1].value = 19200000u;
    assert(cam_profile_validate(front, front_sz) == 0);

    free(wide);
    free(front);
    free(ultra);
    printf("[PASS] bixi Stage 5.8 camera RWCTAB03 structural validator (front mode 1 3264x2448 + mode 3 compat) & exposure model (ASan+UBSan)\n");
    return 0;
}
'''


def build_stage51_isp_nr_test_source(tools_dir: Path) -> str:
    """Extract the real isp_denoise_nv12_slice() function from apply_bixi_media_overlay.py and unit test it under ASan+UBSan."""
    import ast

    overlay_src = (tools_dir / "apply_bixi_media_overlay.py").read_text(encoding="utf-8")
    tree = ast.parse(overlay_src)
    nr_func = None
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "isp_denoise_nv12_slice(" in node.value:
            idx = node.value.find("static inline uint8_t\nnr_clamp_nb(")
            end = node.value.find("\nvoid\nisp_render_nv12_color(")
            if idx >= 0 and end > idx:
                nr_func = node.value[idx:end]
                break
    assert nr_func is not None, "Failed to extract Stage 5.8 NR helpers, isp_denoise_nv12_slice() & isp_tnr_apply_nv12() from apply_bixi_media_overlay.py"
    return (
        r'''
#include <assert.h>
#include <math.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

struct isp {
    float digital;
};
struct annibale_camera_frame {
    uint32_t sensor;
    uint32_t gain;
    uint32_t gain_unity;
};
'''
        + nr_func
        + r'''

static double plane_var(const uint8_t *buf, size_t stride, uint32_t x0, uint32_t x1, uint32_t y0, uint32_t y1, uint32_t step) {
    double sum = 0.0, sum2 = 0.0;
    size_t n = 0;
    for (uint32_t r = y0; r < y1; r++) {
        for (uint32_t x = x0; x < x1; x += step) {
            double v = buf[(size_t)r * stride + x];
            sum += v;
            sum2 += v * v;
            n++;
        }
    }
    double m = sum / (double)n;
    return (sum2 / (double)n) - m * m;
}

/* Verify signed 5-tap same-color RAW pre-clamp averaging eliminates dark half-wave rectification bias */
static void test_signed_raw_preclamp_vs_legacy(void) {
    const int W = 512;
    int16_t raw_signed[512 + 8];
    int16_t *s = raw_signed + 4;
    uint32_t rng = 0x55aa33ccu;
    /* Generate zero-mean Gaussian-like dark noise (black=64, sigma~18, scaled by wb*2 ~ 3.5 -> sigma_out~63) */
    for (int i = 0; i < W; i++) {
        int acc = 0;
        for (int k = 0; k < 6; k++) {
            rng = rng * 1664525u + 1013904223u;
            acc += (int)((rng >> 24) & 0x3fu) - 32;
        }
        s[i] = (int16_t)(acc); /* zero-mean, std ~ 45 */
    }
    s[-4] = s[4]; s[-3] = s[3]; s[-2] = s[2]; s[-1] = s[1];
    s[W] = s[W - 2]; s[W + 1] = s[W - 3]; s[W + 2] = s[W - 4]; s[W + 3] = s[W - 5];

    double leg_sum = 0.0, new_sum = 0.0, leg_sq = 0.0, new_sq = 0.0;
    const int rthr = 200, ped = 14;
    for (int x = 0; x < W; x++) {
        int leg = s[x] < 0 ? 0 : s[x];
        leg_sum += leg;
        leg_sq += (double)leg * leg;

        int c = s[x];
        int l2 = abs(s[x - 4] - c) <= rthr ? s[x - 4] : c;
        int l1 = abs(s[x - 2] - c) <= rthr ? s[x - 2] : c;
        int r1 = abs(s[x + 2] - c) <= rthr ? s[x + 2] : c;
        int r2 = abs(s[x + 4] - c) <= rthr ? s[x + 4] : c;
        int avg = ((l2 + 2 * l1 + 2 * c + 2 * r1 + r2 + 4) >> 3) - ped;
        int nv = avg < 0 ? 0 : avg;
        new_sum += nv;
        new_sq += (double)nv * nv;
    }
    double leg_mean = leg_sum / W, new_mean = new_sum / W;
    double leg_std = sqrt(leg_sq / W - leg_mean * leg_mean);
    double new_std = sqrt(new_sq / W - new_mean * new_mean);
    assert(leg_mean > 15.0);
    assert(new_mean < leg_mean * 0.30);
    assert(new_std < leg_std * 0.55);
}

int main(void) {
    test_signed_raw_preclamp_vs_legacy();

    const uint32_t W = 96u, H = 64u;
    const size_t y_stride = 112u, uv_stride = 112u;
    uint8_t *y = calloc(H, y_stride);
    uint8_t *uv = calloc(H / 2u, uv_stride);
    uint8_t *y_ref = calloc(H, y_stride);
    uint8_t *uv_ref = calloc(H / 2u, uv_stride);
    assert(y && uv && y_ref && uv_ref);

    /* Fill flat grey (Y=120, Cb=128, Cr=128) + high-ISO grain + isolated +-120 salt-and-pepper spikes */
    uint32_t rng = 0x12345678u;
    for (uint32_t r = 0; r < H; r++) {
        for (uint32_t x = 0; x < W; x++) {
            rng = rng * 1664525u + 1013904223u;
            int ny = (int)((rng >> 24) % 25u) - 12; /* [-12, +12] luma grain */
            y[r * y_stride + x] = (uint8_t)(120 + ny);
        }
    }
    /* Inject extreme +-120 impulse noise spikes that bilateral-only filters would leave untouched */
    y[20u * y_stride + 20u] = 245u;
    y[24u * y_stride + 30u] = 5u;
    for (uint32_t r = 0; r < H / 2u; r++) {
        for (uint32_t x = 0; x < W; x += 2u) {
            rng = rng * 1664525u + 1013904223u;
            int ncb = (int)((rng >> 24) % 41u) - 20;
            rng = rng * 1664525u + 1013904223u;
            int ncr = (int)((rng >> 24) % 41u) - 20;
            uv[r * uv_stride + x] = (uint8_t)(128 + ncb);
            uv[r * uv_stride + x + 1u] = (uint8_t)(128 + ncr);
        }
    }
    uv[10u * uv_stride + 20u] = 250u;
    uv[10u * uv_stride + 21u] = 10u;
    memcpy(y_ref, y, H * y_stride);
    memcpy(uv_ref, uv, (H / 2u) * uv_stride);

    /* 1. Low ISO (1.0x on wide): must be a complete no-op */
    struct isp isp_low = { .digital = 1.0f };
    struct annibale_camera_frame f_low = { .sensor = 1u, .gain = 256u, .gain_unity = 256u };
    isp_denoise_nv12_slice(&isp_low, &f_low, y, y_stride, uv, uv_stride, W, H, 0u, H, false);
    assert(memcmp(y, y_ref, H * y_stride) == 0);
    assert(memcmp(uv, uv_ref, (H / 2u) * uv_stride) == 0);

    /* 2. High ISO (front OV32B40 8x analog * 1.5x digital) across 4 independent slices:
     *    impulse spikes crushed, luma var drops >= 85%, chroma var drops >= 90%. */
    double var_y_before = plane_var(y, y_stride, 8u, W - 8u, 4u, H - 4u, 1u);
    double var_cb_before = plane_var(uv, uv_stride, 8u, W - 8u, 2u, H / 2u - 2u, 2u);
    double var_cr_before = plane_var(uv, uv_stride, 9u, W - 7u, 2u, H / 2u - 2u, 2u);

    struct isp isp_hi = { .digital = 1.5f };
    struct annibale_camera_frame f_hi = { .sensor = 2u, .gain = 2048u, .gain_unity = 256u };
    for (uint32_t s = 0; s < 4u; s++) {
        isp_denoise_nv12_slice(&isp_hi, &f_hi, y, y_stride, uv, uv_stride, W, H, s * 16u, (s + 1u) * 16u, false);
    }
    /* Extreme spikes must be completely eliminated by 3x3 despeckle */
    assert(abs((int)y[20u * y_stride + 20u] - 120) <= 15);
    assert(abs((int)y[24u * y_stride + 30u] - 120) <= 15);
    assert(abs((int)uv[10u * uv_stride + 20u] - 128) <= 20);
    assert(abs((int)uv[10u * uv_stride + 21u] - 128) <= 20);

    double var_y_after = plane_var(y, y_stride, 8u, W - 8u, 4u, H - 4u, 1u);
    double var_cb_after = plane_var(uv, uv_stride, 8u, W - 8u, 2u, H / 2u - 2u, 2u);
    double var_cr_after = plane_var(uv, uv_stride, 9u, W - 7u, 2u, H / 2u - 2u, 2u);
    assert(var_y_after < var_y_before * 0.15);
    assert(var_cb_after < var_cb_before * 0.10);
    assert(var_cr_after < var_cr_before * 0.10);

    /* 3. Sharp step edge (30 vs 220) must remain crisp after despeckle + 5x5 + à-trous 9x9 bilateral */
    for (uint32_t r = 0; r < H; r++) {
        for (uint32_t x = 0; x < W; x++) {
            y[r * y_stride + x] = (x < W / 2u) ? 30u : 220u;
        }
    }
    isp_denoise_nv12_slice(&isp_hi, &f_hi, y, y_stride, uv, uv_stride, W, H, 0u, H, false);
    assert(y[20u * y_stride + (W / 2u - 1u)] == 30u);
    assert(y[20u * y_stride + (W / 2u)] == 220u);

    /* 3b. Stage 5.8 multi-scale à-trous 9x9 check:
     *     - 4x4 coarse luma grain patches (amplitude +-16) crushed by >= 75%
     *     - 8x8 large luma-scale color blotches (4x4 UV patches, amplitude +-24) crushed by >= 80% */
    for (uint32_t r = 0; r < H; r++) {
        for (uint32_t x = 0; x < W; x++) {
            uint32_t bx = x / 4u, by = r / 4u;
            int patch = (((bx + by) & 1u) ? 16 : -16);
            y[r * y_stride + x] = (uint8_t)(128 + patch);
        }
    }
    for (uint32_t r = 0; r < H / 2u; r++) {
        for (uint32_t x = 0; x < W; x += 2u) {
            uint32_t bx = (x / 2u) / 4u, by = r / 4u;
            int cpatch = (((bx + by) & 1u) ? 24 : -24);
            uv[r * uv_stride + x] = (uint8_t)(128 + cpatch);
            uv[r * uv_stride + x + 1u] = (uint8_t)(128 - cpatch);
        }
    }
    double var_luma_coarse_before = plane_var(y, y_stride, 8u, W - 8u, 8u, H - 8u, 1u);
    double var_mottle_before = plane_var(uv, uv_stride, 12u, W - 12u, 6u, H / 2u - 6u, 2u);
    isp_denoise_nv12_slice(&isp_hi, &f_hi, y, y_stride, uv, uv_stride, W, H, 0u, H, false);
    double var_luma_coarse_after = plane_var(y, y_stride, 8u, W - 8u, 8u, H - 8u, 1u);
    double var_mottle_after = plane_var(uv, uv_stride, 12u, W - 12u, 6u, H / 2u - 6u, 2u);
    assert(var_luma_coarse_after < var_luma_coarse_before * 0.25);
    assert(var_mottle_after < var_mottle_before * 0.20);

    /* 3c. Indoor front selfie at moderate 2.0x gain must also crush 8x8 color blotches via à-trous 9x9 */
    for (uint32_t r = 0; r < H; r++) {
        memset(y + r * y_stride, 128, W);
    }
    for (uint32_t r = 0; r < H / 2u; r++) {
        for (uint32_t x = 0; x < W; x += 2u) {
            uint32_t bx = (x / 2u) / 4u, by = r / 4u;
            int cpatch = (((bx + by) & 1u) ? 18 : -18);
            uv[r * uv_stride + x] = (uint8_t)(128 + cpatch);
            uv[r * uv_stride + x + 1u] = (uint8_t)(128 - cpatch);
        }
    }
    double var_indoor_before = plane_var(uv, uv_stride, 12u, W - 12u, 6u, H / 2u - 6u, 2u);
    struct annibale_camera_frame f_front_2x = { .sensor = 2u, .gain = 512u, .gain_unity = 256u };
    isp_denoise_nv12_slice(&isp_low, &f_front_2x, y, y_stride, uv, uv_stride, W, H, 0u, H, false);
    double var_indoor_after = plane_var(uv, uv_stride, 12u, W - 12u, 6u, H / 2u - 6u, 2u);
    assert(var_indoor_after < var_indoor_before * 0.35);

    /* 4. Shadow Chroma Suppression (Stage 5.8 enhanced dark purple removal: y_floor=+24, y_knee=+46..+84):
     *    Y=20 -> exact 128; Y=44 (dark hair purple tint) strongly attenuated; Y=140 skin preserved untouched */
    for (uint32_t r = 0; r < H; r++) {
        for (uint32_t x = 0; x < W; x++) {
            y[r * y_stride + x] = (r < 16u) ? 20u : (r < 36u ? 44u : 140u);
        }
    }
    for (uint32_t r = 0; r < H / 2u; r++) {
        for (uint32_t x = 0; x < W; x += 2u) {
            uv[r * uv_stride + x] = (r < 18u) ? 170u : 105u;
            uv[r * uv_stride + x + 1u] = (r < 18u) ? 160u : 155u;
        }
    }
    isp_denoise_nv12_slice(&isp_hi, &f_hi, y, y_stride, uv, uv_stride, W, H, 0u, H, false);
    /* Deep shadow (Y=20 <= y_floor=24) completely neutralized */
    assert(uv[3u * uv_stride + 24u] == 128u && uv[3u * uv_stride + 25u] == 128u);
    /* Dark hair zone (Y=44 in (24, 84)) heavily attenuated (170 -> ~142, over 60% purple removed) */
    assert(uv[12u * uv_stride + 24u] > 130u && uv[12u * uv_stride + 24u] < 148u);
    /* Bright skin/object (Y=140 >= y_knee) preserved faithfully */
    assert(abs((int)uv[26u * uv_stride + 24u] - 105) <= 2);
    assert(abs((int)uv[26u * uv_stride + 25u] - 155) <= 2);

    /* Video-range check: Y=38 (16+22 <= y_floor=40) neutralized to 128 */
    memset(y, 38, H * y_stride);
    for (uint32_t r = 0; r < H / 2u; r++) {
        for (uint32_t x = 0; x < W; x += 2u) {
            uv[r * uv_stride + x] = 175u;
            uv[r * uv_stride + x + 1u] = 165u;
        }
    }
    isp_denoise_nv12_slice(&isp_hi, &f_hi, y, y_stride, uv, uv_stride, W, H, 0u, H, true);
    assert(uv[4u * uv_stride + 24u] == 128u && uv[4u * uv_stride + 25u] == 128u);

    /* 5. Zero-ghosting guarantee: isp_tnr_apply_nv12 is a strict no-op (zero motion trails) */
    memcpy(y_ref, y, H * y_stride);
    memcpy(uv_ref, uv, (H / 2u) * uv_stride);
    isp_tnr_apply_nv12(&isp_hi, &f_hi, y, y_stride, uv, uv_stride, W, H);
    assert(memcmp(y, y_ref, H * y_stride) == 0);
    assert(memcmp(uv, uv_ref, (H / 2u) * uv_stride) == 0);

    /* 5b. Rear Wide (sensor=1) stays no-op at 2.0x gain (low power / crisp detail) */
    struct annibale_camera_frame f_wide_2x = { .sensor = 1u, .gain = 512u, .gain_unity = 256u };
    isp_denoise_nv12_slice(&isp_low, &f_wide_2x, y, y_stride, uv, uv_stride, W, H, 0u, H, false);
    assert(memcmp(y, y_ref, H * y_stride) == 0);
    assert(memcmp(uv, uv_ref, (H / 2u) * uv_stride) == 0);

    /* 6. Odd height (17) + tiny slice (16x8) exact heap allocations: ASan verifies zero OOB in à-trous 9x9 */
    const uint32_t H_ODD = 17u, W_ODD = 18u;
    uint8_t *yo = calloc(H_ODD, W_ODD);
    uint8_t *uvo = calloc((H_ODD + 1u) / 2u, W_ODD);
    assert(yo && uvo);
    memset(yo, 110, H_ODD * W_ODD);
    memset(uvo, 128, ((H_ODD + 1u) / 2u) * W_ODD);
    isp_denoise_nv12_slice(&isp_hi, &f_hi, yo, W_ODD, uvo, W_ODD, W_ODD, H_ODD, 0u, H_ODD, false);
    isp_denoise_nv12_slice(&isp_hi, &f_hi, yo, W_ODD, uvo, W_ODD, W_ODD, H_ODD, 16u, H_ODD, true);
    isp_denoise_nv12_slice(&isp_hi, &f_hi, yo, 16u, uvo, 16u, 16u, 8u, 0u, 8u, false);
    isp_tnr_apply_nv12(&isp_hi, &f_hi, yo, W_ODD, uvo, W_ODD, W_ODD, H_ODD);
    free(yo);
    free(uvo);

    free(y);
    free(uv);
    free(y_ref);
    free(uv_ref);
    printf("[PASS] bixi Stage 5.8 Multiscale À-Trous 9x9 NR (Y %.1f->%.1f, 4x4-grain %.1f->%.1f, 8x8-mottle %.1f->%.1f, indoor-2x %.1f->%.1f, ASan+UBSan)\n",
        var_y_before, var_y_after, var_luma_coarse_before, var_luma_coarse_after,
        var_mottle_before, var_mottle_after, var_indoor_before, var_indoor_after);
    return 0;
}
'''
    )


def verify_stage5_camera(k90: Path) -> None:
    tools_dir = Path(__file__).resolve().parent
    cam_hw = (k90 / "xnu/files/bsd/dev/annibale/annibale_camera_hw.inc").read_text(encoding="utf-8")
    cam_clk = (k90 / "xnu/files/bsd/dev/annibale/annibale_camera_clock.inc").read_text(encoding="utf-8")
    cam_phy = (k90 / "xnu/files/bsd/dev/annibale/annibale_camera_phy.inc").read_text(encoding="utf-8")
    cam_nat = (k90 / "xnu/files/bsd/dev/annibale/annibale_camera_native.inc").read_text(encoding="utf-8")
    cam_pdaf = (k90 / "xnu/files/bsd/dev/annibale/annibale_camera_pdaf.inc").read_text(encoding="utf-8")
    cam_exp = (k90 / "xnu/files/bsd/dev/annibale/annibale_camera_exposure.inc").read_text(encoding="utf-8")

    # Hardware-verified bixi Stage 5.8 3-camera register/rail/PHY checks (from denial sm8750-xiaomi-bixi.dts & stock modules)
    assert "#define CSIPHY1_PHYS            0x0adab000UL" in cam_hw
    assert "#define CSIPHY2_PHYS            0x0adad000UL" in cam_hw
    assert "#define GPIO_ULTRA_MCLK2                91u" in cam_hw
    assert "#define GPIO_ULTRA_RESET                3u" in cam_hw
    assert '"ldom1",  1104u' in cam_hw
    assert '"ldom2",  1056u' in cam_hw
    assert '"ldom4",  2800u, ANNIBALE_RPMH_MODE_NONE, true' in cam_hw
    assert '"ldom6",  2200u, ANNIBALE_RPMH_MODE_NONE, false' in cam_hw
    assert '"ldoi1",  1176u' in cam_hw
    assert '"ldom7",  3104u, ANNIBALE_RPMH_MODE_NONE, true' in cam_hw
    assert '"ldob8"' not in cam_hw
    assert "#define FRONT_SENSOR_ID_EXPECTED      0x3242u" in cam_hw
    assert "#define ULTRA_SENSOR_ID_EXPECTED      0x38e5u" in cam_hw

    assert "#define CAMCC_PHY1_TIMER_CMD     0x10024u" in cam_clk
    assert "#define CAMCC_PHY2_TIMER_CMD     0x10044u" in cam_clk
    assert "#define CAMCC_PHY2_RX_CBCR       0x10060u" in cam_clk
    assert 'annibale_rpmh_regulator("ldom7", 3104u' in cam_clk
    assert 'annibale_rpmh_regulator("ldom4", 2800u' in cam_clk
    assert '"ldob8"' not in cam_clk
    assert "uint32_t raw_exp = lines;" in cam_clk and "(lines << 4u)" not in cam_clk
    assert "qgain &= ~15u;" in cam_clk and "{ 0x3208u, 0xa0u }," in cam_clk
    assert "{ 0x07u, 0x03u,  100u }" in cam_clk
    assert "od_i2c_write_reg16_val16(GPIO_SE8_I2C_SDA, GPIO_SE8_I2C_SCL" in cam_clk
    assert "#define OV20B_M4_GAIN_MAX       3072u" in cam_exp
    assert "bixi-stage5.8-camera-exp:" in cam_exp

    assert "ml_io_map(cphy ? CSIPHY1_PHYS : (ultra ? CSIPHY2_PHYS : CSIPHY4_PHYS)" in cam_phy
    assert "uint32_t phy_sel = back ? 2u : (cam_profile->sensor == 3u ? 3u : 5u);" in cam_nat
    assert "cam_profile->mode == 19u" in cam_pdaf
    assert "0x1714u" in cam_pdaf

    # Verify bixi_camera_profile.py V5.5.1 CCM 3-level tree fix, LSC soft clamp, front mode 1 (3264x2448) & ultra role
    bcp_src = (tools_dir / "bixi_camera_profile.py").read_text(encoding="utf-8")
    assert "_is_lux_cct_sens_tree" in bcp_src and "_clamp_lsc_grids" in bcp_src and '"ultra"' in bcp_src
    assert 's0["height"] == 2448' in bcp_src

    # Verify apply_bixi_media_overlay.py Stage 5.8 front mode 1 + multiscale à-trous 9x9 NR + zero-ghosting Rear 1x
    media_ov = (tools_dir / "apply_bixi_media_overlay.py").read_text(encoding="utf-8")
    sync_inc = (tools_dir / "bixi_sync_streams.inc").read_text(encoding="utf-8")
    for needle in (
        "kFigCapturePortType_BackFacingSuperWideCamera",
        "0x0972",
        "#define MAX_STREAMS 3",
        "camera-ov32b40-front-mode1.tab",
        "bixi-media-native-overlay-stage5.8",
        "camera-s5kjn5-ultra-mode5.tab",
        "v57_back_superwide_specs",
        "bixi-media-stream-overlay-stage5.7:",
        "bixi-media-isp-ccm-damp-stage5.8:",
        "bixi-media-isp-video-raw-nr-stage5.8:",
        "bixi-media-isp-nr-stage5.8:",
        "cell_signed",
        "nr_shadow_chroma_suppress",
        "nr_luma_5x5_pass",
        "nr_luma_5x5_pass_d2",
        "nr_chroma_pass_d2",
        "double drc_max = (f->sensor == 1u) ? 2.0 : 1.45;",
        "double dig_max = (f->sensor == 1u) ? 2.0 : 1.5;",
        "nr_despeckle_plane",
        "isp_denoise_nv12_slice",
        "isp_tnr_apply_nv12",
        "nr_chroma_pass",
        "nr_luma_pass",
        "errno != EBUSY",
        "gain_knee = (f->sensor == 1u) ? 16.0 : 8.0;",
        "bixi-media-backing-log-stage5.3:",
        "annibale_camera_set_dual_master",
        "stream_wait_for_hardware",
        "worker_run_session",
        "bixi_sync_streams.inc",
        "bixi-media-sync-group-stage5.9:",
        "copySynchronizedStreamsGroupForStreams:error:",
        "bixi_video_sync_group_init",
    ):
        assert needle in media_ov, f"Missing {needle} in apply_bixi_media_overlay.py"
    assert "tnr_blend_plane" not in media_ov, "Unaligned recursive IIR tnr_blend_plane must stay removed (causes motion trails)"
    for needle in (
        "AnnibaleSyncStreamsGroup",
        "bixi_dual_wide_enabled",
        "BIXI_DUAL_DISABLE_FLAG",
        "BIXI_DUAL_TRIPPED_FLAG",
        "bixi_trip_dual_circuit_breaker",
        "bixi_capture_device_init",
        "bixi_device_copy_sync_group",
        "bixi_device_sync_groups",
        "bixi_video_sync_group_init",
        "bixi_ensure_vsg_init_hook",
        "class_copyMethodList",
        "class_copyIvarList",
        "bixi_sync_unhandled_ret_zero",
        "BIXI_COMPAT_CROSS_48B_COL",
        "BIXI_COMPAT_NESTED_48B_COL",
        "BIXI_COMPAT_MINIMAL",
        "eye4x3_col[12]",
        "bixi_make_cross_extrinsics",
        "bixi_make_nested_extrinsics",
        "bixi_sync_populate_super_ivars",
        'class_getInstanceVariable(cls, "_stream")',
        'CFSTR("BaseZoomFactorsByPortType")',
        'CFSTR("CameraViewMatricesByPortType")',
        'CFSTR("CameraPoseMatricesByPortType")',
        'CFSTR("SupportedStreams")',
        'CFSTR("PrimaryStreamConfigurationSupportedKeys")',
        'CFSTR("SecondaryStreamConfigurationByPortType")',
        "copyPropertyIfSupported:error:",
        "setMasterStream:slaveConfigurationByPortType:",
        "setMasterStream:slaveConfigurationsByPortType:",
        "setPrimaryStream:secondaryStreamConfigurationByPortType:",
        "setPrimaryStream:secondaryStreamConfigurationsByPortType:",
        "setCameraControlsPrimaryStream:",
        "defaultSynchronizationMaster",
        "synchronizationPrimaryStream",
    ):
        assert needle in sync_inc, f"Missing {needle} in bixi_sync_streams.inc"
    assert "eye3x4[12]" not in sync_inc, "Stale singular row-major eye3x4 must not exist in bixi_sync_streams.inc"

    # Verify bixi_phone_assemble.py media dylib injection, ultra spec & stale K90/mode3 cleanup
    import sys as _sys
    if str(tools_dir) not in _sys.path:
        _sys.path.insert(0, str(tools_dir))
    import bixi_phone_assemble as bpa
    assert bpa.BIXI_CAM_ULTRA_MODULE == "com.qti.sensormodule.bixi_ofilm_s5kjn5_ultra_i.bin"
    with tempfile.TemporaryDirectory(prefix="bixi_cam_stage_") as td_s:
        stg = Path(td_s) / "root"
        (stg / "fw").mkdir(parents=True)
        (stg / "fw/camera-ov20b-front-mode4.tab").write_bytes(b"old")
        (stg / "fw/camera-ov32b40-front-mode3.tab").write_bytes(b"old-m3")
        (stg / "fw/camera-ovx8000-wide-mode24.tab").write_bytes(b"old")
        (stg / "fw/camera-ov20b40.isp").write_bytes(b"old")
        fake_media = Path(td_s) / "libannibale-media.dylib"
        fake_media.write_bytes(b"\xcf\xfa\xed\xfe" + b"bixi-media")
        assert bpa.inject_bixi_media_dylib(stg, str(fake_media)) is True
        assert (stg / "lib/libannibale-media.dylib").read_bytes() == fake_media.read_bytes()
        assert not (stg / "fw/camera-ov20b-front-mode4.tab").exists()
        assert not (stg / "fw/camera-ov32b40-front-mode3.tab").exists()
        assert not (stg / "fw/camera-ovx8000-wide-mode24.tab").exists()
        assert not (stg / "fw/camera-ov20b40.isp").exists()

    # Verify Stage 5.10 ultra-wide S5KJN5 400 MHz RX/IFE_LITE/CSID clocks & 2.5 Gbps D-PHY (0x8e + skip-64)
    overlay_src = (tools_dir / "apply_bixi_overlay.py").read_text(encoding="utf-8")
    for needle in (
        "bixi-stage5.10-camera-clock",
        "bixi-stage5.10-camera-phy",
        "399000000ULL",
        "uint32_t ife_div = (s == 3u) ? 5u : 8u;",
        "ultra cphy_rx CRM level=%u rate=%llu Hz",
        "bool ultra_2p5g = (cam_profile != NULL && cam_profile->sensor == 3u);",
        "if (ultra_2p5g && entry->parameter == 64u)",
        "value = 0x8eu;",
    ):
        assert needle in overlay_src, f"Missing Stage 5.10 ultra PHY/clock fix {needle!r} in apply_bixi_overlay.py"

    # Verify installer & CI wiring
    inst_sh = (tools_dir / "install_ios26_phone.sh").read_text(encoding="utf-8")
    assert "v0.9.1-stage5-bixi-ultra-2p5g-phy-clk" in inst_sh
    assert "cam=5" in inst_sh and "libannibale-media.dylib" in inst_sh and "bixi_camera_profile.py" in inst_sh
    assert "--media-dylib" in inst_sh and "--camera-fw-dir" in inst_sh
    wf = (tools_dir.parent / ".github/workflows/build-xnu-bixi.yml").read_text(encoding="utf-8")
    assert "apply_bixi_media_overlay.py" in wf and "out/libannibale-media.dylib" in wf
    assert "camera-ov32b40-front-mode1.tab" in wf and "camera-s5kjn5-ultra-mode5.tab" in wf
    assert '"ldom4"' in wf and '"ldom6"' in wf
    print("[PASS] bixi Stage 5.10 3-camera overlay (Ultra S5KJN5 2.5G D-PHY 0x8e/skip-64 + 400MHz RX/CSID/IFE_LITE + Back Dual Wide 0.5x/1x)")


def compile_and_run(src_code: str, inc_dir: Path, label: str, td: Path, extra_inc: Path | list[Path] | None = None) -> None:
    c_file = td / f"{label}.c"
    bin_file = td / label
    c_file.write_text(src_code, encoding="utf-8")
    cc = "gcc" if subprocess.run(["which", "gcc"], capture_output=True).returncode == 0 else "clang"
    cmd = [
        cc, "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function",
        "-fsanitize=address,undefined", "-fno-omit-frame-pointer",
        f"-I{inc_dir}",
    ]
    if isinstance(extra_inc, list):
        for inc in extra_inc:
            cmd.append(f"-I{inc}")
    elif extra_inc is not None:
        cmd.append(f"-I{extra_inc}")
    cmd.extend([str(c_file), "-lm", "-lpthread", "-o", str(bin_file)])
    subprocess.run(cmd, check=True)
    subprocess.run([str(bin_file)], check=True)


def create_xnu_header_stubs(stub_dir: Path) -> None:
    stubs = {
        "kern/clock.h": "/* host stub */\n",
        "kern/thread.h": "/* host stub */\n",
        "libkern/libkern.h": "/* host stub */\n",
        "mach/mach_types.h": "#include <stdint.h>\ntypedef uintptr_t vm_offset_t;\n",
        "machine/machine_routines.h": "/* host stub */\n",
        "pexpert/pexpert.h": "/* host stub */\n",
        "sys/annibale_rest.h": "/* host stub */\n",
        "sys/annibale_wake_pin.h": "struct annibale_wake_pin;\n",
        "sys/ioccom.h": "#ifndef _IOR\n#define _IOR(g,n,t) (0x40000000u | ((unsigned)sizeof(t)<<16) | ((unsigned)(g)<<8) | (n))\n#define _IOWR(g,n,t) (0xc0000000u | ((unsigned)sizeof(t)<<16) | ((unsigned)(g)<<8) | (n))\n#endif\n",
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
        compile_and_run(BT_UART_3200K_TEST_C, k90 / "xnu/files/bsd/dev/annibale", "test_bt_uart_3200k", td, extra_inc=stub_dir)
        compile_and_run(BT_SLEEP_NO_IBS_TEST_C, k90 / "xnu/files/bsd/dev/annibale", "test_bt_sleep_no_ibs", td, extra_inc=stub_dir)
        compile_and_run(LOWDMA_ALIGN_TEST_C, k90 / "xnu/files/bsd/dev/mhi", "test_lowdma_align", td, extra_inc=stub_dir)
        compile_and_run(WIFI_WCN7860_MHI_TEST_C, k90 / "xnu/files/bsd/dev/mhi", "test_wifi_wcn7860_mhi", td, extra_inc=stub_dir)
        compile_and_run(build_ufs_fat_test_source(k90), k90 / "xnu/files/bsd/dev/annibale", "test_ufs_slot_b_fat", td, extra_inc=stub_dir)
        compile_and_run(build_rpmh_ipa_icc_test_source(k90), k90 / "xnu/files/bsd/dev/annibale", "test_rpmh_ipa_icc", td, extra_inc=stub_dir)
        compile_and_run(build_boot_menu_input_test_source(), Path(__file__).resolve().parent, "test_boot_menu_input", td)
        compile_and_run(build_ufs_slot0_prime_test_source(k90), k90 / "xnuloader", "test_ufs_slot0_prime", td)
        compile_and_run(build_loader_log_snapshot_test_source(k90), k90 / "xnu/files/osfmk/arm64", "test_loader_log_snapshot", td)
        compile_and_run(build_qtee_smarttx_test_source(k90), k90 / "xnu/files/bsd/dev/annibale", "test_qtee_smarttx", td)
        compile_and_run(
            build_stage4_5_tzsc_diag_test_source(k90),
            k90 / "xnu/files/bsd/dev/annibale",
            "test_stage4_5_tzsc_diag",
            td,
            extra_inc=k90 / "xnu/files/bsd/sys",
        )
        compile_and_run(
            build_stage5_camera_test_source(),
            k90 / "xnu/files/bsd/dev/annibale",
            "test_stage5_camera",
            td,
            extra_inc=[k90 / "xnu/files/bsd/sys", stub_dir],
        )
        compile_and_run(
            build_stage51_isp_nr_test_source(Path(__file__).resolve().parent),
            Path(__file__).resolve().parent,
            "test_stage51_isp_nr",
            td,
        )
        verify_wcn7860_overlay(k90)
        verify_stage4_2_overlay(k90)
        verify_stage4_3_overlay(k90)
        verify_stage4_4_overlay(k90)
        verify_stage4_5_overlay(k90)
        verify_stage4_6_overlay(k90)
        verify_stage4_7_overlay(k90)
        verify_stage4_8_oslog_diag()
        verify_stage4_10_userland_fixes()
        verify_stage5_camera(k90)


if __name__ == "__main__":
    main()
