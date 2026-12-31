# Xiaomi MIX Flip 2 (`bixi`) 原生 iOS 移植进度表

> 最后更新：2026-12-31（**Stage 0 全部达成**：`loader-bixi.efi` 与云端 `macos-15` XNU `12377.121.6` 内核及 `XNUP` 载荷编译全绿通过；真机 `F2FS_IOC_RESIZE_FS` / 原厂 GPT / `dm-default-key` 0 字节差值审计全部通过；多系统在线缩容与 GPT 切分工具 `bixi-gpt-carve` 编通并通过实机原厂 GPT 离线双盲校验）
>
> 图例：✅ 已真机验证/达成 · 🔧 已编译/配置待真机测试 · 🟡 进行中 · ⏳ 计划中

---

## 里程碑路线

| 阶段 | 目标 | 分区表风险 | 状态 |
| --- | --- | --- | --- |
| **Stage 0** | 独立建仓、硬件对账、`bixi` 叠加层（安全内存窗 + 零切槽硬锁）、`loader-bixi.efi` 编通、真机只读 F2FS/GPT/dm-52 审计通过、`macos-15` XNU 12377.121.6 CI 编通 | **零（仅构建与只读审计）** | ✅ 已完成 |
| **Stage 1** | 无损在线缩容 + 多系统 GPT 切分（`bixi-gpt-carve`），通过 `PABL-FB` → `UEFI ESP` 真机点亮 `loader-bixi.efi` 与 XNU `12377` 内核日志 | ⚠️ 需备份后两阶段门控执行 | 🟡 进行中 |
| **Stage 2** | 移植 `Synaptics S3910` 内屏触控、双 `bq27z561` 电量计 + 小米 MCA 充电；写入原版 iOS `26.6.2` 容器至 `darwin` / `darwin_var` / `darwin_nvram`，原生点亮桌面 | 低（分区已就位） | ⏳ 计划中 |
| **Stage 3** | 点亮 Adreno 830 120Hz Metal、`WCN7860` Wi-Fi/AirDrop/BT、3× `cs35l43` 音频、`OVX8000` 相机与 5G 基带 | 低 | ⏳ 计划中 |
| **Stage 4** | 外屏 (`1208×1392` `DSI-1` + `GT9916`)、ADSP 软霍尔合盖切换、`macos` 独立分区及 `iPhone Duo (iPhone19,4)` iOS 27 双屏支线探索 | 低 | ⏳ 计划中 |
