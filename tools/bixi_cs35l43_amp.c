/*
 * Smart amplifier driver for Xiaomi MIX Flip 2 (bixi / O8, SM8750-AB):
 * Triple Cirrus Logic CS35L43 amplifiers on qupv3_hub_i2c0 (0x00980000, SDA GPIO64, SCL GPIO65):
 *   - Bottom speaker     ('B'):  I2C 0x40, Reset GPIO83  (active-high), IRQ GPIO84, I2S Right (ASPRX2)
 *   - Top-front speaker  ('TF'): I2C 0x41, Reset GPIO107 (active-high), IRQ GPIO66, I2S Left  (ASPRX1)
 *   - Top-back speaker   ('TB'): I2C 0x42, Reset GPIO118 (active-high), IRQ GPIO59, I2S Left  (ASPRX1)
 *   - 1.8 V digital supply:      PMIC pm_humu_l15 -> RPMh VRM "ldob15" (1800 mV, HPM mode 7)
 *
 * Audio path:
 *   - LPASS AudioReach (annibale_audio_reach.c) drives Secondary MI2S (i2s1, GPIO121-124) in
 *     standard I2S format at 48 kHz, 32-bit stereo (BCLK = 3.072 MHz).
 *   - Each CS35L43 locks its PLL directly to SCLK (3.072 MHz -> extclk_cfg 0x21, FS_MON_0 36/60)
 *     and routes ASPRX1/ASPRX2 directly into DACPCM1 without requiring closed-source Halo DSP fw.
 *   - Hardware protection: errata patch, 4000 mA boost peak limit, VPBR battery brownout limiter,
 *     DC-in watchdog, HPF + soft ramp, conservative analog gain (+13.5 dB default, clamped <= +18.5 dB),
 *     paired with annibale_guard_pcm_volume() software RMS/peak protection.
 *
 * Register addresses, bitfields, errata, PLL and power sequences follow mainline Linux
 * sound/soc/codecs/cs35l43.c + cs35l43-tables.c + sm8750-xiaomi-bixi.dts.
 */

#ifndef BIXI_CS35L43_HOST_TEST
#include <kern/clock.h>
#include <kern/locks.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <pexpert/pexpert.h>
#include <sys/annibale_audio.h>
#include <sys/annibale_rpmh.h>
#include <sys/systm.h>

extern vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
#endif

#define say(...) printf("damp: " __VA_ARGS__)

#define TLMM_PHYS                       0x0f100000UL
#define TLMM_SIZE                       0x00150000UL

#define PIN_SDA                         64u
#define PIN_SCL                         65u

#define GPIO_CFG(p)                     (tlmm_base + 0x1000UL * (p))
#define GPIO_IO(p)                      (tlmm_base + 0x1000UL * (p) + 4UL)

/* CS35L43 32-bit registers (big-endian 32-bit addr + 32-bit val over I2C) */
#define CS35L43_DEVID                   0x00000000u
#define CS35L43_REVID                   0x00000004u
#define CS35L43_TEST_KEY_CTRL           0x00000040u
#define CS35L43_GLOBAL_ENABLES          0x00002014u
#define CS35L43_BLOCK_ENABLES           0x00002018u
#define CS35L43_BLOCK_ENABLES2          0x0000201cu
#define CS35L43_GLOBAL_STATUS           0x00002028u
#define CS35L43_PUP_PDN_PATCH_REG       0x00002084u
#define CS35L43_GPIO_PAD_CONTROL        0x0000242cu
#define CS35L43_REFCLK_INPUT            0x00002c04u
#define CS35L43_GLOBAL_SAMPLE_RATE      0x00002c0cu
#define CS35L43_FS_MON_0                0x00002d10u
#define CS35L43_BST_IPK_CTL             0x00003808u
#define CS35L43_BST_RSVD_1              0x00003850u
#define CS35L43_ASP_ENABLES1            0x00004800u
#define CS35L43_ASP_CONTROL2            0x00004808u
#define CS35L43_ASP_CONTROL3            0x0000480cu
#define CS35L43_ASP_FRAME_CONTROL5      0x00004820u
#define CS35L43_ASP_DATA_CONTROL5       0x00004840u
#define CS35L43_DACPCM1_INPUT           0x00004c00u
#define CS35L43_AMP_CTRL                0x00006000u
#define CS35L43_VPBR_CONFIG             0x00006404u
#define CS35L43_AMP_GAIN                0x00006c04u
#define CS35L43_TST_DAC_MSM_CONFIG      0x00007404u
#define CS35L43_ALIVE_DCIN_WD           0x00007424u
#define CS35L43_IRQ1_EINT_1             0x00010010u
#define CS35L43_IRQ1_EINT_2             0x00010014u
#define CS35L43_IRQ1_EINT_3             0x00010018u
#define CS35L43_IRQ1_STS_1              0x00010090u
#define CS35L43_IRQ1_STS_2              0x00010094u
#define CS35L43_IRQ1_MASK_1             0x00010110u
#define CS35L43_IRQ1_MASK_2             0x00010114u
#define CS35L43_IRQ1_MASK_3             0x00010118u

/* Bitfields */
#define CS35L43_AMP_EN_MASK             0x00000001u
#define CS35L43_BST_EN_MASK             0x00000030u
#define CS35L43_BST_EN_SHIFT            4u
#define CS35L43_BST_EN_AUTO             2u

#define CS35L43_VPBR_EN_MASK            0x00001000u
#define CS35L43_GP2_CTRL_MASK           0x07000000u
#define CS35L43_GP2_CTRL_SHIFT          24u
#define CS35L43_GP2_PUSH_PULL_ACTV_LO   4u

