<p align="center">
  <img src="assets/app.png" width="84" alt="VWA 图标">
</p>

<h1 align="center">VWA · 术力口工作流助手</h1>

<p align="center">
  <strong>面向 Windows 的全链路歌声合成桌面工作台</strong><br>
  串联歌曲准备 · 逐句调音 · 多轨合唱修音 · 12 格式工程互转 · 16 轨原生混音 · 视频合成与投稿资料整理
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest">
    <img src="https://img.shields.io/github/v/release/Transilent/Better-Vocaloid-Workflow-Assistant?label=Release&color=3b6ce8" alt="Latest Release">
  </a>
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/Transilent/Better-Vocaloid-Workflow-Assistant/ci.yml?branch=main&label=CI" alt="CI Status">
  </a>
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/actions/workflows/codeql.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/Transilent/Better-Vocaloid-Workflow-Assistant/codeql.yml?branch=main&label=CodeQL" alt="CodeQL">
  </a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6" alt="Windows x64">
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/Transilent/Better-Vocaloid-Workflow-Assistant?color=43c58e" alt="MIT License">
  </a>
  <img src="https://img.shields.io/badge/QQ%E4%BA%A4%E6%B5%81%E7%BE%A4-490619616-12B7F5" alt="QQ Group 490619616">
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <strong>简体中文</strong> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>立即下载 v4.0.0</strong></a> ·
  <a href="docs/UserGuide.zh-CN.md">使用指南</a> ·
  <a href="docs/ChorusWorkspace.zh-CN.md">合唱修音工作台</a> ·
  <a href="CHANGELOG.md">更新日志</a> ·
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose">问题反馈</a>
</p>

---

## 目录

