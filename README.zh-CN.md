<p align="center">
  <img src="assets/app.png" width="84" alt="VWA 图标">
</p>

<h1 align="center">VWA · 术力口工作流助手</h1>

<p align="center">
  <strong>面向 Windows 的开源歌声合成辅助工作台</strong><br>
  分轨扒谱与原唱注入 · 校对与快速调教 · 成品质检 · 人声修音 · 多轨混音 · PV 交付 · 工程互转 · MCP
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest">
    <img src="https://img.shields.io/github/v/release/Transilent/Better-Vocaloid-Workflow-Assistant?label=Release&color=3b6ce8" alt="Latest Release">
  </a>
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/Transilent/Better-Vocaloid-Workflow-Assistant/ci.yml?branch=main&label=CI" alt="CI Status">
  </a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6" alt="Windows x64">
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/Transilent/Better-Vocaloid-Workflow-Assistant?color=43c58e" alt="MIT License">
  </a>
  <a href="https://www.bilibili.com/video/BV1nmS3zCE4t/">
    <img src="https://img.shields.io/badge/Bilibili-%E5%AE%9E%E6%9C%BA%E6%BC%94%E7%A4%BA-FB7299?logo=bilibili&logoColor=white" alt="Bilibili 实机演示">
  </a>
  <img src="https://img.shields.io/badge/QQ%E4%BA%A4%E6%B5%81%E7%BE%A4-490619616-12B7F5" alt="QQ Group 490619616">
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <strong>简体中文</strong> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>立即下载最新版</strong></a> ·
  <a href="https://www.bilibili.com/video/BV1nmS3zCE4t/"><strong>实机演示视频</strong></a> ·
  <a href="docs/QuickStart.zh-CN.md">快速上手</a> ·
  <a href="docs/UserGuide.zh-CN.md">使用指南</a> ·
  <a href="llms.txt">AI Agent / MCP 接入</a> ·
  <a href="docs/ROADMAP.md">路线图</a> ·
  <a href="CHANGELOG.md">更新日志</a> ·
  <a href="https://vwa.transilent.dev/feedback">在线反馈</a>
</p>

---

## 这是什么？

VWA（Vocaloid Workflow Assistant）是一个以「单首歌曲」为中心组织的桌面辅助工具，用于把翻调和人声制作中常见的前后期步骤集中在同一套界面里完成。所有导出与编辑默认生成新文件，不覆盖原始音频或工程。

<p align="center">
  <img src="docs/images/manual/preparation.png" width="880" alt="VWA 准备页界面">
</p>

<p align="center">
  🎬 <strong>实机演示视频</strong>：<a href="https://www.bilibili.com/video/BV1nmS3zCE4t/">【VWA 实机演示】自动带参扒谱、修音、PV 工作台全流程（Bilibili · BV1nmS3zCE4t）</a>
</p>

> VWA 不包含商业声库与合成引擎，实际歌声合成仍需在 Synthesizer V、VOCALOID、OpenUtau、TuneLab、ACE Studio 等编辑器中完成。

---

## 主要功能

- **准备（分轨扒谱 & 已有工程注入原唱）**
  - 顶部双模式切换：**「从音频扒谱」**（拖入本地音视频或粘贴 B 站 BV 号/链接，支持多首歌排队与任意 N 轨干声导入）与 **「已有工程注入原唱」**（100% 保留已有工程音符与歌词不动，自动对齐注入原唱稀疏可手修白盒参数并输出能力协商回执）；
  - 支持主唱 / 和声 / 伴奏分离（可选单轨或双轨人声）、不可变阶段缓存与 **4 档串音修复策略**（原始分离 / 轻度串音修复 / 强化串音修复 / 保留齐唱，切换后处理 0 模型重算），内置 **15 秒响度匹配对比试听**，以及分析专用去混响（不影响导出干声）；
  - 支持自动测速、音符提取、原唱音高曲线、独立可开关的 MIDI 共享音符抑制与按格式动态筛选的唱腔参数开关（响度、气声、张力、实声比例、真假声等），保留填词标点与换行并支持**普通话 / 粤语 / 日语 / 英语**歌词识别或参考歌词对齐；
  - 完成后可直接打开输出目录，或一键发送到 **TuneLab** / **ACE Studio**。
