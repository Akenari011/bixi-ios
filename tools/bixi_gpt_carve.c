/*
 * bixi_gpt_carve.c — Safe online F2FS shrink + GPT multiboot carve tool
 * for Xiaomi MIX Flip 2 (bixi / SM8750, 4 KiB UFS LUN0).
 *
 * Default mode is strictly read-only (--dry-run).
 * Actual modification requires explicit --apply --confirm-backup and enforces:
 *   1. Full primary & backup GPT CRC32 and consistency verification
 *   2. Exact userdata / dm-default-key / F2FS superblock geometry check
 *   3. F2FS segment_info tail check (relocation requires --allow-relocate)
 *   4. Backup of original primary/backup GPT + F2FS superblock before any write
 *   5. Pre-flight O_RDWR + BLKROGET check on /dev/block/sda BEFORE touching F2FS
 *   6. Stage 1: F2FS_IOC_RESIZE_FS + live statvfs / segment_info / superblock check
 *   7. Stage 2: Atomic primary/backup GPT write + full read-back verification
 *      (with automatic rollback to original GPT on any read-back mismatch)
 *
 * Never touches UFS LUN4 or A/B slot attributes.
 *
 * License: MIT
 */

#define _GNU_SOURCE
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <linux/fs.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <sys/types.h>
#include <unistd.h>

#define BS 4096ULL
#define GPT_BUF_BLOCKS 8ULL
#define GPT_BUF_BYTES (GPT_BUF_BLOCKS * BS)
#define F2FS_PER_SEG 512ULL /* 2 MiB segment in 4 KiB blocks */
#define F2FS_SUPER_MAGIC 0xF2F52010U
#define F2FS_IOC_RESIZE_FS 0x4008f510UL /* _IOW(0xf5, 16, __u64) */

#define GIB_BLOCKS (1024ULL * 1024ULL * 1024ULL / BS) /* 262144 */
#define MIB_BLOCKS (1024ULL * 1024ULL / BS)           /* 256 */

#define WIN_ESP_MIB 512ULL
#define DARWIN_ROOT_GIB 16ULL
#define NVRAM_MIB 32ULL
#define NVRAM_BLOCKS (NVRAM_MIB * MIB_BLOCKS) /* 8192 */

/* Standard GPT Partition Type GUIDs */
static const char *GUID_EFI_SYSTEM = "C12A7328-F81F-11D2-BA4B-00A0C93BC93B";
static const char *GUID_MS_BASIC   = "EBD0A0A2-B9E5-4433-87C0-68B6B72699C7";
static const char *GUID_APFS       = "7C3457EF-0000-11AA-AA11-00306543ECAC";
/* HackiOS NVRAM partition type (uuid5 of "darwin-nvram.hackios") */
static const char *GUID_NVRAM      = "7BF9472D-0D95-5E78-921B-9DCD5F9C61FA";

/* ---------- CRC32 (IEEE 802.3) ---------- */

static uint32_t crc32_table[256];
static bool crc32_ready = false;

static void crc32_init(void) {
    if (crc32_ready) return;
    for (uint32_t i = 0; i < 256; i++) {
        uint32_t c = i;
        for (int k = 0; k < 8; k++)
            c = (c & 1) ? (0xEDB88320U ^ (c >> 1)) : (c >> 1);
        crc32_table[i] = c;
    }
    crc32_ready = true;
}

static uint32_t crc32_calc(const void *data, size_t len) {
    crc32_init();
    const uint8_t *p = (const uint8_t *)data;
    uint32_t c = 0xFFFFFFFFU;
    for (size_t i = 0; i < len; i++)
        c = crc32_table[(c ^ p[i]) & 0xFFU] ^ (c >> 8);
    return c ^ 0xFFFFFFFFU;
}

/* ---------- Little-endian helpers ---------- */

static inline uint16_t rd16(const uint8_t *p) {
    return (uint16_t)p[0] | ((uint16_t)p[1] << 8);
}
static inline uint32_t rd32(const uint8_t *p) {
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}
static inline uint64_t rd64(const uint8_t *p) {
    return (uint64_t)rd32(p) | ((uint64_t)rd32(p + 4) << 32);
}
static inline void wr32(uint8_t *p, uint32_t v) {
    p[0] = (uint8_t)(v & 0xFF);
    p[1] = (uint8_t)((v >> 8) & 0xFF);
    p[2] = (uint8_t)((v >> 16) & 0xFF);
    p[3] = (uint8_t)((v >> 24) & 0xFF);
}
static inline void wr64(uint8_t *p, uint64_t v) {
    wr32(p, (uint32_t)(v & 0xFFFFFFFFU));
    wr32(p + 4, (uint32_t)(v >> 32));
}

static bool hex_byte(const char *s, uint8_t *out) {
    int hi, lo;
    if (s[0] >= '0' && s[0] <= '9') hi = s[0] - '0';
    else if (s[0] >= 'a' && s[0] <= 'f') hi = s[0] - 'a' + 10;
    else if (s[0] >= 'A' && s[0] <= 'F') hi = s[0] - 'A' + 10;
    else return false;

    if (s[1] >= '0' && s[1] <= '9') lo = s[1] - '0';
    else if (s[1] >= 'a' && s[1] <= 'f') lo = s[1] - 'a' + 10;
    else if (s[1] >= 'A' && s[1] <= 'F') lo = s[1] - 'A' + 10;
    else return false;

    *out = (uint8_t)((hi << 4) | lo);
    return true;
}

/* Parse canonical UUID string into GPT mixed-endian 16-byte representation */
static bool parse_guid_le(const char *s, uint8_t out[16]) {
    if (strlen(s) != 36 || s[8] != '-' || s[13] != '-' || s[18] != '-' || s[23] != '-')
        return false;
    uint8_t b[16];
    const int pos[16] = {0, 2, 4, 6, 9, 11, 14, 16, 19, 21, 24, 26, 28, 30, 32, 34};
    for (int i = 0; i < 16; i++) {
        if (!hex_byte(s + pos[i], &b[i])) return false;
    }
    /* Data1 LE */
    out[0] = b[3]; out[1] = b[2]; out[2] = b[1]; out[3] = b[0];
    /* Data2 LE */
    out[4] = b[5]; out[5] = b[4];
    /* Data3 LE */
    out[6] = b[7]; out[7] = b[6];
    /* Data4 raw order */
    memcpy(out + 8, b + 8, 8);
    return true;
}

static bool random_uuid_v4_le(uint8_t out[16]) {
    int fd = open("/dev/urandom", O_RDONLY);
    if (fd < 0) return false;
    ssize_t n = read(fd, out, 16);
    close(fd);
    if (n != 16) return false;
    /* Set version 4 (in mixed-endian Data3 high byte = out[7]) and RFC4122 variant (out[8]) */
    out[7] = (uint8_t)((out[7] & 0x0F) | 0x40);
    out[8] = (uint8_t)((out[8] & 0x3F) | 0x80);
    return true;
}