#define CS35L43_PLL_OPEN_LOOP_MASK      0x00000800u
#define CS35L43_PLL_REFCLK_FREQ_MASK    0x000007e0u
#define CS35L43_PLL_REFCLK_FREQ_SHIFT   5u
#define CS35L43_PLL_REFCLK_EN_MASK      0x00000010u
#define CS35L43_PLL_REFCLK_SEL_MASK     0x00000007u
#define CS35L43_PLLSRC_SCLK             0u
#define CS35L43_PLL_FREQ_3072000        0x21u

#define CS35L43_GLOBAL_FS_MASK          0x0000001fu
#define CS35L43_GLOBAL_FS_48K           0x03u
#define CS35L43_FS_MON_3072K            (36u | (60u << 12))

/* bixi DT: cirrus,bst-ipk-ma = <4000> -> ((4000 - 1600) / 50) + 0x10 = 0x40 */
#define CS35L43_BST_IPK_MASK            0x0000007fu
#define CS35L43_BST_IPK_4000MA          0x40u

#define CS35L43_ASP_RX1_EN_MASK         0x00010000u
#define CS35L43_ASP_RX2_EN_MASK         0x00020000u
#define CS35L43_ASP_ENABLES_MASK        0x0007000fu

#define CS35L43_ASP_CTRL2_MASK          0xffff0755u
/* RX_WIDTH=32, TX_WIDTH=32, ASP_FMT=2 (I2S), BCLK/FSYNC normal & slave */
#define CS35L43_ASP_CTRL2_I2S_32B       ((32u << 24) | (32u << 16) | (2u << 8))

#define CS35L43_ASP_DOUT_HIZ_MASK       0x00000003u
#define CS35L43_ASP_DOUT_HIZ_UNUSED     3u

#define CS35L43_ASP_RX_SLOTS_MASK       0x00000707u
#define CS35L43_ASP_RX_SLOTS_LR         ((0u << 0) | (1u << 8))

#define CS35L43_ASP_RX_WL_MASK          0x0000003fu
#define CS35L43_ASP_RX_WL_32            32u

#define CS35L43_INPUT_MASK              0x0000003fu
#define CS35L43_INPUT_SRC_ASPRX1        0x08u
#define CS35L43_INPUT_SRC_ASPRX2        0x09u

/* AMP_CTRL: bit15 HPF_EN, bits13:3 11-bit signed 0.125 dB/step (0x000=0 dB, 0x400=mute), bits2:0 ramp */
#define CS35L43_AMP_HPF_PCM_EN_MASK     0x00008000u
#define CS35L43_AMP_VOL_PCM_MASK        0x00003ff8u
#define CS35L43_AMP_VOL_PCM_SHIFT       3u
#define CS35L43_AMP_RAMP_PCM_MASK       0x00000007u
#define CS35L43_AMP_VOL_0DB             0x000u
#define CS35L43_AMP_VOL_MUTE            0x400u
#define CS35L43_AMP_RAMP_4MS            2u

/* AMP_GAIN: bit10 ZC, bits9:5 analog gain (0..20 => +0.5 .. +20.5 dB, 1 dB/step) */
#define CS35L43_AMP_GAIN_ZC_MASK        0x00000400u
#define CS35L43_AMP_GAIN_PCM_MASK       0x000003e0u
#define CS35L43_AMP_GAIN_PCM_SHIFT      5u
#define CS35L43_AMP_GAIN_DEFAULT_STEP   13u /* +13.5 dB safe headroom */
#define CS35L43_AMP_GAIN_MAX_STEP       18u /* +18.5 dB hard safety ceiling */

/* VPBR: bixi DT thld=2, max_att=3, atk_vol=5, atk_rate=0, wait=0, rel_rate=0 */
#define CS35L43_VPBR_CFG_MASK           0x00fff01fu
#define CS35L43_VPBR_CFG_BIXI           ((2u << 0) | (3u << 8) | (5u << 12))

#define CS35L43_DCIN_WD_MASK            0x0000007fu
#define CS35L43_DCIN_WD_BIXI            ((1u << 1) | 1u)

#define CS35L43_PLL_LOCK_MASK           0x00000001u

#define BIXI_AMP_COUNT                  3u

struct bixi_amp_desc {
	const char *name;
	uint8_t     addr;
	unsigned    rst_gpio;
	unsigned    irq_gpio;
	bool        irq_pull_up;
	bool        has_gp2_int;
	uint32_t    dac_src;
	bool        receiver_active;
};

static const struct bixi_amp_desc bixi_amps[BIXI_AMP_COUNT] = {
	{
		.name = "B",
		.addr = 0x40u,
		.rst_gpio = 83u,
		.irq_gpio = 84u,
		.irq_pull_up = true,
		.has_gp2_int = true,
		.dac_src = CS35L43_INPUT_SRC_ASPRX2,
		.receiver_active = false,
	},
	{
		.name = "TF",
		.addr = 0x41u,
		.rst_gpio = 107u,
		.irq_gpio = 66u,
		.irq_pull_up = true,
		.has_gp2_int = false,
		.dac_src = CS35L43_INPUT_SRC_ASPRX1,
		.receiver_active = true,
	},
	{
		.name = "TB",
		.addr = 0x42u,
		.rst_gpio = 118u,
		.irq_gpio = 59u,
		.irq_pull_up = false,
		.has_gp2_int = true,
		.dac_src = CS35L43_INPUT_SRC_ASPRX1,
		.receiver_active = false,
	},
};