- **校对与快速调教（三一级 Tab：核对与灌词 · 风格与导出 · 成品质检）**
  - **核对与灌词**：权威三档分句（优先网易云 YRC/LRC 时间轴 → 带标点歌词 → 换气谷兜底）、拼音工程自动空格排版与 **「挂汉字对照」**（双行展示汉字与拼音而不改动工程音符拼音）、带状 DP 汉字↔拼音逐字对照与原位翻填（最高 4096 音符）、柔和轻钢琴兜底试听（无原唱自动切轻钢琴，绝不做变调试听），以及 **`commonnote` 开放剪贴板 JSON** 跨编辑器音符复制/粘贴；
  - **风格与导出**：默认导出**稀疏可手修**原生控制点（中位数 3–6 点/音符），上方配备只读自动放大白盒曲线预览台（手绘微调默认收起按需打开），左侧支持多选乐句复选框跨句**批量套用多风格**与原地**内嵌批量蒸馏白盒风格卡**；
  - **成品质检**：导入外部编辑器渲染干声对比原唱干声，自动校准全局偏移、匹配响度与检测升降八度，按严重度定位差异乐句并提供响度匹配 A/B 试听与结合目标宿主原生通道的拟人实操建议。
- **人声修音（合唱工作台）**
  - 提供连续音高钢琴卷帘，支持人声干声的音高、节奏与响度微调、选区去爆音/拼轨及对照试听；
  - 仅使用虚拟歌手的用户可在 **设置 → 常规与外观** 随时隐藏修音入口，简化导航。
- **多轨混音**
  - 内置 16 轨实时混音台（原生音频核心，无需额外部署 VST 插件），支持音量、声像、4 段 EQ、去齿音、压缩、混响、A/B 响度匹配对比与实时频谱；
  - 支持干声与伴奏 ±30 秒自动对齐（支持参考干声或伴奏对齐）及波形拖动 / 位置微调；
  - 支持导出 **REAPER `.rpp` 多轨工程**（保留原始 WAV 相对路径、音量、声像与时间偏移，便于交接给专业 DAW 深化混音）。
- **PV 与视频交付**
  - **动态文字 PV（离线 JIZURA）**：已接入组件管理器，按需下载约 3 MB 离线组件后纯本地运行，可自动从支持的工程格式及 `.lrc`/`.srt`/`.vtt`/`.csv` 提取歌词时间轴并预载音频与封面；
  - **曲绘一图流 PV**：支持 16:9 横屏与 9:16 竖屏，叠加模糊底图、波形与 `.ass` 歌词字幕，支持常见硬件编码并可回退软件编码；
  - **常规音视频合成**：替换视频音轨、调整偏移并导出 MP4/MKV/MOV。
- **工程格式互转与生态兼容**
  - 支持读写与互转 **16+ 种常见格式**：`SVP`（SV1/SV2）、`USTX`、`VPR`、`VPRX`、`VSQX`、`ACEP`（含音高导入桥接）、`UFData`、`TLPX` / `TLP`（TuneLab）、`UST`、`SVIP`、`CCS`、`DS`、`DSPX`、`MusicXML`、`MIDI`，以及 `LRC` / `SRT` 歌词；
  - 针对 VOCALOID4 `.vsqx` 与 `.vpr`/`.vprx` 导出做了兼容性清洗与尾音时长余量处理。
- **界面、硬件与组件管理**
  - 全新 **暗色优先 Prism Frost 液态玻璃（Liquid Glass）** Qt 6 桌面界面，采用统一页面骨架、单行变形悬浮操作岛、集中模态管理（消除叠弹窗）与中 / 英 / 日三语切换；支持 `Ctrl+K` 快捷命令、`F1` / `Ctrl+/` 快捷键列表以及侧栏「使用指南」；
  - 自动识别本机算力（NVIDIA CUDA / DirectML、AMD/Intel DirectML / WebGPU 或 CPU），失败时可一键改用 CPU 重试并保留已完成分轨；
  - 内置按能力与语言分类的模型/组件管理器（含离线 JIZURA 组件），支持国内魔搭镜像下载、断点续传、完整性校验，以及 RSA-SHA256 签名校验 + 独立 WAL 原子事务更新与失败自动回滚。

