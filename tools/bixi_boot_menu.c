/*
 * bixi_boot_menu.c — Freestanding AArch64 UEFI Quad-Boot Menu (BixiBootMenu.efi)
 * for Xiaomi MIX Flip 2 (bixi / SM8750, 1224x2912 inner OLED via PABL-FB).
 *
 * Features:
 *   - 4-OS selector: iOS 26.6.2 (XNU 12377) / Windows 11 ARM64 / macOS / Reboot to Android
 *   - Dual input path: UEFI SimpleTextInput + SM8750 SPMI v7 hardware keys
 *     (Volume Up / Volume Down to navigate, Power to select; 6s auto-boot countdown)
 *   - Auto-scans all UEFI FAT volumes (512 MiB win_esp & logfs) to detect installed payloads
 *   - Chainloads child EFI applications via LoadImage/StartImage (passes "direct" LoadOptions
 *     to loader-bixi.efi to skip duplicate nested menus)
 *   - Zero slot writes / zero UFS LUN4 writes; "Reboot to Android" performs a clean cold reset
 *
 * Build:
 *   clang --target=aarch64-unknown-windows -ffreestanding -fno-builtin \
 *         -fno-stack-protector -fshort-wchar -mgeneral-regs-only -O2 \
 *         -Wall -Wextra -Werror -c bixi_boot_menu.c -o bixi_boot_menu.obj
 *   lld-link /subsystem:efi_application /entry:efi_main /nodefaultlib \
 *            /base:0xA0800000 /out:BixiBootMenu.efi bixi_boot_menu.obj
 *
 * License: MIT
 */

#include <stdint.h>
#include <stddef.h>

#define EFIAPI
typedef uint64_t efi_status;
typedef void *efi_handle;
typedef uint16_t char16;

#define EFI_ERROR_BIT 0x8000000000000000ULL
#define EFI_ERROR(s)  (((s) & EFI_ERROR_BIT) != 0)

typedef struct {
	uint32_t a; uint16_t b; uint16_t c; uint8_t d[8];
} efi_guid;

typedef struct {
	uint64_t signature; uint32_t revision; uint32_t header_size; uint32_t crc32; uint32_t reserved;
} efi_table_header;

typedef struct {
	uint16_t scan_code;
	char16   unicode_char;
} efi_input_key;

struct efi_simple_text_input;
typedef struct efi_simple_text_input {
	efi_status (EFIAPI *reset)(struct efi_simple_text_input *self, uint8_t ext);
	efi_status (EFIAPI *read_key_stroke)(struct efi_simple_text_input *self, efi_input_key *key);
	void *wait_for_key;
} efi_simple_text_input;

typedef struct {
	uint16_t year; uint8_t month, day, hour, minute, second, pad1;
	uint32_t nanosecond; int16_t timezone; uint8_t daylight, pad2;
} efi_time;

enum { EfiLoaderData = 2 };
enum { ByProtocol = 2 };

typedef struct {
	efi_table_header hdr;
	void *raise_tpl, *restore_tpl;
	void *allocate_pages, *free_pages, *get_memory_map;
	efi_status (EFIAPI *allocate_pool)(int type, uint64_t size, void **buf);
	efi_status (EFIAPI *free_pool)(void *buf);
	void *create_event, *set_timer, *wait_for_event, *signal_event, *close_event, *check_event;
	void *install_proto, *reinstall_proto, *uninstall_proto;
	efi_status (EFIAPI *handle_protocol)(efi_handle h, const efi_guid *guid, void **iface);
	void *reserved, *register_proto_notify, *locate_handle, *locate_dev_path, *install_cfg_table;
	efi_status (EFIAPI *load_image)(uint8_t boot_policy, efi_handle parent, void *dev_path,
	    void *src_buf, uint64_t src_size, efi_handle *img_handle);
	efi_status (EFIAPI *start_image)(efi_handle img_handle, uint64_t *exit_data_sz, char16 **exit_data);
	void *exit;
	efi_status (EFIAPI *unload_image)(efi_handle img_handle);
	void *exit_boot_services, *get_next_mono_count;
	efi_status (EFIAPI *stall)(uint64_t microseconds);
	efi_status (EFIAPI *set_watchdog_timer)(uint64_t timeout, uint64_t code, uint64_t size, char16 *data);
	void *connect_ctrl, *disconnect_ctrl, *open_proto, *close_proto, *open_proto_info, *protos_per_handle;
	efi_status (EFIAPI *locate_handle_buffer)(int type, const efi_guid *guid, void *key,
	    uint64_t *count, efi_handle **buf);
	efi_status (EFIAPI *locate_protocol)(const efi_guid *guid, void *reg, void **iface);
} efi_boot_services;

typedef struct {
	efi_table_header hdr;
	void *get_time, *set_time, *get_wakeup_time, *set_wakeup_time;
	void *set_virt_addr_map, *convert_ptr;
	void *get_var, *get_next_var, *set_var, *get_next_high_mono;
	void (EFIAPI *reset_system)(int type, efi_status status, uint64_t size, void *data);
} efi_runtime_services;

typedef struct {
	efi_table_header hdr;
	char16 *vendor; uint32_t revision; uint32_t pad;
	efi_handle con_in_handle; efi_simple_text_input *con_in;
	efi_handle con_out_handle; void *con_out;
	efi_handle stderr_handle; void *std_err;
	efi_runtime_services *rt;
	efi_boot_services *bs;
} efi_system_table;

typedef struct {
	uint32_t version, width, height, pixel_format;
	uint32_t pixel_mask[4];
	uint32_t pixels_per_scanline;
} efi_gop_mode_info;

typedef struct {
	uint32_t max_mode, mode;
	efi_gop_mode_info *info;
	uint64_t info_size;
	uint64_t fb_base;
	uint64_t fb_size;
} efi_gop_mode;

