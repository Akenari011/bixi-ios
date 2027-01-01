/*
 * bixi_esp_ext.inc — PC-Free UEFI SimpleFileSystem payload loader & log writer
 * for Xiaomi MIX Flip 2 (bixi / SM8750).
 *
 * Included into xnuloader via tools/apply_bixi_overlay.py:
 *   1. bixi_esp_load_payload(): locates \EFI\bixi-ios\bixi-xnu.payload on any
 *      UEFI FAT volume (e.g. 512 MiB win_esp), reserves PAYLOAD_BASE (0xE5000000),
 *      reads the full XNUP payload into RAM, and cleans D-cache.
 *   2. bixi_esp_save_log(): persists loader + XNU kernel log (staged_data) to
 *      \EFI\bixi-ios\bixi_xnu_last.log on the same FAT volume so logs can be read
 *      back directly from Android without a PC or UART wire.
 *   3. bixi_is_direct_launch(): detects "direct" LoadOptions passed by
 *      BixiBootMenu.efi to skip the nested sub-menu and boot straight into XNU.
 *
 * License: MIT
 */
#ifndef BIXI_ESP_EXT_INC
#define BIXI_ESP_EXT_INC

#define EFI_SIMPLE_FILE_SYSTEM_GUID \
	{ 0x964e5b22, 0x6459, 0x11d2, { 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b } }
#define EFI_FILE_INFO_GUID \
	{ 0x09576e92, 0x6d3f, 0x11d2, { 0x8e, 0x39, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b } }
#define EFI_LOADED_IMAGE_GUID \
	{ 0x5b1b31a1, 0x9562, 0x11d2, { 0x8e, 0x3f, 0x00, 0xa0, 0xc9, 0x69, 0x72, 0x3b } }

#define EFI_FILE_MODE_READ   0x0000000000000001ULL
#define EFI_FILE_MODE_WRITE  0x0000000000000002ULL
#define EFI_FILE_MODE_CREATE 0x8000000000000000ULL

struct bixi_efi_file;
typedef struct bixi_efi_file {
	uint64_t revision;
	efi_status (EFIAPI *open)(struct bixi_efi_file *self, struct bixi_efi_file **new_handle,
	    const char16 *file_name, uint64_t open_mode, uint64_t attributes);
	efi_status (EFIAPI *close)(struct bixi_efi_file *self);
	efi_status (EFIAPI *del)(struct bixi_efi_file *self);
	efi_status (EFIAPI *read)(struct bixi_efi_file *self, uint64_t *buffer_size, void *buffer);
	efi_status (EFIAPI *write)(struct bixi_efi_file *self, uint64_t *buffer_size, const void *buffer);
	efi_status (EFIAPI *get_position)(struct bixi_efi_file *self, uint64_t *position);
	efi_status (EFIAPI *set_position)(struct bixi_efi_file *self, uint64_t position);
	efi_status (EFIAPI *get_info)(struct bixi_efi_file *self, const efi_guid *info_type,
	    uint64_t *buffer_size, void *buffer);
	efi_status (EFIAPI *set_info)(struct bixi_efi_file *self, const efi_guid *info_type,
	    uint64_t buffer_size, void *buffer);
	efi_status (EFIAPI *flush)(struct bixi_efi_file *self);
} bixi_efi_file;

typedef struct bixi_efi_sfs {
	uint64_t revision;
	efi_status (EFIAPI *open_volume)(struct bixi_efi_sfs *self, bixi_efi_file **root);
} bixi_efi_sfs;

typedef struct {
	uint64_t size;
	uint64_t file_size;
	uint64_t physical_size;
	struct efi_time create_time;
	struct efi_time last_access_time;
	struct efi_time mod_time;
	uint64_t attribute;
	char16 file_name[64];
} bixi_efi_file_info;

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
	uint32_t image_code_type;
	uint32_t image_data_type;
	void *unload;
} bixi_efi_loaded_image;

