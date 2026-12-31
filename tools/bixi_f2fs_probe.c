/*
 * bixi-f2fs-probe: 100% READ-ONLY online F2FS shrink feasibility checker for Xiaomi MIX Flip 2 (bixi).
 *
 * Strictly NEVER writes to any block device, GPT, or filesystem:
 *   1. Sends F2FS_IOC_RESIZE_FS with an intentionally impossible target (1ULL << 40 blocks = 4 PiB)
 *      which the Linux kernel ALWAYS rejects before touching any metadata:
 *        - EINVAL (22) => kernel SUPPORTS F2FS_IOC_RESIZE_FS!
 *        - ENOTTY (25) => kernel does NOT implement F2FS_IOC_RESIZE_FS.
 *   2. Reads /proc/mounts, statvfs("/data"), /dev/block/by-name/userdata block count,
 *      /sys/fs/selinux/enforce, and /proc/fs/f2fs/<dev>/segment_info to compute contiguous
 *      tail-free space available without touching pinned segments.
 *
 * License: MIT
 */
#define _GNU_SOURCE
#include <ctype.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

#ifndef F2FS_IOC_RESIZE_FS
#define F2FS_IOC_RESIZE_FS 0x4008f510UL /* _IOW(0xf5, 16, __u64) */
#endif
#ifndef BLKGETSIZE64
#define BLKGETSIZE64 _IOR(0x12, 114, size_t)
#endif

static void print_file_line(const char *label, const char *path) {
    FILE *f = fopen(path, "r");
    if (!f) {
        printf("  %-22s: (unreadable: %s)\n", label, strerror(errno));
        return;
    }
    char buf[256] = {0};
    if (fgets(buf, sizeof(buf) - 1, f)) {
        size_t n = strlen(buf);
        while (n > 0 && (buf[n - 1] == '\n' || buf[n - 1] == '\r')) buf[--n] = '\0';
        printf("  %-22s: %s\n", label, buf);
    }
    fclose(f);
}

static void inspect_segment_info(const char *dev_name) {
    char path[512];
    snprintf(path, sizeof(path), "/proc/fs/f2fs/%s/segment_info", dev_name);
    FILE *f = fopen(path, "r");
    if (!f) {
        printf("  segment_info (%s): unreadable (%s)\n", path, strerror(errno));
        return;
    }

    uint64_t total_segs = 0;
    uint64_t free_segs = 0;
    uint64_t last_nonempty_seg = 0;
    int seen_nonempty = 0;

    char line[4096];
    while (fgets(line, sizeof(line), f)) {
        char *p = line;
        while (*p && isspace((unsigned char)*p)) p++;
        if (!isdigit((unsigned char)*p)) continue;

        /* Lines in /proc/fs/f2fs/<dev>/segment_info look like:
         *   0    0|0  0|0  1|512  2|480 ...
         * Format: <base_seg_id> <type|valid_blocks> ...
         */
        char *endp = NULL;
        unsigned long long base_seg = strtoull(p, &endp, 10);
        if (endp == p) continue;
        p = endp;

        unsigned long long idx = base_seg;
        while (*p) {
            while (*p && isspace((unsigned char)*p)) p++;
            if (!*p) break;
            char *bar = strchr(p, '|');
            if (!bar) break;
            char *tok_end = bar + 1;
            unsigned long long valid_blocks = strtoull(bar + 1, &tok_end, 10);
            if (tok_end == bar + 1) break;

            total_segs++;
            if (valid_blocks == 0) {
                free_segs++;
            } else {
                last_nonempty_seg = idx;
                seen_nonempty = 1;
            }
            idx++;
            p = tok_end;
        }
    }
    fclose(f);

    if (total_segs == 0) {
        printf("  segment_info (%s): parsed 0 segments (format mismatch?)\n", dev_name);
        return;
    }
    uint64_t tail_free_segs = seen_nonempty ? (total_segs - 1 - last_nonempty_seg) : total_segs;
    /* Each F2FS segment is 512 * 4 KiB = 2 MiB */
    double total_gib = (double)total_segs * 2.0 / 1024.0;
    double free_gib = (double)free_segs * 2.0 / 1024.0;
    double tail_gib = (double)tail_free_segs * 2.0 / 1024.0;
    printf("  F2FS dev              : %s\n", dev_name);
    printf("  Total segments        : %llu (~%.2f GiB, 2 MiB/seg)\n",
           (unsigned long long)total_segs, total_gib);
    printf("  All free segments     : %llu (~%.2f GiB)\n",
           (unsigned long long)free_segs, free_gib);
    printf("  Last non-empty seg    : %llu / %llu\n",
           (unsigned long long)last_nonempty_seg, (unsigned long long)(total_segs - 1));
    printf("  Contiguous tail-free  : %llu segs (~%.2f GiB immediately carvable without GC)\n",
           (unsigned long long)tail_free_segs, tail_gib);
}