struct cs35l43_reg_val {
	uint32_t reg;
	uint32_t val;
};

static const struct cs35l43_reg_val cs35l43_errata_patch[] = {
	{ CS35L43_TST_DAC_MSM_CONFIG, 0x11330000u },
	{ CS35L43_BST_RSVD_1,         0x50000802u },
};

static const struct cs35l43_reg_val cs35l43_pup_patch[] = {
	{ CS35L43_TEST_KEY_CTRL,      0x00000055u },
	{ CS35L43_TEST_KEY_CTRL,      0x000000aau },
	{ CS35L43_PUP_PDN_PATCH_REG,  0x000f1aa0u },
	{ CS35L43_TEST_KEY_CTRL,      0x000000ccu },
	{ CS35L43_TEST_KEY_CTRL,      0x00000033u },
};

static const struct cs35l43_reg_val cs35l43_pdn_patch[] = {
	{ CS35L43_TEST_KEY_CTRL,      0x00000055u },
	{ CS35L43_TEST_KEY_CTRL,      0x000000aau },
	{ CS35L43_PUP_PDN_PATCH_REG,  0x000f1aa3u },
	{ CS35L43_TEST_KEY_CTRL,      0x000000ccu },
	{ CS35L43_TEST_KEY_CTRL,      0x00000033u },
};

enum amp_power_state {
	AMP_POWER_OFF,
	AMP_POWER_ON,
	AMP_POWER_UNKNOWN,
};

static vm_offset_t tlmm_base;
static enum amp_power_state power_state = AMP_POWER_UNKNOWN;
static bool amp_bus_online = false;
static bool amp_ldo_voted = false;
static bool amp_present[BIXI_AMP_COUNT];
static bool amp_configured[BIXI_AMP_COUNT];
static uint32_t amp_devid[BIXI_AMP_COUNT];
static uint32_t amp_revid[BIXI_AMP_COUNT];
static uint32_t amp_gain_step = CS35L43_AMP_GAIN_DEFAULT_STEP;
static uint32_t current_below_eighths = 18u * 8u; /* -18 dB default safe level */
static bool current_muted = false;
static uint32_t amp_route = ANNIBALE_AUDIO_ROUTE_SPEAKER;
static bool amp_route_repower = false;

static lck_grp_t *amp_lock_grp;
static lck_mtx_t *amp_lock;
static lck_mtx_t *amp_state_lock;

bool annibale_i2c_xfer(uint8_t addr, const uint8_t *wbuf, size_t wlen, uint8_t *rbuf, size_t rlen);
void annibale_audio_amp_set_volume(uint32_t below_eighths_db, bool muted);
bool annibale_audio_amp_probe(void);
bool annibale_audio_amp_power(bool enable);
bool annibale_audio_amp_set_route(uint32_t route);
void annibale_audio_amp_status(const char *when);

/* ---- TLMM & Open-drain Software I2C (hub_i2c0: SDA GPIO64, SCL GPIO65) ----------------------- */

#ifndef BIXI_CS35L43_HOST_TEST
static inline uint32_t
tlmm_rd(vm_offset_t reg)
{
	return *(volatile uint32_t *)reg;
}

static inline void
tlmm_wr(vm_offset_t reg, uint32_t val)
{
	*(volatile uint32_t *)reg = val;
	__builtin_arm_dsb(0xf);
}
#endif

static uint32_t
od_input_cfg(unsigned pin)
{
	uint32_t cfg = tlmm_rd(GPIO_CFG(pin));
	cfg = (cfg & ~0x3ffu) | 3u; /* GPIO func 0, input, pull-up */
	if (cfg & (1u << 11)) {
		cfg |= (1u << 12);
	}
	return cfg;
}

static uint32_t
input_nopull_cfg(unsigned pin)
{
	uint32_t cfg = tlmm_rd(GPIO_CFG(pin));
	cfg = (cfg & ~0x3ffu); /* GPIO func 0, input, no-pull */
	if (cfg & (1u << 11)) {
		cfg |= (1u << 12);
	}
	return cfg;
}

static uint32_t
od_low_cfg(unsigned pin)
{
	return (od_input_cfg(pin) & ~0x1c0u) | (1u << 9) | (2u << 6);
}

static void
gpio_push_pull(unsigned pin, bool high)
{
	uint32_t cfg = tlmm_rd(GPIO_CFG(pin));
	cfg = (cfg & ~0x3ffu) | (1u << 9) | (2u << 6);
	if (cfg & (1u << 11)) {
		cfg |= (1u << 12);
	}
	tlmm_wr(GPIO_IO(pin), high ? 2u : 0u);
	tlmm_wr(GPIO_CFG(pin), cfg);
}

static bool
gpio_in(unsigned pin)
{
	return (tlmm_rd(GPIO_IO(pin)) & 1u) != 0;
}

static void
gpio_init_once(void)
{
	if (tlmm_base == 0) {
		tlmm_base = ml_io_map(TLMM_PHYS, TLMM_SIZE);
		if (amp_lock_grp == NULL) {
			amp_lock_grp = lck_grp_alloc_init("bixi-cs35l43", LCK_GRP_ATTR_NULL);
			amp_lock = lck_mtx_alloc_init(amp_lock_grp, LCK_ATTR_NULL);
			amp_state_lock = lck_mtx_alloc_init(amp_lock_grp, LCK_ATTR_NULL);
		}
		tlmm_wr(GPIO_IO(PIN_SDA), 0);
		tlmm_wr(GPIO_IO(PIN_SCL), 0);
		tlmm_wr(GPIO_CFG(PIN_SDA), od_input_cfg(PIN_SDA));
		tlmm_wr(GPIO_CFG(PIN_SCL), od_input_cfg(PIN_SCL));

		uint32_t arg_gain = CS35L43_AMP_GAIN_DEFAULT_STEP;
		if (PE_parse_boot_argn("cs35l43_gain", &arg_gain, sizeof(arg_gain))) {
			if (arg_gain > CS35L43_AMP_GAIN_MAX_STEP) {
				arg_gain = CS35L43_AMP_GAIN_MAX_STEP;
			}
			amp_gain_step = arg_gain;
		}
	}
}