typedef struct {
	void *query_mode, *set_mode, *blt;
	efi_gop_mode *mode;
} efi_gop;

struct efi_file;
typedef struct efi_file {
	uint64_t revision;
	efi_status (EFIAPI *open)(struct efi_file *self, struct efi_file **out,
	    const char16 *name, uint64_t mode, uint64_t attr);
	efi_status (EFIAPI *close)(struct efi_file *self);
	efi_status (EFIAPI *del)(struct efi_file *self);
	efi_status (EFIAPI *read)(struct efi_file *self, uint64_t *size, void *buf);
	efi_status (EFIAPI *write)(struct efi_file *self, uint64_t *size, const void *buf);
	void *get_pos, *set_pos;
	efi_status (EFIAPI *get_info)(struct efi_file *self, const efi_guid *type,
	    uint64_t *size, void *buf);
} efi_file;

typedef struct efi_sfs {
	uint64_t revision;
	efi_status (EFIAPI *open_volume)(struct efi_sfs *self, efi_file **root);
} efi_sfs;

typedef struct {
	uint64_t size, file_size, physical_size;
	efi_time ctime, atime, mtime;
	uint64_t attribute;
	char16 name[64];
} efi_file_info;

typedef struct {
	uint32_t revision;
	efi_handle parent_handle;
	efi_system_table *system_table;
	efi_handle device_handle;
	void *file_path;
	void *reserved;
	uint32_t load_options_size;
	void *load_options;
	void *image_base;
	uint64_t image_size;
	uint32_t code_type, data_type;
	void *unload;
} efi_loaded_image;

static const efi_guid GUID_GOP =
	{ 0x9042a9de, 0x23dc, 0x4a38, { 0x96, 0xfb, 0x7a, 0xde, 0xd0, 0x80, 0x51, 0x6a } };
static const efi_guid GUID_SFS =
	{ 0x964e5b22, 0x6459, 0x11d2, { 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b } };
static const efi_guid GUID_FILE_INFO =
	{ 0x09576e92, 0x6d3f, 0x11d2, { 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b } };
static const efi_guid GUID_DEV_PATH =
	{ 0x09576e91, 0x6d3f, 0x11d2, { 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b } };
static const efi_guid GUID_LOADED_IMAGE =
	{ 0x5b1b31a1, 0x9562, 0x11d2, { 0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b } };

#define EFI_FILE_MODE_READ 1ULL

/* Freestanding memory ops required by clang -fno-builtin */
void *memset(void *dst, int c, size_t n) {
	uint8_t *p = (uint8_t *)dst;
	while (n--) *p++ = (uint8_t)c;
	return dst;
}
void *memcpy(void *dst, const void *src, size_t n) {
	uint8_t *d = (uint8_t *)dst;
	const uint8_t *s = (const uint8_t *)src;
	while (n--) *d++ = *s++;
	return dst;
}

static inline uint64_t read_cntvct(void) {
	uint64_t v;
	__asm__ volatile("mrs %0, cntvct_el0" : "=r"(v));
	return v;
}
static inline uint64_t read_cntfrq(void) {
	uint64_t v;
	__asm__ volatile("mrs %0, cntfrq_el0" : "=r"(v));
	return v ? v : 19200000ULL;
}
static void clean_dcache(uint64_t start, uint64_t end) {
	uint64_t p = start & ~63ULL;
	for (; p < end; p += 64) __asm__ volatile("dc cvac, %0" :: "r"(p) : "memory");
	__asm__ volatile("dsb sy" ::: "memory");
}