static bool is_zero16(const uint8_t p[16]) {
    for (int i = 0; i < 16; i++) if (p[i] != 0) return false;
    return true;
}

/* ---------- GPT Structures & Verification ---------- */

struct gpt_hdr {
    uint32_t size;
    bool crc_ok;
    uint64_t my_lba;
    uint64_t alt_lba;
    uint64_t first_usable;
    uint64_t last_usable;
    uint64_t entries_lba;
    uint32_t count;
    uint32_t entry_size;
    uint32_t entries_crc;
};

struct gpt_part {
    uint8_t type_guid[16];
    uint8_t uniq_guid[16];
    uint64_t first_lba;
    uint64_t last_lba;
    uint64_t attrs;
    char name[40];
    bool used;
};

static bool parse_gpt_hdr(const uint8_t *blk, struct gpt_hdr *h) {
    if (memcmp(blk, "EFI PART", 8) != 0) return false;
    uint32_t sz = rd32(blk + 12);
    if (sz < 92 || sz > BS) return false;
    uint32_t want = rd32(blk + 16);
    uint8_t tmp[BS];
    memcpy(tmp, blk, sz);
    wr32(tmp + 16, 0);
    h->size = sz;
    h->crc_ok = (crc32_calc(tmp, sz) == want);
    h->my_lba = rd64(blk + 24);
    h->alt_lba = rd64(blk + 32);
    h->first_usable = rd64(blk + 40);
    h->last_usable = rd64(blk + 48);
    h->entries_lba = rd64(blk + 72);
    h->count = rd32(blk + 80);
    h->entry_size = rd32(blk + 84);
    h->entries_crc = rd32(blk + 88);
    return true;
}

static void seal_gpt_hdr(uint8_t *blk, const uint8_t *entries, size_t entries_len) {
    uint32_t sz = rd32(blk + 12);
    wr32(blk + 88, crc32_calc(entries, entries_len));
    wr32(blk + 16, 0);
    wr32(blk + 16, crc32_calc(blk, sz));
}

static void decode_utf16le_name(const uint8_t *p, char out[40]) {
    int j = 0;
    for (int i = 0; i < 36 && j < 39; i++) {
        uint16_t ch = rd16(p + i * 2);
        if (ch == 0) break;
        out[j++] = (ch < 128) ? (char)ch : '?';
    }
    out[j] = '\0';
}

static void encode_gpt_entry(uint8_t *dst, uint32_t es, const char *type_guid_str,
                             uint64_t first_lba, uint64_t last_lba, const char *name) {
    memset(dst, 0, es);
    if (!parse_guid_le(type_guid_str, dst)) {
        fprintf(stderr, "FATAL: bad GUID %s\n", type_guid_str);
        exit(2);
    }
    if (!random_uuid_v4_le(dst + 16)) {
        fprintf(stderr, "FATAL: /dev/urandom read failed\n");
        exit(2);
    }
    wr64(dst + 32, first_lba);
    wr64(dst + 40, last_lba);
    wr64(dst + 48, 0);
    size_t nlen = strlen(name);
    if (nlen > 35) nlen = 35;
    for (size_t i = 0; i < nlen; i++) {
        dst[56 + i * 2] = (uint8_t)name[i];
        dst[56 + i * 2 + 1] = 0;
    }
}

struct span {
    uint64_t first;
    uint64_t last;
};

static int cmp_span(const void *a, const void *b) {
    const struct span *sa = (const struct span *)a;
    const struct span *sb = (const struct span *)b;
    if (sa->first < sb->first) return -1;
    if (sa->first > sb->first) return 1;
    if (sa->last < sb->last) return -1;
    if (sa->last > sb->last) return 1;
    return 0;
}

static bool extract_entries(const uint8_t *buf, const struct gpt_hdr *h, uint64_t base_lba,
                            const uint8_t **raw_out, size_t *raw_len_out,
                            struct gpt_part *parts_out, uint32_t max_parts) {
    if (h->count == 0 || h->count > max_parts || h->entry_size < 128 || h->entry_size > 512)
        return false;
    if (h->entries_lba < base_lba) return false;
    uint64_t off = (h->entries_lba - base_lba) * BS;
    uint64_t len = (uint64_t)h->count * h->entry_size;
    if (off + len > GPT_BUF_BYTES) return false;
    const uint8_t *raw = buf + off;
    *raw_out = raw;
    *raw_len_out = (size_t)len;
    for (uint32_t i = 0; i < h->count; i++) {
        const uint8_t *e = raw + (size_t)i * h->entry_size;
        struct gpt_part *p = &parts_out[i];
        memcpy(p->type_guid, e, 16);
        memcpy(p->uniq_guid, e + 16, 16);
        p->first_lba = rd64(e + 32);
        p->last_lba = rd64(e + 40);
        p->attrs = rd64(e + 48);
        decode_utf16le_name(e + 56, p->name);
        p->used = !is_zero16(p->type_guid);
    }
    return true;
}

static bool verify_gpt_pair(const char *label, const uint8_t *head, const uint8_t *tail,
                            uint64_t disk_blocks, struct gpt_hdr *ph_out, struct gpt_hdr *bh_out,
                            struct gpt_part *parts_out, uint32_t max_parts) {
    struct gpt_hdr ph, bh;
    if (!parse_gpt_hdr(head + BS, &ph)) {
        fprintf(stderr, "[ERR] %s: invalid primary GPT signature\n", label);
        return false;
    }
    if (!parse_gpt_hdr(tail + 7 * BS, &bh)) {
        fprintf(stderr, "[ERR] %s: invalid backup GPT signature\n", label);
        return false;
    }
    const uint8_t *praw = NULL, *braw = NULL;
    size_t plen = 0, blen = 0;
    struct gpt_part bparts[256];
    if (!extract_entries(head, &ph, 0, &praw, &plen, parts_out, max_parts) ||
        !extract_entries(tail, &bh, disk_blocks - 8, &braw, &blen, bparts, 256)) {
        fprintf(stderr, "[ERR] %s: GPT entries out of saved 8-block window\n", label);
        return false;
    }

    bool pcrc = (crc32_calc(praw, plen) == ph.entries_crc);
    bool bcrc = (crc32_calc(braw, blen) == bh.entries_crc);
    bool same = (plen == blen && memcmp(praw, braw, plen) == 0);
    bool geom = (ph.my_lba == 1 && ph.alt_lba == disk_blocks - 1 &&
                 bh.my_lba == disk_blocks - 1 && bh.alt_lba == 1 &&
                 ph.first_usable == bh.first_usable && ph.last_usable == bh.last_usable &&
                 ph.count == bh.count && ph.entry_size == bh.entry_size);

    /* Non-overlap and bounds check */
    struct span spans[256];
    size_t nspans = 0;
    for (uint32_t i = 0; i < ph.count; i++) {
        if (parts_out[i].used) {
            spans[nspans].first = parts_out[i].first_lba;
            spans[nspans].last = parts_out[i].last_lba;
            nspans++;
        }
    }
    qsort(spans, nspans, sizeof(spans[0]), cmp_span);
    bool ranges_ok = true;
    uint64_t prev = ph.first_usable - 1;
    for (size_t i = 0; i < nspans; i++) {
        if (!(prev < spans[i].first && spans[i].first <= spans[i].last &&
              spans[i].last <= ph.last_usable)) {
            fprintf(stderr, "[ERR] %s: overlapping or out-of-range span %" PRIu64 "..%" PRIu64 "\n",
                    label, spans[i].first, spans[i].last);
            ranges_ok = false;
            break;
        }
        prev = spans[i].last;
    }

    bool ok = ph.crc_ok && bh.crc_ok && pcrc && bcrc && same && geom && ranges_ok;
    printf("[GPT] %s: pri_hdr=%s pri_tbl=%s bak_hdr=%s bak_tbl=%s match=%s ranges=%s -> %s\n",
           label,
           ph.crc_ok ? "OK" : "BAD", pcrc ? "OK" : "BAD",
           bh.crc_ok ? "OK" : "BAD", bcrc ? "OK" : "BAD",
           same ? "IDENTICAL" : "DIFF",
           ranges_ok ? "OK" : "BAD",
           ok ? "VALID" : "INVALID");
    if (ph_out) *ph_out = ph;
    if (bh_out) *bh_out = bh;
    return ok;
}