static efi_handle bixi_esp_vol_handle = NULL;
static int bixi_esp_log_saved = 0;

static int
bixi_is_direct_launch(void)
{
	static const efi_guid li_guid = EFI_LOADED_IMAGE_GUID;
	bixi_efi_loaded_image *li = NULL;

	if (BS == NULL || IMAGE == NULL) return 0;
	if (EFI_ERROR(BS->handle_protocol(IMAGE, &li_guid, (void **)&li)) || li == NULL) return 0;
	if (li->load_options == NULL || li->load_options_size < 12) return 0;

	const char16 *opt = (const char16 *)li->load_options;
	static const char16 want[6] = { 'd', 'i', 'r', 'e', 'c', 't' };
	for (unsigned i = 0; i < 6; i++) {
		if (opt[i] != want[i]) return 0;
	}
	return 1;
}

static int
bixi_alloc_payload_window(void)
{
	if (bixi_payload_base != 0) return 1;
	uint64_t pages = PAYLOAD_RESERVE_SIZE >> 12; /* 129 MiB */
	uint64_t addr = 0;
	efi_status st = (efi_status)-1;

	/*
	 * Keep <4 GiB free for XNU's 128 MiB 32-bit lowdma arena (WCN7860 Wi-Fi 7 MHI/DMA).
	 * On bixi, <4 GiB has only ~216 MiB contiguous below loader-bixi.efi (0xBD930000..0xCB15B000);
	 * putting this 129 MiB container in <4 GiB starves lowdma (leaving 87 MiB < 128 MiB).
	 * Pick a >=4 GiB region: prefer the smallest fitting region, else carve the very top
	 * of the largest region so choose_window()'s 8 GiB contiguous XNU window is never split.
	 */
	static uint8_t mmap_buf[65536];
	uint64_t map_size = sizeof(mmap_buf), map_key = 0, desc_size = 0;
	uint32_t desc_ver = 0;
	if (!EFI_ERROR(BS->get_memory_map(&map_size, mmap_buf, &map_key, &desc_size, &desc_ver)) &&
	    desc_size >= sizeof(efi_memory_descriptor)) {
		uint64_t best_small_sz = ~0ULL, best_small_at = 0;
		uint64_t best_large_sz = 0, best_large_at = 0;
		for (uint64_t off = 0; off + desc_size <= map_size; off += desc_size) {
			efi_memory_descriptor *d = (efi_memory_descriptor *)(mmap_buf + off);
			if (d->type != EfiConventionalMemory || d->pages == 0) continue;
			uint64_t hi = d->phys_start + (d->pages << 12);
			if (hi <= 0x100000000ULL) continue;
			uint64_t lo = d->phys_start < 0x100000000ULL ? 0x100000000ULL : d->phys_start;
			if (hi < lo + PAYLOAD_RESERVE_SIZE) continue;
			uint64_t cand = (hi - PAYLOAD_RESERVE_SIZE) & ~0xFFFFFULL;
			if (cand < lo || cand + PAYLOAD_RESERVE_SIZE > hi) continue;
			uint64_t span = hi - lo;
			if (span > best_large_sz) {
				best_large_sz = span;
				best_large_at = cand;
			}
			if (span < best_small_sz) {
				best_small_sz = span;
				best_small_at = cand;
			}
		}
		if (best_small_at != 0 && best_small_at != best_large_at) {
			addr = best_small_at;
			st = BS->allocate_pages(AllocateAddress, EfiLoaderData, pages, &addr);
		}
		if (EFI_ERROR(st) && best_large_at != 0) {
			addr = best_large_at;
			st = BS->allocate_pages(AllocateAddress, EfiLoaderData, pages, &addr);
		}
	}
	if (EFI_ERROR(st)) {
		addr = 0;
		st = BS->allocate_pages(AllocateAnyPages, EfiLoaderData, pages, &addr);
	}
	if (EFI_ERROR(st)) {
		addr = 0xFFFFFFFFULL;
		st = BS->allocate_pages(AllocateMaxAddress, EfiLoaderData, pages, &addr);
	}
	if (EFI_ERROR(st) || addr == 0) {
		print("bixi-esp: FATAL allocate_pages(%d MiB) failed: %x\n",
		      PAYLOAD_RESERVE_SIZE >> 20, st);
		return 0;
	}
	bixi_payload_base = addr;
	memset((void *)(uintptr_t)bixi_payload_base, 0, 4096);
	print("bixi-esp: allocated safe %d MiB window at %x (panic=%x, <4GiB kept free)\n",
	      PAYLOAD_RESERVE_SIZE >> 20, bixi_payload_base, PANIC_LOG_BASE);
	return 1;
}