/* ---------- Minimal 8x8 ASCII bitmap font (0x20..0x7E) ---------- */
/* Public-domain 8x8 font subset for clean crisp rendering at 2x/3x/4x */
static const uint8_t FONT8X8[96][8] = {
	[0]  = {0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00}, /* ' ' */
	[1]  = {0x18,0x3C,0x3C,0x18,0x18,0x00,0x18,0x00}, /* '!' */
	[2]  = {0x36,0x36,0x00,0x00,0x00,0x00,0x00,0x00}, /* '"' */
	[3]  = {0x36,0x36,0x7F,0x36,0x7F,0x36,0x36,0x00}, /* '#' */
	[4]  = {0x0C,0x3E,0x03,0x1E,0x30,0x1F,0x0C,0x00}, /* '$' */
	[5]  = {0x00,0x63,0x33,0x18,0x0C,0x66,0x63,0x00}, /* '%' */
	[6]  = {0x1C,0x36,0x1C,0x6E,0x3B,0x33,0x6E,0x00}, /* '&' */
	[7]  = {0x06,0x06,0x03,0x00,0x00,0x00,0x00,0x00}, /* '\'' */
	[8]  = {0x18,0x0C,0x06,0x06,0x06,0x0C,0x18,0x00}, /* '(' */
	[9]  = {0x06,0x0C,0x18,0x18,0x18,0x0C,0x06,0x00}, /* ')' */
	[10] = {0x00,0x66,0x3C,0xFF,0x3C,0x66,0x00,0x00}, /* '*' */
	[11] = {0x00,0x0C,0x0C,0x3F,0x0C,0x0C,0x00,0x00}, /* '+' */
	[12] = {0x00,0x00,0x00,0x00,0x00,0x0C,0x0C,0x06}, /* ',' */
	[13] = {0x00,0x00,0x00,0x3F,0x00,0x00,0x00,0x00}, /* '-' */
	[14] = {0x00,0x00,0x00,0x00,0x00,0x0C,0x0C,0x00}, /* '.' */
	[15] = {0x60,0x30,0x18,0x0C,0x06,0x03,0x01,0x00}, /* '/' */
	[16] = {0x3E,0x63,0x73,0x7B,0x6F,0x67,0x3E,0x00}, /* '0' */
	[17] = {0x0C,0x0E,0x0C,0x0C,0x0C,0x0C,0x3F,0x00}, /* '1' */
	[18] = {0x1E,0x33,0x30,0x1C,0x06,0x33,0x3F,0x00}, /* '2' */
	[19] = {0x1E,0x33,0x30,0x1C,0x30,0x33,0x1E,0x00}, /* '3' */
	[20] = {0x38,0x3C,0x36,0x33,0x7F,0x30,0x78,0x00}, /* '4' */
	[21] = {0x3F,0x03,0x1F,0x30,0x30,0x33,0x1E,0x00}, /* '5' */
	[22] = {0x1C,0x06,0x03,0x1F,0x33,0x33,0x1E,0x00}, /* '6' */
	[23] = {0x3F,0x33,0x30,0x18,0x0C,0x0C,0x0C,0x00}, /* '7' */
	[24] = {0x1E,0x33,0x33,0x1E,0x33,0x33,0x1E,0x00}, /* '8' */
	[25] = {0x1E,0x33,0x33,0x3E,0x30,0x18,0x0E,0x00}, /* '9' */
	[26] = {0x00,0x0C,0x0C,0x00,0x00,0x0C,0x0C,0x00}, /* ':' */
	[27] = {0x00,0x0C,0x0C,0x00,0x00,0x0C,0x0C,0x06}, /* ';' */
	[28] = {0x18,0x0C,0x06,0x03,0x06,0x0C,0x18,0x00}, /* '<' */
	[29] = {0x00,0x00,0x3F,0x00,0x00,0x3F,0x00,0x00}, /* '=' */
	[30] = {0x06,0x0C,0x18,0x30,0x18,0x0C,0x06,0x00}, /* '>' */
	[31] = {0x1E,0x33,0x30,0x18,0x0C,0x00,0x0C,0x00}, /* '?' */
	[32] = {0x3E,0x63,0x7B,0x7B,0x7B,0x03,0x1E,0x00}, /* '@' */
	[33] = {0x0C,0x1E,0x33,0x33,0x3F,0x33,0x33,0x00}, /* 'A' */
	[34] = {0x3F,0x66,0x66,0x3E,0x66,0x66,0x3F,0x00}, /* 'B' */
	[35] = {0x3C,0x66,0x03,0x03,0x03,0x66,0x3C,0x00}, /* 'C' */
	[36] = {0x1F,0x36,0x66,0x66,0x66,0x36,0x1F,0x00}, /* 'D' */
	[37] = {0x7F,0x46,0x16,0x1E,0x16,0x46,0x7F,0x00}, /* 'E' */
	[38] = {0x7F,0x46,0x16,0x1E,0x16,0x06,0x0F,0x00}, /* 'F' */
	[39] = {0x3C,0x66,0x03,0x03,0x73,0x66,0x7C,0x00}, /* 'G' */
	[40] = {0x33,0x33,0x33,0x3F,0x33,0x33,0x33,0x00}, /* 'H' */
	[41] = {0x1E,0x0C,0x0C,0x0C,0x0C,0x0C,0x1E,0x00}, /* 'I' */
	[42] = {0x78,0x30,0x30,0x30,0x33,0x33,0x1E,0x00}, /* 'J' */
	[43] = {0x67,0x66,0x36,0x1E,0x36,0x66,0x67,0x00}, /* 'K' */
	[44] = {0x0F,0x06,0x06,0x06,0x46,0x66,0x7F,0x00}, /* 'L' */
	[45] = {0x63,0x77,0x7F,0x7F,0x6B,0x63,0x63,0x00}, /* 'M' */
	[46] = {0x63,0x67,0x6F,0x7B,0x73,0x63,0x63,0x00}, /* 'N' */
	[47] = {0x1C,0x36,0x63,0x63,0x63,0x36,0x1C,0x00}, /* 'O' */
	[48] = {0x3F,0x66,0x66,0x3E,0x06,0x06,0x0F,0x00}, /* 'P' */
	[49] = {0x1E,0x33,0x33,0x33,0x3B,0x1E,0x38,0x00}, /* 'Q' */
	[50] = {0x3F,0x66,0x66,0x3E,0x36,0x66,0x67,0x00}, /* 'R' */
	[51] = {0x1E,0x33,0x07,0x0E,0x38,0x33,0x1E,0x00}, /* 'S' */
	[52] = {0x3F,0x2D,0x0C,0x0C,0x0C,0x0C,0x1E,0x00}, /* 'T' */
	[53] = {0x33,0x33,0x33,0x33,0x33,0x33,0x3F,0x00}, /* 'U' */
	[54] = {0x33,0x33,0x33,0x33,0x33,0x1E,0x0C,0x00}, /* 'V' */
	[55] = {0x63,0x63,0x63,0x6B,0x7F,0x77,0x63,0x00}, /* 'W' */
	[56] = {0x63,0x63,0x36,0x1C,0x1C,0x36,0x63,0x00}, /* 'X' */
	[57] = {0x33,0x33,0x33,0x1E,0x0C,0x0C,0x1E,0x00}, /* 'Y' */
	[58] = {0x7F,0x63,0x31,0x18,0x4C,0x66,0x7F,0x00}, /* 'Z' */
	[59] = {0x1E,0x06,0x06,0x06,0x06,0x06,0x1E,0x00}, /* '[' */
	[60] = {0x03,0x06,0x0C,0x18,0x30,0x60,0x40,0x00}, /* '\\' */
	[61] = {0x1E,0x18,0x18,0x18,0x18,0x18,0x1E,0x00}, /* ']' */
	[62] = {0x08,0x1C,0x36,0x63,0x00,0x00,0x00,0x00}, /* '^' */
	[63] = {0x00,0x00,0x00,0x00,0x00,0x00,0x00,0xFF}, /* '_' */
	[64] = {0x0C,0x0C,0x18,0x00,0x00,0x00,0x00,0x00}, /* '`' */
	[65] = {0x00,0x00,0x1E,0x30,0x3E,0x33,0x6E,0x00}, /* 'a' */
	[66] = {0x07,0x06,0x06,0x3E,0x66,0x66,0x3B,0x00}, /* 'b' */
	[67] = {0x00,0x00,0x1E,0x33,0x03,0x33,0x1E,0x00}, /* 'c' */
	[68] = {0x38,0x30,0x30,0x3E,0x33,0x33,0x6E,0x00}, /* 'd' */
	[69] = {0x00,0x00,0x1E,0x33,0x3F,0x03,0x1E,0x00}, /* 'e' */
	[70] = {0x1C,0x36,0x06,0x0F,0x06,0x06,0x0F,0x00}, /* 'f' */
	[71] = {0x00,0x00,0x6E,0x33,0x33,0x3E,0x30,0x1F}, /* 'g' */
	[72] = {0x07,0x06,0x36,0x6E,0x66,0x66,0x67,0x00}, /* 'h' */
	[73] = {0x0C,0x00,0x0E,0x0C,0x0C,0x0C,0x1E,0x00}, /* 'i' */
	[74] = {0x30,0x00,0x30,0x30,0x30,0x33,0x33,0x1E}, /* 'j' */
	[75] = {0x07,0x06,0x66,0x36,0x1E,0x36,0x67,0x00}, /* 'k' */
	[76] = {0x0E,0x0C,0x0C,0x0C,0x0C,0x0C,0x1E,0x00}, /* 'l' */
	[77] = {0x00,0x00,0x33,0x7F,0x7F,0x6B,0x63,0x00}, /* 'm' */
	[78] = {0x00,0x00,0x1F,0x33,0x33,0x33,0x33,0x00}, /* 'n' */
	[79] = {0x00,0x00,0x1E,0x33,0x33,0x33,0x1E,0x00}, /* 'o' */
	[80] = {0x00,0x00,0x3B,0x66,0x66,0x3E,0x06,0x0F}, /* 'p' */
	[81] = {0x00,0x00,0x6E,0x33,0x33,0x3E,0x30,0x78}, /* 'q' */
	[82] = {0x00,0x00,0x3B,0x6E,0x66,0x06,0x0F,0x00}, /* 'r' */
	[83] = {0x00,0x00,0x3E,0x03,0x1E,0x30,0x1F,0x00}, /* 's' */
	[84] = {0x08,0x0C,0x3E,0x0C,0x0C,0x2C,0x18,0x00}, /* 't' */
	[85] = {0x00,0x00,0x33,0x33,0x33,0x33,0x6E,0x00}, /* 'u' */
	[86] = {0x00,0x00,0x33,0x33,0x33,0x1E,0x0C,0x00}, /* 'v' */
	[87] = {0x00,0x00,0x63,0x6B,0x7F,0x7F,0x36,0x00}, /* 'w' */
	[88] = {0x00,0x00,0x63,0x36,0x1C,0x36,0x63,0x00}, /* 'x' */
	[89] = {0x00,0x00,0x33,0x33,0x33,0x3E,0x30,0x1F}, /* 'y' */
	[90] = {0x00,0x00,0x3F,0x19,0x0C,0x26,0x3F,0x00}, /* 'z' */
	[91] = {0x38,0x0C,0x0C,0x07,0x0C,0x0C,0x38,0x00}, /* '{' */
	[92] = {0x18,0x18,0x18,0x00,0x18,0x18,0x18,0x00}, /* '|' */
	[93] = {0x07,0x0C,0x0C,0x38,0x0C,0x0C,0x07,0x00}, /* '}' */
	[94] = {0x6E,0x3B,0x00,0x00,0x00,0x00,0x00,0x00}, /* '~' */
	[95] = {0x00,0x00,0x00,0x00,0x00,0x00,0x00,0x00},
};

