# Xiaomi MIX Flip 2 (`bixi`) 原生 iOS 开荒实录

## 2026-12-31 — Day 0：独立建仓 `Akenari011/bixi-ios` 与 Stage 0 骨架落地

1. **项目立项与基线评估**：
   - 建立独立公开仓 `Akenari011/bixi-ios`。
   - 审计 [`iola1999/hackios-redmi-k90-annibale`](https://github.com/iola1999/hackios-redmi-k90-annibale) (`v0.3.15`, 锁定内核基线 `1ddda4fb6aae893c7ec7a99844e220931d760dad`) 与折叠屏 [`iPhone Duo (iPhone19,4)`](IPHONE_DUO_ANALYSIS.md) 现状，确立「主线先基于开源 XNU 12377 + iOS 26.6.2，后续再评估 `iPhone Duo` iOS 27 双屏」的双轨路线。
2. **针对 `bixi` 真机内存与切槽安全的关键首改**：
   - 对照 `bixi` 实机内存表，K90 默认 `PAYLOAD_BASE=0xEB700000` + `0x08100000` 会跨过 `bixi` 的 `Kernel_Log (0xF3000000..0xF3200000)`；在 [`config/bixi.conf`](../config/bixi.conf) 与 [`tools/apply_bixi_overlay.py`](../tools/apply_bixi_overlay.py) 中安全迁移至 **`PAYLOAD_BASE=0xE5000000` / `PANIC_LOG_BASE=0xED000000`**（完全落于 `0xD5100000..0xF3000000` 479 MiB 连续空闲 DDR 内）。
   - 严格贯彻 `bixi` 切槽红线：在 `xnuloader` 叠加 `BIXI_DISABLE_SLOT_WRITE` 硬锁，禁用 `slot_set_active_other()` 对 GPT 槽位与 UFS Boot LUN4 的改写，并把默认无 GOP 几何与 `MiniFramebufferIsland.h` 面板常量对齐至 `1224 × 2912`。
3. **只读在线缩容预检与云端 macOS CI**：
   - 编写 100% 纯只读零写入工具 [`tools/bixi_f2fs_probe.c`](../tools/bixi_f2fs_probe.c)（仅发 `F2FS_IOC_RESIZE_FS` 超界探针 + 读取 `segment_info` 尾部空闲分布），便于后续零风险核验 `bixi` Linux `6.6.118` 对在线无损缩容的支持度。
   - 编写 [`.github/workflows/build-xnu-bixi.yml`](../.github/workflows/build-xnu-bixi.yml)，利用 GitHub Actions `macos-15`（Apple Silicon + Xcode）零 KDK 自动编译 `bixi` XNU `12377.121.6` 内核。
4. **真机只读无损缩容预检通过（`v0.1.0-f2fs-probe`，零写入）**：
   - 实机 `Linux 6.6.118-android15` 内核实测：`F2FS_IOC_RESIZE_FS` 返回 **`EINVAL (22)`（原生支持在线缩容）**；
   - `/data` (`/dev/block/dm-52`) 共 `232.44 GiB`（可用 `201.97 GiB`），F2FS `segment_info` 总段数 `118,655`（最后非空段 `68,160`），**尾部连续纯空段高达 `50,494` 段（`~98.62 GiB`），无需 GC 搬迁即可直接划出双系统分区**；
   - 确认 `userdata` = `/dev/block/sda34`（4K LBA `3,107,840..64,041,978`，共 `60,934,139` 块），精准位于 256 GB UFS LUN0 (`64,041,984` 块) 最末尾紧贴备 GPT；
   - SELinux 处于 `Enforcing (1)`，root 终端上下文 `u:r:ksu:s0`，`/dev/block/sda` 标签 `u:object_r:vendor_gpt_block_device:s0`（写 GPT 前需验证或放行 KSU SELinux 写权限）。