static void
amp_ensure_ldo(void)
{
	if (!amp_ldo_voted) {
		amp_ldo_voted = annibale_rpmh_regulator("ldob15", 1800u, true, ANNIBALE_RPMH_MODE_HPM);
		if (amp_ldo_voted) {
			delay_for_interval(2, NSEC_PER_MSEC);
		}
	}
}

static void
i2c_delay(void)
{
	delay_for_interval(4, NSEC_PER_USEC);
}

static bool
i2c_scl_high(void)
{
	tlmm_wr(GPIO_CFG(PIN_SCL), od_input_cfg(PIN_SCL));
	for (unsigned i = 0; i < 250; i++) {
		if (gpio_in(PIN_SCL)) {
			i2c_delay();
			return true;
		}
		delay_for_interval(1, NSEC_PER_USEC);
	}
	return gpio_in(PIN_SCL);
}

static void
i2c_scl_low(void)
{
	tlmm_wr(GPIO_IO(PIN_SCL), 0);
	tlmm_wr(GPIO_CFG(PIN_SCL), od_low_cfg(PIN_SCL));
	i2c_delay();
}

static void
i2c_sda_set(bool high)
{
	if (high) {
		tlmm_wr(GPIO_CFG(PIN_SDA), od_input_cfg(PIN_SDA));
	} else {
		tlmm_wr(GPIO_IO(PIN_SDA), 0);
		tlmm_wr(GPIO_CFG(PIN_SDA), od_low_cfg(PIN_SDA));
	}
}

static bool
i2c_bus_recover_and_check(void)
{
	i2c_sda_set(true);
	(void)i2c_scl_high();
	i2c_delay();
	if (gpio_in(PIN_SDA) && gpio_in(PIN_SCL)) {
		return true;
	}
	for (unsigned i = 0; i < 9; i++) {
		i2c_scl_low();
		i2c_sda_set(true);
		(void)i2c_scl_high();
		if (gpio_in(PIN_SDA)) {
			break;
		}
	}
	i2c_sda_set(false);
	i2c_delay();
	(void)i2c_scl_high();
	i2c_sda_set(true);
	i2c_delay();
	return gpio_in(PIN_SDA) && gpio_in(PIN_SCL);
}

static bool
i2c_start(void)
{
	i2c_sda_set(true);
	if (!i2c_scl_high() || !gpio_in(PIN_SDA)) {
		return false;
	}
	i2c_sda_set(false);
	i2c_delay();
	i2c_scl_low();
	return true;
}

static bool
i2c_stop(void)
{
	i2c_sda_set(false);
	i2c_delay();
	bool clocked = i2c_scl_high();
	i2c_sda_set(true);
	i2c_delay();
	return clocked;
}

static bool
i2c_write_byte(uint8_t byte)
{
	for (int bit = 7; bit >= 0; bit--) {
		i2c_sda_set(((byte >> bit) & 1) != 0);
		i2c_delay();
		if (!i2c_scl_high()) {
			i2c_scl_low();
			return false;
		}
		i2c_scl_low();
	}
	i2c_sda_set(true);
	i2c_delay();
	if (!i2c_scl_high()) {
		i2c_scl_low();
		return false;
	}
	bool ack = !gpio_in(PIN_SDA);
	i2c_scl_low();
	return ack;
}

static bool
i2c_read_byte(bool send_ack, uint8_t *value)
{
	uint8_t byte = 0;
	i2c_sda_set(true);
	for (int bit = 7; bit >= 0; bit--) {
		i2c_delay();
		if (!i2c_scl_high()) {
			i2c_scl_low();
			return false;
		}
		if (gpio_in(PIN_SDA)) {
			byte |= (uint8_t)(1u << bit);
		}
		i2c_scl_low();
	}
	i2c_sda_set(!send_ack);
	i2c_delay();
	bool clocked = i2c_scl_high();
	i2c_scl_low();
	i2c_sda_set(true);
	if (!clocked) {
		return false;
	}
	*value = byte;
	return true;
}

bool
annibale_i2c_xfer(uint8_t addr, const uint8_t *wbuf, size_t wlen, uint8_t *rbuf, size_t rlen)
{
	bool ok = false;

	gpio_init_once();
	lck_mtx_lock(amp_lock);
	if (!i2c_start()) {
		goto out;
	}
	ok = true;
	if (wlen > 0 || rlen == 0) {
		ok = i2c_write_byte((uint8_t)(addr << 1));
		for (size_t i = 0; ok && i < wlen; i++) {
			ok = i2c_write_byte(wbuf[i]);
		}
		if (ok && rlen > 0 && !i2c_start()) {
			ok = false;
		}
	}
	if (ok && rlen > 0) {
		ok = i2c_write_byte((uint8_t)((addr << 1) | 1u));
		for (size_t i = 0; ok && i < rlen; i++) {
			ok = i2c_read_byte(i + 1 < rlen, &rbuf[i]);
		}
	}
	bool stopped = i2c_stop();
	ok = ok && stopped;
out:
	lck_mtx_unlock(amp_lock);
	return ok;
}

