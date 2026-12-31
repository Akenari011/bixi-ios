# bixi-ios — Xiaomi MIX Flip 2 (`bixi`, SM8750) 原生 iOS 移植项目

全球首个面向 **Xiaomi MIX Flip 2（代号 `bixi` / `O8`，型号 `2505APX7BC`，高通骁龙 8 至尊版 `SM8750-AB`）** 的开源裸机原生 iOS 移植工程。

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

## 仓库结构

```text
bixi-ios/
├── .github/workflows/
│   └── build-xnu-bixi.yml        # Ubuntu 编译 loader/工具 + macOS-15 云端自动编译 XNU 12377
├── config/
│   └── bixi.conf                 # bixi 真机硬件参数与上游锁定基线
├── tools/
│   ├── apply_bixi_overlay.py     # 将 bixi 适配无痛叠加至上游 SM8750 HackiOS 内核与 loader
│   ├── bixi_f2fs_probe.c         # 100% 纯只读零写入 F2FS_IOC_RESIZE_FS & 尾部段预检工具
│   ├── build_f2fs_probe.sh       # 静态交叉编译 ARM64 bixi-f2fs-probe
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

# 2. 编译 100% 只读 F2FS 在线缩容预检工具（静态 ARM64）
bash tools/build_f2fs_probe.sh

# 3. 叠加 bixi 补丁并编译 loader-bixi.efi（需先浅克隆上游 k90-port 到 .work/ref-k90-kernel）
python3 tools/apply_bixi_overlay.py --k90-dir .work/ref-k90-kernel
```

XNU `12377.121.6` 内核请通过 GitHub Actions **`Build bixi-ios (Loader + XNU 12377)`** 工作流在 `macos-15` 云端自动编译（或在 Apple Silicon Mac 本地执行对应步骤）。