static void
bixi_esp_load_payload(void)
{
	static const efi_guid sfs_guid = EFI_SIMPLE_FILE_SYSTEM_GUID;
	static const efi_guid fi_guid = EFI_FILE_INFO_GUID;
	static const char16 path1[] = u"\\EFI\\bixi-ios\\bixi-xnu.payload";
	static const char16 path2[] = u"\\bixi-xnu.payload";

	if (!bixi_alloc_payload_window()) return;

	uint64_t nhandles = 0;
	efi_handle *handles = NULL;
	if (EFI_ERROR(BS->locate_handle_buffer(ByProtocol, &sfs_guid, NULL, &nhandles, &handles)) ||
	    nhandles == 0 || handles == NULL) {
		print("bixi-esp: no SimpleFileSystem volumes found\n");
		return;
	}
	print("bixi-esp: scanning %d FAT volumes for bixi-xnu.payload...\n", nhandles);

	for (uint64_t i = 0; i < nhandles; i++) {
		bixi_efi_sfs *sfs = NULL;
		bixi_efi_file *root = NULL;
		bixi_efi_file *f = NULL;

		if (EFI_ERROR(BS->handle_protocol(handles[i], &sfs_guid, (void **)&sfs)) || sfs == NULL)
			continue;
		if (EFI_ERROR(sfs->open_volume(sfs, &root)) || root == NULL)
			continue;

		const char16 *opened = NULL;
		if (!EFI_ERROR(root->open(root, &f, path1, EFI_FILE_MODE_READ, 0)) && f != NULL) {
			opened = path1;
		} else if (!EFI_ERROR(root->open(root, &f, path2, EFI_FILE_MODE_READ, 0)) && f != NULL) {
			opened = path2;
		}
		if (f == NULL) {
			root->close(root);
			continue;
		}

		bixi_esp_vol_handle = handles[i];

		uint8_t info_buf[512];
		uint64_t info_sz = sizeof(info_buf);
		efi_status st = f->get_info(f, &fi_guid, &info_sz, info_buf);
		if (EFI_ERROR(st)) {
			print("bixi-esp: GetInfo failed (%x)\n", st);
			f->close(f);
			root->close(root);
			continue;
		}
		bixi_efi_file_info *fi = (bixi_efi_file_info *)info_buf;
		uint64_t fsize = fi->file_size;
		if (fsize < sizeof(struct payload_header) || fsize > PAYLOAD_CONTAINER_MAX) {
			print("bixi-esp: payload size %d out of bounds (max %d)\n",
			      fsize, (uint64_t)PAYLOAD_CONTAINER_MAX);
			f->close(f);
			root->close(root);
			continue;
		}

		print("bixi-esp: reading %d bytes from vol[%d] (%s)...\n",
		      fsize, i, opened == path1 ? "EFI/bixi-ios" : "root");
		uint8_t *dst = (uint8_t *)(uintptr_t)PAYLOAD_BASE;
		uint64_t done = 0;
		int read_ok = 1;
		while (done < fsize) {
			uint64_t chunk = fsize - done;
			if (chunk > (1ULL << 20)) chunk = 1ULL << 20;
			uint64_t got = chunk;
			st = f->read(f, &got, dst + done);
			if (EFI_ERROR(st) || got == 0) {
				print("bixi-esp: read error at +%d: status=%x\n", done, st);
				read_ok = 0;
				break;
			}
			done += got;
			if ((done & ((4ULL << 20) - 1)) == 0 && wdt_armed) wdt_pet();
		}
		f->close(f);
		root->close(root);

		if (read_ok && done == fsize) {
			clean_dcache(PAYLOAD_BASE, PAYLOAD_BASE + fsize);
			struct payload_header *ph = (struct payload_header *)(uintptr_t)PAYLOAD_BASE;
			if (ph->magic == PAYLOAD_MAGIC) {
				print("bixi-esp: OK loaded %d bytes (magic=XNUP) at %x\n",
				      fsize, PAYLOAD_BASE);
				break;
			} else {
				print("bixi-esp: bad magic %x in file\n", (uint64_t)ph->magic);
				ph->magic = 0;
			}
		}
	}

	BS->free_pool(handles);
}