/* ---- CS35L43 32-bit Big-Endian Register Helpers ---------------------------------------------- */

static bool
cs35l43_read(uint8_t addr, uint32_t reg, uint32_t *val)
{
	uint8_t wbuf[4] = {
		(uint8_t)(reg >> 24),
		(uint8_t)(reg >> 16),
		(uint8_t)(reg >> 8),
		(uint8_t)(reg & 0xffu),
	};
	uint8_t rbuf[4] = { 0, 0, 0, 0 };
	if (!annibale_i2c_xfer(addr, wbuf, sizeof(wbuf), rbuf, sizeof(rbuf))) {
		return false;
	}
	*val = ((uint32_t)rbuf[0] << 24) |
	       ((uint32_t)rbuf[1] << 16) |
	       ((uint32_t)rbuf[2] << 8)  |
	       (uint32_t)rbuf[3];
	return true;
}

static bool
cs35l43_write(uint8_t addr, uint32_t reg, uint32_t val)
{
	uint8_t wbuf[8] = {
		(uint8_t)(reg >> 24),
		(uint8_t)(reg >> 16),
		(uint8_t)(reg >> 8),
		(uint8_t)(reg & 0xffu),
		(uint8_t)(val >> 24),
		(uint8_t)(val >> 16),
		(uint8_t)(val >> 8),
		(uint8_t)(val & 0xffu),
	};
	return annibale_i2c_xfer(addr, wbuf, sizeof(wbuf), NULL, 0);
}

static bool
cs35l43_update_bits(uint8_t addr, uint32_t reg, uint32_t mask, uint32_t val)
{
	uint32_t cur = 0;
	if (!cs35l43_read(addr, reg, &cur)) {
		return false;
	}
	uint32_t next = (cur & ~mask) | (val & mask);
	return cs35l43_write(addr, reg, next);
}

static bool
cs35l43_write_seq(uint8_t addr, const struct cs35l43_reg_val *seq, size_t count)
{
	for (size_t i = 0; i < count; i++) {
		if (!cs35l43_write(addr, seq[i].reg, seq[i].val)) {
			return false;
		}
	}
	return true;
}

/* ---- CS35L43 Init, PLL, Power & Volume Control ----------------------------------------------- */

static bool
cs35l43_set_mute_hw(uint8_t addr, bool muted)
{
	uint32_t vol_code = muted ? CS35L43_AMP_VOL_MUTE : CS35L43_AMP_VOL_0DB;
	uint32_t amp_ctrl = CS35L43_AMP_HPF_PCM_EN_MASK |
	    (vol_code << CS35L43_AMP_VOL_PCM_SHIFT) |
	    CS35L43_AMP_RAMP_4MS;
	uint32_t amp_ctrl_mask = CS35L43_AMP_HPF_PCM_EN_MASK |
	    CS35L43_AMP_VOL_PCM_MASK |
	    CS35L43_AMP_RAMP_PCM_MASK;
	return cs35l43_update_bits(addr, CS35L43_AMP_CTRL, amp_ctrl_mask, amp_ctrl);
}

static bool
cs35l43_configure_pll_3072k(uint8_t addr)
{
	/* Exact sequence from Linux cs35l43_pll_config() + cs35l43_component_set_sysclk(3072000) */
	if (!cs35l43_update_bits(addr, CS35L43_REFCLK_INPUT,
	        CS35L43_PLL_OPEN_LOOP_MASK, CS35L43_PLL_OPEN_LOOP_MASK) ||
	    !cs35l43_update_bits(addr, CS35L43_REFCLK_INPUT,
	        CS35L43_PLL_REFCLK_FREQ_MASK,
	        CS35L43_PLL_FREQ_3072000 << CS35L43_PLL_REFCLK_FREQ_SHIFT) ||
	    !cs35l43_update_bits(addr, CS35L43_REFCLK_INPUT,
	        CS35L43_PLL_REFCLK_EN_MASK, 0u) ||
	    !cs35l43_update_bits(addr, CS35L43_REFCLK_INPUT,
	        CS35L43_PLL_REFCLK_SEL_MASK, CS35L43_PLLSRC_SCLK) ||
	    !cs35l43_update_bits(addr, CS35L43_REFCLK_INPUT,
	        CS35L43_PLL_OPEN_LOOP_MASK, 0u) ||
	    !cs35l43_update_bits(addr, CS35L43_REFCLK_INPUT,
	        CS35L43_PLL_REFCLK_EN_MASK, CS35L43_PLL_REFCLK_EN_MASK)) {
		return false;
	}
	return cs35l43_write(addr, CS35L43_FS_MON_0, CS35L43_FS_MON_3072K);
}

