<p align="center"><img src="assets/app.png" width="80" alt="VWA 图标"></p>

# VWA 4.x（术力口工作流助手）

[English](README.md) | [简体中文](README.zh-CN.md)

面向 Windows 10/11 x64 的开源免费一站式歌声合成工作台：拖入一首歌，顺序完成人声分轨与 15 秒对比试听、扒谱写词、逐句调音与 `commonnote` 剪贴板互通、多轨合唱修音、16+ 格式工程互转、16 轨原生混音与 REAPER `.rpp` 导出、离线 JIZURA / 一图流 PV 交付与投稿资料整理。

## 快速开始

1. **启动软件**：保持程序目录内 `VWA.exe` 与配套目录（`dependencies`、`runtime/qt6`、`models`、`assets`、`components`、`vendor`）完整相邻，双击 **`VWA.exe`** 启动。
2. **准备工作流**：拖入本地音频/视频或粘贴 B 站 BV 号/链接，选择演唱语言（支持**普通话 / 粤语 / 日语 / 英语**）与目标工程格式，点击**开始准备**即可分轨、扒谱并导出工程；双轨分轨支持 4 档串音修复策略切换（0 模型重算）与 15 秒响度匹配对比试听，完成后可一键发送到 **TuneLab** / **ACE Studio**。
3. **调音与 16+ 格式互转**：在**虚拟歌手调音**打开任务工程或本地 `SVP`（SV1 / SV2）、`USTX`、`VPR`/`VPRX`、`VSQX`、`ACEP`、`UFData`、`TLPX` 等，支持一键灌词、中文转拼音与 `commonnote` 剪贴板复制/粘贴（绝不覆盖原文件）；跨编辑器转换请使用**格式互转**（支持 **ACE Studio 音高线直接桥接导入** 与 LRC/SRT 导出）。
4. **修音与 16 轨实时混音**：在**人声修音**对照参考谱逐句精修（仅用虚拟歌手可在设置中随时隐藏此入口），再进入**混音**（内置纯 MIT 原生 16 轨实时混音核心，**无需安装外部插件**）完成 EQ、去齿音、压缩、混响、±30 秒自动对齐与频谱试听，支持导出 Mixdown WAV 或 **REAPER `.rpp`** 多轨工程。
5. **PV、视频合成与交付**：支持离线 **JIZURA** 动态文字 PV、16:9 / 9:16 曲绘一图流 PV 与常规音视频偏移合成，并在**交付**整理封面与平台文案，最后手动确认发布。

> 按 `Ctrl+K` 唤出全局快捷命令，按 `Ctrl+/` 查看快捷键；直接把音视频或工程文件拖进窗口即可自动跳转对应工作区。

## 版本与包型说明

- **⭐ 一键安装与升级助手（`VWA-Setup-<版本>-x64.exe`）**：推荐从[发布页](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)下载，图形化自选 **Core 轻量版** 或 **Full 完整版**，自动国内魔搭镜像加速、断点续传并校验解压；指向真正的旧版 VWA 根目录即可原地升级并保留 `VWA.old-<进程号>` 安全备份。
- **Core 轻量便携版（`VWA-Windows-x64-Core.zip`，约 512 MB）**：完整工作台开箱可用，中/粤/英/日语言包与新一代三轨分离、去混响分析等大模型可在应用内**模型与组件**按需一键补装。
- **Full 完整便携版（`VWA-Windows-x64.zip.001`～`.003` + `portable-metadata-full.json` + `Merge-PortableParts.ps1`，合并约 4.67 GB）**：开箱内置全套核心识别与基础运行库，离线解压即用。

> GitHub 自动生成的 Source code 源码包与增量更新包（`VWA-Program-Update.zip`）均不含完整运行库，不能直接当作完整绿色包单独解压启动。

## 显卡加速、模型与下载源

- **不挑显卡**：自动识别 NVIDIA（CUDA / DirectML）、AMD / Intel（WebGPU / DirectML）与纯 CPU 运行；可在**设置 → 硬件与引擎**自由切换。
- **按需扩展模型**：在**模型与组件**中可按语言包和分离能力一键补齐（如 Mel-Band RoFormer 三轨高精度分离、BS-RoFormer WebGPU、FoxJoy 分析专用去混响等）。
- **外观与多语言**：支持全新液态玻璃界面、浅/深色自适应以及简体中文 / English / 日本語随时切换。
- **下载加速**：默认优先走已校验的国内魔搭镜像，可在设置或组件页切换线路，详见[下载来源](docs/DownloadSources.zh-CN.md)与[简易混音说明](docs/SimpleMixingComponent.zh-CN.md)。

## 更新、反馈与排错

- **v4.x 旧版升级至最新版**：直接在应用内 **设置 → 更新与关于 → 检查更新** 即可一键增量热更（约 3.5 MB），安装后自动执行健康校验并在异常时自动回滚，无需重下完整包。
- **旧主版本 / 内测版升级**：关闭旧版 VWA，运行 **`VWA-Setup-<版本>-x64.exe`** 并指向真正的旧版根目录（顶层需含 `VWA.exe` / `BVWA.exe` 或有效 `version.json`）即可原地升级，完整迁移 `jobs/`、个人设置、预设库、账号会话与已下载模型，并将旧程序及未迁移文件保留在 `VWA.old-<进程号>` 安全备份中（确认新版正常后可手动删除）。
- **可选 Agent / MCP**：兼容宿主可通过 [MCP 配置脚本](tools/Setup-AgentMCP.ps1) 接入本地 MCP 工具。
- **故障排查与交流**：启动异常请查看程序目录 `launcher.log`；遇到处理报错请在应用内点击右上角常驻的 **本机诊断** 按钮导出脱敏诊断包（`.zip`）或复制 AI 排障提示词。用户 QQ 交流群：**`490619616`**。

项目原创代码采用 [MIT 许可](LICENSE)，第三方组件与模型许可详见[授权说明](THIRD_PARTY_NOTICES.zh-CN.md)。[项目仓库](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant)。