#define BIXI_LOG_IO_CAP  (2048u << 10)
static uint8_t bixi_log_io_buf[BIXI_LOG_IO_CAP] __attribute__((aligned(0x2000)));
static uint8_t bixi_slot0_read_buf[8192] __attribute__((aligned(0x1000)));

static efi_block_io *bixi_nvram_bio = NULL;
static uint64_t bixi_watch_start_ticks = 0;
static uint64_t bixi_watch_last_flush_ticks = 0;
static uint32_t bixi_watch_last_klog_len = 0;
static uint32_t bixi_watch_last_ring_at = 0;

static void
bixi_nvram_cache_bio(void)
{
	static const char16 nv_name[] = u"darwin_nvram";
	if (bixi_nvram_bio == NULL && BS != NULL && !firmware_fault) {
		bixi_nvram_bio = find_partition_named(nv_name, sizeof(nv_name) / sizeof(nv_name[0]));
	}
}

/*
 * Issue a single 1-block SCSI READ(10) via UEFI BlockIo so UFSHC slot 0 holds
 * CDB 0x28 (READ(10)) instead of CDB 0x35 (SYNCHRONIZE CACHE) left behind by
 * write_blocks()/flush_blocks(). XNU's annibale_ufshc.c hc_uefi_slot0() checks
 * slot 0 before enabling native 32-slot UFS 4.0 and W-LUN 0xC4 RPMB (needed by
 * QTEE CPFM / qteels for SM8750 MPSS Smart Transmit license verification).
 */
static void
bixi_ufs_prime_slot0_read(int quiet)
{
	if (BS == NULL || firmware_fault || !hc_is_uefis_while_running()) return;
	bixi_nvram_cache_bio();
	efi_block_io *bio = bixi_nvram_bio;
	if (bio == NULL) {
		static const char16 darwin_name[] = u"darwin";
		bio = find_partition_named(darwin_name, sizeof(darwin_name) / sizeof(darwin_name[0]));
	}
	if (bio == NULL || bio->media == NULL) return;
	uint64_t bs = bio->media->block_size;
	if (bs < 512ULL || bs > sizeof(bixi_slot0_read_buf)) return;

	flush_dcache((uint64_t)(uintptr_t)bixi_slot0_read_buf,
	             (uint64_t)(uintptr_t)bixi_slot0_read_buf + bs);
	efi_status rs = bio->read_blocks(bio, bio->media->media_id, 0, bs, bixi_slot0_read_buf);
	if (!quiet) {
		print("bixi-ufs: primed UEFI slot0 READ(10) LBA 0 (bs=%d status=%x)\n", bs, rs);
	}
}