static bool
cs35l43_cold_init_one(unsigned idx)
{
	const struct bixi_amp_desc *d = &bixi_amps[idx];
	uint32_t devid = 0, revid = 0;

	if (!cs35l43_read(d->addr, CS35L43_DEVID, &devid) ||
	    !cs35l43_read(d->addr, CS35L43_REVID, &revid) ||
	    devid == 0u || devid == 0xffffffffu) {
		return false;
	}
	amp_devid[idx] = devid;
	amp_revid[idx] = revid;

	/* Hold in standby while programming registers */
	if (!cs35l43_write(d->addr, CS35L43_GLOBAL_ENABLES, 0u) ||
	    !cs35l43_update_bits(d->addr, CS35L43_BLOCK_ENABLES,
	        CS35L43_BST_EN_MASK | CS35L43_AMP_EN_MASK,
	        CS35L43_BST_EN_AUTO << CS35L43_BST_EN_SHIFT)) {
		return false;
	}

	/* Mandatory silicon errata */
	if (!cs35l43_write_seq(d->addr, cs35l43_errata_patch,
	        sizeof(cs35l43_errata_patch) / sizeof(cs35l43_errata_patch[0]))) {
		return false;
	}

	/* Mask external IRQs and clear any stale latches */
	if (!cs35l43_write(d->addr, CS35L43_IRQ1_MASK_1, 0xffffffffu) ||
	    !cs35l43_write(d->addr, CS35L43_IRQ1_MASK_2, 0xffffffffu) ||
	    !cs35l43_write(d->addr, CS35L43_IRQ1_MASK_3, 0xffffffffu) ||
	    !cs35l43_write(d->addr, CS35L43_IRQ1_EINT_1, 0xffffffffu) ||
	    !cs35l43_write(d->addr, CS35L43_IRQ1_EINT_2, 0xffffffffu) ||
	    !cs35l43_write(d->addr, CS35L43_IRQ1_EINT_3, 0xffffffffu)) {
		return false;
	}

	/* Board DT settings: 4000 mA boost peak, SDOUT Hi-Z, VPBR brownout limiter, DC watchdog */
	if (!cs35l43_update_bits(d->addr, CS35L43_BST_IPK_CTL,
	        CS35L43_BST_IPK_MASK, CS35L43_BST_IPK_4000MA) ||
	    !cs35l43_update_bits(d->addr, CS35L43_ASP_CONTROL3,
	        CS35L43_ASP_DOUT_HIZ_MASK, CS35L43_ASP_DOUT_HIZ_UNUSED) ||
	    !cs35l43_update_bits(d->addr, CS35L43_VPBR_CONFIG,
	        CS35L43_VPBR_CFG_MASK, CS35L43_VPBR_CFG_BIXI) ||
	    !cs35l43_update_bits(d->addr, CS35L43_BLOCK_ENABLES2,
	        CS35L43_VPBR_EN_MASK, CS35L43_VPBR_EN_MASK) ||
	    !cs35l43_update_bits(d->addr, CS35L43_ALIVE_DCIN_WD,
	        CS35L43_DCIN_WD_MASK, CS35L43_DCIN_WD_BIXI)) {
		return false;
	}
	if (d->has_gp2_int) {
		if (!cs35l43_update_bits(d->addr, CS35L43_GPIO_PAD_CONTROL,
		        CS35L43_GP2_CTRL_MASK,
		        CS35L43_GP2_PUSH_PULL_ACTV_LO << CS35L43_GP2_CTRL_SHIFT)) {
			return false;
		}
	}

	/* I2S 48 kHz 32-bit stereo slave -> direct DAC PCM input (no Halo DSP required) */
	if (!cs35l43_update_bits(d->addr, CS35L43_GLOBAL_SAMPLE_RATE,
	        CS35L43_GLOBAL_FS_MASK, CS35L43_GLOBAL_FS_48K) ||
	    !cs35l43_update_bits(d->addr, CS35L43_ASP_CONTROL2,
	        CS35L43_ASP_CTRL2_MASK, CS35L43_ASP_CTRL2_I2S_32B) ||
	    !cs35l43_update_bits(d->addr, CS35L43_ASP_DATA_CONTROL5,
	        CS35L43_ASP_RX_WL_MASK, CS35L43_ASP_RX_WL_32) ||
	    !cs35l43_update_bits(d->addr, CS35L43_ASP_FRAME_CONTROL5,
	        CS35L43_ASP_RX_SLOTS_MASK, CS35L43_ASP_RX_SLOTS_LR) ||
	    !cs35l43_update_bits(d->addr, CS35L43_ASP_ENABLES1,
	        CS35L43_ASP_ENABLES_MASK,
	        CS35L43_ASP_RX1_EN_MASK | CS35L43_ASP_RX2_EN_MASK) ||
	    !cs35l43_update_bits(d->addr, CS35L43_DACPCM1_INPUT,
	        CS35L43_INPUT_MASK, d->dac_src)) {
		return false;
	}

	/* Lock PLL to SCLK = 3.072 MHz */
	if (!cs35l43_configure_pll_3072k(d->addr)) {
		return false;
	}

	/* Safe analog gain with zero-crossing + HPF/soft-ramp digital PCM control */
	if (!cs35l43_update_bits(d->addr, CS35L43_AMP_GAIN,
	        CS35L43_AMP_GAIN_ZC_MASK | CS35L43_AMP_GAIN_PCM_MASK,
	        CS35L43_AMP_GAIN_ZC_MASK | (amp_gain_step << CS35L43_AMP_GAIN_PCM_SHIFT)) ||
	    !cs35l43_set_mute_hw(d->addr, current_muted)) {
		return false;
	}

	amp_configured[idx] = true;
	say("CS35L43 %s (%#x) init OK: devid=%#x revid=%#x src=%s gain=+%u.5 dB\n",
	    d->name, d->addr, devid, revid,
	    d->dac_src == CS35L43_INPUT_SRC_ASPRX1 ? "L(ASPRX1)" : "R(ASPRX2)",
	    amp_gain_step);
	return true;
}