/* ---------- F2FS Superblock & segment_info ---------- */

struct f2fs_sb {
    uint32_t magic;
    uint16_t major_ver;
    uint16_t minor_ver;
    uint32_t log_blocksize;
    uint32_t log_blocks_per_seg;
    uint32_t segs_per_sec;
    uint32_t secs_per_zone;
    uint64_t block_count;
    uint32_t segment_count_main;
    uint32_t main_blkaddr;
};

static bool parse_f2fs_sb(const uint8_t blk[BS], struct f2fs_sb *sb) {
    const uint8_t *p = blk + 1024;
    sb->magic = rd32(p + 0);
    sb->major_ver = rd16(p + 4);
    sb->minor_ver = rd16(p + 6);
    sb->log_blocksize = rd32(p + 16);
    sb->log_blocks_per_seg = rd32(p + 20);
    sb->segs_per_sec = rd32(p + 24);
    sb->secs_per_zone = rd32(p + 28);
    sb->block_count = rd64(p + 36);
    sb->segment_count_main = rd32(p + 68);
    sb->main_blkaddr = rd32(p + 92);
    return (sb->magic == F2FS_SUPER_MAGIC && sb->log_blocksize == 12 &&
            sb->log_blocks_per_seg == 9 && sb->segs_per_sec == 1 && sb->secs_per_zone == 1);
}

struct seg_stats {
    uint64_t total_segs;
    uint64_t tail_used_segs;
    uint64_t tail_valid_blocks;
    uint64_t total_valid_blocks;
    int64_t last_used_seg;
};

static bool inspect_segment_info(const char *path, uint64_t expected_total,
                                 uint64_t new_segs, struct seg_stats *st) {
    FILE *f = fopen(path, "r");
    if (!f) return false;
    memset(st, 0, sizeof(*st));
    st->last_used_seg = -1;

    char line[4096];
    while (fgets(line, sizeof(line), f)) {
        char *p = line;
        while (*p == ' ' || *p == '\t') p++;
        if (!isdigit((unsigned char)*p)) continue;
        char *end = NULL;
        unsigned long long base = strtoull(p, &end, 10);
        if (end == p || (*end != ' ' && *end != '\t')) continue;
        p = end;
        uint64_t seg = (uint64_t)base;
        while (*p) {
            while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') p++;
            if (!*p) break;
            char *bar = strchr(p, '|');
            if (!bar) break;
            char *v_end = NULL;
            unsigned long long v = strtoull(bar + 1, &v_end, 10);
            if (v_end == bar + 1) break;
            st->total_segs++;
            if (v > 0) {
                st->total_valid_blocks += v;
                if ((int64_t)seg > st->last_used_seg) st->last_used_seg = (int64_t)seg;
                if (seg >= new_segs) {
                    st->tail_used_segs++;
                    st->tail_valid_blocks += v;
                }
            }
            seg++;
            p = v_end;
        }
    }
    fclose(f);
    if (expected_total > 0 && st->total_segs != expected_total) {
        fprintf(stderr, "[ERR] segment_info count %" PRIu64 " != superblock segs_main %" PRIu64 "\n",
                st->total_segs, expected_total);
        return false;
    }
    return true;
}

/* ---------- IO Helpers ---------- */

static bool read_all_file(const char *path, uint8_t *buf, size_t len) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) return false;
    size_t got = 0;
    while (got < len) {
        ssize_t r = read(fd, buf + got, len - got);
        if (r <= 0) { close(fd); return false; }
        got += (size_t)r;
    }
    close(fd);
    return true;
}

static bool write_all_file(const char *path, const uint8_t *buf, size_t len) {
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) return false;
    size_t done = 0;
    while (done < len) {
        ssize_t w = write(fd, buf + done, len - done);
        if (w <= 0) { close(fd); return false; }
        done += (size_t)w;
    }
    bool ok = (fsync(fd) == 0);
    close(fd);
    return ok;
}

static bool pread_exact(int fd, void *buf, size_t len, uint64_t off) {
    uint8_t *p = (uint8_t *)buf;
    size_t got = 0;
    while (got < len) {
        ssize_t r = pread(fd, p + got, len - got, (off_t)(off + got));
        if (r <= 0) return false;
        got += (size_t)r;
    }
    return true;
}

static bool pwrite_exact(int fd, const void *buf, size_t len, uint64_t off) {
    const uint8_t *p = (const uint8_t *)buf;
    size_t done = 0;
    while (done < len) {
        ssize_t w = pwrite(fd, p + done, len - done, (off_t)(off + done));
        if (w <= 0) return false;
        done += (size_t)w;
    }
    return fsync(fd) == 0;
}

static bool read_block0_fresh(const char *dev, uint8_t out[BS]) {
    void *aligned = NULL;
    if (posix_memalign(&aligned, BS, BS) == 0) {
        int fd = open(dev, O_RDONLY | O_DIRECT);
        if (fd >= 0) {
            ssize_t r = pread(fd, aligned, BS, 0);
            close(fd);
            if (r == (ssize_t)BS) {
                memcpy(out, aligned, BS);
                free(aligned);
                return true;
            }
        }
        free(aligned);
    }
    /* Fallback to buffered read if O_DIRECT not supported on device */
    return read_all_file(dev, out, BS);
}

static bool find_data_mount_dev(char *dev_out, size_t dev_sz, char *base_out, size_t base_sz) {
    FILE *f = fopen("/proc/mounts", "r");
    if (!f) return false;
    char dev[256], mnt[256], fstype[64];
    bool found = false;
    while (fscanf(f, "%255s %255s %63s %*[^\n]\n", dev, mnt, fstype) == 3) {
        if (strcmp(mnt, "/data") == 0 && strcmp(fstype, "f2fs") == 0) {
            snprintf(dev_out, dev_sz, "%s", dev);
            const char *slash = strrchr(dev, '/');
            snprintf(base_out, base_sz, "%s", slash ? slash + 1 : dev);
            found = true;
            break;
        }
    }
    fclose(f);
    return found;
}

