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
   - SELinux 处于 `Enforcing (1)`，root 终端上下文 `u:r:ksu:s0`，`/dev/block/sda` 标签 `u:object_r:vendor_gpt_block_device:s0`（写 GPT 前需通过 `/data/adb/ksud sepolicy live` 放行写权限）。
5. **原厂 GPT、`/dev/block/dm-52` 与 `fstab` 几何零差值实锤**：
   - 主 GPT（`LBA 1`，表 `LBA 2..3`）与备 GPT（`LBA 64,041,983`，表 `LBA 64,041,979..64,041,980`）CRC32 全部通过且主备逐字节一致；64 槽位已用 34 个，剩余 30 个空闲槽位；
   - 实测 `sda34 (userdata)` = `/dev/block/dm-52` = F2FS `raw_super->block_count` = **`249,586,233,344` 字节**（`60,934,139 × 4 KiB`），三者差值精确为 `0` 字节；
   - `/vendor/etc/fstab.qcom` 确认 `metadata_encryption` 密钥位于独立 `sda17 (metadata)` 分区，`userdata` 尾部无加密 footer，且 F2FS `main_blkaddr = 182,272`、`segment_count_main = 118,655`（保留尾差 `507` 块）。
6. **云端 `macos-15` XNU `12377.121.6` 完整编通（CI Run `53025482566`）**：
   - 补齐 Apple Silicon runner 缺失的 `gmake` 与 `nproc` shim 后，零 KDK 自动完成 XNU Headers 导出、`libfirehose_kernel` / `libpthread_kext` 静态库构建、`mach.development.bixi` 内核编译与 Stage 1 `XNUP` 载荷打包（产物 `bixi-ios-xnu12377-stage1`, `14.48 MiB`）。
7. **多系统安全缩容切分工具 [`tools/bixi_gpt_carve.c`](../tools/bixi_gpt_carve.c) 离线双盲校验通过**：
   - 零外部依赖静态 ARM64 可执行程序，默认 `--dry-run` 纯只读；支持 `quad-136`（Win 48G + iOS 44G + macOS 44G，Android 保留 `~96.45 GiB`）、`quad-128`、`quad-120`、`triple-96` 及自定义配比；
   - 严格对照 Linux 6.6 `fs/f2fs/gc.c` `f2fs_resize_fs()` 与 `update_sb_metadata()` 语义设计五道门控（写前 `O_RDWR` + `BLKROGET` 预检、原厂 GPT 落盘备份、`F2FS_IOC_RESIZE_FS` 含 `EAGAIN` 重试 + `statvfs`/`segment_info`/`O_DIRECT` superblock 三重核验、动态备表 `entries_lba` 原子写入与全段回读比对及失败自动回滚）；
   - 已在宿主机使用实机原厂主/备 GPT 与 F2FS superblock 副本离线演练 `quad-136` 与 `triple-96`，经独立上游 GPT 校验器双盲交叉核验 100% 通过。
8. **真机无损四系统在线缩容与 GPT 切分一次通过（`quad-136`，零数据丢失）**：
   - 使用 `v0.2.0-multiboot-carve` 实机放行 `ksud sepolicy patch` 后执行 `--preset quad-136 --allow-relocate --apply --confirm-backup`：
     - `F2FS_IOC_RESIZE_FS` 在线迁移 `3,340.86 MiB` 温数据返回 `0`，`block_count=25,282,555`、`segs_main=49,023` 与新 `sda34` 零块差值；
     - 重启回原厂 HyperOS 后 `/data` 完整保留 `96 GiB`（30 GiB 用户数据完好，BL 解锁与 AVB 状态未受任何影响），新增 `win_esp (sda35)`、`darwin (sda36)`、`darwin_var (sda37)`、`win_os (sda38)`、`macos (sda39)`、`darwin_nvram (sda40)` 6 个分区全部识别上线。
