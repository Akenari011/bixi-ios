/*
 * bixi_s3910_touch.c — Xiaomi MIX Flip 2 (bixi / O8, SM8750-AB)
 * Native XNU kernel touch driver for inner OLED Synaptics S3910 over QUPv3_1 SE2 SPI.
 *
 * Replaces Goodix GT9916K protocol in annibale_goodix.c while keeping the exact
 * annibale_goodix_init() / annibale_goodix_mode() ABI expected by annibale_input.c
 * and feeding normalized 10-finger multitouch samples (0..65535) into /dev/annibale-touch.
 *
 * Hardware verified on live Xiaomi MIX Flip 2 (bixi):
 *   - Bus        : QUPv3_1 SE2 (SPI2) @ 0x00A88000 (TLMM GPIO 40..43, func=1)
 *   - VDD 1.8V   : PM8550B LDO12 ("ldob12") via SM8750 RPMh cmd-db
 *   - AVDD 3.3V  : TLMM GPIO 112 (Active High)
 *   - Reset      : TLMM GPIO 161 (Active Low, 15 ms pulse + 120 ms boot settle)
 *   - IRQ        : TLMM GPIO 162 (Active Low)
 *   - Geometry   : S3910VA0A0-15.20 -> 19583 x 46591 (1224*16-1 x 2912*16-1)
 *   - Protocol   : Synaptics TouchComm v1 over SPI Mode 0 (0x11 touch + 0xC0 frame fallback)
 *
 * License: APSL-2.0 / MIT
 */
#include <kern/clock.h>
#include <kern/sched_prim.h>
#include <kern/thread.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <pexpert/pexpert.h>
#include <sys/annibale_rpmh.h>
#include <sys/annibale_input.h>
#include <sys/annibale_rest.h>
#include <sys/annibale_wake_pin.h>
#include <sys/systm.h>

extern void annibale_tl(const char *format, ...) __printflike(1, 2);

extern vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);
extern vm_offset_t ml_io_map_wcomb(vm_offset_t phys_addr, vm_size_t size);
extern kern_return_t thread_terminate(thread_t thread);

#include "annibale_touch_bus_private.h"

/* ---- Synaptics S3910 TouchComm v1 constants -------------------------------------------------------- */

#define SYNA_MARKER                 0xA5u
#define SYNA_PADDING                0x5Au
#define SYNA_SPI_FILL               0xFFu
#define SYNA_HEADER_SIZE            4u
#define SYNA_MIN_READ_LEN           9u
#define SYNA_MAX_BUF                4096u

#define SYNA_CMD_CONTINUE_WRITE     0x01u
#define SYNA_CMD_RESET              0x04u
#define SYNA_CMD_RUN_APP_FW         0x14u
#define SYNA_CMD_GET_APP_INFO       0x20u
#define SYNA_CMD_SET_DYNAMIC_CFG    0x24u
#define SYNA_CMD_GET_TOUCH_CFG      0x25u
#define SYNA_CMD_SET_TOUCH_CFG      0x26u

#define SYNA_DC_GESTURE             0x09u
#define SYNA_DC_TOUCH_HOLD          0xD4u

#define SYNA_STATUS_IDLE            0x00u
#define SYNA_STATUS_OK              0x01u
#define SYNA_STATUS_BUSY            0x02u
#define SYNA_STATUS_CONTINUED_READ  0x03u
#define SYNA_STATUS_ERROR           0x0Fu
#define SYNA_STATUS_INVALID         0xFFu

#define SYNA_REPORT_IDENTIFY        0x10u
#define SYNA_REPORT_TOUCH           0x11u
#define SYNA_REPORT_FRAME           0xC0u

#define SYNA_FRAME_HDR_SIZE         64u
#define SYNA_FRAME_COLS_OFF         48u
#define SYNA_FRAME_ROWS_OFF         49u
#define SYNA_FRAME_TOUCH_LEVEL      250
#define SYNA_FRAME_NOISE_LEVEL      35
#define SYNA_FRAME_REACH            2

#define SYNA_OBJ_FINGER             1u
#define SYNA_OBJ_GLOVED_FINGER      2u
#define SYNA_MAX_TOUCHES            10u

/* Verified bixi S3910VA0A0-15.20 coordinates: 1224*16-1 x 2912*16-1 */
#define BIXI_S3910_DEFAULT_MAX_X    19583u
#define BIXI_S3910_DEFAULT_MAX_Y    46591u

static uint8_t syna_in[SYNA_MAX_BUF];
static uint8_t syna_tmp[SYNA_MAX_BUF];
static uint8_t syna_out[SYNA_MAX_BUF];
static uint8_t syna_ff[SYNA_MAX_BUF];

static uint8_t syna_touch_cfg[256];
static uint32_t syna_touch_cfg_len;
static uint32_t syna_max_touch_cfg = 128u;
static uint32_t syna_wr_chunk = 1024u;
static uint32_t syna_read_len = SYNA_MIN_READ_LEN;
static uint32_t syna_max_objects = SYNA_MAX_TOUCHES;
static uint32_t max_x = BIXI_S3910_DEFAULT_MAX_X;
static uint32_t max_y = BIXI_S3910_DEFAULT_MAX_Y;
static uint32_t flip; /* boot-arg touch_flip: 1 = mirror X, 2 = mirror Y */