static bool get_blkdev_size(const char *dev, uint64_t *bytes_out) {
    int fd = open(dev, O_RDONLY);
    if (fd < 0) return false;
    uint64_t sz = 0;
    bool ok = (ioctl(fd, BLKGETSIZE64, &sz) == 0);
    close(fd);
    if (ok) *bytes_out = sz;
    return ok;
}

/* ---------- Partition Layout Planner ---------- */

struct new_part_spec {
    const char *name;
    const char *type_guid;
    uint64_t first_lba;
    uint64_t last_lba;
    uint32_t slot;
};

static uint64_t align_up(uint64_t v, uint64_t a) {
    return ((v + a - 1) / a) * a;
}

static void usage(const char *prog) {
    printf(
        "Usage: %s [OPTIONS]\n"
        "  --preset <name>      Layout preset:\n"
        "                         quad-136   (default: Win 48G + iOS 44G + macOS 44G, Android ~96.45G)\n"
        "                         quad-128   (Win 44G + iOS 44G + macOS 40G, Android ~104.45G)\n"
        "                         quad-120   (Win 40G + iOS 40G + macOS 40G, Android ~112.45G)\n"
        "                         triple-96  (Win 48G + iOS 48G, 0 relocation, Android ~136.45G)\n"
        "  --win-gib <N>        Override total Windows allocation in GiB (0 to omit)\n"
        "  --ios-gib <N>        Override total iOS allocation in GiB (default 44)\n"
        "  --macos-gib <N>      Override macOS allocation in GiB (0 to omit)\n"
        "  --dry-run            Read-only verification & layout preview (default)\n"
        "  --offline-dir <dir>  Test against dumped gpt-head.bin / gpt-tail.bin offline\n"
        "  --backup-dir <dir>   Where to save original GPT backup (default /sdcard/Download/bixi_gpt_backup)\n"
        "  --allow-relocate     Permit F2FS_IOC_RESIZE_FS to migrate non-empty tail segments\n"
        "  --apply              Execute online F2FS shrink + GPT write (requires --confirm-backup)\n"
        "  --confirm-backup     Explicit acknowledgement that important user data is backed up\n",
        prog);
}