/* ---------- Graphics Primitives ---------- */

static struct {
	uint32_t *fb;
	uint32_t w, h, pps, fmt;
} G;

static inline uint32_t mk_rgb(uint32_t rgb) {
	if (G.fmt == 0) {
		/* PixelRedGreenBlueReserved8BitPerColor */
		uint32_t r = (rgb >> 16) & 0xFF, g = (rgb >> 8) & 0xFF, b = rgb & 0xFF;
		return (b << 16) | (g << 8) | r;
	}
	/* PixelBlueGreenRedReserved8BitPerColor (bixi PABL-FB PixelFormat=1) */
	return rgb;
}

static void fill_rect(int x, int y, int w, int h, uint32_t rgb) {
	if (!G.fb) return;
	uint32_t c = mk_rgb(rgb);
	if (x < 0) { w += x; x = 0; }
	if (y < 0) { h += y; y = 0; }
	if (x + w > (int)G.w) w = (int)G.w - x;
	if (y + h > (int)G.h) h = (int)G.h - y;
	if (w <= 0 || h <= 0) return;
	for (int j = 0; j < h; j++) {
		uint32_t *row = G.fb + (uint64_t)(y + j) * G.pps + x;
		for (int i = 0; i < w; i++) row[i] = c;
	}
}

static void draw_border(int x, int y, int w, int h, int t, uint32_t rgb) {
	fill_rect(x, y, w, t, rgb);
	fill_rect(x, y + h - t, w, t, rgb);
	fill_rect(x, y, t, h, rgb);
	fill_rect(x + w - t, y, t, h, rgb);
}