static void
bixi_nvram_save_raw_log(const char *data, uint64_t len, int quiet)
{
	if (BS == NULL || data == NULL || len == 0 || firmware_fault) return;
	bixi_nvram_cache_bio();
	efi_block_io *bio = bixi_nvram_bio;
	if (bio == NULL || bio->media == NULL || bio->media->block_size == 0) return;

	uint64_t bs = bio->media->block_size;
	/*
	 * Write at +24 MiB inside 32 MiB darwin_nvram:
	 *   +0 .. +16 MiB : CHRP NVRAM banks + fastboot latch
	 *   +16 .. +24 MiB: XNU native KLOG panic log (annibale_nvram.inc)
	 *   +24 .. +32 MiB: Core 0 / XNU live BIXILOG1 blackbox (never overlaps XNU KLOG)
	 * Uses dedicated bixi_log_io_buf so shared block_buffer (ufs=2) is never touched.
	 */
	uint64_t start_lba = (24ULL << 20) / bs;
	if (bio->media->last_block <= start_lba + (BIXI_LOG_IO_CAP / bs)) return;

	uint64_t max_payload = BIXI_LOG_IO_CAP - 16ULL;
	uint64_t out_len = len;
	if (out_len > max_payload) {
		static const char mid[] = "\n...[bixi blackbox truncated middle]...\n";
		uint64_t head_keep = 524288ULL; /* 512 KiB head: loader + early MPSS/IPA/CommCenter bring-up */
		uint64_t mid_len = sizeof(mid) - 1ULL;
		uint64_t tail_keep = max_payload - head_keep - mid_len;
		out_len = max_payload;
		uint64_t total = 16ULL + out_len;
		uint64_t aligned = (total + bs - 1ULL) / bs * bs;
		if (aligned > BIXI_LOG_IO_CAP) aligned = BIXI_LOG_IO_CAP;
		memset(bixi_log_io_buf, 0, aligned);
		memcpy(bixi_log_io_buf, "BIXILOG1", 8);
		memcpy(bixi_log_io_buf + 8, &out_len, 8);
		memcpy(bixi_log_io_buf + 16, data, head_keep);
		memcpy(bixi_log_io_buf + 16 + head_keep, mid, mid_len);
		memcpy(bixi_log_io_buf + 16 + head_keep + mid_len, data + (len - tail_keep), tail_keep);
		clean_dcache((uint64_t)(uintptr_t)bixi_log_io_buf, (uint64_t)(uintptr_t)bixi_log_io_buf + aligned);
		efi_status ws = bio->write_blocks(bio, bio->media->media_id, start_lba, aligned, bixi_log_io_buf);
		if (!EFI_ERROR(ws)) {
			bio->flush_blocks(bio);
			bixi_ufs_prime_slot0_read(1);
			if (!quiet) {
				print("bixi-log: raw blackbox saved %d bytes (head+tail) to darwin_nvram +24MiB\n", out_len);
			}
		} else if (!quiet) {
			print("bixi-log: raw blackbox write failed (%x)\n", ws);
		}
		return;
	}

	uint64_t total = 16ULL + out_len;
	uint64_t aligned = (total + bs - 1ULL) / bs * bs;
	if (aligned > BIXI_LOG_IO_CAP) aligned = BIXI_LOG_IO_CAP;

	memset(bixi_log_io_buf, 0, aligned);
	memcpy(bixi_log_io_buf, "BIXILOG1", 8);
	memcpy(bixi_log_io_buf + 8, &out_len, 8);
	memcpy(bixi_log_io_buf + 16, data, out_len);
	clean_dcache((uint64_t)(uintptr_t)bixi_log_io_buf, (uint64_t)(uintptr_t)bixi_log_io_buf + aligned);

	efi_status ws = bio->write_blocks(bio, bio->media->media_id, start_lba, aligned, bixi_log_io_buf);
	if (!EFI_ERROR(ws)) {
		bio->flush_blocks(bio);
		bixi_ufs_prime_slot0_read(1);
		if (!quiet) {
			print("bixi-log: raw blackbox saved %d bytes to darwin_nvram +24MiB\n", out_len);
		}
	} else if (!quiet) {
		print("bixi-log: raw blackbox write failed (%x)\n", ws);
	}
}