---

## 下载与升级

前往 [**VWA 发布页**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)（国内用户优先使用发布页提供的魔搭镜像直链或 `VWA-Setup` 自动加速）：

- **推荐：全新安装与升级助手 — `VWA-Setup-<版本>-x64.exe`**
  - 采用 **Split Layout v2（程序 / 用户数据 / 模型组件三区分离）** 与 WAL 原子事务安装引擎：默认快速安装 **Pure Core 底座**（解压约 689 MB，完整工作台与 16+ 格式转换/调音/修音/混音/PV 开箱即用），并在安装向导第 3 步按需勾选下载 **AI 基础包（分轨 + 扒谱 + 对齐）**、**日语词包** 或 **中文词包**；
  - 支持国内魔搭镜像自动加速、断点续传、RSA-SHA256 清单验签与失败自动回滚；升级程序时无需重复下载大模型。
- **纯净核心便携包（`VWA-Core-<版本>-x64.zip`）**
  - 供手动部署或离线场景使用的 Pure Core 底座包，解压后双击 `VWA.exe` 启动，所需 AI 模型包可在软件内 **模型与组件** 按需一键补齐。
- **从 `v4.3.0` 及以上版本升级**：在应用内 **设置 → 更新与关于 → 检查更新** 即可获取经过 RSA-SHA256 验签的文件级差量更新（`VWA-Delta` / `VWA-Program-Update`），由独立事务引擎原子替换并支持自动回滚。小的新功能与修复直接发布至 `stable` 通道；大型新特性或架构变动会先在 `beta` 通道试跑。
- **从 `v4.0–v4.2.4` 或 `v3.x` 旧版升级**：关闭旧版 VWA，下载并运行 **`VWA-Setup-<版本>-x64.exe`**，指向**原旧版 VWA 根目录**（顶层需含 `VWA.exe` / `BVWA.exe` 或有效 `version.json`）即可原地无损迁移至 Split Layout v2；所有 `jobs/` 工程、设置、预设库、反馈工单、账号会话与已下载模型均会自动保留复用，未归类旧文件安全留存于 `data/migrated-unclassified/`。

> 仅支持 Windows 10 / 11 x64。请勿将 `VWA-Program-Update.zip`、`VWA-Delta-*.zip` 或 GitHub 自动生成的 Source code 源码包当作完整安装包手动解压。

---

## 面向 AI Agent 与本地 MCP 接入

