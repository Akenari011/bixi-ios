# bixi-ios — Xiaomi MIX Flip 2 (`bixi`, SM8750) 原生 iOS 移植项目

面向 **Xiaomi MIX Flip 2（代号 `bixi` / `O8`，型号 `2505APX7BC`，高通骁龙 8 至尊版 `SM8750-AB`）** 的开源裸机原生 iOS 移植工程。

> **安全红线与合规声明**
> - **零专有文件**：本公开仓库与 Release **不含任何 Apple iOS IPSW / DMG / KDK、小米/高通闭源固件、原厂 DXE 二进制或个人单机备份**；所有厂商与系统文件均由使用者从本人合法渠道/本机提取并在本地合成。
> - **严禁触碰不可逆防回滚（ARB）分区**：严禁刷写 `xbl`、`abl`、`tz`、`hyp`、`devcfg` 等分区。
> - **严禁在 `bixi` 上使用 `qbootctl` 或盲改 UFS LUN4 切槽属性**：本项目 `loader-bixi.efi` 默认开启 `BIXI_DISABLE_SLOT_WRITE` 硬保护，切槽与恢复一律通过双槽 TWRP 或 PABL-FB 完成。
> - **先只读、后测试、全备份后再动分区**：Stage 0–1 全程零刷机、零改分区；Stage 2 在线无损缩容前必须先运行 `bixi-f2fs-probe` 只读确认内核支持并做好全量数据备份。

---

## 技术路线（双轨演进）

