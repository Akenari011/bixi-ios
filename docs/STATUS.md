# Xiaomi MIX Flip 2 (`bixi`) 原生 iOS 移植进度表

> 最后更新：2027-01-01（**Stage 4 `v0.7.0-stage4-bixi-dualsim-voicememos-fix` 稳定基线封板**：原生 **iOS 26.6.2 (`23G90`)** 在 Xiaomi MIX Flip 2 上已打通 120Hz 硬件双缓冲、居中灵动岛、Adreno 830 Metal、双电芯电量、3× CS35L43 扬声器、DMIC01 麦克风与语音备忘录、WCN7860 Wi-Fi 7 + 蓝牙、双实体卡 5GA/LTE 与双卡状态栏显示、以及 PMK8550 静音正常关机）
>
> 图例：✅ 已真机验证/达成 · 🔧 已编译/配置待真机测试 · 🟡 进行中 · ⏳ 计划中

---

## 里程碑路线

| 阶段 | 目标 | 分区表风险 | 状态 |
| --- | --- | --- | --- |
| **Stage 0** | 独立建仓、硬件对账、`bixi` 叠加层（安全内存窗 + 零切槽硬锁）、`loader-bixi.efi` 编通、真机只读 F2FS/GPT/dm-52 审计通过、`macos-15` XNU 12377.121.6 CI 编通 | 零 | ✅ 已完成 |
| **Stage 1** | 无损在线缩容 + 四系统 GPT 切分（`bixi-gpt-carve quad-136`），`PABL-FB` → `BixiBootMenu.efi` → `loader-bixi.efi` → XNU 12377.121.6 内核真机跑通并修复 `minicrypto` ARM64 CE Bug | 已落盘验证（零数据丢失） | ✅ 已完成 |
| **Stage 2** | 纯手机端部署原版 iOS `26.6.2 (23G90)` 至 `darwin`/`darwin_var`/`darwin_nvram`，原生点亮 SpringBoard 桌面 + Adreno 830 Metal + Synaptics S3910 触控 + 实体按键 + 原生 UFS 4.0 + CPUCP 调频 | 零（分区已就位） | ✅ 已完成 |
| **Stage 3** | DPU 12.0 硬件双缓冲 120Hz (`fb_flip=2`) + 居中灵动岛 + 8 GiB 内存窗 + 双电芯电量 + 170Hz 震动 + 3× `CS35L43` 扬声器音频 + **WCN7860 (`peach`) Wi-Fi 7 与蓝牙 3.2M** | 零 | ✅ 已完成（`v0.5.7`） |
| **Stage 4** | SM8750 MPSS/IPA **双实体卡 5GA/LTE**、QTEELS Smart Transmit 防崩停、PMK8550 静音正常关机、内置 **DMIC01 (`GPIO 201`) 麦克风**、`libbixi-fixes.dylib` 修复**语音备忘录录音**与**双卡状态栏显示** | 零 | ✅ 已完成（`v0.7.0`） |
| **Stage 5** | **`bixi` 三摄原生相机适配**（主摄 `OVX8000` / 超广角 `S5KJN5` / 前摄 `OV32B40`）、通话与双卡切换实测、外屏 (`1208×1392` + `GT9916`) 与合盖联动 | 零 | 🟡 进行中 |

---

## 硬件真机验证矩阵（`v0.7.0-stage4-bixi-dualsim-voicememos-fix`）

| 子系统 | 真机实测结果 | 状态 |
| --- | --- | --- |
| 7 核 SM8750 SMP / GICv3 / PSCI / LLCC / 8 GiB 内存窗 | 7/7 核上线，LLCC 32 slices 全开，8 GiB RAM 稳定 | ✅ |
| 内屏显示 & 120Hz 硬件双缓冲 & 灵动岛 | `1224×2910` 原生比例 `fb_flip=2` 零拷贝 120Hz，居中灵动岛，MIPI DCS 调光正常 | ✅ |
| Adreno 830 GPU & Metal | `adreno8=23` 全步通过，`apple3=1` 液态玻璃流畅 0 错 | ✅ |
| 内屏触控（Synaptics S3910）& 实体按键 & 防抖引导菜单 | S3910 0 错包，三实体键正常，`BixiBootMenu.efi` 3 采样 SPMI 防抖切系统流畅 | ✅ |
| UFS 4.0 存储 & Slot B 固件直读 | `ufs_native=1` + Slot B 优先 FAT16/FAT32 LFN 固件读取，零切槽保护 | ✅ |
| CPUCP SCMI 调频 & 双电芯电量 & 170Hz 震动马达 | `cpufreq=1`、双 `bq27z561` 电量/10 档 JEITA 充电、170Hz HV-Haptics 全部正常 | ✅ |
| 扬声器 / 听筒（3× Cirrus Logic `CS35L43`） | I2C Bit-Bang 3.072MHz PLL 识别 3/3 功放，外放与听筒路由正常 | ✅ |
| 麦克风（DMIC01 `GPIO 201`）& 语音备忘录 / 备忘录 / Siri | 内置 DMIC01 实录清晰人声；`libbixi-fixes.dylib` 降级 `SpatialCapture -> Default` 彻底修复语音备忘录 0.7s 停录 | ✅ |
| WCN7860 (`peach`) Wi-Fi 7 & 蓝牙 3.2M | 13 段双 ELF MHI 稳定上线扫描连网；BT Peri 3.2M (`bt_no_ibs=1`) 搜配正常 | ✅ |
| 双实体卡 5GA / LTE & 双卡状态栏/控制中心 | 卡一 5GA + 卡二 LTE 双满格驻网（`bixi_qteels_hold=1` 零崩停），`libbixi-fixes.dylib` 修复 `STTelephonyStateProvider` 状态栏双排信号与控制中心双卡显示 | ✅ |
| 关机断电 | PMK8550 静音正常断电关机，无跑码 | ✅ |
| 三摄原生相机（`OVX8000` / `S5KJN5` / `OV32B40`） | Stage 5 正在基于 `denial`/Linux 三摄硬件实锤参数对接 XNU 相机驱动 | 🟡 |
| 外屏 (`1208×1392` + `GT9916`) & 翻盖霍尔 | 待 Stage 5 后续推进 | ⏳ |