VWA 提供 **跨平台纯 Python 轻量包 `vwa-mcp`**（已上架 [PyPI](https://pypi.org/project/vwa-mcp/) 与官方 MCP Registry `io.github.Transilent/vwa-mcp`，最新 `4.3.3`，支持 `uvx vwa-mcp` 零配置体验乐句检视、挂汉字对照、华语/粤语倒字协音质检、自动和声、多风格稀疏编译、乐谱体检、宿主就绪打包与 16+ 格式互转）以及 Windows 桌面完整档位（`src/vwa/mcp/server.py`，稳定 10 工具、25+ 项 `song_ops` 动作，覆盖原唱注入、风格卡蒸馏、成品质检、宿主就绪打包、人声分离扒谱、人声修音 `chorus_ops`、多轨混音导出与检查点撤销）。Claude Code、Codex、Cursor、Antigravity 等支持 MCP 的 AI 助手可直接接入。

- **面向大模型的结构化索引**：[llms.txt](llms.txt)
- **可安装的 Agent Skill 指南**：[skills/vwa-tuning/SKILL.md](skills/vwa-tuning/SKILL.md)
- **MCP 详细文档与配置示例**：[本地 Agent / MCP 文档](docs/AgentMCP.zh-CN.md) · [agent-mcp.example.json](packaging/agent-mcp.example.json)

在 VWA 安装目录执行（Windows PowerShell）：

```powershell
# 只读自检：验证便携 Python 与 MCP 握手是否正常
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Setup-AgentMCP.ps1 -AutoDetect -Check

# 输出对应客户端配置或注册命令（generic | claude-code | codex | claude-desktop | cursor | antigravity）
powershell -NoProfile -ExecutionPolicy Bypass -File .\tools\Setup-AgentMCP.ps1 -AutoDetect -Client codex -ExchangeRoot .\exchange
```

---

## 文档、社区与参与贡献

- **使用文档**：[快速上手指南](docs/QuickStart.zh-CN.md) · [完整使用指南](docs/UserGuide.zh-CN.md) · [路线图](docs/ROADMAP.md) · [本地 Agent / MCP](docs/AgentMCP.zh-CN.md) · [合唱修音工作台](docs/ChorusWorkspace.zh-CN.md) · [便携版与安装](docs/Portable.zh-CN.md) · [下载源设置](docs/DownloadSources.zh-CN.md) · [更新日志](CHANGELOG.md)
- **开发者与贡献**：想参与开发请先看 [贡献规范与推荐贡献方向](CONTRIBUTING.zh-CN.md)、[开发者快速上手指南](docs/DeveloperGuide.zh-CN.md) 与 [文档总索引](docs/README.md)。当前最欢迎社区共建的方向包括 **v4.2 真实宿主回开与成品质检反馈**、**16+ 工程格式保真与跨软件生态**、**AMD/Intel WebGPU 实机验证与 ONNX 模型评测**、**中粤人工音素金标与 v4.3 研究方向**（如华语/粤语「倒字协音」质检、声库响应先验）以及三语文档。
- **交流与反馈**：QQ 交流群 **`490619616`** ｜ [在线反馈与工单追踪](https://vwa.transilent.dev/feedback) ｜ [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose)（软件内支持直接提交带脱敏诊断包的工单并查询处理进度）

---

## 致谢与许可

感谢所有上游开源项目与社区贡献者：

- **核心技术与模型**：[Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi)、[LibreSVIP](https://github.com/SoulMelody/LibreSVIP)、[Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch)、[SwiftF0](https://github.com/lars76/swift-f0)、[UVR](https://github.com/Anjok07/ultimatevocalremovergui)、[Pymss](https://github.com/pymss-project/pymss)、[becruily BS-RoFormer](https://huggingface.co/becruily/bs-roformer-karaoke)、[JIZURA](https://github.com/852wa/JIZURA/)、[WORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder)、[FFmpeg / Jellyfin](https://github.com/jellyfin/jellyfin-ffmpeg)、[yt-dlp](https://github.com/yt-dlp/yt-dlp)、[ONNX Runtime](https://github.com/microsoft/onnxruntime)、[Qt Quick / PySide6](https://doc.qt.io/qtforpython-6.10/)。
- **特别致谢**：[@reqiqiu111](https://github.com/reqiqiu111)（ACE Studio 音高桥接与 ACEP2 锚点解析 [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42)）、[@AU-ki](https://github.com/AU-ki)（BS-RoFormer ONNX 导出与跨厂商 WebGPU 验证）、[@YaoGuangTX](https://github.com/YaoGuangTX)（**@耀光听雪**，v4.0.5→v4.1 更新器状态机修复、Windows 任务栏提醒策略 [#44](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/44) 与异步导航/UI 稳定化 [#43](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/43)）、**@茉茶旷世奇才**（GAME 8 步与模式自适应解码阈值、RMVPE 释放尾音/能量谷重起音检测、N 轨干声导入与角色归类及带状 DP 歌词对照/原位翻填设计贡献）、[CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces) 与 [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass)（液态玻璃着色参考）、[Pymss Studio](https://github.com/pymss-project/pymss-studio)（界面布局参考）。

VWA 原创代码采用 [MIT 许可证](LICENSE)；第三方组件、运行库与模型权重遵循各自原许可，详见 [第三方说明](THIRD_PARTY_NOTICES.zh-CN.md) 与 [运行库源码声明](docs/ThirdPartyRuntime.md)。