9. **Stage 1 四系统 UEFI 引导菜单与 PC-Free XNU 载荷套件就绪（`v0.3.0-stage1-xnu-boot`）**：
   - 新增独立 freestanding AArch64 四系统总菜单 [`tools/bixi_boot_menu.c`](../tools/bixi_boot_menu.c)（`BixiBootMenu.efi`, `11.5 KiB`，双通道 UEFI `ConIn` + SM8750 SPMI v7 按键）；
   - 为 `loader-bixi.efi` 集成 [`tools/bixi_esp_ext.inc`](../tools/bixi_esp_ext.inc)（自动从 512 MiB `win_esp` 读取 `bixi-xnu.payload` 至 `0xE5000000` 并落盘 `bixi_xnu_last.log`），同时修复 K90 `ui_flush_splash_fb()` 在 `bixi` `1224×2912` 显存下覆盖 `0xFD400000` 的重叠拷贝问题；
   - 封装 Stage 1 `bootcpu=7 cpus=7 -v` XNU `12377.121.6` 测试载荷，准备首次真机点亮并回收完整内核日志。
10. **真机首次完整跑通 XNU `12377.121.6` 内核至 `IONVRAM` 并抓回 23,737 B 完整日志（`v0.3.2-stage1-dynmem`）**：
    - 实机验证修复：`v0.3.1` 停在 `wdt_arm()` 后源于固定地址 `0xE5000000` 盲读与 `PABL-FB` 下 `usb_start()` 重入；升级 UEFI `AllocatePages` 动态安全分配窗口 + 跳过直启 `usb_start()` 后，`loader-bixi.efi` 一次顺畅拉起 `phys window 0x8c0000000 (6 GiB)` 与 `PSCI CPU_ON core 0x10100`；
    - **Darwin Kernel Version `25.6.0` (`xnu-12377.121.6`) 首次在 MIX Flip 2 (`bixi`) 真机点亮**：顺利跑过 `pmap_startup`（29 ms）、`vm_page_bootstrap`（385,756 free pages）、16 GiB `zones` / `zone_init`、Clutch 调度器、7 核 `processor_init`、`OSLog`、`Firehose`、`KDP`、`IOKit` 与 `IONVRAM`（自动识别新划出的 `darwin_nvram`）；
    - 在 `STARTUP(EARLY_BOOT, minicrypto_init)` 处命中 `minicrypto: sha384 self-test failed @mc_provider.c:522`，随后 `other_cpu_return_stub` 零卡死收拢 `19,437 B` 内核日志并完整写入 `win_esp:\EFI\bixi-ios\bixi_xnu_last.log` 后安全重启回 Android；
    - 经 `llvm-objdump` 反汇编 `mach.development.bixi` 中的 `_mc_ce_sha512_compress`，精准定位上游 `mc_ce_arm64.c` 的两处 Bug：
      1. `ID_AA64ISAR0_EL1` 第 `[19:16]` 位是 `CRC32` 而非 `SHA512`（`FEAT_SHA512` 位于 `SHA2` `[15:12] >= 2`）；
      2. XNU `DEVELOPMENT_ARM64_BCM2837` 编译时开启了 `__ARM_NEON`，上游用 `#ifdef KERNEL` 省略了内联汇编的 `"v0".."v4"` clobber 声明，导致 Clang 自动向量化将循环变量暂存在 `v1`/`v2` 时被 `ldp q0, q1` / `ldr q2` 踩坏。
    - 已在 [`tools/apply_bixi_overlay.py`](../tools/apply_bixi_overlay.py) 同步修正两处 Bug（`sha2_val >= 2` 与 `#if defined(KERNEL) && !defined(__ARM_NEON)`），触发 `macos-15` CI 重编 XNU `12377.121.6`。

---

## 2027-01-01 — Day 1：Stage 2 全线点亮 iOS 26.6.2 (`23G90`) SpringBoard 桌面（Adreno 830 GPU + Synaptics S3910 真机触控 + 原生 UFS 4.0）

1. **Stage 1 `r2` 跨过 `minicrypto` 崩溃（`v0.3.3-stage1-xnu-r2`）**：
   - 修复 `mc_ce_arm64.c` 后实机进度条推进至 `40% (MiniIOMobileFramebuffer)` 并进入 BSD，证实 7 核 SMP、IOKit 与显示管线全部健康。