int main(int argc, char **argv) {
    uint64_t win_gib = 48;
    uint64_t ios_gib = 44;
    uint64_t macos_gib = 44;
    bool do_apply = false;
    bool confirm_backup = false;
    bool allow_relocate = false;
    const char *offline_dir = NULL;
    const char *backup_dir = "/sdcard/Download/bixi_gpt_backup";

    for (int i = 1; i < argc; i++) {
        if (strcmp(argv[i], "--help") == 0 || strcmp(argv[i], "-h") == 0) {
            usage(argv[0]);
            return 0;
        } else if (strcmp(argv[i], "--preset") == 0 && i + 1 < argc) {
            const char *p = argv[++i];
            if (strcmp(p, "quad-136") == 0)      { win_gib = 48; ios_gib = 44; macos_gib = 44; }
            else if (strcmp(p, "quad-128") == 0) { win_gib = 44; ios_gib = 44; macos_gib = 40; }
            else if (strcmp(p, "quad-120") == 0) { win_gib = 40; ios_gib = 40; macos_gib = 40; }
            else if (strcmp(p, "triple-96") == 0){ win_gib = 48; ios_gib = 48; macos_gib = 0;  }
            else { fprintf(stderr, "[ERR] Unknown preset: %s\n", p); return 2; }
        } else if (strcmp(argv[i], "--win-gib") == 0 && i + 1 < argc) {
            win_gib = strtoull(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--ios-gib") == 0 && i + 1 < argc) {
            ios_gib = strtoull(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--macos-gib") == 0 && i + 1 < argc) {
            macos_gib = strtoull(argv[++i], NULL, 10);
        } else if (strcmp(argv[i], "--dry-run") == 0) {
            do_apply = false;
        } else if (strcmp(argv[i], "--apply") == 0) {
            do_apply = true;
        } else if (strcmp(argv[i], "--confirm-backup") == 0) {
            confirm_backup = true;
        } else if (strcmp(argv[i], "--allow-relocate") == 0) {
            allow_relocate = true;
        } else if (strcmp(argv[i], "--offline-dir") == 0 && i + 1 < argc) {
            offline_dir = argv[++i];
        } else if (strcmp(argv[i], "--backup-dir") == 0 && i + 1 < argc) {
            backup_dir = argv[++i];
        } else {
            fprintf(stderr, "[ERR] Unknown option: %s\n", argv[i]);
            usage(argv[0]);
            return 2;
        }
    }

    if (offline_dir && do_apply) {
        fprintf(stderr, "[ERR] --offline-dir cannot be combined with --apply\n");
        return 2;
    }
    if (do_apply && !confirm_backup) {
        fprintf(stderr, "[ERR] --apply requires --confirm-backup (confirm you backed up personal data)\n");
        return 2;
    }
    if (ios_gib < DARWIN_ROOT_GIB + 4) {
        fprintf(stderr, "[ERR] --ios-gib must be >= %llu (16 GiB darwin + >=4 GiB darwin_var)\n",
                (unsigned long long)(DARWIN_ROOT_GIB + 4));
        return 2;
    }
    if (win_gib > 0 && win_gib < 8) {
        fprintf(stderr, "[ERR] --win-gib must be 0 or >= 8\n");
        return 2;
    }
    if (macos_gib > 0 && macos_gib < 16) {
        fprintf(stderr, "[ERR] --macos-gib must be 0 or >= 16\n");
        return 2;
    }

    uint64_t total_carve_gib = win_gib + ios_gib + macos_gib;
    printf("=============================================================\n");
    printf(" bixi-gpt-carve (%s)\n",
           offline_dir ? "OFFLINE SIMULATION" : (do_apply ? "LIVE APPLY" : "DRY-RUN READ-ONLY"));
    printf(" Target carve: %" PRIu64 " GiB (Win=%" PRIu64 "G, iOS=%" PRIu64 "G, macOS=%" PRIu64 "G)\n",
           total_carve_gib, win_gib, ios_gib, macos_gib);
    printf("=============================================================\n");

    uint8_t orig_head[GPT_BUF_BYTES];
    uint8_t orig_tail[GPT_BUF_BYTES];
    uint8_t sb_blk[BS];
    bool have_sb = false;
    uint64_t disk_blocks = 0;
    char dm_dev[256] = {0}, dm_base[256] = {0};
    char seg_info_path[512] = {0};
    int sda_fd = -1;

    if (offline_dir) {
        char p[512];
        snprintf(p, sizeof(p), "%s/gpt-head.bin", offline_dir);
        if (!read_all_file(p, orig_head, GPT_BUF_BYTES)) {
            fprintf(stderr, "[ERR] Failed to read %s\n", p);
            return 1;
        }
        snprintf(p, sizeof(p), "%s/gpt-tail.bin", offline_dir);
        if (!read_all_file(p, orig_tail, GPT_BUF_BYTES)) {
            fprintf(stderr, "[ERR] Failed to read %s\n", p);
            return 1;
        }
        struct gpt_hdr tmp_bh;
        if (!parse_gpt_hdr(orig_tail + 7 * BS, &tmp_bh)) {
            fprintf(stderr, "[ERR] Invalid backup GPT header in %s\n", p);
            return 1;
        }
        disk_blocks = tmp_bh.my_lba + 1;

        snprintf(p, sizeof(p), "%s/userdata-meta-before.bin", offline_dir);
        if (read_all_file(p, sb_blk, BS)) have_sb = true;
        snprintf(seg_info_path, sizeof(seg_info_path), "%s/segment_info-before.txt", offline_dir);
    } else {
        if (geteuid() != 0) {
            fprintf(stderr, "[ERR] Must run as root on device\n");
            return 1;
        }
        uint64_t disk_bytes = 0;
        if (!get_blkdev_size("/dev/block/sda", &disk_bytes) || disk_bytes % BS != 0) {
            fprintf(stderr, "[ERR] Cannot read /dev/block/sda size (errno=%d)\n", errno);
            return 1;
        }
        disk_blocks = disk_bytes / BS;

        /* Pre-flight write check BEFORE touching F2FS when --apply is set */
        int open_flags = do_apply ? (O_RDWR | O_SYNC) : O_RDONLY;
        sda_fd = open("/dev/block/sda", open_flags);
        if (sda_fd < 0) {
            fprintf(stderr, "[ERR] Cannot open /dev/block/sda (%s): errno=%d (%s)\n",
                    do_apply ? "O_RDWR" : "O_RDONLY", errno, strerror(errno));
            if (do_apply) {
                fprintf(stderr, "      Hint: run ksud sepolicy live \"allow ksu vendor_gpt_block_device blk_file { read write open ioctl getattr }\"\n");
            }
            return 1;
        }
        if (do_apply) {
            int ro = 1;
            if (ioctl(sda_fd, BLKROGET, &ro) != 0 || ro != 0) {
                fprintf(stderr, "[ERR] /dev/block/sda is read-only (BLKROGET=%d)\n", ro);
                close(sda_fd);
                return 1;
            }
            printf("[OK] Pre-flight O_RDWR + writable check passed on /dev/block/sda\n");
        }

        if (!pread_exact(sda_fd, orig_head, GPT_BUF_BYTES, 0) ||
            !pread_exact(sda_fd, orig_tail, GPT_BUF_BYTES, (disk_blocks - 8) * BS)) {
            fprintf(stderr, "[ERR] Failed reading GPT head/tail from /dev/block/sda\n");
            close(sda_fd);
            return 1;
        }

        if (!find_data_mount_dev(dm_dev, sizeof(dm_dev), dm_base, sizeof(dm_base))) {
            fprintf(stderr, "[ERR] Could not find f2fs /data mount in /proc/mounts\n");
            close(sda_fd);
            return 1;
        }
        printf("[OK] /data mounted on %s (sysfs=%s)\n", dm_dev, dm_base);
        if (!read_block0_fresh(dm_dev, sb_blk)) {
            fprintf(stderr, "[ERR] Failed reading F2FS superblock from %s\n", dm_dev);
            close(sda_fd);
            return 1;
        }
        have_sb = true;
        snprintf(seg_info_path, sizeof(seg_info_path), "/proc/fs/f2fs/%s/segment_info", dm_base);
    }

    printf("[INFO] Disk LUN0: %" PRIu64 " blocks of 4 KiB (%.3f GiB)\n",
           disk_blocks, (double)(disk_blocks * BS) / (1024.0 * 1024.0 * 1024.0));

    struct gpt_hdr ph, bh;
    struct gpt_part parts[256];
    if (!verify_gpt_pair("original GPT", orig_head, orig_tail, disk_blocks, &ph, &bh, parts, 256)) {
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }

    /* Locate userdata and verify it is the very last partition */
    int u_idx = -1;
    int max_used = -1;
    uint32_t used_count = 0;
    for (uint32_t i = 0; i < ph.count; i++) {
        if (parts[i].used) {
            used_count++;
            if ((int)i > max_used) max_used = (int)i;
            if (strcmp(parts[i].name, "userdata") == 0) {
                if (u_idx >= 0) {
                    fprintf(stderr, "[ERR] Duplicate userdata partition\n");
                    if (sda_fd >= 0) close(sda_fd);
                    return 1;
                }
                u_idx = (int)i;
            }
        }
    }
    if (u_idx < 0) {
        fprintf(stderr, "[ERR] Partition 'userdata' not found\n");
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }
    for (uint32_t i = 0; i < ph.count; i++) {
        if (parts[i].used && parts[i].last_lba > parts[u_idx].last_lba) {
            fprintf(stderr, "[ERR] Partition '%s' lies after userdata\n", parts[i].name);
            if (sda_fd >= 0) close(sda_fd);
            return 1;
        }
    }
    if (parts[u_idx].last_lba != ph.last_usable) {
        fprintf(stderr, "[ERR] userdata last_lba (%" PRIu64 ") != last_usable (%" PRIu64 ")\n",
                parts[u_idx].last_lba, ph.last_usable);
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }

    uint64_t ud_first = parts[u_idx].first_lba;
    uint64_t ud_blocks = parts[u_idx].last_lba - ud_first + 1;
    printf("[INFO] userdata (sda%d): LBA %" PRIu64 "..%" PRIu64 " (%" PRIu64 " blocks = %.3f GiB)\n",
           u_idx + 1, ud_first, parts[u_idx].last_lba, ud_blocks,
           (double)(ud_blocks * BS) / (1024.0 * 1024.0 * 1024.0));

    /* On live device, enforce dm-52 exact size == userdata partition size */
    if (!offline_dir) {
        uint64_t dm_bytes = 0;
        if (!get_blkdev_size(dm_dev, &dm_bytes)) {
            fprintf(stderr, "[ERR] Cannot read size of %s\n", dm_dev);
            close(sda_fd);
            return 1;
        }
        if (dm_bytes != ud_blocks * BS) {
            fprintf(stderr, "[ERR] Size mismatch: %s is %" PRIu64 " B, userdata GPT is %" PRIu64 " B.\n"
                            "      Refusing to proceed (possible crypto footer or reserved tail).\n",
                    dm_dev, dm_bytes, (uint64_t)(ud_blocks * BS));
            close(sda_fd);
            return 1;
        }
        printf("[OK] Exact 0-byte delta verified: %s == sda%d (%" PRIu64 " bytes)\n",
               dm_dev, u_idx + 1, dm_bytes);
    }

    /* Validate F2FS superblock & segment_info */
    if (!have_sb) {
        fprintf(stderr, "[ERR] F2FS superblock is required for exact resize calculation\n");
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }
    struct f2fs_sb sb;
    if (!parse_f2fs_sb(sb_blk, &sb)) {
        fprintf(stderr, "[ERR] Invalid or non-4K F2FS superblock\n");
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }
    uint64_t main_end = (uint64_t)sb.main_blkaddr + (uint64_t)sb.segment_count_main * F2FS_PER_SEG;
    if (!(sb.main_blkaddr > 0 && main_end <= sb.block_count && sb.block_count <= ud_blocks)) {
        fprintf(stderr, "[ERR] F2FS geometry out of userdata bounds\n");
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }

    uint64_t cut_blocks = total_carve_gib * GIB_BLOCKS;
    uint64_t cut_segs = cut_blocks / F2FS_PER_SEG;
    if (cut_segs >= sb.segment_count_main || cut_blocks >= sb.block_count) {
        fprintf(stderr, "[ERR] Requested carve %" PRIu64 " GiB exceeds userdata size\n", total_carve_gib);
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }
    uint64_t new_segs = (uint64_t)sb.segment_count_main - cut_segs;
    uint64_t new_f2fs_blocks = (uint64_t)sb.main_blkaddr + new_segs * F2FS_PER_SEG;
    uint64_t new_ud_blocks = sb.block_count - cut_blocks; /* preserves original tail slack (>= new_f2fs_blocks) */
    if (new_ud_blocks < new_f2fs_blocks) {
        fprintf(stderr, "[ERR] Internal math error: new_ud_blocks < new_f2fs_blocks\n");
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }

    printf("[F2FS] superblock v%u.%u: block_count=%" PRIu64 ", main_blkaddr=%u, segs_main=%u\n",
           sb.major_ver, sb.minor_ver, sb.block_count, sb.main_blkaddr, sb.segment_count_main);
    printf("[F2FS] resize target: new_blocks=%" PRIu64 " (new_segs=%" PRIu64 ", slack=%" PRIu64 " blocks)\n",
           new_f2fs_blocks, new_segs, new_ud_blocks - new_f2fs_blocks);

    struct seg_stats st;
    if (!inspect_segment_info(seg_info_path, sb.segment_count_main, new_segs, &st)) {
        fprintf(stderr, "[ERR] Failed to inspect segment_info at %s\n", seg_info_path);
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }
    double used_gib = (double)(st.total_valid_blocks * BS) / (1024.0 * 1024.0 * 1024.0);
    double new_cap_gib = (double)(new_segs * F2FS_PER_SEG * BS) / (1024.0 * 1024.0 * 1024.0);
    double tail_mib = (double)(st.tail_valid_blocks * BS) / (1024.0 * 1024.0);
    printf("[F2FS] segment_info: total_used=%.2f GiB, new_cap=%.2f GiB, last_used_seg=%" PRId64 "\n",
           used_gib, new_cap_gib, st.last_used_seg);
    printf("[F2FS] tail past new_segs (%" PRIu64 "..%u): %" PRIu64 " non-empty segments (%.2f MiB to relocate)\n",
           new_segs, sb.segment_count_main - 1, st.tail_used_segs, tail_mib);

    /* Ensure generous headroom (used + 8 GiB < new capacity) */
    if (used_gib + 8.0 >= new_cap_gib) {
        fprintf(stderr, "[ERR] Insufficient headroom in target /data (used %.2f GiB vs new %.2f GiB)\n",
                used_gib, new_cap_gib);
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }
    if (st.tail_used_segs > 0 && !allow_relocate) {
        fprintf(stderr, "[WARN] Tail has %.2f MiB in %" PRIu64 " segments; re-run with --allow-relocate to permit kernel online migration.\n",
                tail_mib, st.tail_used_segs);
        if (do_apply) {
            if (sda_fd >= 0) close(sda_fd);
            return 1;
        }
    }

    /* Plan new partitions */
    struct new_part_spec plan[8];
    int nplan = 0;
    const char *want_names[8];
    int nnames = 0;
    if (win_gib > 0) want_names[nnames++] = "win_esp";
    want_names[nnames++] = "darwin";
    want_names[nnames++] = "darwin_var";
    if (win_gib > 0) want_names[nnames++] = "win_os";
    if (macos_gib > 0) want_names[nnames++] = "macos";
    want_names[nnames++] = "darwin_nvram";

    for (int k = 0; k < nnames; k++) {
        for (uint32_t i = 0; i < ph.count; i++) {
            if (parts[i].used && strcmp(parts[i].name, want_names[k]) == 0) {
                fprintf(stderr, "[ERR] Partition '%s' already exists in GPT\n", want_names[k]);
                if (sda_fd >= 0) close(sda_fd);
                return 1;
            }
        }
    }

    uint32_t free_slots[8];
    int nfree = 0;
    for (uint32_t i = (uint32_t)(max_used + 1); i < ph.count && nfree < nnames; i++) {
        if (!parts[i].used) free_slots[nfree++] = i;
    }
    if (nfree < nnames) {
        fprintf(stderr, "[ERR] Need %d free GPT slots after sda%d, only %d available\n",
                nnames, max_used + 1, nfree);
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }

    uint64_t new_ud_last = ud_first + new_ud_blocks - 1;
    uint64_t cursor = align_up(new_ud_last + 1, F2FS_PER_SEG);
    uint64_t nvram_last = ph.last_usable;
    uint64_t nvram_first = nvram_last - NVRAM_BLOCKS + 1;

    /* 1. win_esp (optional, 512 MiB) */
    if (win_gib > 0) {
        uint64_t len = WIN_ESP_MIB * MIB_BLOCKS;
        plan[nplan++] = (struct new_part_spec){"win_esp", GUID_EFI_SYSTEM, cursor, cursor + len - 1, 0};
        cursor += len;
    }
    /* 2. darwin (fixed 16 GiB) */
    {
        uint64_t len = DARWIN_ROOT_GIB * GIB_BLOCKS;
        plan[nplan++] = (struct new_part_spec){"darwin", GUID_APFS, cursor, cursor + len - 1, 0};
        cursor += len;
    }
    /* 3. darwin_var */
    if (win_gib == 0 && macos_gib == 0) {
        plan[nplan++] = (struct new_part_spec){"darwin_var", GUID_APFS, cursor, nvram_first - 1, 0};
        cursor = nvram_first;
    } else {
        uint64_t len = (ios_gib - DARWIN_ROOT_GIB) * GIB_BLOCKS - NVRAM_BLOCKS;
        plan[nplan++] = (struct new_part_spec){"darwin_var", GUID_APFS, cursor, cursor + len - 1, 0};
        cursor += len;
    }
    /* 4. win_os (optional) */
    if (win_gib > 0) {
        if (macos_gib == 0) {
            plan[nplan++] = (struct new_part_spec){"win_os", GUID_MS_BASIC, cursor, nvram_first - 1, 0};
            cursor = nvram_first;
        } else {
            uint64_t len = win_gib * GIB_BLOCKS - WIN_ESP_MIB * MIB_BLOCKS;
            plan[nplan++] = (struct new_part_spec){"win_os", GUID_MS_BASIC, cursor, cursor + len - 1, 0};
            cursor += len;
        }
    }
    /* 5. macos (optional, adjacent to win_os) */
    if (macos_gib > 0) {
        if (cursor >= nvram_first) {
            fprintf(stderr, "[ERR] Layout overflow before macos partition\n");
            if (sda_fd >= 0) close(sda_fd);
            return 1;
        }
        plan[nplan++] = (struct new_part_spec){"macos", GUID_APFS, cursor, nvram_first - 1, 0};
        cursor = nvram_first;
    }
    /* 6. darwin_nvram (fixed 32 MiB at last_usable) */
    plan[nplan++] = (struct new_part_spec){"darwin_nvram", GUID_NVRAM, nvram_first, nvram_last, 0};

    for (int k = 0; k < nplan; k++) plan[k].slot = free_slots[k];

    printf("\n--- Planned LUN0 Partition Layout ---\n");
    printf("  sda%-2d %-14s LBA %9" PRIu64 "..%9" PRIu64 " (%7.3f GiB) [Android retained]\n",
           u_idx + 1, "userdata", ud_first, new_ud_last,
           (double)(new_ud_blocks * BS) / (1024.0 * 1024.0 * 1024.0));
    for (int k = 0; k < nplan; k++) {
        uint64_t blks = plan[k].last_lba - plan[k].first_lba + 1;
        printf("  sda%-2u %-14s LBA %9" PRIu64 "..%9" PRIu64 " (%7.3f GiB / %8.2f MiB)\n",
               plan[k].slot + 1, plan[k].name, plan[k].first_lba, plan[k].last_lba,
               (double)(blks * BS) / (1024.0 * 1024.0 * 1024.0),
               (double)(blks * BS) / (1024.0 * 1024.0));
    }
    printf("-------------------------------------\n");

    /* Construct new primary & backup GPT images in memory */
    uint8_t new_head[GPT_BUF_BYTES];
    uint8_t new_tail[GPT_BUF_BYTES];
    memcpy(new_head, orig_head, GPT_BUF_BYTES);
    memcpy(new_tail, orig_tail, GPT_BUF_BYTES);

    size_t table_len = (size_t)ph.count * ph.entry_size;
    size_t p_off = (size_t)(ph.entries_lba * BS);
    size_t b_off = (size_t)((bh.entries_lba - (disk_blocks - 8)) * BS);
    uint8_t *ptbl = new_head + p_off;
    uint8_t *btbl = new_tail + b_off;

    /* Shrink userdata ending_lba in primary table */
    wr64(ptbl + (size_t)u_idx * ph.entry_size + 40, new_ud_last);
    /* Populate new entries in primary table */
    for (int k = 0; k < nplan; k++) {
        encode_gpt_entry(ptbl + (size_t)plan[k].slot * ph.entry_size,
                         ph.entry_size, plan[k].type_guid,
                         plan[k].first_lba, plan[k].last_lba, plan[k].name);
    }
    /* Mirror exact table (including identical Unique GUIDs) to backup table */
    memcpy(btbl, ptbl, table_len);

    seal_gpt_hdr(new_head + BS, ptbl, table_len);
    seal_gpt_hdr(new_tail + 7 * BS, btbl, table_len);

    /* Independent verification of generated GPT pair */
    struct gpt_hdr nph, nbh;
    struct gpt_part nparts[256];
    if (!verify_gpt_pair("generated new GPT", new_head, new_tail, disk_blocks, &nph, &nbh, nparts, 256)) {
        fprintf(stderr, "[FATAL] Generated GPT failed self-verification! Aborting without any write.\n");
        if (sda_fd >= 0) close(sda_fd);
        return 1;
    }

    /* Diff audit: verify ONLY userdata + planned slots changed */
    for (uint32_t i = 0; i < ph.count; i++) {
        bool expected_change = ((int)i == u_idx);
        for (int k = 0; k < nplan; k++) {
            if (plan[k].slot == i) expected_change = true;
        }
        bool changed = (memcmp(orig_head + p_off + (size_t)i * ph.entry_size,
                               new_head + p_off + (size_t)i * ph.entry_size,
                               ph.entry_size) != 0);
        if (changed != expected_change) {
            fprintf(stderr, "[FATAL] Unexpected GPT diff at slot %u (changed=%d, expected=%d)\n",
                    i, changed, expected_change);
            if (sda_fd >= 0) close(sda_fd);
            return 1;
        }
    }
    printf("[OK] Diff audit passed: untouched sda1..sda%d byte-identical; only sda%d + %d new slots modified\n",
           u_idx, u_idx + 1, nplan);

    /* Save offline or backup artifacts */
    const char *save_dir = offline_dir ? offline_dir : backup_dir;
    if (save_dir && save_dir[0]) {
        mkdir(save_dir, 0755);
        char p[512];
        if (!offline_dir) {
            snprintf(p, sizeof(p), "%s/gpt-head.orig.bin", save_dir);
            if (!write_all_file(p, orig_head, GPT_BUF_BYTES)) {
                fprintf(stderr, "[ERR] Failed writing backup %s\n", p);
                if (sda_fd >= 0) close(sda_fd);
                return 1;
            }
            snprintf(p, sizeof(p), "%s/gpt-tail.orig.bin", save_dir);
            if (!write_all_file(p, orig_tail, GPT_BUF_BYTES)) {
                fprintf(stderr, "[ERR] Failed writing backup %s\n", p);
                if (sda_fd >= 0) close(sda_fd);
                return 1;
            }
            snprintf(p, sizeof(p), "%s/userdata-meta.orig.bin", save_dir);
            write_all_file(p, sb_blk, BS);
            printf("[OK] Original GPT backup saved & fsynced to %s/\n", save_dir);
        }
        snprintf(p, sizeof(p), "%s/gpt-head.new.bin", save_dir);
        write_all_file(p, new_head, GPT_BUF_BYTES);
        snprintf(p, sizeof(p), "%s/gpt-tail.new.bin", save_dir);
        write_all_file(p, new_tail, GPT_BUF_BYTES);
        printf("[OK] New GPT images written to %s/gpt-{head,tail}.new.bin\n", save_dir);
    }

    if (!do_apply) {
        printf("\n[DRY-RUN COMPLETE] Zero bytes written to /dev/block/sda or /data.\n");
        if (sda_fd >= 0) close(sda_fd);
        return 0;
    }

    /* ================= LIVE APPLY: STAGE 1 (F2FS SHRINK) ================= */
    printf("\n[STAGE 1/2] Syncing /data and running F2FS_IOC_RESIZE_FS to %" PRIu64 " blocks...\n",
           new_f2fs_blocks);
    printf("            (Migrating ~%.2f MiB if needed; do NOT power off!)\n", tail_mib);
    fflush(stdout);
    sync();

    int data_fd = open("/data", O_RDONLY | O_DIRECTORY);
    if (data_fd < 0) {
        fprintf(stderr, "[ERR] Cannot open /data: errno=%d (%s). GPT untouched.\n",
                errno, strerror(errno));
        close(sda_fd);
        return 1;
    }
    uint64_t req_blocks = new_f2fs_blocks;
    int rc = -1, last_err = 0;
    for (int attempt = 1; attempt <= 3; attempt++) {
        req_blocks = new_f2fs_blocks;
        rc = ioctl(data_fd, F2FS_IOC_RESIZE_FS, &req_blocks);
        if (rc == 0) break;
        last_err = errno;
        if (last_err == EAGAIN && attempt < 3) {
            printf("[INFO] F2FS_IOC_RESIZE_FS returned EAGAIN (GC lock busy), retrying (%d/3) in 2s...\n",
                   attempt + 1);
            fflush(stdout);
            sleep(2);
            continue;
        }
        break;
    }
    if (rc != 0) {
        fprintf(stderr, "[ERR] F2FS_IOC_RESIZE_FS failed: errno=%d (%s).\n"
                        "      SAFE ABORT: GPT was NOT modified; Android /data is untouched.\n",
                last_err, strerror(last_err));
        close(data_fd);
        close(sda_fd);
        return 1;
    }
    close(data_fd);
    sync();
    printf("[OK] F2FS_IOC_RESIZE_FS returned 0! Verifying live /data geometry...\n");

    /* Live verification 1: statvfs */
    struct statvfs vfs;
    if (statvfs("/data", &vfs) != 0) {
        fprintf(stderr, "[ERR] statvfs(/data) failed after resize! Aborting before GPT write.\n");
        close(sda_fd);
        return 1;
    }
    printf("[VERIFY 1/3] statvfs(/data): f_blocks=%lu (f_frsize=%lu -> %.2f GiB)\n",
           (unsigned long)vfs.f_blocks, (unsigned long)vfs.f_frsize,
           ((double)vfs.f_blocks * (double)vfs.f_frsize) / (1024.0 * 1024.0 * 1024.0));
    if ((uint64_t)vfs.f_blocks > new_ud_blocks) {
        fprintf(stderr, "[ERR] statvfs f_blocks (%lu) > new_ud_blocks (%" PRIu64 "). Aborting before GPT write!\n",
                (unsigned long)vfs.f_blocks, new_ud_blocks);
        close(sda_fd);
        return 1;
    }

    /* Live verification 2: segment_info */
    struct seg_stats st_after;
    if (!inspect_segment_info(seg_info_path, new_segs, new_segs, &st_after)) {
        fprintf(stderr, "[ERR] segment_info after resize does not match new_segs=%" PRIu64 ". Aborting before GPT write!\n",
                new_segs);
        close(sda_fd);
        return 1;
    }
    printf("[VERIFY 2/3] segment_info: total_segs=%" PRIu64 " (matches new_segs=%" PRIu64 ")\n",
           st_after.total_segs, new_segs);

    /* Live verification 3: direct read of F2FS superblock
     * Linux 6.6 update_sb_metadata() subtracts (cut_segs * 512) from raw_sb->block_count,
     * so on-disk sb_after.block_count equals new_ud_blocks (exact GPT partition length). */
    uint8_t sb_after_blk[BS];
    struct f2fs_sb sb_after;
    if (read_block0_fresh(dm_dev, sb_after_blk) && parse_f2fs_sb(sb_after_blk, &sb_after)) {
        printf("[VERIFY 3/3] fresh superblock: block_count=%" PRIu64 " (expect %" PRIu64 "), segs_main=%u (expect %" PRIu64 ")\n",
               sb_after.block_count, new_ud_blocks, sb_after.segment_count_main, new_segs);
        if (sb_after.block_count != new_ud_blocks || sb_after.segment_count_main != new_segs) {
            fprintf(stderr, "[ERR] On-disk F2FS superblock does not match shrunk target! Aborting before GPT write!\n");
            close(sda_fd);
            return 1;
        }
    } else {
        fprintf(stderr, "[ERR] Failed reading fresh F2FS superblock after resize! Aborting before GPT write!\n");
        close(sda_fd);
        return 1;
    }

    /* ================= LIVE APPLY: STAGE 2 (GPT WRITE) ================= */
    printf("\n[STAGE 2/2] Writing primary & backup GPT to /dev/block/sda...\n");
    fflush(stdout);
    size_t table_write_len = align_up(table_len, BS);
    uint64_t pri_tbl_off = ph.entries_lba * BS;
    uint64_t bak_tbl_off = bh.entries_lba * BS;
    uint64_t bak_hdr_off = (disk_blocks - 1) * BS;

    bool write_ok =
        pwrite_exact(sda_fd, new_head + p_off, table_write_len, pri_tbl_off) &&
        pwrite_exact(sda_fd, new_head + BS, BS, BS) &&
        pwrite_exact(sda_fd, new_tail + b_off, table_write_len, bak_tbl_off) &&
        pwrite_exact(sda_fd, new_tail + 7 * BS, BS, bak_hdr_off);

    uint8_t rb_head[GPT_BUF_BYTES];
    uint8_t rb_tail[GPT_BUF_BYTES];
    bool rb_ok = write_ok &&
        pread_exact(sda_fd, rb_head, GPT_BUF_BYTES, 0) &&
        pread_exact(sda_fd, rb_tail, GPT_BUF_BYTES, (disk_blocks - 8) * BS) &&
        memcmp(rb_head, new_head, GPT_BUF_BYTES) == 0 &&
        memcmp(rb_tail, new_tail, GPT_BUF_BYTES) == 0;

    if (!rb_ok) {
        fprintf(stderr, "[CRITICAL] GPT write/read-back mismatch! Attempting automatic rollback to original GPT...\n");
        bool roll =
            pwrite_exact(sda_fd, orig_head + p_off, table_write_len, pri_tbl_off) &&
            pwrite_exact(sda_fd, orig_head + BS, BS, BS) &&
            pwrite_exact(sda_fd, orig_tail + b_off, table_write_len, bak_tbl_off) &&
            pwrite_exact(sda_fd, orig_tail + 7 * BS, BS, bak_hdr_off);
        fprintf(stderr, "[ROLLBACK] %s\n", roll ? "SUCCEEDED (original GPT restored)" : "FAILED (use saved orig backup immediately!)");
        close(sda_fd);
        return 1;
    }

    verify_gpt_pair("on-disk read-back GPT", rb_head, rb_tail, disk_blocks, NULL, NULL, nparts, 256);
    fsync(sda_fd);
    close(sda_fd);
    sync();

    printf("\n=============================================================\n");
    printf(" SUCCESS! F2FS shrunk & GPT updated and byte-verified.\n");
    printf(" Reboot Android normally now to load the new sda35..sda%u\n", plan[nplan - 1].slot + 1);
    printf(" partition nodes. Do NOT touch UFS LUN4 or slot flags.\n");
    printf("=============================================================\n");
    return 0;
}