1. **主线（Stage 0–2 优先落地）：原生 iOS 26.6.2 (`23G90`) + 开源 XNU `12377.121.6`**
   - 基于成熟 SM8750 开源移植 [`iola1999/hackios-redmi-k90-annibale`](https://github.com/iola1999/hackios-redmi-k90-annibale)（与 `bixi` 硬件重合度超 80%：同款 SM8750-AB、Adreno 830、UFS 4.0 `64041984` 块、`0xFC800000` 帧缓冲、Iris VPU35、小米 MCA 充电 + `bq27z561`、`OVX8000` 主摄、`PMIH0108 hv-haptics`）。
   - **100% 开源云端构建**：利用 GitHub Actions 免费 `macos-15`（Apple Silicon + Xcode）自动从 `apple-oss-distributions/xnu (xnu-12377.121.6)` 构建 **`bixi` 专属 XNU 内核**，无需本地 Mac、无需 KDK。
   - 重点补齐 `bixi` 专属硬件：`1224×2912` 内屏几何与面板、**Synaptics S3910** 内屏触控、双电芯 `2× bq27z561`、**WCN7860 (`17cb:110e`)** Wi-Fi/BT 与 **3× `cs35l43`** 功放。
2. **进阶支线（Stage 3+ 折叠屏探索）：`iPhone Duo (iPhone19,4)` iOS 27 双屏研究**
   - 详见 [`docs/IPHONE_DUO_ANALYSIS.md`](docs/IPHONE_DUO_ANALYSIS.md)。在单内屏全功能跑稳后，结合 `bixi` 外屏（`1208×1392` `DSI-1` + `Goodix GT9916` 触控）探索 `iPhone Duo` 双屏与合盖联动。

---

## 当前进展（已真机验证至 `v0.7.0-stage4-bixi-dualsim-voicememos-fix`）

- **四系统共存零数据丢失**：基于 `bixi-gpt-carve` 无损在线缩容 `userdata`，在单台 `256 GB` MIX Flip 2 上实现 Android (Slot B 零切槽) / iOS 26.6.2 / Windows 11 ARM64 / macOS 预留四分区共存；防抖四系统 UEFI 菜单 `BixiBootMenu.efi` 流畅切系统。
- **原生 iOS 26.6.2 (`23G90`) 日用核心硬件已全绿验证**：
  - ✅ **XNU `12377.121.6` + 8 GiB 内存窗**：7 核 SM8750 SMP + LLCC 32 slices + `minicrypto` ARM64 CE 修复 + PMK8550 静音正常断电关机（无跑码）
  - ✅ **显示与 GPU**：`1224×2910` 原生比例 120Hz 零拷贝硬件双缓冲（`fb_flip=2`）+ 居中灵动岛 + Adreno 830 硬件 Metal（`apple3=1`）+ OLED MIPI DCS 硬件背光
  - ✅ **交互与电源**：Synaptics S3910 内屏触控（[`tools/bixi_s3910_touch.c`](tools/bixi_s3910_touch.c)）、三实体键、双电芯 `2× bq27z561` 电量/充电、170Hz HV-Haptics 线性马达
  - ✅ **存储与调频**：原生 UFS 4.0 直通（`ufs_native=1` + Slot B FAT16/FAT32 固件直读）+ CPUCP SCMI 动态调频（`cpufreq=1`）+ LPASS ADSP
  - ✅ **音频与麦克风**：3× Cirrus Logic `CS35L43` 功放（外放/听筒切换）+ 内置 DMIC01 (`GPIO 201`) 麦克风 + [`libbixi-fixes.dylib`](tools/bixi_userland_fixes.m) 降级 `SpatialCapture` 彻底修复「语音备忘录」录音（同步验证备忘录、Siri 录音正常）
  - ✅ **无线连接**：WCN7860 (`peach`) Wi-Fi 7 (MLO / Station / BA) + 蓝牙 3.2M UART (`bt_no_ibs=1`)
  - ✅ **双实体卡蜂窝 5GA/LTE**：SM8750 MPSS + IPA 数据通道 + QTEELS Smart Transmit 防崩停（`bixi_qteels_hold=1`）+ 双卡满格驻网与短信/数据就绪 + [`libbixi-fixes.dylib`](tools/bixi_userland_fixes.m) 修复 `STTelephonyStateProvider` 状态栏/控制中心双卡显示
  - 🟡 **Stage 5 进行中**：`bixi` 三摄原生相机适配（主摄 `OVX8000` / 超广角 `S5KJN5` / 前摄 `OV32B40`）、通话与双卡数据切换实测、外屏/合盖联动

---

## 仓库结构

```text
bixi-ios/
├── .github/workflows/
│   └── build-xnu-bixi.yml        # Ubuntu 编译 loader/工具 + macOS-15 云端编译 XNU 12377 与 arm64e dylib
├── config/
│   └── bixi.conf                 # bixi 真机硬件参数、验证通过的启动参数与上游锁定基线
├── tools/
│   ├── apply_bixi_overlay.py     # 将 bixi 硬件适配叠加至上游 SM8750 HackiOS 内核与 loader
│   ├── bixi_s3910_touch.c        # MIX Flip 2 内屏 Synaptics S3910 原生 XNU 触控驱动
│   ├── bixi_userland_fixes.m     # 正式用户态修复模块（libbixi-fixes.dylib：语音备忘录 + 双卡状态栏）
│   ├── bixi_oslog_diag.c         # 可选按需诊断模块（libbixi-oslog.dylib，正式版默认自动移除）
│   ├── bixi_esp_ext.inc          # 免 PC UEFI ESP 载荷加载与独立缓冲双槽黑匣子
│   ├── bixi_boot_menu.c          # 四系统防抖 UEFI 引导菜单（BixiBootMenu.efi）
│   ├── bixi_f2fs_probe.c         # 100% 纯只读零写入 F2FS_IOC_RESIZE_FS 预检工具
│   ├── bixi_gpt_carve.c          # 五重门控 F2FS 在线无损缩容 + 四系统 GPT 切分工具
│   ├── bixi_phone_assemble.py    # 纯手机端（免 PC / 免 Termux）iOS 26.6.2 组装器与热升级器
│   ├── install_ios26_phone.sh    # 纯手机端一键部署/热升级脚本（--upgrade）
│   ├── test_stage3_host.py       # 宿主机全套 ASan+UBSan 回归测试门禁
│   └── verify_public_tree.py     # 公开树合规审计（0 闭源 / 0 凭据 / 0 危险切槽）
└── docs/
    ├── HARDWARE_DIFF.md          # MIX Flip 2 (bixi) vs REDMI K90 (annibale) 精确对账表
    ├── IPHONE_DUO_ANALYSIS.md    # iPhone Duo (iOS 27) vs iPhone 17 (iOS 26.6.2) 路线分析
    ├── STATUS.md                 # 分阶段里程碑与硬件点亮状态矩阵
    └── BRINGUP_LOG.md            # 逐轮开荒与实机测试实录
```

---

## 快速构建（Linux）

```bash
# 1. 合规校验
python3 tools/verify_public_tree.py

# 2. 编译只读 F2FS 预检与 GPT 切分工具（静态 ARM64）
bash tools/build_tools.sh

# 3. 叠加 bixi 补丁并编译 loader-bixi.efi（需先浅克隆上游 k90-port 到 .work/ref-k90-kernel）
python3 tools/apply_bixi_overlay.py --k90-dir .work/ref-k90-kernel --build-loader --out-dir out
```

XNU `12377.121.6` 内核请通过 GitHub Actions **`Build bixi-ios (Loader + XNU 12377)`** 工作流在 `macos-15` 云端自动编译（支持双层缓存增量编译，或在 Apple Silicon Mac 本地执行对应步骤）。
