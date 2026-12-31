# 折叠屏路线评估：`iPhone Duo (iPhone19,4)` iOS 27 vs `iPhone 17 (iPhone18,3)` iOS 26.6.2

> 针对问题：“MIX Flip 2 (`bixi`) 本身是双屏折叠手机，能否直接使用苹果折叠屏 **`iPhone Duo (iPhone19,4)`** 的 IPSW 镜像？”

---

## 1. 截至 2026-12-31 的最新实证事实

1. **`iPhone Duo` (`iPhone19,4`, A20 Pro)** 已于 2026 年 10 月正式发布，首发 **iOS 27.1 (`24A94425`)**，截至 2026-12-31 最新正式版为 **iOS 27.3.1 (`24C101`)**，系统内置双屏布局、**Close to Lock（合盖锁屏）** 与前置快速解锁等特性。
2. 社区已有先例：[`none24smu/UniXNU-zeta`](https://github.com/none24smu/UniXNU-zeta) 于 2026-12-28 使用 `iPhone19,4_27.1_24A94425_Restore.ipsw` 在 Microsoft Surface Duo 2 上点亮了 `iPhone Duo` 双屏主屏幕。
3. **关键开源分水岭**：
   - `apple-oss-distributions/xnu` 目前最新开源内核源码为 **`xnu-12377.121.6`（对应 iOS 26.6.2 / macOS 26.5）**；
   - iOS 27 对应的 `xnu-13432` **尚未开源源码**，因此当前所有 iOS 27 移植（包括 `UniXNU-zeta`）均需借助 `XnuPrelink` + Apple 开发者网站的 `KDK` + `Xcode.xip` 进行内核/用户态嫁接，且目前 `UniXNU-zeta` 上声音、通话、相机、传感器、真机 Wi-Fi 与动态合盖切换均尚未跑通。

---

## 2. 两条路线核心对比

| 维度 | 路线 A：iOS 26.6.2 (`iPhone18,3`, `xnu-12377.121.6`) | 路线 B：`iPhone Duo` iOS 27 (`iPhone19,4`) |
| --- | --- | --- |
| **XNU 内核源码** | ✅ **100% 开源直编**（无需 KDK，GitHub Actions `macos-15` 免费全自动编译） | 🟡 需自行准备 Apple 开发者账号下载 `KDK` + `Xcode.xip` + `XnuPrelink` 嫁接 |
| **SM8750 驱动成熟度** | ✅ **极高**（K90 已跑通 Adreno 830 120Hz、VPU35 硬解、5G/VoNR、Wi-Fi/AirDrop/CarPlay、蓝牙、OVX8000 相机、小米 MCA 充电、休眠） | 🟡 早期实验（Surface Duo 2 仅双屏桌面/触控/慢速渲染，无声音/通话/相机/传感器/真机联网） |
| **屏幕形态匹配度** | ✅ `bixi` 内屏 `1224×2912` 为经典修长单屏形态，原生契合直板 iOS 交互 | 🟡 `iPhone Duo` 为**横折书本式大折叠**（展开为平板宽屏），与 `bixi` 竖折翻盖（长条内屏 + 方形小外屏）UI 比例差异较大 |
| **数据安全 / 分区方式** | ✅ 已有验证过的 `F2FS_IOC_RESIZE_FS` 在线无损缩容（保留原 Android） | ⚠️ `UniXNU-zeta` 现成脚本默认清空整块 `userdata` |

---

## 3. `bixi-ios` 结论：双轨并行，主线先起飞

- **Stage 0–2（当前主线）**：锁定 **`iOS 26.6.2 (23G90)` + 开源 `xnu-12377.121.6`（基于 K90 HackiOS）**！最快在无 Mac、无 KDK、前期零改分区的前提下跑通 `bixi` 内屏 XNU 内核、`Synaptics S3910` 触控、双 `bq27z561` + 小米 MCA 充电、Adreno 830 120Hz、`WCN7860` Wi-Fi/AirDrop 与 `OVX8000` 主摄。
- **Stage 3+（折叠屏进阶支线）**：一旦 `bixi` 的底层硬件（尤其是 `DSI-1` 外屏驱动、`Goodix GT9916` 外屏触控、ADSP 软霍尔铰链角读取）全部打通，即可在同仓开启 **`iPhone Duo (iPhone19,4)` iOS 27 双屏实验分支**，探索外屏独立/双屏联动与合盖自动锁屏！
