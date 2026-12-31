# Xiaomi MIX Flip 2 (`bixi`) 原生 iOS 移植进度表

> 最后更新：2026-12-31（**Stage 0 独立建仓启动**：建立 `Akenari011/bixi-ios` 公开仓，锁定 K90 SM8750 基线、修正 `bixi` 安全内存窗与零切槽保护、编写只读 F2FS 缩容探测工具与 GitHub Actions `macos-15` XNU 12377 云端编译流水线）
>
> 图例：✅ 已真机验证 · 🔧 已编译/配置待真机测试 · 🟡 进行中 · ⏳ 计划中

---

## 里程碑路线

| 阶段 | 目标 | 分区表风险 | 状态 |
| --- | --- | --- | --- |
| **Stage 0** | 独立建仓、硬件对账、`bixi` 叠加层（安全内存窗 + 零切槽硬锁）、`loader-bixi.efi` 本地编通、`bixi-f2fs-probe` 只读工具与 `macos-15` XNU 12377 CI 跑通 | **零（仅构建）** | 🟡 进行中 |
| **Stage 1** | 零改分区/零扩展坞：通过 `PABL-FB` → `UEFI ESP` 真机点亮 `loader-bixi.efi` 与 XNU `12377` 内核日志；同步用 `bixi-f2fs-probe` 只读摸底 `/data` 在线缩容能力 | **零（不改 GPT）** | ⏳ 计划中 |
| **Stage 2** | 移植 `Synaptics S3910` 内屏触控、双 `bq27z561` 电量计 + 小米 MCA 充电；全备份后按需在线无损划出 `darwin` / `darwin_var` / `darwin_nvram`，原生启动 **iOS 26.6.2** 桌面 | ⚠️ 需全备份后在线缩容 | ⏳ 计划中 |
| **Stage 3** | 点亮 Adreno 830 120Hz Metal、`WCN7860` Wi-Fi/AirDrop/BT、3× `cs35l43` 音频、`OVX8000` 相机与 5G 基带 | 低 | ⏳ 计划中 |
| **Stage 4** | 外屏 (`1208×1392` `DSI-1` + `GT9916`)、ADSP 软霍尔合盖切换与 **`iPhone Duo (iPhone19,4)` iOS 27** 双屏支线探索 | 低 | ⏳ 计划中 |