static void
bixi_watch_flush_blackbox(const struct kernel_live *live, uint64_t slide)
{
	if (live == NULL || bixi_nvram_bio == NULL || firmware_fault) return;
	if (!hc_is_uefis_while_running()) return;

	uint64_t now = READ_SYSREG(CNTVCT_EL0);
	uint64_t freq = READ_SYSREG(CNTFRQ_EL0);
	if (freq == 0) return;
	if (bixi_watch_start_ticks == 0) {
		bixi_watch_start_ticks = now;
	}

	flush_dcache(live->log_len + slide, live->log_len + slide + 4);
	flush_dcache(live->log_ring_at + slide, live->log_ring_at + slide + 4);
	flush_dcache(live->log_wrapped + slide, live->log_wrapped + slide + 4);

	uint32_t klen = *(volatile uint32_t *)(live->log_len + slide);
	uint32_t ring_at = *(volatile uint32_t *)(live->log_ring_at + slide);
	uint8_t wrapped = *(volatile uint8_t *)(live->log_wrapped + slide);
	uint64_t max_klen = live->log_head + live->log_ring;
	if (klen == 0 || klen > max_klen) {
		return;
	}
	if (klen == bixi_watch_last_klog_len && ring_at == bixi_watch_last_ring_at) {
		return;
	}

	/* First 25s of boot: flush every 250ms (or 80ms on 2 KiB bursts); steady state: every 2s. */
	int early_boot = (now - bixi_watch_start_ticks) < (freq * 25ULL);
	uint64_t min_gap = early_boot ? (freq / 4ULL) : (freq * 2ULL);
	if (early_boot && !wrapped && klen > bixi_watch_last_klog_len &&
	    (klen - bixi_watch_last_klog_len) >= 2048u) {
		min_gap = freq / 12ULL;
	}
	if (bixi_watch_last_flush_ticks != 0 && (now - bixi_watch_last_flush_ticks) < min_gap) {
		return;
	}

	const char *klog = (const char *)(live->log + slide);
	if (!wrapped && bixi_watch_last_klog_len <= klen) {
		uint32_t from = bixi_watch_last_klog_len > 64u ? (bixi_watch_last_klog_len - 64u) : 0u;
		flush_dcache((uint64_t)(uintptr_t)(klog + from), (uint64_t)(uintptr_t)(klog + klen));
	} else {
		flush_dcache((uint64_t)(uintptr_t)klog, (uint64_t)(uintptr_t)(klog + max_klen));
	}

	compose_live_log(live, slide);
	if (staged_len > 0) {
		bixi_nvram_save_raw_log(staged_data, staged_len, 1);
		bixi_watch_last_klog_len = klen;
		bixi_watch_last_ring_at = ring_at;
		bixi_watch_last_flush_ticks = now;
	}
}

static void
bixi_esp_delete_file(const char16 *target_path)
{
	static const efi_guid sfs_guid = EFI_SIMPLE_FILE_SYSTEM_GUID;
	if (BS == NULL || bixi_esp_vol_handle == NULL || firmware_fault) return;

	bixi_efi_sfs *sfs = NULL;
	bixi_efi_file *root = NULL;
	if (!EFI_ERROR(BS->handle_protocol(bixi_esp_vol_handle, &sfs_guid, (void **)&sfs)) && sfs != NULL &&
	    !EFI_ERROR(sfs->open_volume(sfs, &root)) && root != NULL) {
		bixi_efi_file *f = NULL;
		if (!EFI_ERROR(root->open(root, &f, target_path, EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE, 0)) && f != NULL) {
			f->del(f);
		}
		root->flush(root);
		root->close(root);
	}
}