static void draw_char(int x, int y, char ch, int scale, uint32_t rgb) {
	if (!G.fb) return;
	int idx = (ch >= 32 && ch <= 126) ? (ch - 32) : 0;
	const uint8_t *glyph = FONT8X8[idx];
	uint32_t c = mk_rgb(rgb);
	for (int row = 0; row < 8; row++) {
		uint8_t bits = glyph[row];
		if (!bits) continue;
		for (int col = 0; col < 8; col++) {
			if (bits & (1u << col)) {
				int px = x + col * scale;
				int py = y + row * scale;
				for (int dy = 0; dy < scale; dy++) {
					if (py + dy < 0 || py + dy >= (int)G.h) continue;
					uint32_t *r = G.fb + (uint64_t)(py + dy) * G.pps;
					for (int dx = 0; dx < scale; dx++) {
						if (px + dx >= 0 && px + dx < (int)G.w)
							r[px + dx] = c;
					}
				}
			}
		}
	}
}

static void draw_str(int x, int y, const char *s, int scale, uint32_t rgb) {
	for (; *s; s++, x += 8 * scale) draw_char(x, y, *s, scale, rgb);
}

static void flush_fb(void) {
	if (!G.fb) return;
	clean_dcache((uint64_t)(uintptr_t)G.fb,
	             (uint64_t)(uintptr_t)G.fb + (uint64_t)G.h * G.pps * 4ULL);
}

/* ---------- SM8750 SPMI v7 Hardware Button Observer ---------- */

#define SPMI_ARB_CORE  ((uintptr_t)0x0c400000ULL)
#define SPMI_ARB_OBSRV ((uintptr_t)0x0c440000ULL)

struct spmi_btn { int usable, live, last, down, stable; };
struct spmi_ctx { int pon_ch, pin_ch; struct spmi_btn pwr, vol_up, vol_down; };

static int spmi_read(int ch, uint8_t reg, uint8_t *buf, uint32_t cnt) {
	if (ch < 0 || cnt == 0 || cnt > 8) return 0;
	uintptr_t base = SPMI_ARB_OBSRV + (uintptr_t)0x20ULL * (uintptr_t)ch;
	uint32_t opc = (cnt > 4) ? 1u : 13u, st = 0;
	*(volatile uint32_t *)(base + 0x00) = (opc << 27) | (((uint32_t)reg & 0xffu) << 4) | (cnt - 1);
	for (int i = 0; i < 4000; i++) {
		st = *(volatile uint32_t *)(base + 0x08);
		if (st & 1u) break;
	}
	if (!(st & 1u) || (st & 0xeu)) return 0;
	uint32_t d[2] = { *(volatile uint32_t *)(base + 0x18), (cnt > 4) ? *(volatile uint32_t *)(base + 0x1c) : 0 };
	for (uint32_t i = 0; i < cnt; i++) buf[i] = (uint8_t)(d[i / 4] >> (8 * (i % 4)));
	return 1;
}

static void spmi_init(struct spmi_ctx *ctx) {
	memset(ctx, 0, sizeof(*ctx));
	ctx->pon_ch = -1;
	ctx->pin_ch = -1;
	if (*(volatile uint32_t *)(SPMI_ARB_CORE + 0x000) < 0x70000000u) return;
	uint32_t chs = *(volatile uint32_t *)(SPMI_ARB_CORE + 0x004) & 0x7ffu;
	if (chs == 0 || chs > 1024) chs = 1024;
	for (uint32_t n = 0; n < chs; n++) {
		uint32_t map = *(volatile uint32_t *)(SPMI_ARB_CORE + 0x2000ULL + 4ULL * n);
		uint16_t ppid = (uint16_t)((map >> 8) & 0xfffu);
		if (ppid == 0x013u && ctx->pon_ch < 0) ctx->pon_ch = (int)n;
		if (ppid == 0x18du && ctx->pin_ch < 0) ctx->pin_ch = (int)n;
	}
	uint8_t id[2], rt = 0, cfg[8];
	if (ctx->pon_ch >= 0 && spmi_read(ctx->pon_ch, 0x04, id, 2) &&
	    id[0] == 0x01 && id[1] == 0x09 && spmi_read(ctx->pon_ch, 0x10, &rt, 1)) {
		ctx->pwr.usable = 1;      ctx->pwr.last = (rt & 0x80u) != 0;      ctx->pwr.live = !ctx->pwr.last;
		ctx->vol_down.usable = 1; ctx->vol_down.last = (rt & 0x40u) != 0; ctx->vol_down.live = !ctx->vol_down.last;
	}
	if (ctx->pin_ch >= 0 && spmi_read(ctx->pin_ch, 0x04, id, 2) &&
	    id[0] == 0x10 && id[1] >= 0x10 && id[1] <= 0x13 &&
	    spmi_read(ctx->pin_ch, 0x40, cfg, 8) &&
	    (cfg[0] & 3u) == 0 && (cfg[2] & 7u) < 4 && (cfg[6] & 0x80u) != 0 &&
	    spmi_read(ctx->pin_ch, 0x10, &rt, 1)) {
		ctx->vol_up.usable = 1; ctx->vol_up.last = (rt & 0x01u) == 0; ctx->vol_up.live = !ctx->vol_up.last;
	}
}

/* Require 3 consecutive identical samples (~30 ms) for both press and release to kill bounce. */
#define SPMI_DEBOUNCE_SAMPLES 3

static int spmi_edge(struct spmi_btn *b, int pressed) {
	if (!b->usable) return 0;
	if (pressed == b->last) {
		if (b->stable < SPMI_DEBOUNCE_SAMPLES) b->stable++;
	} else {
		b->last = pressed;
		b->stable = 1;
	}
	if (b->stable < SPMI_DEBOUNCE_SAMPLES) return 0;
	if (!b->live) {
		if (!pressed) b->live = 1;
		return 0;
	}
	if (pressed == b->down) return 0;
	b->down = pressed;
	return pressed ? 1 : 0;
}

