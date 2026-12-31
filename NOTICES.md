# 第三方开源组件与版权声明 (Third-Party Notices)

本仓库（`Akenari011/bixi-ios`）顶层的原创脚本、配置、只读诊断工具、叠加补丁与文档采用 MIT 许可证。
构建过程中拉取或参考的上游开源组件各自保留其原有版权与许可证：

1. **Apple XNU (`apple-oss-distributions/xnu`, `xnu-12377.121.6`)**
   - 许可证：Apple Public Source License 2.0 (APSL-2.0)
   - 本项目对 XNU 与 `xnuloader` 的叠加改动作为衍生作品遵循 APSL-2.0。

2. **HackiOS 上游与 REDMI K90 (`annibale`) 移植**
   - 上游发起团队：OOSEX GANG (`oosexgang`)
   - SM8750 K90 移植参考：[iola1999/hackios-redmi-k90-annibale](https://github.com/iola1999/hackios-redmi-k90-annibale) 与 [iola1999/hackios-xnu-kernel](https://github.com/iola1999/hackios-xnu-kernel) (`k90-port`，锁定基线提交 `1ddda4fb6aae893c7ec7a99844e220931d760dad`)
   - 许可证：顶层工具 MIT，内核与 `xnuloader` APSL-2.0，其余第三方子组件按其原始许可（BSD-3-Clause-Clear / BSD-2-Clause / BSD-2-Clause-Patent / Apache-2.0）。

3. **UniXNU 生态与折叠屏参考**
   - [UniXNU/UniXNU](https://github.com/UniXNU/UniXNU)（BSD-2-Clause-Patent）
   - [none24smu/UniXNU-zeta](https://github.com/none24smu/UniXNU-zeta)（Surface Duo 2 适配 `iPhone Duo / iPhone19,4` iOS 27 双屏思路参考）
   - [lenzhang/UniXNU-xiaomipad8pro](https://github.com/lenzhang/UniXNU-xiaomipad8pro)（小米 SM8750 双 `bq27z561` + 小米 MCA 充电协议参考）

4. **Project Silicium / Mu-Silicium**
   - [Project-Silicium/Mu-Silicium](https://github.com/Project-Silicium/Mu-Silicium)（BSD-2-Clause-Patent）

5. **免责与非专有声明**
   - 本项目为独立底层技术研究项目，与 Apple Inc.、Xiaomi / REDMI 及 Qualcomm 无任何官方关联。
   - **本公开仓库与任何公开 Release 均不包含、不分发任何 Apple iOS 系统镜像/IPSW/KDK、高通/小米闭源固件或个人单机数据。**