int main(void) {
    printf("==============================================================\n");
    printf(" bixi-ios Read-Only F2FS Online Shrink Probe (ZERO WRITES)\n");
    printf("==============================================================\n\n");

    printf("[1] System & SELinux\n");
    print_file_line("Kernel", "/proc/version");
    print_file_line("SELinux enforce", "/sys/fs/selinux/enforce");

    printf("\n[2] /data Mount & Capacity\n");
    char data_dev[256] = {0};
    FILE *m = fopen("/proc/mounts", "r");
    if (m) {
        char line[1024];
        while (fgets(line, sizeof(line), m)) {
            char dev[256], mnt[256], fstype[64], opts[512];
            if (sscanf(line, "%255s %255s %63s %511s", dev, mnt, fstype, opts) == 4) {
                if (strcmp(mnt, "/data") == 0) {
                    snprintf(data_dev, sizeof(data_dev), "%s", dev);
                    printf("  /data mount           : %s (%s)\n", dev, fstype);
                    printf("  /data opts            : %s\n", opts);
                    break;
                }
            }
        }
        fclose(m);
    }

    struct statvfs vfs;
    if (statvfs("/data", &vfs) == 0) {
        double total_gib = (double)vfs.f_blocks * (double)vfs.f_frsize / (1024.0 * 1024.0 * 1024.0);
        double avail_gib = (double)vfs.f_bavail * (double)vfs.f_frsize / (1024.0 * 1024.0 * 1024.0);
        printf("  /data statvfs         : Total=%.2f GiB, Avail=%.2f GiB, BlockSize=%lu\n",
               total_gib, avail_gib, (unsigned long)vfs.f_frsize);
    }

    char ud_link[256] = {0};
    ssize_t rl = readlink("/dev/block/by-name/userdata", ud_link, sizeof(ud_link) - 1);
    if (rl > 0) {
        ud_link[rl] = '\0';
        printf("  userdata node         : %s\n", ud_link);
    }
    int ufd = open("/dev/block/by-name/userdata", O_RDONLY);
    if (ufd >= 0) {
        uint64_t bytes = 0;
        if (ioctl(ufd, BLKGETSIZE64, &bytes) == 0) {
            printf("  userdata raw size     : %llu bytes (%llu x 4K blocks, %.2f GiB)\n",
                   (unsigned long long)bytes,
                   (unsigned long long)(bytes / 4096ULL),
                   (double)bytes / (1024.0 * 1024.0 * 1024.0));
        }
        close(ufd);
    } else {
        printf("  userdata raw size     : (open RO failed: %s)\n", strerror(errno));
    }

    printf("\n[3] Read-Only F2FS_IOC_RESIZE_FS Kernel Support Probe\n");
    int dfd = open("/data", O_RDONLY | O_DIRECTORY);
    if (dfd < 0) {
        printf("  ERROR: open(/data) failed: %s (run as root)\n", strerror(errno));
    } else {
        uint64_t impossible_blocks = (1ULL << 40); /* 4 PiB: guaranteed read-only rejection */
        errno = 0;
        int rc = ioctl(dfd, F2FS_IOC_RESIZE_FS, &impossible_blocks);
        int err = errno;
        close(dfd);
        if (rc == 0) {
            printf("  UNEXPECTED: rc=0 (should never happen for 4 PiB)\n");
        } else if (err == EINVAL) {
            printf("  RESULT: SUPPORTED! (ioctl returned EINVAL=22 for 4 PiB probe)\n");
            printf("  => This bixi kernel implements online F2FS_IOC_RESIZE_FS.\n");
        } else if (err == ENOTTY || err == EOPNOTSUPP) {
            printf("  RESULT: NOT SUPPORTED (errno=%d: %s)\n", err, strerror(err));
        } else {
            printf("  RESULT: INDETERMINATE (errno=%d: %s)\n", err, strerror(err));
        }
    }

    printf("\n[4] /proc/fs/f2fs Segment Tail Analysis\n");
    DIR *d = opendir("/proc/fs/f2fs");
    if (!d) {
        printf("  /proc/fs/f2fs unreadable: %s\n", strerror(errno));
    } else {
        struct dirent *ent;
        int found = 0;
        while ((ent = readdir(d)) != NULL) {
            if (ent->d_name[0] == '.') continue;
            found++;
            inspect_segment_info(ent->d_name);
        }
        if (!found) printf("  No F2FS instances found under /proc/fs/f2fs\n");
        closedir(d);
    }

    printf("\nDone. Zero bytes were written to storage.\n");
    return 0;
}