static bool
cs35l43_power_up_one(unsigned idx)
{
	const struct bixi_amp_desc *d = &bixi_amps[idx];

	if (!amp_configured[idx] && !cs35l43_cold_init_one(idx)) {
		return false;
	}
	if (!cs35l43_set_mute_hw(d->addr, current_muted)) {
		return false;
	}
	/* Clear PLL lock sticky bit before global enable */
	(void)cs35l43_write(d->addr, CS35L43_IRQ1_EINT_2, 0xffffffffu);

	if (!cs35l43_write_seq(d->addr, cs35l43_pup_patch,
	        sizeof(cs35l43_pup_patch) / sizeof(cs35l43_pup_patch[0])) ||
	    !cs35l43_write(d->addr, CS35L43_GLOBAL_ENABLES, 1u) ||
	    !cs35l43_update_bits(d->addr, CS35L43_BLOCK_ENABLES,
	        CS35L43_BST_EN_MASK | CS35L43_AMP_EN_MASK,
	        (CS35L43_BST_EN_AUTO << CS35L43_BST_EN_SHIFT) |
	        (current_muted ? 0u : CS35L43_AMP_EN_MASK))) {
		return false;
	}

	uint32_t eint2 = 0, sts2 = 0, blk = 0;
	for (unsigned i = 0; i < 20; i++) {
		(void)cs35l43_read(d->addr, CS35L43_IRQ1_EINT_2, &eint2);
		(void)cs35l43_read(d->addr, CS35L43_IRQ1_STS_2, &sts2);
		if (((eint2 | sts2) & CS35L43_PLL_LOCK_MASK) != 0) {
			break;
		}
		delay_for_interval(1, NSEC_PER_MSEC);
	}
	(void)cs35l43_read(d->addr, CS35L43_BLOCK_ENABLES, &blk);
	say("CS35L43 %s (%#x) operating: blk=%#x eint2=%#x sts2=%#x muted=%d\n",
	    d->name, d->addr, blk, eint2, sts2, current_muted);
	return true;
}

static bool
cs35l43_power_down_one(unsigned idx)
{
	const struct bixi_amp_desc *d = &bixi_amps[idx];

	bool dis = cs35l43_update_bits(d->addr, CS35L43_BLOCK_ENABLES,
	    CS35L43_AMP_EN_MASK, 0u);
	bool pdn = cs35l43_write_seq(d->addr, cs35l43_pdn_patch,
	    sizeof(cs35l43_pdn_patch) / sizeof(cs35l43_pdn_patch[0]));
	delay_for_interval(2, NSEC_PER_MSEC);
	bool gdis = cs35l43_write(d->addr, CS35L43_GLOBAL_ENABLES, 0u);
	return dis && pdn && gdis;
}

static bool
cs35l43_route_uses(unsigned idx, uint32_t route)
{
	if (route == ANNIBALE_AUDIO_ROUTE_RECEIVER) {
		return bixi_amps[idx].receiver_active;
	}
	return true;
}

static unsigned
cs35l43_present_count(void)
{
	unsigned n = 0;
	for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
		if (amp_present[i]) {
			n++;
		}
	}
	return n;
}

static bool
cs35l43_power_down_all(void)
{
	bool all_ok = true;
	unsigned present = 0;

	if (!amp_bus_online) {
		power_state = AMP_POWER_UNKNOWN;
		return false;
	}
	for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
		if (!amp_present[i]) {
			continue;
		}
		present++;
		if (!cs35l43_power_down_one(i)) {
			all_ok = false;
		}
	}
	if (present == 0) {
		power_state = AMP_POWER_UNKNOWN;
		return false;
	}
	power_state = all_ok ? AMP_POWER_OFF : AMP_POWER_UNKNOWN;
	if (!all_ok) {
		say("CS35L43 powerdown failed on one or more amps\n");
	}
	return all_ok;
}

/* ---- Public annibale_audio_amp_* Interface --------------------------------------------------- */

void
annibale_audio_amp_set_volume(uint32_t below_eighths_db, bool muted)
{
	gpio_init_once();
	lck_mtx_lock(amp_state_lock);
	current_below_eighths = below_eighths_db;
	current_muted = muted;

	if (power_state != AMP_POWER_ON || !amp_bus_online) {
		lck_mtx_unlock(amp_state_lock);
		return;
	}
	for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
		if (!amp_present[i]) {
			continue;
		}
		bool want_on = !muted && cs35l43_route_uses(i, amp_route);
		(void)cs35l43_set_mute_hw(bixi_amps[i].addr, !want_on);
		(void)cs35l43_update_bits(bixi_amps[i].addr, CS35L43_BLOCK_ENABLES,
		    CS35L43_AMP_EN_MASK, want_on ? CS35L43_AMP_EN_MASK : 0u);
	}
	lck_mtx_unlock(amp_state_lock);
}