enum menu_action {
	MENU_ACT_NONE = 0,
	MENU_ACT_UP,
	MENU_ACT_DOWN,
	MENU_ACT_CONFIRM,
};

/*
 * Translate a UEFI SimpleTextInput keystroke while suppressing hardware-button scan codes that
 * already have a live SPMI observer (otherwise one physical Volume press fires both SimpleTextInput
 * and SPMI, plus PABL-FB key-repeat bursts in the con_in FIFO, skipping multiple items at once).
 */
static enum menu_action decode_con_in_key(const efi_input_key *k, const struct spmi_ctx *spmi) {
	if (!k) return MENU_ACT_NONE;
	if (k->scan_code == 0x0001) {
		return (spmi && spmi->vol_up.usable) ? MENU_ACT_NONE : MENU_ACT_UP;
	}
	if (k->scan_code == 0x0002) {
		return (spmi && spmi->vol_down.usable) ? MENU_ACT_NONE : MENU_ACT_DOWN;
	}
	if (k->scan_code == 0x0017 || k->scan_code == 0x0003) {
		return (spmi && spmi->pwr.usable) ? MENU_ACT_NONE : MENU_ACT_CONFIRM;
	}
	if (k->unicode_char == '+' || k->unicode_char == 'k') return MENU_ACT_UP;
	if (k->unicode_char == '-' || k->unicode_char == 'j') return MENU_ACT_DOWN;
	if (k->unicode_char == '\r' || k->unicode_char == '\n' || k->unicode_char == ' ') return MENU_ACT_CONFIRM;
	return MENU_ACT_NONE;
}

static void drain_con_in(efi_simple_text_input *con_in) {
	if (!con_in) return;
	efi_input_key dump;
	for (int i = 0; i < 64; i++) {
		if (EFI_ERROR(con_in->read_key_stroke(con_in, &dump))) break;
	}
}

/* ---------- UEFI FAT File Discovery & Chainload ---------- */

struct boot_item {
	const char   *title;
	const char   *subtitle;
	const char16 *efi_path1;
	const char16 *efi_path2;
	const char16 *extra_check; /* optional payload check */
	const char16 *load_opts;
	uint32_t      load_opts_bytes;
	int           is_reboot;
	/* discovered runtime state */
	int           ready;
	int           extra_ready;
	efi_handle    vol_handle;
	const char16 *found_path;
};

static const char16 OPT_DIRECT[] = u"direct";

static struct boot_item ITEMS[4] = {
	{
		"1. iOS 26.6.2 (XNU 12377)",
		"bixi-ios  |  sda36 darwin + sda37 darwin_var",
		u"\\EFI\\bixi-ios\\loader-bixi.efi",
		NULL,
		u"\\EFI\\bixi-ios\\bixi-xnu.payload",
		OPT_DIRECT, sizeof(OPT_DIRECT), 0, 0, 0, NULL, NULL
	},
	{
		"2. Windows 11 ARM64",
		"bixi-woa  |  sda35 win_esp + sda38 win_os",
		u"\\EFI\\bixi-woa\\BixiWoaLoader.efi",
		u"\\EFI\\Microsoft\\Boot\\bootmgfw.efi",
		NULL,
		NULL, 0, 0, 0, 0, NULL, NULL
	},
	{
		"3. macOS ARM64 (Reserved)",
		"sda39 macos  |  \\EFI\\bixi-macos\\loader-macos.efi",
		u"\\EFI\\bixi-macos\\loader-macos.efi",
		NULL,
		NULL,
		NULL, 0, 0, 0, 0, NULL, NULL
	},
	{
		"4. Reboot to Android",
		"Stock HyperOS (zero slot switch, cold reset)",
		NULL, NULL, NULL, NULL, 0, 1, 1, 0, NULL, NULL
	},
};

static int file_exists(efi_file *root, const char16 *path) {
	if (!path) return 0;
	efi_file *f = NULL;
	if (EFI_ERROR(root->open(root, &f, path, EFI_FILE_MODE_READ, 0)) || !f) return 0;
	f->close(f);
	return 1;
}

static void scan_volumes(efi_boot_services *bs) {
	uint64_t nh = 0;
	efi_handle *handles = NULL;
	if (EFI_ERROR(bs->locate_handle_buffer(ByProtocol, &GUID_SFS, NULL, &nh, &handles)) || !handles)
		return;
	for (uint64_t i = 0; i < nh; i++) {
		efi_sfs *sfs = NULL;
		efi_file *root = NULL;
		if (EFI_ERROR(bs->handle_protocol(handles[i], &GUID_SFS, (void **)&sfs)) || !sfs) continue;
		if (EFI_ERROR(sfs->open_volume(sfs, &root)) || !root) continue;
		for (int k = 0; k < 4; k++) {
			if (ITEMS[k].is_reboot || ITEMS[k].ready) continue;
			if (file_exists(root, ITEMS[k].efi_path1)) {
				ITEMS[k].ready = 1;
				ITEMS[k].vol_handle = handles[i];
				ITEMS[k].found_path = ITEMS[k].efi_path1;
				if (ITEMS[k].extra_check) ITEMS[k].extra_ready = file_exists(root, ITEMS[k].extra_check);
			} else if (file_exists(root, ITEMS[k].efi_path2)) {
				ITEMS[k].ready = 1;
				ITEMS[k].vol_handle = handles[i];
				ITEMS[k].found_path = ITEMS[k].efi_path2;
			}
		}
		root->close(root);
	}
	bs->free_pool(handles);
}

