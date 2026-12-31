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

static void
bixi_esp_load_payload(void)
{
	static const efi_guid sfs_guid = EFI_SIMPLE_FILE_SYSTEM_GUID;
	static const efi_guid fi_guid = EFI_FILE_INFO_GUID;
	static const char16 path1[] = u"\\EFI\\bixi-ios\\bixi-xnu.payload";
	static const char16 path2[] = u"\\bixi-xnu.payload";

	/* Respect an already-staged XNUP payload in RAM (e.g., via USB fastboot or standalone shim). */
	struct payload_header *existing = (struct payload_header *)PAYLOAD_BASE;
	if (existing->magic == PAYLOAD_MAGIC && existing->size > 0 &&
	    existing->size <= PAYLOAD_CONTAINER_MAX - sizeof(*existing)) {
		print("bixi-esp: reusing pre-staged XNUP payload at %x (%d bytes)\n",
		      PAYLOAD_BASE, (uint64_t)existing->size);
		return;
	}

	uint64_t nhandles = 0;
	efi_handle *handles = NULL;
	if (EFI_ERROR(BS->locate_handle_buffer(ByProtocol, &sfs_guid, NULL, &nhandles, &handles)) ||
	    nhandles == 0 || handles == NULL) {
		print("bixi-esp: no SimpleFileSystem volumes found\n");
		return;
	}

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

		/* Claim PAYLOAD_BASE..PAYLOAD_BASE+PAYLOAD_RESERVE_SIZE so UEFI won't reuse it */
		uint64_t claim = PAYLOAD_BASE;
		efi_status ast = BS->allocate_pages(AllocateAddress, EfiLoaderData,
		    PAYLOAD_RESERVE_SIZE >> 12, &claim);
		if (EFI_ERROR(ast)) {
			uint64_t need_pages = (fsize + 4095ULL) >> 12;
			claim = PAYLOAD_BASE;
			ast = BS->allocate_pages(AllocateAddress, EfiLoaderData, need_pages, &claim);
			print("bixi-esp: reserve %x full failed, partial(%d pages)=%x\n",
			      PAYLOAD_BASE, need_pages, ast);
		}

		uint8_t *dst = (uint8_t *)PAYLOAD_BASE;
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
		}
		f->close(f);
		root->close(root);

		if (read_ok && done == fsize) {
			clean_dcache(PAYLOAD_BASE, PAYLOAD_BASE + fsize);
			struct payload_header *ph = (struct payload_header *)PAYLOAD_BASE;
			if (ph->magic == PAYLOAD_MAGIC) {
				print("bixi-esp: loaded %d bytes from vol[%d] (%s) to %x\n",
				      fsize, i, opened == path1 ? "EFI/bixi-ios" : "root", PAYLOAD_BASE);
				break;
			} else {
				print("bixi-esp: bad magic %x in file\n", (uint64_t)ph->magic);
				ph->magic = 0;
			}
		}
	}

	BS->free_pool(handles);
}

static void
bixi_esp_save_log(const char *data, uint64_t len)
{
	static const efi_guid sfs_guid = EFI_SIMPLE_FILE_SYSTEM_GUID;
	static const char16 log_path[] = u"\\EFI\\bixi-ios\\bixi_xnu_last.log";
	static const char16 fallback_path[] = u"\\bixi_xnu_last.log";

	if (BS == NULL || data == NULL || len == 0 || firmware_fault) return;
	if (kernel_resources_held) {
		print("bixi-esp: kernel_resources_held=1, skipping FAT write to avoid IRQ/UFS stall\n");
		return;
	}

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
		const char16 *target = log_path;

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
				print("bixi-esp: saved %d bytes kernel/loader log to win_esp\n", done);
			}
		}
		root->flush(root);
		root->close(root);
	}
	if (handles != NULL) BS->free_pool(handles);
}

#endif /* BIXI_ESP_EXT_INC */