- [v4.0 核心更新](#v40-核心更新)
- [功能与工作区一览](#功能与工作区一览)
- [下载与安装](#下载与安装)
- [旧版本升级](#旧版本升级)
- [快速上手](#快速上手)
- [硬件与 GPU 加速支持](#硬件与-gpu-加速支持)
- [文档导航](#文档导航)
- [社区支持与反馈](#社区支持与反馈)
- [项目致谢与许可证](#项目致谢与许可证)

---

## v4.0 核心更新

- **纯 MIT C++17 原生 5 槽混音核（零 GPL 外部依赖）**：内置 `vwa_mixdown_core.dll`（纯 MIT 许可）原生实现去齿音、4 段 EQ、门限、压缩、混响与真峰值限幅，实时处理性能 **25x+** 领先参考实现，开箱即用无需额外安装 Pedalboard，同时具备自动科学回退保护。
- **新一代人声分离与音高精修管线**：可选 **Mel-Band RoFormer Duality+KARA2** 三轨高精度分离（Apache-2.0，支持 WebGPU / CPU 自动回退）、**SwiftF0 + RMVPE** 联合音高提取与尖刺抑制、**FoxJoy Reverb_HQ** 非破坏分析专用去混响、**粤语**准备识别工作流、自动测速（Auto-BPM）与干声体检，以及调音页交互式音符核对。
- **Studio A + Liquid Glass 原生桌面体验（Qt 6.10.3）**：引入基于 `CNDY1390/liquid-glass-surfaces` 与 `Kyant0/AndroidLiquidGlass` 适配的 Qt Quick 6 液态玻璃光学表面与弹簧动力学（支持软件渲染自动降级）、原生 `Win32FramelessHost`（Aero Snap / DPI 适配）、全编辑器 `QUndoStack` 撤销重做、`pageActive` 休眠保活与 8 领域模块化中／英／日三语。
- **统一安装与维护助手（`VWA-Setup-4.0.0-x64.exe`）与瘦身便携版**：合一在线安装、零拷贝原地覆盖升级（事务回滚保护）与旧版数据／全模型离线迁移；精简超过 150 MiB 冗余运行库依赖，所有核心与可选模型均已配置不可变提交哈希的 ModelScope 国内镜像。
- **后端可靠性、多轨修音与 12 格式安全互转**：全链路 `Win32JobObject` 托管退出、双代 `.bak` 原子持久化恢复、SQLite WAL 预设索引、安全 XML 解析（优先 `lxml` + 有界 `expat`）、Signalsmith Stretch 高保真合唱修音，以及 12 种歌声合成工程（含 **ACE Studio CLI 音高桥接**与新版 ACEP2 锚点解析）无损互转。

---

## 功能与工作区一览

| 工作区 | 核心能力 |
| --- | --- |
| **准备工作流** | 导入本地音频或 B站 BV 号／链接（支持批量队列与安全暂停续跑），分离主唱、和声与伴奏（内置 MDX、Mel-Band RoFormer Duality+KARA2、BS-RoFormer ONNX/PyTorch），识别中／粤／日／英歌词与音符，自动测速、干声体检与可选分析专用去混响，导出 MIDI、USTX、VSQX、VPR、ACEP、UFData 或 SVP（SV1 / SV2）。 |
| **调音工作流** | 打开任务工程或导入 SVP／SV2（支持 `version: 203+` 独立音符组）、USTX、VPR、VSQX、ACEP、UFData；内置交互式音符核对清单、按歌词定位、音符与词编修、手绘音高、参考人声映射、实测声库校准与戏腔实验层，另存独立工程不覆写源文件。 |
| **修音与合唱工作台** | 面向多轨人声干声的修音与合唱对齐：对照参考 MIDI 逐句复核、手绘音高、音节力度调节、Signalsmith Stretch 原生高保真连续变调试听与分轨干声交付。详见[合唱工作台说明](docs/ChorusWorkspace.zh-CN.md)。 |
| **工程格式互转** | 独立安全转换 12 种歌声合成工程格式，支持轨拆分、转换后回读体检、ACE Studio CLI 音高桥接与时间轴 LRC／SRT 歌词导出。 |
| **简易混音** | 最高 16 轨原生实时 PCM 混音台（内置 MIT `vwa_mixdown_core.dll`），支持音量、声像、静音／独奏、时间对齐、独立混响返回、共享人声总线 EQ／去齿音／压限、A/B 响度匹配试听与 WASAPI 设备热插拔恢复。 |
| **合成视频** | 将原视频或静态封面图与导出 Mixdown 合成，支持自动对齐、手动偏移、对齐片段试听与可选响度处理。 |
| **发布** | 整理封面、标题、简介、STAFF 署名与平台文案；B站支持辅助上传，小红书提供本地发布包、一键复制与 AI 内容声明核对，由用户在官方端手动确认发布。 |
| **历史工程与结果** | SQLite 任务索引支持搜索、筛选、断点续跑、参数重做、自定义任务目录、文件血缘校验、日志与隐私脱敏的本机诊断摘要导出。 |
| **模型与组件** | 按语言包与能力分类一键下齐中／粤／英 Qwen3-ASR（含按需补齐的 Qwen 运行库）、Mel-Band RoFormer Duality+KARA2、BS-RoFormer ONNX/PyTorch、FoxJoy 分析去混响与基础核心组件，支持 ModelScope 国内镜像优先、SHA-256 校验与实时进度。 |
| **设置与支持** | 浅色／深色主题、液态玻璃／月光玻璃／纯色材质、中／英／日界面语言、界面缩放、[本机预设库](docs/PresetLibrary.zh-CN.md)、缓存扫描清理与正式版／内测版双渠道在线更新。 |
| **Agent／MCP（可选）** | 独立可选安装的技术预览，向兼容宿主暴露 8 个创作与诊断工具，不提供任意命令执行器。详见[MCP 配置脚本](tools/Setup-AgentMCP.ps1)。 |

> **效率快捷键**：在桌面窗口任意位置按 `Ctrl+K` 唤出全局快捷命令面板，按 `Ctrl+/` 查看完整快捷键速查；直接拖入音频、视频或工程文件即可自动路由至对应工作区。

---

## 下载与安装

前往 [**VWA v4.0.0 正式发布页**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest) 选择适合你的安装方式（均原生支持简体中文、英语、日语界面，界面语言与歌词识别语言分开设置）：

| 方式 | 推荐人群 | 下载内容 | 特点 |
| --- | --- | --- | --- |
| **⭐ 统一安装与维护助手（推荐）** | 新用户 & 任意旧版本覆盖升级 / 迁移 | `VWA-Setup-4.0.0-x64.exe`（轻量单文件） | Windows 10/11 零依赖引导程序；图形界面自选 **Core 轻量版 / Full 完整版** 与安装目录，优先走 **ModelScope 国内镜像** 竞速与多线程断点续传，覆盖升级与离线迁移自动无损保留个人数据与已下载模型。 |
| **绿色便携版 · Core 轻量版** | 轻快下载 / 按需选装模型 / 从 v3.0.0 迁移旧模型 | `VWA-Windows-x64-Core.zip`（单文件） | 包含全部桌面工作台、Qt 6.10.3、内置 MIT 原生混音核与基础运行库；大体积 AI 模型可在首次使用或「模型与组件」页按语言／能力一键下齐，或从旧版无损迁入。 |
| **绿色便携版 · Full 完整版** | 离线部署 / 开箱即用全量模型 | `VWA-Windows-x64.zip.001`～分卷 + `portable-metadata-full.json` + `Merge-PortableParts.ps1` | 开箱包含中／粤／英 Qwen3-ASR 权重及运行库、基础分离与扒谱模型与全部运行库，解压即用，移动文件夹不依赖注册表。 |

> **注意**：GitHub 自动生成的 **Source code** 源码包，以及 `VWA-Program-Update.zip`、`VWA-App-Update-*.zip`、`VWA-Runtime-Upgrade-*.zip` 等更新包均**不是**完整安装包，请勿手工解压覆盖。

### 方式一：使用 `VWA-Setup-4.0.0-x64.exe`（最省心）

1. 下载并双击运行 **`VWA-Setup-4.0.0-x64.exe`**。
2. 选择 **Core 轻量版** 或 **Full 完整版**，指定安装目录（建议较短可写路径如 `D:\Apps\VWA`；若指向已有旧版 VWA 目录会自动启用零拷贝原地覆盖升级并保留个人数据与模型）。
3. 点击**开始下载并安装**，等待自动竞速下载、SHA-256 校验并解压完成即可启动。

### 方式二：手动使用绿色便携版

- **Core 轻量版**：下载 `VWA-Windows-x64-Core.zip` 直接完整解压，进入 `VWA` 文件夹双击 **`VWA.exe`**。
- **Full 完整版**：将全部分卷 `VWA-Windows-x64.zip.001`…、`portable-metadata-full.json`、`Merge-PortableParts.ps1` 放在同一文件夹，在该目录打开 PowerShell 运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Merge-PortableParts.ps1
```

脚本校验全部分卷并生成 `VWA-Windows-x64.zip`，完整解压后进入 `VWA` 文件夹运行 **`VWA.exe`**。所有发布附件均可通过 `SHA256SUMS.txt` 核对完整性。

---

## 旧版本升级

| 当前已安装版本 | 推荐升级方式 | 个人数据与模型保留 |
| --- | --- | --- |
| **`v3.0.0`** | 下载 **`VWA-Setup-4.0.0-x64.exe`**，指向现有 v3.0.0 目录执行**原地覆盖升级**（或在全新目录安装后点击内置离线迁移导入旧目录）。 | 自动保留并升级 `config.json`（含原任务输出目录与外观设置）、`jobs/`、`user-presets/`、`cache/accounts/`、`cache/tuning-sessions/`、`publish-packages/`、`dependencies/optional/` 与全部已下载模型；失败自动事务回滚。 |
| **`v4.0.0-beta.1` ～ `beta.5`** | 推荐使用 **`VWA-Setup-4.0.0-x64.exe`** 指向原目录一键覆盖升级到正式版（`beta.5` 亦可在设置页直接检查更新）。 | 完整保留全部配置、任务、预设、账号会话与已下载模型（含 WebGPU 运行库与 Duality+KARA2 权重）。 |
| **`v0.3.x` ～ `v2.1.0`** | 下载 **`VWA-Setup-4.0.0-x64.exe`** 执行无损覆盖升级或新目录离线迁移。 | 自动无损保留个人设置、任务工程、预设库与模型权重。 |

> 升级前请先关闭正在运行的 VWA，并备份仍在外部声库编辑器中打开的工程文件。

---

## 快速上手

1. **歌曲准备**：在**准备工作流**拖入本地歌曲或粘贴 B站 BV 号／链接，点击**准备方案**按本机硬件一键选择配置（或自定义分离引擎、歌词语言与输出目录），点击开始即可生成分轨音频、MIDI 与编辑器工程。
2. **调音与互转**：在**调音工作流**打开任务工程或本地 SVP／SV2／USTX／VPR／VSQX／ACEP／UFData，利用交互式核对清单修剪音符、编辑风格或音高曲线，另存候选后在对应声库编辑器中合成干声；跨平台转换工程或对接 ACE Studio 音高线时，直接使用**格式互转**。
3. **修音与混音**：在**修音与合唱工作台**对多轨人声干声逐句精修，再进入**简易混音**（最高 16 轨原生 MIT 混音核）完成音量、EQ、去齿音、压缩与混响实时试听并导出 Mixdown。
4. **合成视频与发布**：在**交付**页合成视频与 Mixdown、整理封面与署名，在平台页面核对后手动发布。

---

## 硬件与 GPU 加速支持

- **运行环境**：Windows 10 / 11 x64，便携包与安装器均自带独立 Python 3.12 与 Qt 6.10.3 运行库，无需本机预装 Python。声库合成需自行准备对应编辑器与声库。
- **显卡与后端建议**：

| 显卡类型 | 推荐推理后端 | 说明 |
| --- | --- | --- |
| **NVIDIA / AMD / Intel 独立显卡** | 基础 DirectML + 可选 **Mel-Band RoFormer Duality+KARA2 (ONNX WebGPU)** | 跨厂商原生 WebGPU 加速三轨分离（FP16），显著提升人声与和声分离质量；NVIDIA 用户亦可选用旧版 PyTorch CUDA BS-RoFormer。 |
| **核显 / 显存受限设备（≤8 GB）** | 基础 DirectML + 可选 **Duality+KARA2** 或 **BS-RoFormer ONNX `10s FP16`** | WebGPU 自动跳过软件渲染器，遇到显存不足（OOM）或驱动超时（TDR）时自动安全回退 CPU 完成分离，不中断任务。 |
| **纯 CPU / 远程桌面 / 无 GPU 环境** | CPU 模式 + 软件渲染自适应 | 图形界面自动检测软件渲染后端并关闭 GPU 着色器特效；所有分离、音高与混音链路均支持纯 CPU 完整运行。 |

---

## 文档导航

| 分类 | 文档 |
| --- | --- |
| **新手与日常使用** | [完整使用指南](docs/UserGuide.zh-CN.md) · [便携版与安装说明](docs/Portable.zh-CN.md) · [启动引导与教程](docs/StartupExperience.zh-CN.md) · [本机预设库](docs/PresetLibrary.zh-CN.md) |
| **核心工作流专题** | [调音工作流与工程边界](docs/TuningWorkflow.zh-CN.md) · [修音与合唱工作台](docs/ChorusWorkspace.zh-CN.md) · [简易混音说明](docs/SimpleMixingComponent.zh-CN.md) · [实时试听说明](docs/RealtimeAudition.zh-CN.md) · [风格预设与戏腔](docs/StylePresets.zh-CN.md) |
| **模型、网络与更新** | [下载来源与镜像加速](docs/DownloadSources.zh-CN.md) · [AMD 显卡与 WebGPU 适配](docs/AmdGpuAdaptation.zh-CN.md) · [更新协议与兼容性](docs/UpdateProtocol.zh-CN.md) · [界面语言说明](docs/InterfaceLanguages.zh-CN.md) |
| **进阶与开发** | [MCP 配置脚本](tools/Setup-AgentMCP.ps1) · [系统架构](docs/Architecture.zh-CN.md) · [开发者指南](docs/DeveloperGuide.zh-CN.md) · [贡献规范](CONTRIBUTING.zh-CN.md) · [安全策略](SECURITY.md) |

---

## 社区支持与反馈

- **用户交流群：QQ 群 `490619616`**（日常使用交流、经验分享与简短答疑）
- **问题反馈与功能建议**：前往 [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose)（提交前建议先在应用内点击 **设置 → 更新与关于 → 复制环境摘要**，诊断摘要会自动脱敏个人用户名与私有路径，并请按[支持说明](.github/SUPPORT.md)核对隐私信息）

---

## 项目致谢与许可证

感谢以下开源项目、模型作者与社区贡献者：

| 项目 / 贡献者 | 在 VWA 中的用途 |
| --- | --- |
| [Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi) | 音符识别与中／粤／日／英歌词对齐。 |
| [LibreSVIP](https://github.com/SoulMelody/LibreSVIP) | 多格式歌声合成工程读写与互转。 |
| [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch) | 合唱修音工作台原生高保真连续变调与共振峰保留（MIT）。 |
| [SwiftF0](https://github.com/lars76/swift-f0) | 快速高精度基频提取与联合音高尖刺抑制（MIT）。 |
| [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui)／[UVR 模型仓库](https://github.com/TRvlvr/model_repo) | MDX 人声分离、FoxJoy 分析去混响模型权重与参数。 |
| [Mel-Band RoFormer Duality+KARA2](https://huggingface.co/datasets/Transilent/vwa-release-mirror)／[Pymss](https://github.com/pymss-project/pymss)／[becruily BS-RoFormer karaoke](https://huggingface.co/becruily/bs-roformer-karaoke) | 可选高精度主唱／和声／伴奏分离模型与引擎。 |
| [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces)／[Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) | Qt Quick 6 液态玻璃光学着色器与弹簧动力学设计灵感与数学实现参考（Apache-2.0）。 |
| [@reqiqiu111](https://github.com/reqiqiu111) | [ACE Studio CLI 音高桥接](https://github.com/reqiqiu111/ace-studio-ufdata-pitch-importer) · UFData 音高线导出与回读校验、新版 ACEP2 音高锚点解析。 [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42) |
| [@AU-ki](https://github.com/AU-ki) | BS-RoFormer ONNX 导出脚本（`tools/export_roformer_onnx.py`）与跨厂商 WebGPU 验证（RX 9070 XT、Arc 130V、RTX 2080Ti 等）。 |
| [Pymss Studio](https://github.com/pymss-project/pymss-studio) | 界面及模型管理设计参考。 |
| [PyWORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder)／[WORLD](https://github.com/mmorise/World) | 参考演唱声学分析。 |
| [163MusicLyrics](https://github.com/jitwxs/163MusicLyrics) | 歌词查询行为参考。 |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | 媒体下载。 |
| [FFmpeg](https://ffmpeg.org/)／[Jellyfin FFmpeg](https://github.com/jellyfin/jellyfin-ffmpeg) | 音视频处理。 |
| [Playwright for Python](https://github.com/microsoft/playwright-python) | 浏览器登录与上传辅助。 |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime)／[PyTorch](https://pytorch.org/) | 模型推理运行库（DirectML / WebGPU / CUDA / CPU）。 |
| [Qt Quick 与 PySide6](https://doc.qt.io/qtforpython-6.10/) | 桌面界面框架。 |
| [NumPy](https://numpy.org/)、[SciPy](https://scipy.org/)、[librosa](https://librosa.org/)、[SoundFile](https://github.com/bastibe/python-soundfile)、[Mido](https://github.com/mido/mido)、[Pillow](https://python-pillow.org/) | 数值、音频、MIDI 与图像处理。 |

所集成的 Vocal2Midi 流程还使用 [GAME](https://github.com/openvpi/GAME)、[HubertFA](https://github.com/wolfgitpr/HubertFA)、[LyricFA](https://github.com/wolfgitpr/LyricFA)、[RomajiASR](https://github.com/Xiantaidu/RomajiASR)、[llama.cpp](https://github.com/ggml-org/llama.cpp) 及相关语音和音高模型，更多致谢见[上游说明](dependencies/vocal2midi2/ACKNOWLEDGEMENTS.md)。

- **许可证**：VWA 原创代码（含原生 C++17 `vwa_mixdown_core.dll`）采用 [MIT 许可证](LICENSE)。第三方代码、运行库与模型权重分别保留其原有许可证与声明，详见[第三方说明](THIRD_PARTY_NOTICES.zh-CN.md)与 [v4.0.0 运行库许可及对应源码说明](docs/ThirdPartyRuntime.md)。