static efi_status chainload_item(efi_handle self_img, efi_boot_services *bs, const struct boot_item *it) {
	efi_sfs *sfs = NULL;
	efi_file *root = NULL, *f = NULL;
	efi_status st;

	if (!it->ready || !it->vol_handle || !it->found_path) return EFI_ERROR_BIT | 14;
	st = bs->handle_protocol(it->vol_handle, &GUID_SFS, (void **)&sfs);
	if (EFI_ERROR(st) || !sfs) return st;
	st = sfs->open_volume(sfs, &root);
	if (EFI_ERROR(st) || !root) return st;
	st = root->open(root, &f, it->found_path, EFI_FILE_MODE_READ, 0);
	if (EFI_ERROR(st) || !f) { root->close(root); return st; }

	uint8_t info_buf[512];
	uint64_t info_sz = sizeof(info_buf);
	st = f->get_info(f, &GUID_FILE_INFO, &info_sz, info_buf);
	if (EFI_ERROR(st)) { f->close(f); root->close(root); return st; }
	uint64_t fsize = ((efi_file_info *)info_buf)->file_size;
	if (fsize < 512 || fsize > (32ULL << 20)) { f->close(f); root->close(root); return EFI_ERROR_BIT | 2; }

	void *buf = NULL;
	st = bs->allocate_pool(EfiLoaderData, fsize, &buf);
	if (EFI_ERROR(st) || !buf) { f->close(f); root->close(root); return st; }

	uint64_t done = 0;
	while (done < fsize) {
		uint64_t chunk = fsize - done;
		if (chunk > (1ULL << 20)) chunk = 1ULL << 20;
		uint64_t got = chunk;
		st = f->read(f, &got, (uint8_t *)buf + done);
		if (EFI_ERROR(st) || got == 0) break;
		done += got;
	}
	f->close(f);
	root->close(root);
	if (done != fsize) { bs->free_pool(buf); return EFI_ERROR_BIT | 7; }

	void *vol_dp = NULL;
	(void)bs->handle_protocol(it->vol_handle, &GUID_DEV_PATH, &vol_dp);

	efi_handle child = NULL;
	st = bs->load_image(0, self_img, vol_dp, buf, fsize, &child);
	bs->free_pool(buf);
	if (EFI_ERROR(st) || !child) return st;

	if (it->load_opts && it->load_opts_bytes > 0) {
		efi_loaded_image *li = NULL;
		if (!EFI_ERROR(bs->handle_protocol(child, &GUID_LOADED_IMAGE, (void **)&li)) && li) {
			li->load_options = (void *)it->load_opts;
			li->load_options_size = it->load_opts_bytes;
		}
	}

	/* Clear screen cleanly before handing control to child EFI */
	fill_rect(0, 0, (int)G.w, (int)G.h, 0x000000);
	flush_fb();

	st = bs->start_image(child, NULL, NULL);
	(void)bs->unload_image(child);
	return st;
}

/* ---------- Menu Rendering ---------- */

static void draw_menu(int sel, int countdown, int paused, const char *status_msg) {
	const int pad_x = 72;
	const int card_w = (int)G.w - pad_x * 2;
	const int card_h = 250;
	const int gap = 42;
	int y0 = 360;

	fill_rect(0, 0, (int)G.w, (int)G.h, 0x0B0F17);

	/* Header */
	draw_str(pad_x, 140, "BIXI MULTIBOOT", 4, 0xF8FAFC);
	draw_str(pad_x, 200, "Xiaomi MIX Flip 2 (SM8750)  |  UEFI Boot Menu", 2, 0x94A3B8);
	fill_rect(pad_x, 248, card_w, 3, 0x1E293B);

	/* 4 OS Cards */
	for (int i = 0; i < 4; i++) {
		int cy = y0 + i * (card_h + gap);
		int active = (i == sel);
		uint32_t bg = active ? 0x172554 : 0x141B29;
		uint32_t bd = active ? 0x3B82F6 : 0x243044;
		fill_rect(pad_x, cy, card_w, card_h, bg);
		draw_border(pad_x, cy, card_w, card_h, active ? 6 : 2, bd);

		if (active) draw_str(pad_x + 28, cy + 56, ">", 3, 0x60A5FA);
		draw_str(pad_x + 76, cy + 56, ITEMS[i].title, 3, active ? 0xFFFFFF : 0xCBD5E1);
		draw_str(pad_x + 76, cy + 124, ITEMS[i].subtitle, 2, 0x94A3B8);

		const char *badge = "[NOT INSTALLED]";
		uint32_t bcol = 0x64748B;
		if (ITEMS[i].is_reboot) {
			badge = "[ALWAYS READY]";
			bcol = 0x38BDF8;
		} else if (ITEMS[i].ready) {
			if (i == 0 && ITEMS[i].extra_check) {
				badge = ITEMS[i].extra_ready ? "[READY + PAYLOAD]" : "[LOADER ONLY]";
				bcol = ITEMS[i].extra_ready ? 0x4ADE80 : 0xFACC15;
			} else {
				badge = "[READY]";
				bcol = 0x4ADE80;
			}
		}
		draw_str(pad_x + 76, cy + 178, badge, 2, bcol);
	}

	/* Footer controls & countdown */
	int fy = y0 + 4 * (card_h + gap) + 80;
	fill_rect(pad_x, fy, card_w, 3, 0x1E293B);
	draw_str(pad_x, fy + 36, "VOL+ / VOL- : Select     POWER : Boot", 2, 0x94A3B8);

	if (status_msg) {
		draw_str(pad_x, fy + 96, status_msg, 2, 0xF87171);
	} else if (paused) {
		draw_str(pad_x, fy + 96, "Auto-boot paused. Press POWER to boot.", 2, 0x60A5FA);
	} else {
		char msg[64] = "Auto-booting selected item in  s...";
		msg[30] = (char)('0' + (countdown > 9 ? 9 : (countdown < 0 ? 0 : countdown)));
		draw_str(pad_x, fy + 96, msg, 2, 0xE2E8F0);
	}

	flush_fb();
}