bool
annibale_audio_amp_probe(void)
{
	gpio_init_once();
	amp_ensure_ldo();

	for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
		const struct bixi_amp_desc *d = &bixi_amps[i];
		tlmm_wr(GPIO_CFG(d->irq_gpio),
		    d->irq_pull_up ? od_input_cfg(d->irq_gpio) : input_nopull_cfg(d->irq_gpio));
		amp_present[i] = false;
		amp_configured[i] = false;
		amp_devid[i] = 0;
		amp_revid[i] = 0;
	}

	/* Assert active-high reset low (>= 2 ms per CS35L43 datasheet), then release high */
	for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
		gpio_push_pull(bixi_amps[i].rst_gpio, false);
	}
	delay_for_interval(2, NSEC_PER_MSEC);
	for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
		gpio_push_pull(bixi_amps[i].rst_gpio, true);
	}
	delay_for_interval(4, NSEC_PER_MSEC);

	amp_bus_online = i2c_bus_recover_and_check();
	say("bixi hub_i2c0 (SDA GPIO64=%u, SCL GPIO65=%u, ldob15=%d) bus_online=%d\n",
	    gpio_in(PIN_SDA), gpio_in(PIN_SCL), amp_ldo_voted, amp_bus_online);

	if (!amp_bus_online) {
		return false;
	}

	char responding[128];
	int pos = 0;
	for (uint8_t a = 0x08u; a < 0x78u && pos < (int)sizeof(responding) - 8; a++) {
		if (annibale_i2c_xfer(a, NULL, 0, NULL, 0)) {
			pos += snprintf(responding + pos, sizeof(responding) - (size_t)pos, " %#x", a);
		}
	}
	responding[pos] = '\0';
	say("bixi hub_i2c0 scan (rst_high=1):%s\n", pos > 0 ? responding : " none");

	unsigned found = 0;
	for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
		if (cs35l43_cold_init_one(i)) {
			amp_present[i] = true;
			found++;
		} else {
			say("CS35L43 %s (%#x, rst=GPIO%u) not responding\n",
			    bixi_amps[i].name, bixi_amps[i].addr, bixi_amps[i].rst_gpio);
		}
	}

	if (found > 0) {
		annibale_guard_pcm_volume();
		power_state = AMP_POWER_OFF;
		say("detected %u/%u Cirrus Logic CS35L43 amplifiers on bixi (gain=+%u.5 dB)\n",
		    found, BIXI_AMP_COUNT, amp_gain_step);
		return true;
	}

	say("no CS35L43 amplifier detected on bixi hub_i2c0\n");
	return false;
}

static bool
annibale_audio_amp_power_locked(bool on)
{
	bool receiver = (amp_route == ANNIBALE_AUDIO_ROUTE_RECEIVER);

	if (power_state == (on ? AMP_POWER_ON : AMP_POWER_OFF)) {
		return true;
	}
	if (on) {
		amp_ensure_ldo();
		if (!amp_ldo_voted) {
			return false;
		}
		for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
			gpio_push_pull(bixi_amps[i].rst_gpio, true);
		}
		if (!amp_bus_online) {
			amp_bus_online = i2c_bus_recover_and_check();
		}
		if (!amp_bus_online) {
			return false;
		}
		if (cs35l43_present_count() == 0) {
			for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
				if (cs35l43_cold_init_one(i)) {
					amp_present[i] = true;
				}
			}
		}
		if (cs35l43_present_count() == 0) {
			return false;
		}

		unsigned active_ok = 0;
		for (unsigned i = 0; i < BIXI_AMP_COUNT; i++) {
			if (!amp_present[i]) {
				continue;
			}
			if (cs35l43_route_uses(i, amp_route)) {
				if (cs35l43_power_up_one(i)) {
					active_ok++;
				} else {
					say("CS35L43 %s (%#x) power-up failed\n",
					    bixi_amps[i].name, bixi_amps[i].addr);
				}
			} else {
				(void)cs35l43_power_down_one(i);
			}
		}
		if (active_ok == 0) {
			(void)cs35l43_power_down_all();
			say("CS35L43 startup failed: 0 active amps (route=%s)\n",
			    receiver ? "receiver" : "speaker");
			return false;
		}
		power_state = AMP_POWER_ON;
		say("CS35L43 powered on (%u active, route=%s, below=%u.%03u dB, muted=%d)\n",
		    active_ok, receiver ? "receiver" : "speaker",
		    current_below_eighths / 8u, (current_below_eighths % 8u) * 125u, current_muted);
		return true;
	}

	if (!cs35l43_power_down_all()) {
		return false;
	}
	say("CS35L43 powered off\n");
	return true;
}

bool
annibale_audio_amp_power(bool on)
{
	bool ok;

	gpio_init_once();
	lck_mtx_lock(amp_state_lock);
	ok = annibale_audio_amp_power_locked(on);
	lck_mtx_unlock(amp_state_lock);
	return ok;
}

bool
annibale_audio_amp_set_route(uint32_t route)
{
	bool ok = true;

	if (route != ANNIBALE_AUDIO_ROUTE_SPEAKER && route != ANNIBALE_AUDIO_ROUTE_RECEIVER) {
		return false;
	}
	gpio_init_once();
	lck_mtx_lock(amp_state_lock);
	bool live = (route != amp_route && power_state == AMP_POWER_ON) || amp_route_repower;

	if (route != amp_route) {
		amp_route = route;
		amp_route_repower = false;
	}
	if (live) {
		ok = annibale_audio_amp_power_locked(false) &&
		     annibale_audio_amp_power_locked(true);
		amp_route_repower = !ok;
		say("CS35L43 route: %s (ok=%d)\n",
		    route == ANNIBALE_AUDIO_ROUTE_RECEIVER ? "receiver" : "speaker", ok);
	}
	lck_mtx_unlock(amp_state_lock);
	return ok;
}

void
annibale_audio_amp_status(const char *when)
{
	gpio_init_once();
	say("status (%s): bixi-cs35l43 power=%d bus=%d present=%u/%u [B:%d/%#x TF:%d/%#x TB:%d/%#x] route=%s gain=+%u.5 dB\n",
	    when, power_state, amp_bus_online, cs35l43_present_count(), BIXI_AMP_COUNT,
	    amp_present[0], amp_devid[0],
	    amp_present[1], amp_devid[1],
	    amp_present[2], amp_devid[2],
	    amp_route == ANNIBALE_AUDIO_ROUTE_RECEIVER ? "receiver" : "speaker",
	    amp_gain_step);
}