static const uint8_t syna_minimal_cfg[] = {
	0x01u,          /* FOREACH_ACTIVE_OBJECT */
	0x06u, 4u,      /* OBJECT_N_INDEX (4 bits) */
	0x07u, 4u,      /* OBJECT_N_CLASSIFICATION (4 bits) */
	0x08u, 16u,     /* OBJECT_N_X_POSITION (16 bits) */
	0x09u, 16u,     /* OBJECT_N_Y_POSITION (16 bits) */
	0x03u,          /* FOREACH_END */
	0x00u           /* TOUCH_END */
};

static const uint8_t syna_gesture_cfg[] = {
	0x10u, 8u, 0xC6u, 48u, 0xC7u, 192u,
	0x01u,
	0x06u, 4u,
	0x07u, 4u,
	0x08u, 16u,
	0x09u, 16u,
	0x03u,
	0x00u
};

static struct {
	uint32_t polls, reports, touches, bad, last_x, last_y;
} seen;

static struct {
	bool down, seen;
	uint32_t missed;
	uint32_t x, y;
} contact[SYNA_MAX_TOUCHES];

struct syna_finger {
	bool active;
	uint32_t id;
	uint32_t x;
	uint32_t y;
};

static uint16_t
le16(const uint8_t *p)
{
	return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t
le32(const uint8_t *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
	    ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t
micros_now(void)
{
	uint64_t ns;

	absolutetime_to_nanoseconds(mach_absolute_time(), &ns);
	return ns / 1000u;
}

static void
touch_reset(void)
{
	gpio_set(PIN_RESET, false);
	sleep_ms(15);
	gpio_set(PIN_RESET, true);
	sleep_ms(120);
	syna_read_len = SYNA_MIN_READ_LEN;
}

/* ---- TouchComm v1 SPI transport -------------------------------------------------------------------- */

static bool
syna_spi_read(uint8_t *rx, uint32_t len)
{
	if (len == 0u || len > SYNA_MAX_BUF) {
		return false;
	}
	return spi_transfer(syna_ff, rx, len);
}

static bool
syna_spi_write(const uint8_t *tx, uint32_t len)
{
	if (len == 0u || len > SYNA_MAX_BUF) {
		return false;
	}
	return spi_transfer(tx, NULL, len);
}

/* Returns: 0 = message ready in syna_in, 1 = idle/busy, -1 = error */
static int
syna_read_message(uint8_t *out_code, uint32_t *out_plen)
{
	if (syna_read_len < SYNA_MIN_READ_LEN) {
		syna_read_len = SYNA_MIN_READ_LEN;
	}
	if (syna_read_len > SYNA_MAX_BUF - 2u) {
		syna_read_len = SYNA_MAX_BUF - 2u;
	}

	for (int attempt = 0; attempt < 2; attempt++) {
		if (!syna_spi_read(syna_in, syna_read_len)) {
			sleep_us(5000);
			continue;
		}
		if (syna_in[0] != SYNA_MARKER) {
			sleep_us(5000);
			continue;
		}

		uint8_t code = syna_in[1];
		uint32_t plen = (uint32_t)le16(&syna_in[2]);

		if (code == SYNA_STATUS_IDLE || code == SYNA_STATUS_BUSY ||
		    code == SYNA_STATUS_CONTINUED_READ) {
			*out_code = code;
			*out_plen = 0u;
			return 1;
		}
		if (code == SYNA_STATUS_INVALID) {
			if (attempt == 0) {
				sleep_us(5000);
				continue;
			}
			return -1;
		}

		uint32_t total = SYNA_HEADER_SIZE + plen + 1u;
		if (total > SYNA_MAX_BUF) {
			return -1;
		}

		if (total - 1u == syna_read_len) {
			syna_in[total - 1u] = SYNA_PADDING;
		} else if (total > syna_read_len) {
			uint32_t rem = total - syna_read_len;
			if (rem + 2u > SYNA_MAX_BUF) {
				return -1;
			}
			if (!syna_spi_read(syna_tmp, rem + 2u)) {
				return -1;
			}
			if (syna_tmp[0] != SYNA_MARKER || syna_tmp[1] != SYNA_STATUS_CONTINUED_READ) {
				return -1;
			}
			memcpy(&syna_in[syna_read_len], &syna_tmp[2], rem);
		}

		if (syna_in[total - 1u] != SYNA_PADDING) {
			return -1;
		}

		syna_read_len = (total > SYNA_MIN_READ_LEN) ? total : SYNA_MIN_READ_LEN;
		*out_code = code;
		*out_plen = plen;
		return 0;
	}
	return -1;
}

static bool
syna_write_cmd_chunked(uint8_t cmd, const uint8_t *payload, uint32_t plen)
{
	uint32_t remaining = plen + 2u;
	uint32_t chunk_space = (syna_wr_chunk > 2u) ? (syna_wr_chunk - 1u) : remaining;
	if (chunk_space > SYNA_MAX_BUF - 2u) {
		chunk_space = SYNA_MAX_BUF - 2u;
	}

	uint32_t idx = 0u;
	while (remaining > 0u) {
		uint32_t xfer = (remaining < chunk_space) ? remaining : chunk_space;
		if (idx == 0u) {
			syna_out[0] = cmd;
			syna_out[1] = (uint8_t)(plen & 0xFFu);
			syna_out[2] = (uint8_t)((plen >> 8) & 0xFFu);
			if (xfer > 2u && payload != NULL) {
				memcpy(&syna_out[3], payload, xfer - 2u);
			}
		} else {
			syna_out[0] = SYNA_CMD_CONTINUE_WRITE;
			uint32_t src_off = idx * chunk_space - 2u;
			if (payload != NULL && src_off < plen) {
				uint32_t cp = (src_off + xfer <= plen) ? xfer : (plen - src_off);
				memcpy(&syna_out[1], &payload[src_off], cp);
			}
		}

		if (!syna_spi_write(syna_out, xfer + 1u)) {
			return false;
		}
		remaining -= xfer;
		idx++;
		if (remaining > 0u) {
			sleep_us(600);
		}
	}
	return true;
}

static void
syna_record_identify(uint32_t plen, uint8_t *out_mode)
{
	if (plen < 22u) {
		return;
	}
	const uint8_t *p = &syna_in[SYNA_HEADER_SIZE];
	char part[17];
	memcpy(part, &p[2], 16);
	part[16] = '\0';
	uint8_t mode = p[1];
	uint32_t build_id = le32(&p[18]);
	uint32_t wr_chunk = (plen >= 24u) ? (uint32_t)le16(&p[22]) : 0u;
	if (wr_chunk >= 16u && wr_chunk <= SYNA_MAX_BUF) {
		syna_wr_chunk = wr_chunk;
	}
	if (out_mode != NULL) {
		*out_mode = mode;
	}
	printf("s3910: IDENTIFY ver=%u mode=%#x part=\"%s\" build=%u wr_chunk=%u\n",
	    p[0], mode, part, build_id, wr_chunk);
}

static bool
syna_send_cmd(uint8_t cmd, const uint8_t *payload, uint32_t plen,
    uint8_t *resp_buf, uint32_t resp_cap, uint32_t *resp_len)
{
	if (plen + 3u > SYNA_MAX_BUF) {
		return false;
	}
	if (!syna_write_cmd_chunked(cmd, payload, plen)) {
		return false;
	}
	sleep_us(600);

	bool expects_reset = (cmd == SYNA_CMD_RESET || cmd == SYNA_CMD_RUN_APP_FW);

	for (int wait = 0; wait < 250; wait++) {
		if (gpio_get(PIN_INT) && (wait % 4) != 3) {
			sleep_ms(2);
			continue;
		}
		uint8_t code = 0u;
		uint32_t rlen = 0u;
		int rc = syna_read_message(&code, &rlen);
		if (rc == 0) {
			if (code == SYNA_STATUS_OK) {
				uint32_t cp = (rlen < resp_cap) ? rlen : resp_cap;
				if (cp > 0u && resp_buf != NULL) {
					memcpy(resp_buf, &syna_in[SYNA_HEADER_SIZE], cp);
				}
				if (resp_len != NULL) {
					*resp_len = rlen;
				}
				return true;
			}
			if (code == SYNA_REPORT_IDENTIFY && expects_reset) {
				syna_record_identify(rlen, NULL);
				if (resp_len != NULL) {
					*resp_len = 0u;
				}
				return true;
			}
			if (code > SYNA_STATUS_OK && code <= SYNA_STATUS_ERROR) {
				uint8_t err_b = (rlen > 0u) ? syna_in[SYNA_HEADER_SIZE] : 0u;
				printf("s3910: cmd %#x failed status=%#x err=%#x rlen=%u\n",
				    cmd, code, err_b, rlen);
				return false;
			}
		} else {
			sleep_ms(3);
		}
	}
	printf("s3910: cmd %#x response timeout\n", cmd);
	return false;
}

static bool
syna_set_dynamic_cfg(uint8_t id, uint16_t val)
{
	uint8_t payload[3] = { id, (uint8_t)(val & 0xFFu), (uint8_t)((val >> 8) & 0xFFu) };
	return syna_send_cmd(SYNA_CMD_SET_DYNAMIC_CFG, payload, sizeof(payload), NULL, 0u, NULL);
}

static bool
syna_handshake(bool verbose)
{
	uint8_t code = 0u, mode = 0u;
	uint32_t plen = 0u;
	bool got_id = false;

	for (int i = 0; i < 40; i++) {
		int rc = syna_read_message(&code, &plen);
		if (rc == 0 && code == SYNA_REPORT_IDENTIFY && plen >= 22u) {
			syna_record_identify(plen, &mode);
			got_id = true;
			break;
		}
		sleep_ms(10);
	}
	if (!got_id && verbose) {
		printf("s3910: no initial IDENTIFY (%02x %02x %02x %02x %02x %02x %02x %02x)\n",
		    syna_in[0], syna_in[1], syna_in[2], syna_in[3],
		    syna_in[4], syna_in[5], syna_in[6], syna_in[7]);
	}

	if (!got_id || mode != 0x01u) {
		(void)syna_send_cmd(SYNA_CMD_RUN_APP_FW, NULL, 0u, NULL, 0u, NULL);
		sleep_ms(80);
	}

	uint8_t app_info[64];
	uint32_t app_len = 0u;
	bool got_app = false;
	for (int tries = 0; tries < 10; tries++) {
		memset(app_info, 0, sizeof(app_info));
		app_len = 0u;
		if (syna_send_cmd(SYNA_CMD_GET_APP_INFO, NULL, 0u, app_info, sizeof(app_info), &app_len) &&
		    app_len >= 38u) {
			uint16_t app_ver = le16(&app_info[0]);
			uint16_t app_st  = le16(&app_info[2]);
			uint16_t cfg_max = le16(&app_info[12]);
			uint16_t mx      = le16(&app_info[32]);
			uint16_t my      = le16(&app_info[34]);
			uint16_t mobj    = le16(&app_info[36]);

			if (app_st == 1u || app_st == 2u) {
				sleep_ms(100);
				continue;
			}
			if (mx > 100u && my > 100u) {
				max_x = mx;
				max_y = my;
			}
			if (mobj > 0u && mobj <= SYNA_MAX_TOUCHES) {
				syna_max_objects = mobj;
			}
			if (cfg_max >= 128u && cfg_max <= sizeof(syna_touch_cfg)) {
				syna_max_touch_cfg = cfg_max;
			}
			printf("s3910: APP_INFO ver=%u st=%u max=%ux%u obj=%u cfgMax=%u\n",
			    app_ver, app_st, max_x, max_y, syna_max_objects, syna_max_touch_cfg);
			got_app = true;
			break;
		}
		sleep_ms(50);
	}

	if (!got_id && !got_app) {
		return false;
	}

	uint32_t set_len = (syna_max_touch_cfg >= 128u && syna_max_touch_cfg <= sizeof(syna_touch_cfg))
	    ? syna_max_touch_cfg : 128u;
	uint8_t cfg_buf[256];
	memset(cfg_buf, 0, sizeof(cfg_buf));
	memcpy(cfg_buf, syna_minimal_cfg, sizeof(syna_minimal_cfg));
	if (!syna_send_cmd(SYNA_CMD_SET_TOUCH_CFG, cfg_buf, set_len, NULL, 0u, NULL)) {
		memset(cfg_buf, 0, sizeof(cfg_buf));
		memcpy(cfg_buf, syna_gesture_cfg, sizeof(syna_gesture_cfg));
		(void)syna_send_cmd(SYNA_CMD_SET_TOUCH_CFG, cfg_buf, set_len, NULL, 0u, NULL);
	}

	uint32_t cfg_len = 0u;
	if (syna_send_cmd(SYNA_CMD_GET_TOUCH_CFG, NULL, 0u, syna_touch_cfg, sizeof(syna_touch_cfg), &cfg_len) &&
	    cfg_len > 0u) {
		syna_touch_cfg_len = (cfg_len <= sizeof(syna_touch_cfg)) ? cfg_len : (uint32_t)sizeof(syna_touch_cfg);
		printf("s3910: GET_TOUCH_CFG %u bytes (head %02x %02x %02x %02x)\n",
		    syna_touch_cfg_len, syna_touch_cfg[0], syna_touch_cfg[1],
		    syna_touch_cfg[2], syna_touch_cfg[3]);
	} else {
		memcpy(syna_touch_cfg, syna_minimal_cfg, sizeof(syna_minimal_cfg));
		syna_touch_cfg_len = (uint32_t)sizeof(syna_minimal_cfg);
	}

	(void)syna_set_dynamic_cfg(SYNA_DC_GESTURE, 0u);
	(void)syna_set_dynamic_cfg(SYNA_DC_TOUCH_HOLD, 2u);
	return true;
}

/* ---- Report parsing (0x11 touch + 0xC0 mutual-cap frame) ------------------------------------------- */

static uint32_t
syna_get_bits(const uint8_t *report, uint32_t plen, uint32_t bit_off, uint32_t bits)
{
	if (bits == 0u || bits > 32u || bit_off + bits > plen * 8u) {
		return 0u;
	}
	uint32_t byte_off = bit_off / 8u;
	uint32_t shift = bit_off % 8u;
	uint32_t rem = bits;
	uint32_t out = 0u;
	while (rem > 0u) {
		uint32_t take = 8u - shift;
		if (take > rem) {
			take = rem;
		}
		uint8_t v = (uint8_t)((report[byte_off] >> shift) & (0xFFu >> (8u - take)));
		out |= ((uint32_t)v << (bits - rem));
		shift = 0u;
		byte_off++;
		rem -= take;
	}
	return out;
}

static uint32_t
syna_parse_touch(uint32_t plen, struct syna_finger *fingers, uint32_t max_f)
{
	if (syna_touch_cfg_len == 0u || plen == 0u) {
		return 0u;
	}
	const uint8_t *cfg = syna_touch_cfg;
	uint32_t cfg_len = syna_touch_cfg_len;
	const uint8_t *rep = &syna_in[SYNA_HEADER_SIZE];
	uint32_t rep_bits = plen * 8u;

	struct { uint8_t status; uint32_t x; uint32_t y; } objs[SYNA_MAX_TOUCHES];
	memset(objs, 0, sizeof(objs));

	uint32_t idx = 0u, next = 0u, obj = 0u, objects = 0u, off = 0u, loop_off = 0u, active_objs = 0u;
	bool active_only = false, have_count = false;
	uint32_t max_obj = (syna_max_objects > 0u && syna_max_objects <= SYNA_MAX_TOUCHES)
	    ? syna_max_objects : SYNA_MAX_TOUCHES;

	while (idx < cfg_len) {
		uint8_t code = cfg[idx++];
		if (code == 0x00u) {
			break;
		}
		if (code == 0x01u || code == 0x02u) {
			active_only = (code == 0x01u);
			obj = 0u;
			next = idx;
			loop_off = off;
			if (active_only && !have_count && off >= rep_bits) {
				while (idx < cfg_len) {
					uint8_t sc = cfg[idx++];
					if (sc == 0x00u) { idx--; break; }
					if (sc == 0x03u) { break; }
					if (sc >= 0x05u && idx < cfg_len) { idx++; }
				}
			}
			continue;
		}
		if (code == 0x03u) {
			uint32_t iter_bits = off - loop_off;
			if (!active_only) {
				if (++obj < max_obj && off < rep_bits) { idx = next; }
			} else if (have_count) {
				if (++objects < active_objs && objects < max_obj && off < rep_bits) { idx = next; }
			} else if (iter_bits > 0u && (off + iter_bits) <= rep_bits && objects + 1u < max_obj) {
				objects++;
				idx = next;
			}
			loop_off = off;
			continue;
		}
		if (code == 0x04u) {
			off = (off + 7u) & ~7u;
			continue;
		}
		if (code < 0x05u) {
			continue;
		}
		if (idx >= cfg_len) {
			break;
		}
		uint32_t bits = cfg[idx++];
		if (code >= 0x80u) {
			off += bits;
			continue;
		}
		if (off + bits > rep_bits) {
			break;
		}
		uint32_t val = syna_get_bits(rep, plen, off, bits);
		off += bits;

		if (code == 0x06u) {
			obj = val;
		} else if (code == 0x07u && obj < max_obj) {
			objs[obj].status = (uint8_t)val;
		} else if (code == 0x08u && obj < max_obj) {
			objs[obj].x = val;
		} else if (code == 0x09u && obj < max_obj) {
			objs[obj].y = val;
		} else if (code == 0x18u) {
			active_objs = val;
			have_count = true;
			if (active_objs == 0u) {
				while (idx < cfg_len) {
					uint8_t sc = cfg[idx++];
					if (sc == 0x00u) { idx--; break; }
					if (sc == 0x03u) { break; }
					if (sc >= 0x05u && idx < cfg_len) { idx++; }
				}
			}
		}
	}

	uint32_t cnt = 0u;
	for (uint32_t i = 0u; i < max_obj && cnt < max_f; i++) {
		if (objs[i].status == SYNA_OBJ_FINGER || objs[i].status == SYNA_OBJ_GLOVED_FINGER) {
			if (objs[i].x <= max_x && objs[i].y <= max_y) {
				fingers[cnt].active = true;
				fingers[cnt].id = i;
				fingers[cnt].x = objs[i].x;
				fingers[cnt].y = objs[i].y;
				cnt++;
			}
		}
	}
	return cnt;
}

static int32_t
syna_frame_node(const uint8_t *nodes, int rows, int cols, int r, int c)
{
	if (r < 0 || r >= rows || c < 0 || c >= cols) {
		return 0;
	}
	int off = 2 * (r * cols + c);
	return (int32_t)(int16_t)le16(&nodes[off]);
}

static uint32_t
syna_scale_coord(int32_t pos256, int nodes, uint32_t max_val)
{
	if (nodes <= 0) {
		return 0u;
	}
	int64_t v = ((int64_t)pos256 + 128) * (int64_t)(max_val + 1u) / ((int64_t)nodes * 256);
	if (v < 0) {
		return 0u;
	}
	if ((uint64_t)v > max_val) {
		return max_val;
	}
	return (uint32_t)v;
}

static uint32_t
syna_parse_frame(uint32_t plen, struct syna_finger *fingers, uint32_t max_f)
{
	if (plen < SYNA_FRAME_HDR_SIZE) {
		return 0u;
	}
	const uint8_t *hdr = &syna_in[SYNA_HEADER_SIZE];
	int cols = (int)hdr[SYNA_FRAME_COLS_OFF];
	int rows = (int)hdr[SYNA_FRAME_ROWS_OFF];
	if (rows <= 0 || cols <= 0 || rows > 100 || cols > 100) {
		return 0u;
	}
	if (plen < SYNA_FRAME_HDR_SIZE + (uint32_t)(2 * rows * cols)) {
		return 0u;
	}
	const uint8_t *nodes = hdr + SYNA_FRAME_HDR_SIZE;
	uint32_t cnt = 0u;

	for (int r = 0; r < rows && cnt < max_f; r++) {
		for (int c = 0; c < cols && cnt < max_f; c++) {
			int32_t val = syna_frame_node(nodes, rows, cols, r, c);
			if (val < SYNA_FRAME_TOUCH_LEVEL) {
				continue;
			}
			bool peak = true;
			int active_nb = 0;
			for (int dr = -1; peak && dr <= 1; dr++) {
				for (int dc = -1; dc <= 1; dc++) {
					if (dr == 0 && dc == 0) { continue; }
					int32_t nb = syna_frame_node(nodes, rows, cols, r + dr, c + dc);
					if (nb > val || (nb == val && (dr < 0 || (dr == 0 && dc < 0)))) {
						peak = false;
						break;
					}
					if (nb > SYNA_FRAME_NOISE_LEVEL * 2) {
						active_nb++;
					}
				}
			}
			if (!peak || active_nb < 2) {
				continue;
			}
			int32_t sum = 0, sum_r = 0, sum_c = 0;
			for (int dr = -SYNA_FRAME_REACH; dr <= SYNA_FRAME_REACH; dr++) {
				for (int dc = -SYNA_FRAME_REACH; dc <= SYNA_FRAME_REACH; dc++) {
					int32_t n = syna_frame_node(nodes, rows, cols, r + dr, c + dc) - SYNA_FRAME_NOISE_LEVEL;
					if (n > 0) {
						sum += n;
						sum_r += n * dr;
						sum_c += n * dc;
					}
				}
			}
			if (sum <= 0) {
				continue;
			}
			fingers[cnt].active = true;
			fingers[cnt].id = cnt;
			fingers[cnt].x = syna_scale_coord(r * 256 + (sum_r * 256) / sum, rows, max_x);
			fingers[cnt].y = syna_scale_coord(c * 256 + (sum_c * 256) / sum, cols, max_y);
			cnt++;
		}
	}
	return cnt;
}

static void
syna_emit_fingers(const struct syna_finger *fingers, uint32_t count)
{
	static unsigned shown;

	for (uint32_t i = 0u; i < SYNA_MAX_TOUCHES; i++) {
		contact[i].seen = false;
	}
	for (uint32_t i = 0u; i < count; i++) {
		uint32_t id = fingers[i].id;
		uint32_t rx = fingers[i].x;
		uint32_t ry = fingers[i].y;
		if (id >= SYNA_MAX_TOUCHES) {
			continue;
		}
		if (shown < 30u) {
			shown++;
			printf("s3910: finger %u at %u, %u (of %u x %u)\n", id, rx, ry, max_x, max_y);
		}
		seen.touches++;
		seen.last_x = rx;
		seen.last_y = ry;

		uint32_t nx = (rx >= max_x) ? 65535u : (uint32_t)((uint64_t)rx * 65535u / max_x);
		uint32_t ny = (ry >= max_y) ? 65535u : (uint32_t)((uint64_t)ry * 65535u / max_y);
		if (flip & 1u) { nx = 65535u - nx; }
		if (flip & 2u) { ny = 65535u - ny; }

		contact[id].seen = true;
		contact[id].missed = 0u;
		if (!contact[id].down) {
			contact[id].down = true;
			contact[id].x = nx;
			contact[id].y = ny;
			annibale_touch_post(ANNIBALE_TOUCH_DOWN, id, nx, ny);
		} else if (contact[id].x != nx || contact[id].y != ny) {
			contact[id].x = nx;
			contact[id].y = ny;
			annibale_touch_post(ANNIBALE_TOUCH_MOVE, id, nx, ny);
		}
	}
	for (uint32_t id = 0u; id < SYNA_MAX_TOUCHES; id++) {
		if (contact[id].down && !contact[id].seen) {
			if (++contact[id].missed >= 1u) {
				contact[id].down = false;
				contact[id].missed = 0u;
				annibale_touch_post(ANNIBALE_TOUCH_UP, id, contact[id].x, contact[id].y);
			}
		}
	}
}

static void
syna_release_all(void)
{
	for (uint32_t id = 0u; id < SYNA_MAX_TOUCHES; id++) {
		if (contact[id].down) {
			contact[id].down = false;
			contact[id].missed = 0u;
			annibale_touch_post(ANNIBALE_TOUCH_UP, id, contact[id].x, contact[id].y);
		}
	}
}

static void
syna_poll(void)
{
	struct syna_finger fingers[SYNA_MAX_TOUCHES];

	for (int drain = 0; drain < 4; drain++) {
		uint8_t code = 0u;
		uint32_t plen = 0u;
		seen.polls++;
		int rc = syna_read_message(&code, &plen);
		if (rc != 0) {
			if (rc < 0) {
				seen.bad++;
			}
			break;
		}
		seen.reports++;
		if (code == SYNA_REPORT_TOUCH) {
			uint32_t cnt = syna_parse_touch(plen, fingers, SYNA_MAX_TOUCHES);
			syna_emit_fingers(fingers, cnt);
		} else if (code == SYNA_REPORT_FRAME) {
			uint32_t cnt = syna_parse_frame(plen, fingers, SYNA_MAX_TOUCHES);
			syna_emit_fingers(fingers, cnt);
		} else if (code == SYNA_REPORT_IDENTIFY) {
			printf("s3910: unexpected IDENTIFY, re-handshaking\n");
			syna_release_all();
			(void)syna_handshake(false);
			break;
		}
		if (gpio_get(PIN_INT)) {
			break;
		}
	}
}

static bool
chip_probe(bool verbose)
{
	touch_reset();
	return syna_handshake(verbose);
}

/* ---- Bring-up, IRQ & mode control ------------------------------------------------------------------ */

static void
show_state(const char *when)
{
	printf("s3910: %s: votes %#x, clocks %#x %#x %#x; pins cs/clk/mosi/miso %#x %#x %#x %#x,"
	    " rst %#x/%u, int %#x/%u, avdd(gpio%u) %#x/%u\n", when, rd(GCC_VOTE), rd(GCC_QUP1_M_AHB_CBCR),
	    rd(GCC_QUP1_S_AHB_CBCR), rd(A_SE2_HALT), rd(GPIO_CFG(PIN_CS)), rd(GPIO_CFG(PIN_CLK)),
	    rd(GPIO_CFG(PIN_MOSI)), rd(GPIO_CFG(PIN_MISO)), rd(GPIO_CFG(PIN_RESET)),
	    rd(GPIO_IO(PIN_RESET)), rd(GPIO_CFG(PIN_INT)), rd(GPIO_IO(PIN_INT)), PIN_AVDD,
	    rd(GPIO_CFG(PIN_AVDD)), rd(GPIO_IO(PIN_AVDD)));
}

static void
power_on(void)
{
	gpio_output(PIN_RESET, false, PULL_UP, 8);
	gpio_configure(PIN_INT, 0, PULL_UP, 8, false);
	(void)io_supply_on();
	sleep_ms(3);
	gpio_output(PIN_AVDD, true, PULL_NONE, 2);
	sleep_ms(15);
}

static void
use_engine_pins(void)
{
	gpio_configure(PIN_MISO, PIN_FUNCTION_SPI, PULL_NONE, 6, false);
	gpio_configure(PIN_MOSI, PIN_FUNCTION_SPI, PULL_NONE, 6, false);
	gpio_configure(PIN_CLK, PIN_FUNCTION_SPI, PULL_NONE, 6, false);
	gpio_configure(PIN_CS, PIN_FUNCTION_SPI, PULL_NONE, 6, false);
}

static bool
bring_up(void)
{
	const char *problem = "clocks unavailable";

	printf("s3910: bringing up Xiaomi MIX Flip 2 (bixi) inner touch\n");
	show_state("as found");
	if (touch_steps < 3u) { return false; }
	power_on();
	if (touch_steps < 4u) { return false; }

	if (clocks_on()) {
		if (touch_steps < 5u) { return false; }
		uint32_t spi_hz = 1000000u;
		PE_parse_boot_argn("touch_spi_hz", &spi_hz, sizeof(spi_hz));
		if (spi_hz < 100000u || spi_hz > 10000000u) {
			spi_hz = 1000000u;
		}
		problem = geni_spi_init(spi_hz);
	}
	if (problem == NULL) {
		use_engine_pins();
		spi_transfer = geni_transfer;
		show_state("powered, on GENI SPI");
		if (chip_probe(true)) {
			printf("s3910: online via QUPv3_1 SE2 GENI SPI\n");
			return true;
		}
		printf("s3910: no answer on GENI SPI; falling back to timed GPIO bit-bang\n");
	} else {
		printf("s3910: GENI SPI skipped (%s); using timed GPIO bit-bang\n", problem);
	}

	spi_transfer = bitbang_transfer;
	bitbang_in = PIN_MISO;
	bitbang_out = PIN_MOSI;
	bitbang_init();
	if (chip_probe(true)) {
		printf("s3910: online via timed TLMM bit-bang SPI (MISO=gpio%u MOSI=gpio%u)\n",
		    bitbang_in, bitbang_out);
		return true;
	}
	show_state("no answer");
	return false;
}

#define GPIO_INTR_CFG(n)        (tlmm + 0x1000UL * (n) + 8)
#define GPIO_INTR_STATUS(n)     (tlmm + 0x1000UL * (n) + 0xc)
#define TLMM_SUMMARY_INTID      (32u + 208u)
#define GPIO_INTR_APPS          (3u << 8)

static bool int_latched;
static volatile uint32_t int_rung;
static volatile bool int_wakes;

extern kern_return_t gic_v3_spi_attach(uint32_t intid, bool edge,
    void (*handler)(void *context, uint32_t intid), void *context);
extern void gic_v3_spi_mask(uint32_t intid);

static void
int_rang(void)
{
	__atomic_add_fetch(&int_rung, 1u, __ATOMIC_RELEASE);
	thread_wakeup((event_t)(uintptr_t)&int_rung);
}

static void
int_arrived(__unused void *context, uint32_t intid)
{
	if (rd(GPIO_INTR_STATUS(PIN_INT)) & 1u) {
		wr(GPIO_INTR_STATUS(PIN_INT), 0u);
		__builtin_arm_dsb(0xf);
	} else {
		gic_v3_spi_mask(intid);
		int_wakes = false;
	}
	int_rang();
}

static void
int_latch_on(void)
{
	uint32_t before = rd(GPIO_INTR_CFG(PIN_INT));

	wr(GPIO_INTR_CFG(PIN_INT), (before & ~0x1fu) | (1u << 4) | (2u << 2) | (1u << 1));
	wr(GPIO_INTR_STATUS(PIN_INT), 0u);
	int_latched = true;
}

static void
int_wake_on(void)
{
	int_wakes = gic_v3_spi_attach(TLMM_SUMMARY_INTID, false, int_arrived, NULL) == KERN_SUCCESS;
	if (int_wakes) {
		wr(GPIO_INTR_CFG(PIN_INT), (rd(GPIO_INTR_CFG(PIN_INT)) & ~(7u << 8)) | GPIO_INTR_APPS | 1u);
	}
	printf("s3910: %s\n", int_wakes ? "IRQ summary interrupt enabled" : "polling IRQ pin");
}

static uint32_t mode_asked = ANNIBALE_TOUCH_MODE_ON;

void
annibale_goodix_mode(uint32_t mode)
{
	__atomic_store_n(&mode_asked, mode, __ATOMIC_RELEASE);
	thread_wakeup((event_t)(uintptr_t)&int_rung);
}

static uint32_t
mode_wanted(void)
{
	uint32_t mode = __atomic_load_n(&mode_asked, __ATOMIC_ACQUIRE);

	return (mode == ANNIBALE_TOUCH_MODE_TAP || mode == ANNIBALE_TOUCH_MODE_NONE)
	    ? mode : ANNIBALE_TOUCH_MODE_ON;
}

static void
int_wait(uint32_t prev_rung, uint32_t mode, uint64_t deadline)
{
	assert_wait_deadline((event_t)(uintptr_t)&int_rung, THREAD_UNINT, deadline);
	if (__atomic_load_n(&int_rung, __ATOMIC_ACQUIRE) != prev_rung || mode_wanted() != mode) {
		clear_wait(current_thread(), THREAD_AWAKENED);
	} else {
		thread_block(THREAD_CONTINUE_NULL);
	}
}

static bool
syna_any_contact_down(void)
{
	for (uint32_t id = 0u; id < SYNA_MAX_TOUCHES; id++) {
		if (contact[id].down) {
			return true;
		}
	}
	return false;
}

static void
syna_rest(void)
{
	uint32_t mode;

	syna_release_all();
	while ((mode = mode_wanted()) != ANNIBALE_TOUCH_MODE_ON) {
		uint32_t rung = __atomic_load_n(&int_rung, __ATOMIC_ACQUIRE);
		int_wait(rung, mode, annibale_rest_deadline(250u, 250u));
		if (mode == ANNIBALE_TOUCH_MODE_TAP && !gpio_get(PIN_INT)) {
			/* Wake screen on tap while panel is off */
			syna_poll();
			annibale_touch_post(ANNIBALE_TOUCH_DOWN, 0u, 32768u, 32768u);
			annibale_touch_post(ANNIBALE_TOUCH_UP, 0u, 32768u, 32768u);
		}
	}
	/* Ensure controller is still in normal coordinate mode after panel wake */
	(void)syna_set_dynamic_cfg(SYNA_DC_GESTURE, 0u);
	(void)syna_set_dynamic_cfg(SYNA_DC_TOUCH_HOLD, 2u);
}

static void
s3910_thread(__unused void *parameter, __unused wait_result_t result)
{
	uint32_t boot_poll_us = 4000u, latency = 0u, reads = 0u, answered = 0u;
	uint64_t before = 0u, reading = 0u, last_status_us = 0u;

	memset(syna_ff, SYNA_SPI_FILL, sizeof(syna_ff));
	if (PE_parse_boot_argn("touch_poll_us", &boot_poll_us, sizeof(boot_poll_us))) {
		if (boot_poll_us < 1000u || boot_poll_us > 50000u) {
			boot_poll_us = 4000u;
		}
	}
	PE_parse_boot_argn("touch_lat", &latency, sizeof(latency));

	tlmm = ml_io_map(TLMM_PHYS, TLMM_SIZE);
	gcc = ml_io_map(GCC_PHYS, GCC_SIZE);
	se = ml_io_map(SE_PHYS, SE_SIZE);
	rsc = ml_io_map(RSC_PHYS, RSC_SIZE);
	rsc_version = (rd(rsc) >> 16) & 0xffu;
	cmd_db = ml_io_map_wcomb(CMD_DB_PHYS, CMD_DB_SIZE);
	printf("s3910: cmd-db %s = %#x, rsc_ver=%u\n", supply_name, rpmh_address(supply_name), rsc_version);
	if (touch_steps == 1u) {
		thread_terminate(current_thread());
		return;
	}
	if (!bring_up()) {
		printf("s3910: touch controller bring-up failed\n");
		thread_terminate(current_thread());
		return;
	}
	int_latch_on();
	int_wake_on();
	printf("s3910: Xiaomi MIX Flip 2 inner touch ready (max=%ux%u, poll=%u us)\n",
	    max_x, max_y, boot_poll_us);

	last_status_us = micros_now();
	for (;;) {
		if (mode_wanted() != ANNIBALE_TOUCH_MODE_ON) {
			syna_rest();
		}
		uint64_t looked = micros_now(), read_at = looked;
		uint32_t rung = __atomic_load_n(&int_rung, __ATOMIC_ACQUIRE);
		bool waiting = !gpio_get(PIN_INT) || rung != answered;
		answered = rung;

		if (int_latched && (rd(GPIO_INTR_STATUS(PIN_INT)) & 1u)) {
			wr(GPIO_INTR_STATUS(PIN_INT), 0u);
			waiting = true;
		}
		if (waiting) {
			syna_poll();
			read_at = micros_now();
			reads++;
			reading += read_at - looked;
			if (latency) {
				annibale_tl("tl: c before %llu seen %llu read %llu\n", before, looked, read_at);
			}
		}
		before = looked;

		if (read_at - last_status_us >= 60000000ULL) {
			last_status_us = read_at;
			printf("s3910: %u reports in %u polls (%u bad), %u samples, last (%u,%u), irq=%s, avg=%llu us\n",
			    seen.reports, seen.polls, seen.bad, seen.touches, seen.last_x, seen.last_y,
			    gpio_get(PIN_INT) ? "high" : "low", reads ? reading / reads : 0ULL);
		}
		if (int_wakes && answered != 0u) {
			uint32_t ms = syna_any_contact_down() ? 16u : 250u;
			int_wait(answered, ANNIBALE_TOUCH_MODE_ON, annibale_rest_deadline(ms, ms));
			continue;
		}
		sleep_us(syna_any_contact_down() ? 4000u : boot_poll_us);
	}
}

void
annibale_goodix_init(void)
{
	uint32_t enabled = 0u;
	thread_t thread;

	if (!PE_parse_boot_argn("touchscreen", &enabled, sizeof(enabled)) || !enabled) {
		return;
	}
	PE_parse_boot_argn("touch_hv_steps", &touch_steps, sizeof(touch_steps));
	if (touch_steps < 1u || touch_steps > 5u) {
		touch_steps = 5u;
	}
	PE_parse_boot_argn("touch_flip", &flip, sizeof(flip));
	if (kernel_thread_start(s3910_thread, NULL, &thread) == KERN_SUCCESS) {
		thread_set_thread_name(thread, "bixi-s3910-touch");
		thread_deallocate(thread);
	}
}