static void
bixi_esp_save_file(const char16 *target_path, const char *data, uint64_t len)
{
	static const efi_guid sfs_guid = EFI_SIMPLE_FILE_SYSTEM_GUID;
	static const char16 fallback_path[] = u"\\bixi_xnu_last.log";

	if (BS == NULL || data == NULL || len == 0 || firmware_fault) return;

	efi_handle vol = bixi_esp_vol_handle;
	efi_handle *handles = NULL;
	uint64_t nhandles = 0;
	if (vol == NULL) {
		if (!EFI_ERROR(BS->locate_handle_buffer(ByProtocol, &sfs_guid, NULL, &nhandles, &handles)) &&
		    nhandles > 0 && handles != NULL) {
			vol = handles[0];
		}
	}
	if (vol == NULL) return;

	bixi_efi_sfs *sfs = NULL;
	bixi_efi_file *root = NULL;
	if (!EFI_ERROR(BS->handle_protocol(vol, &sfs_guid, (void **)&sfs)) && sfs != NULL &&
	    !EFI_ERROR(sfs->open_volume(sfs, &root)) && root != NULL) {
		bixi_efi_file *f = NULL;
		const char16 *target = target_path;

		/* Delete previous log file first so no trailing garbage remains */
		if (!EFI_ERROR(root->open(root, &f, target, EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE, 0)) && f != NULL) {
			f->del(f);
			f = NULL;
		}
		if (EFI_ERROR(root->open(root, &f, target,
		    EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE | EFI_FILE_MODE_CREATE, 0)) || f == NULL) {
			target = fallback_path;
			if (!EFI_ERROR(root->open(root, &f, target, EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE, 0)) && f != NULL) {
				f->del(f);
				f = NULL;
			}
			(void)root->open(root, &f, target,
			    EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE | EFI_FILE_MODE_CREATE, 0);
		}
		if (f != NULL) {
			uint64_t done = 0;
			while (done < len) {
				uint64_t chunk = len - done;
				if (chunk > (64ULL << 10)) chunk = 64ULL << 10;
				uint64_t wr = chunk;
				if (EFI_ERROR(f->write(f, &wr, data + done)) || wr == 0) break;
				done += wr;
			}
			f->flush(f);
			f->close(f);
			if (done == len) {
				bixi_esp_log_saved = 1;
				print("bixi-esp: saved %d bytes log to win_esp\n", done);
			}
		}
		root->flush(root);
		root->close(root);
	}
	if (handles != NULL) BS->free_pool(handles);
}

static void
bixi_esp_save_log(const char *data, uint64_t len)
{
	static const char16 log_path[] = u"\\EFI\\bixi-ios\\bixi_xnu_last.log";
	if (data == NULL || len == 0) {
		compose_logs(NULL, 0);
		data = staged_data;
		len = staged_len;
	}
	/* Channel 1: polled raw BlockIo write to darwin_nvram +24 MiB (works even under held_irq_mask) */
	bixi_nvram_save_raw_log(data, len, 0);
	/* Channel 2: standard FAT32 file on win_esp */
	bixi_esp_save_file(log_path, data, len);
}

static void
bixi_esp_save_preboot_log(void)
{
	static const char16 pre_path[] = u"\\EFI\\bixi-ios\\bixi_xnu_preboot.log";
	static const char16 last_path[] = u"\\EFI\\bixi-ios\\bixi_xnu_last.log";
	bixi_watch_start_ticks = 0;
	bixi_watch_last_flush_ticks = 0;
	bixi_watch_last_klog_len = 0;
	bixi_watch_last_ring_at = 0;
	bixi_nvram_cache_bio();
	/* Remove stale bixi_xnu_last.log from prior boots so logs can never be confused */
	bixi_esp_delete_file(last_path);
	compose_logs(NULL, 0);
	bixi_esp_save_file(pre_path, staged_data, staged_len);
	/* Seed raw blackbox with current preboot header so even an instant reset updates it */
	bixi_nvram_save_raw_log(staged_data, staged_len, 1);
	/* Ensure UFSHC UEFI slot 0 holds READ(10) rather than SYNCHRONIZE CACHE(10) before XNU probes ufs_native */
	bixi_ufs_prime_slot0_read(0);
}

#endif /* BIXI_ESP_EXT_INC */