/* ---------- Entry Point ---------- */

efi_status EFIAPI efi_main(efi_handle image, efi_system_table *st) {
	efi_boot_services *bs = st->bs;
	bs->set_watchdog_timer(0, 0, 0, NULL);

	efi_gop *gop = NULL;
	if (!EFI_ERROR(bs->locate_protocol(&GUID_GOP, NULL, (void **)&gop)) &&
	    gop && gop->mode && gop->mode->info && gop->mode->fb_base) {
		G.fb  = (uint32_t *)(uintptr_t)gop->mode->fb_base;
		G.w   = gop->mode->info->width;
		G.h   = gop->mode->info->height;
		G.pps = gop->mode->info->pixels_per_scanline;
		G.fmt = gop->mode->info->pixel_format;
	} else {
		G.fb  = (uint32_t *)(uintptr_t)0xFC800000ULL;
		G.w   = 1224;
		G.h   = 2912;
		G.pps = 1224;
		G.fmt = 1;
	}

	scan_volumes(bs);

	/* Default selection: first READY OS, else Reboot to Android */
	int sel = 3;
	for (int i = 0; i < 3; i++) {
		if (ITEMS[i].ready) { sel = i; break; }
	}

	struct spmi_ctx spmi;
	spmi_init(&spmi);

	uint64_t freq = read_cntfrq();
	uint64_t poll_step = freq / 100ULL;
	if (poll_step == 0) poll_step = 1;
	uint64_t nav_cooldown = (freq * 220ULL) / 1000ULL;
	uint64_t confirm_guard = (freq * 350ULL) / 1000ULL;

	const char *status_msg = NULL;

	for (;;) {
		int countdown = 6;
		int paused = 0;
		drain_con_in(st->con_in);
		uint64_t t0 = read_cntvct();
		uint64_t last_poll = t0;
		uint64_t last_nav = 0;
		int has_nav = 0;

		draw_menu(sel, countdown, paused, status_msg);
		drain_con_in(st->con_in);

		int confirm = 0;
		while (!confirm) {
			uint64_t now = read_cntvct();
			enum menu_action act = MENU_ACT_NONE;

			/* 1. UEFI SimpleTextInput (deduplicated against live SPMI buttons + FIFO drained) */
			if (st->con_in) {
				efi_input_key k;
				for (int i = 0; i < 16; i++) {
					if (EFI_ERROR(st->con_in->read_key_stroke(st->con_in, &k))) break;
					enum menu_action a = decode_con_in_key(&k, &spmi);
					if (a != MENU_ACT_NONE) {
						act = a;
						drain_con_in(st->con_in);
						break;
					}
				}
			}

			/* 2. SM8750 SPMI v7 Hardware Keys (3-sample debounced edge, zero key-repeat) */
			if (now - last_poll >= poll_step) {
				last_poll = now;
				uint8_t rt = 0;
				int pwr_e = 0, up_e = 0, dn_e = 0;
				if ((spmi.pwr.usable || spmi.vol_down.usable) && spmi_read(spmi.pon_ch, 0x10, &rt, 1)) {
					pwr_e = spmi_edge(&spmi.pwr, (rt & 0x80u) != 0);
					dn_e  = spmi_edge(&spmi.vol_down, (rt & 0x40u) != 0);
				}
				if (spmi.vol_up.usable && spmi_read(spmi.pin_ch, 0x10, &rt, 1)) {
					up_e = spmi_edge(&spmi.vol_up, (rt & 0x01u) == 0);
				}
				if (act == MENU_ACT_NONE) {
					if (up_e) act = MENU_ACT_UP;
					else if (dn_e) act = MENU_ACT_DOWN;
					else if (pwr_e) act = MENU_ACT_CONFIRM;
				}
			}

			if (act == MENU_ACT_UP || act == MENU_ACT_DOWN) {
				if (!has_nav || (now - last_nav >= nav_cooldown)) {
					status_msg = NULL;
					sel = (act == MENU_ACT_UP) ? ((sel + 3) % 4) : ((sel + 1) % 4);
					paused = 1;
					draw_menu(sel, countdown, paused, NULL);
					/* Start cooldown AFTER redraw and flush any bursts queued during framebuffer flush. */
					drain_con_in(st->con_in);
					last_nav = read_cntvct();
					has_nav = 1;
				} else {
					drain_con_in(st->con_in);
				}
			} else if (act == MENU_ACT_CONFIRM) {
				if (now - t0 >= confirm_guard) {
					confirm = 1;
				}
			}

			if (!paused && !confirm) {
				int left = 6 - (int)((now - t0) / freq);
				if (left <= 0) {
					confirm = 1;
				} else if (left != countdown) {
					countdown = left;
					draw_menu(sel, countdown, paused, status_msg);
				}
			}
			bs->stall(5000);
		}

		if (ITEMS[sel].is_reboot) {
			fill_rect(0, 0, (int)G.w, (int)G.h, 0x000000);
			draw_str(72, 400, "Rebooting to Android...", 3, 0x38BDF8);
			flush_fb();
			bs->stall(400000);
			st->rt->reset_system(0 /* EfiResetCold */, 0, 0, NULL);
			for (;;) __asm__ volatile("wfe");
		}

		if (!ITEMS[sel].ready) {
			status_msg = "Selected OS loader is not installed on win_esp yet.";
			continue;
		}

		draw_menu(sel, 0, 1, "Launching selected EFI loader...");
		efi_status st_run = chainload_item(image, bs, &ITEMS[sel]);
		status_msg = EFI_ERROR(st_run) ? "Chainload failed or returned error." : "Child loader returned to menu.";
	}
}
