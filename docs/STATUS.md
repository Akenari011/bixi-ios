# Xiaomi MIX Flip 2 (`bixi`) 原生 iOS 移植进度表

> 最后更新：2027-01-01（**Stage 2 里程碑达成**：原生 **iOS 26.6.2 (`23G90`)** 在 Xiaomi MIX Flip 2 内屏点亮至 SpringBoard 桌面；Adreno 830 硬件 Metal `apple3=1`、原生 Synaptics S3910 内屏触控、三实体键、UFS 4.0 原生直通、CPUCP SCMI 调频、OLED MIPI DCS 背光与 ADSP/QRTR 全部真机通过）
>
> 图例：✅ 已真机验证/达成 · 🔧 已编译/配置待真机测试 · 🟡 进行中 · ⏳ 计划中

---

## 里程碑路线

| 阶段 | 目标 | 分区表风险 | 状态 |
| --- | --- | --- | --- |
| **Stage 0** | 独立建仓、硬件对账、`bixi` 叠加层（安全内存窗 + 零切槽硬锁）、`loader-bixi.efi` 编通、真机只读 F2FS/GPT/dm-52 审计通过、`macos-15` XNU 12377.121.6 CI 编通 | 零 | ✅ 已完成 |
| **Stage 1** | 无损在线缩容 + 四系统 GPT 切分（`bixi-gpt-carve quad-136`），`PABL-FB` → `BixiBootMenu.efi` → `loader-bixi.efi` → XNU 12377.121.6 内核真机跑通并修复 `minicrypto` ARM64 CE Bug | 已落盘验证（零数据丢失） | ✅ 已完成 |
| **Stage 2** | 纯手机端部署原版 iOS `26.6.2 (23G90)` 至 `darwin`/`darwin_var`/`darwin_nvram`，原生点亮 SpringBoard 桌面 + **Adreno 830 GPU Metal** + **Synaptics S3910 内屏触控** + **实体按键** + **UFS 4.0 原生直通** + **CPUCP 调频** | 零（分区已就位） | ✅ 已完成 |
| **Stage 3** | DPU 12.0 硬件双缓冲（`fb_flip=2`）、双电芯 `2× bq27z561` 电池电量与充电、**WCN7850/7860 (`peach`) Wi-Fi 7**、蓝牙、3× `cs35l43` 扬声器音频与 `OVX8000` 相机 | 零 | 🟡 进行中 |
| **Stage 4** | 外屏 (`1208×1392` `DSI-1` + `GT9916`)、ADSP 软霍尔合盖切换、`macos` 独立分区及 `iPhone Duo (iPhone19,4)` 双屏探索 | 零 | ⏳ 计划中 |

---

## 硬件真机验证矩阵（2027-01-01）

| 子系统 | 真机实测结果 | 状态 |
| --- | --- | --- |
| 7 核 SM8750 SMP / GICv3 / PSCI / LLCC | 7/7 核上线，LLCC 32 slices 全开 | ✅ |
| 内屏显示 & OLED 亮度调节 | `1206×2622 → 1224×2912` GOP 显示，MIPI DCS `0x51` 硬件调光回读一致 | ✅ |
| DPU 12.0 硬件双缓冲 (`fb_flip=2`) | 当前使用软件缩放单缓冲 `fb_flip=0`，待探测 `fb_flip=1/2` | 🔧 |
| Adreno 830 GPU & Metal | `adreno8=23` 全步通过，`AnnibaleMetalDevice backend=Adreno (TM) 830 apple3=1`，320+ CommandBuffer 0 错误 | ✅ |
| 内屏触控（Synaptics S3910） | 自研 `bixi_s3910_touch.c`，定时 TLMM SPI 1106/1110 包 0 错包，平均 `215 us` | ✅ |
| 实体按键（电源 / 音量+ / 音量-） | PMK8550 `pon_hlos` + PM8550 GPIO6，1137 次读取 0 失败、0 误中断 | ✅ |
| UFS 4.0 存储（`darwin` / `darwin_var` / `darwin_nvram`） | `0x1d84000` UFSHCI v4.00，`ufs=2` 与 `ufs_native=1` 均跑通 | ✅ |
| CPUCP SCMI 调频 & TSENS 温控 | `cpufreq=1` 解锁 TSENS 与 CPU/GPU 动态升频 | ✅ |
| LPASS ADSP / QRTR / FastRPC | `adsp.mdt` (55 segs) 420 ms 鉴权就绪，Sensors PD 上线 | ✅ |
| 电池电量 / Wi-Fi 7 (`peach`) / 蓝牙 / 音频 / 外屏 | Stage 3 正在探测与适配 | ⏳ |
