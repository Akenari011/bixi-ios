# Xiaomi MIX Flip 2 (`bixi`) vs REDMI K90 (`annibale`) 精确硬件对账表

> 本表基于 `bixi` 真机实测（HyperOS `OS4.0.4.0.XOHCNXM` + `bixi-woa` Stage 1–2C & `BixiOtgProbe r2`）与 `iola1999/hackios-redmi-k90-annibale` (`1ddda4fb6aae`) 实证源码逐项比对，用于精准指导 `bixi-ios` 的复用与定制边界。

---

## 1. 高度一致 / 可直接复用模块（~80% SoC & 小米平台底盘）

| 子系统 | REDMI K90 (`annibale`) | Xiaomi MIX Flip 2 (`bixi`) | 对账结论 |
| --- | --- | --- | --- |
| **SoC / CPU** | `SM8750-AB` (`MPIDR 0..500`, `10000/10100`, `small_cores=0x3f`) | **完全一致**（实测 `MIDR 0x514F0014`, 8 核 Oryon V2） | ✅ 100% 复用 |
| **GICv3 / IO 窗口** | `GICD 0x16000000`, `GICR 0x16080000` (stride `0x40000`), `IO 0x00400000 + 0x3FC00000` | **完全一致**（真机 `02_APIC.bin` 验证） | ✅ 100% 复用 |
| **UFS 4.0 存储** | 256 GB = `64041984` × 4 KiB 块 (`annibale_ufshc`) | **完全一致**（实测 `LastBlk=64041983`, 共 `64041984` 块） | ✅ 100% 复用 |
| **显存保留区** | `Display_Reserved = 0xFC800000`, Size `0x2B00000` (43 MiB) | **完全一致**，且 `PABL-FB` 原生点亮内屏 GOP | ✅ 复用且更易调试 |
| **GPU & 视频硬解** | Adreno 830 (`0x44050001`, `gen80000_*`) + Iris `vpu35_4v.mbn` | **完全一致**（需核实 `bixi` `gpu_zap` 物理地址并限温） | ✅ 核心引擎直接复用 |
| **主充 & 充电协议** | `PMIH0108 (SID=7)` + 小米 ADSP MCA (`owner 0x800a`, `0x2001..0x202a`) + `sc8541` | **完全一致**（实测 `mca,adsp_glink` + 双 `sc8541 @7-006a/@7-006c`） | ✅ MCA 协议栈直接复用 |
| **线性马达 / 按键** | `PMIH0108 hv-haptics (0xF000..0xF200)` + SPMI 按键 | **完全一致**（`BixiOtgProbe r2` 实测 `0xF000/0xF100/0xF200` 在 `EE=0`） | ✅ 100% 复用 |
| **主摄像头** | 光影猎人 800 (`OVX8000` wide) | **同款主摄 `OVX8000`** | ✅ 传感器驱动高度复用 |
| **蜂窝基带 / GNSS** | SM8750 Modem (`IPA` / `QRTR` / `QMI` / `RMTFS`) | **同代 SM8750 Modem** | ✅ 高度复用 |

---

## 2. 必须专门针对 `bixi` 定制的 7 项板级差异

| # | 子系统 | K90 (`annibale`) 原实现 | MIX Flip 2 (`bixi`) 实机规格 | `bixi-ios` 适配策略 |
| --- | --- | --- | --- | --- |
| **1** | **载荷内存窗** | `PAYLOAD_BASE=0xEB700000`, `PANIC_LOG_BASE=0xF3700000` | `HWFence_Shmem=0xD4E00000..0xD5100000`, `Kernel_Log=0xF3000000..0xF3200000` | **Stage 0 已修正**：挪至 `PAYLOAD_BASE=0xE5000000`, `PANIC_LOG_BASE=0xED000000`，彻底避开 `Kernel_Log` 与 `HWFence_Shmem` |
| **2** | **切槽与启动安全** | 双槽切换调用 `slot_set_active_other()` 改写 UFS Boot LUN | **`bixi` 严禁在未审计场景改写 LUN4 槽位**（双槽有 TWRP + `PABL-FB`） | **Stage 0 已锁死**：启用 `BIXI_DISABLE_SLOT_WRITE`，loader 严禁改写 GPT 槽位与 Boot LUN |
| **3** | **内屏几何与面板** | `1156 × 2510` (`P11` DSC Cmd)，UEFI 无 GOP | **`1224 × 2912`** (`Panel_O8_42_02_0a_prim_ltpo_dsc_cmd`, `DSI-0` 4-Lane, 13-bit `0x51` 调光)，`PABL-FB` 原生提供 GOP | Stage 0 对齐 loader/framebuffer 几何为 `1224×2912`；Stage 2 替换 `bixi` 亮灭屏与 13-bit DCS 调光 |
| **4** | **内屏触控** | Goodix (`annibale_goodix.c`) | **Synaptics S3910** (`SPI2 @ 0x00A88000`, `TLMM 40..43`, AVDD `GPIO 112`, RST `GPIO 161`, IRQ `GPIO 162`, `ldob12 1.8V`) | 直接移植我们在 `bixi-woa` 已真机通关的 `bixi_touch_s3910.c`（RPMh `ldob12` + 定时 TLMM Bit-Bang SPI Mode 0 + TouchComm v1）进 XNU |
| **5** | **双电芯电量计** | 单颗 `bq27z561 (@0x55)` on QUP1 SE5 (`GPIO 52/53`) | **2× `bq27z561 (@0x55)`**（`3-0055` 主电芯 3900 mAh + `4-0055` 副电芯 1265 mAh = 5165 mAh） | 沿用 K90 的 TLMM 开漏 I2C 读取方案，扩展为双总线双电芯汇总电压/电流/容量/最高温度 |
| **6** | **Wi-Fi / 蓝牙** | `WCN7850 (kiwi, PCI 17cb:1107)` | **`WCN7860 (peach_v2, PCI 17cb:110e)`** + `UART14 (QUP2_SE6, GPIO 24..27, 3.2 Mbps)` | 仍属 `ath12k` 家族，将 PCI ID/固件表与 BT UART 波特率对齐 `peach_v2` |
| **7** | **音频 / 指纹 / 外屏** | 2× `TFA9865` / 超声波 `QFS4008` / 单屏 | **3× `cs35l43 (@40/@41/@42)`** + `wcd939x` / 侧边 `Goodix GF3626` / 外屏 `1208×1392` (`DSI-1` + `Goodix GT9916`) | Stage 3+ 逐项补齐（外屏触控 `GT9916` 反而可直接复用 K90 `annibale_goodix.c`！） |