2. **自研 MIX Flip 2 内屏 Synaptics S3910 XNU 触控驱动与纯手机一键安装器（`v0.4.0-stage2-ios26`）**：
   - 新增 [`tools/bixi_s3910_touch.c`](../tools/bixi_s3910_touch.c)：实现 Synaptics TouchComm v1（`0x11` 触控报告 + `0xC0` 互容帧回退，10 指上报 `/dev/annibale-touch`），配合 [`tools/apply_bixi_overlay.py`](../tools/apply_bixi_overlay.py) 将 `PIN_AVDD` 对齐至 `bixi` 实测的 **GPIO 112**，并加入 `CNTVCT_EL0` 精确定时 Mode-0 TLMM bit-bang SPI 回退；
   - 新增 [`tools/bixi_phone_assemble.py`](../tools/bixi_phone_assemble.py) 与 [`tools/install_ios26_phone.sh`](../tools/install_ios26_phone.sh)：零电脑、零 Termux，借助便携 Alpine v3.21 `aarch64` Python 3.12 + 开源 `liblzfse.so.1` 在手机端直接下载/解密官方 Apple iPhone18,3 iOS `26.6.2 (23G90)` 三容器镜像（`os.dmg` + `systemos.dmg` + `appos.dmg` 共 `15.03 GiB`）写入 `sda36 (darwin)`、格式化 `sda37 (darwin_var)`，并结合本机 `/odm/firmware/{gen80000_zap,vpu35_4v}.mbn` 组装 `root.apfs` 与 `59 MiB` `bixi-xnu.payload`（同步修复 OpenSSL `CRYPTOGRAPHY_OPENSSL_NO_LEGACY=1` 与 Android 无 `/dev/shm` 下 `mkapfs.py` 的线程模式）。
3. **升级双槽独立高刷黑匣子（`v0.4.1-stage2-diag`, `bixi-stage2.1`）**：
   - 修复 [`tools/bixi_esp_ext.inc`](../tools/bixi_esp_ext.inc) 复用 `ufs=2` 共享 `block_buffer` 的并发隐患，改用独立 512 KiB 对齐缓冲；
   - 将 Core 0 实时 `BIXILOG1` 移至 `darwin_nvram +24 MiB`，彻底避开 XNU 原生 panic `KLOG`（`+16 MiB`），前 25 秒每 `250 ms`（突发 `80 ms`）刷盘。
4. **二分排障精准定位并一次性打通全核心硬件**：
   - **最小基线（`boot_defaults=0 metal=0 ufs_native=0`）**：首次在 MIX Flip 2 内屏亮出原生 iOS 26.6.2 白苹果，524 KB 黑匣子确认 `SpringBoard[30]`、`backboardd[39]` 等 417+ 个 iOS 系统进程全部就绪；同时查明 `mesa=1` 为 K90 超声波指纹（`annibale_fp.c`），必须设为 `mesa=0`。
   - **定位此前自动重启真凶**：黑匣子精确捕获 `adreno8: GPU startup probes require keep=1, return=0` 与随后 `adreno8_return=1` 触发的主动 `loader_return()`；改为 **`adreno8_return=0`** 后，Adreno 830 第 1～23 步全部一次通过。
   - **Adreno 830 硬件 Metal 实机跑通**：日志实录 `AnnibaleMetalDevice backend=Adreno (TM) 830 apple3=1`，`backboardd` / `SpringBoard` / `MercuryPosterExtension` 在真机 GPU 上编译 34 套 CoreAnimation 液态玻璃着色器并完成 320+ 次硬件 CommandBuffer 提交（`errors 0`）；同时实测 OLED 面板 MIPI DCS `0x51` 硬件亮度调节回读一致、LPASS ADSP（`adsp.mdt` 55 segs）420 ms 鉴权就绪。
   - **Synaptics S3910 真机触控 + 三实体键首测通过**：加入 `autounlock=1 touchscreen=2 buttons=1` 后成功点亮 **iOS 26.6.2 液态玻璃锁屏与主桌面**并顺利滑动操作。黑匣子实测数据：
     - `s3910`: 定时 TLMM bit-bang SPI 实测 **`1106 reports in 1110 polls (0 bad), 1031 samples, avg=215 us`**；
     - `buttons`: 电源键、音量+、音量- 全部正常，**`1137 reads, 8 us avg, 0 failed, 0 strays`**。
   - **满血解锁（`v0.4.2-stage2-springboard`）**：从触控日志查出 `cpufreq=0` 会导致 TSENS 未映射从而使 GPU 被安全锁死在 `160 MHz`；开启 **`ufs_native=1 ufs_native_auto_hibern8=2` + `cpufreq=1` + `fb_hz=120 fb_ca_hz=120`** 后，原生 UFS 4.0 与 CPU/GPU 调频在 MIX Flip 2 上全部通过，桌面交互正常。
   - **下一阶段（Stage 3）重点**：DPU 12.0 硬件双缓冲 `fb_flip=2`（解决设置等长列表全屏滚动软拷贝瓶颈）、双电芯 `bq27z561` 电池电量、`peach` Wi-Fi 7、蓝牙、3× `cs35l43` 音频及外屏/合盖检测。

---

## 2027-01-01 — Stage 3 & Stage 4 里程碑封板（`v0.5.0` → `v0.7.0-stage4-bixi-dualsim-voicememos-fix`）

1. **Stage 3 图形、电源、音频与无线全线贯通（`v0.5.0` → `v0.5.7`）**：
   - 修复 DPU 12.0 硬件双缓冲 `fb_flip=2` 与零拷贝 120Hz 刷新（解决滑动掉帧），将内屏画布与灵动岛几何精确对齐至 `1224×2910` 原生比例，并扩展 XNU 内存窗至 `8 GiB`；
   - 适配双电芯 `2× bq27z561` 电量计 + 10 档 JEITA 充电表 + 170Hz HV-Haptics 线性马达；
   - 实现 `bixi` 专属 3× Cirrus Logic `CS35L43`（`0x40/0x41/0x42`，`hub_i2c0` GPIO64/65）功放驱动与外放/听筒路由；
   - 攻克 WCN7860 (`peach`) Wi-Fi 7 13 段双 ELF MHI 加载（动态 `BHIEOFF=0x224`、ER1/CMD 环对齐、`lowdma` <4GiB 分配）与蓝牙 Peri 3.2M UART（`bt_no_ibs=1`、跳过 `0x34`），实现 Wi-Fi 7 与蓝牙全通；
   - 修复 `BixiBootMenu.efi` 3 采样 SPMI 按键防抖（解决按一下音量键连跳多格）并改名内置控制 App。
2. **Stage 4 双实体卡 5GA/LTE、静音关机、DMIC01 麦克风与用户态双修复（`v0.6.0` → `v0.7.0`）**：
   - 实现 Slot B 优先的 UFS FAT16/FAT32 (LFN) 基带固件直读、RPMh IPA ICC 投票、QTEE CBOR + `tzsc <-> SSGSCA(85)/5009` 桥接，并在 `v0.6.7` 通过 `bixi_qteels_hold=1` 彻底根治 MPSS Smart Transmit `Code (1, 3, 1)` 崩停，实机稳定达到 `live radio nas0=1/12 (5GA) nas1=1/8 (LTE) stops=0 ipa=1 ssr(cr=0)`；
   - 修复 PMK8550 静音正常断电关机（无跑码），启用内置 DMIC01 (`GPIO 201`) 并在「备忘录」与 Siri 实录清晰人声；
   - 通过两轮无噪滑动窗脱敏诊断库（[`tools/bixi_oslog_diag.c`](../tools/bixi_oslog_diag.c)，`v0.6.8`/`v0.6.9`）100% 实锤定位最后两大用户态问题，并在 **`v0.7.0-stage4-bixi-dualsim-voicememos-fix`** 中通过正式精简修复库 [`tools/bixi_userland_fixes.m`](../tools/bixi_userland_fixes.m)（`libbixi-fixes.dylib`，自动卸载临时诊断库）一次性修复且实机验证双双通过：
     1. **语音备忘录录音自动停止（同时实锤上游 K90 `#117`）**：`v57` 下 `VoiceMemos` 默认请求 `AudioMode=SpatialCapture`，导致 `audiomxd` 构建 `flexible_video_recording` 时触发 `VirtualStream.cpp:423 underlying stream is nullptr` 并立即停用会话；双层透明降级 `SpatialCapture -> Default` 后录音与回放完全正常；
     2. **双卡状态栏/控制中心仅显单卡**：MPSS/CommCenter 双卡均满格且就绪，但 `SpringBoard` 中 `STTelephonyStateProvider` 保持 `dualSIMEnabled = NO`；在 `SpringBoard` 正确上报双卡硬件能力并在双卡均就绪时同步 `dualSIMEnabled = YES` 后，状态栏双排信号格与控制中心双卡均正常显示。
3. **下一阶段（Stage 5）重点**：移植并复用此前 `denial` / `bixi` Linux 三摄完美修复硬件参数，攻克 `bixi` iOS 26 原生三摄（`OVX8000` 主摄、`S5KJN5` 超广角、`OV32B40` 前摄）。
