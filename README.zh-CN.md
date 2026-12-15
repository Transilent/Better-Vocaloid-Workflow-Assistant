<p align="center">
  <img src="assets/app.png" width="84" alt="VWA 图标">
</p>

<h1 align="center">VWA · 术力口工作流助手</h1>

<p align="center">
  <strong>一首歌到投稿成品，Windows 开源免费的一站式歌声合成工作台</strong><br>
  人声分轨 · 扒谱写词 · 逐句调音 · 合唱修音 · 12 格式互转 · 16 轨混音 · 视频交付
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
  <img src="https://img.shields.io/badge/QQ%E4%BA%A4%E6%B5%81%E7%BE%A4-490619616-12B7F5" alt="QQ Group 490619616">
</p>

<p align="center">
  <a href="README.md">English</a> ·
  <strong>简体中文</strong> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>立即下载 v4.0.2</strong></a> ·
  <a href="docs/UserGuide.zh-CN.md">使用指南</a> ·
  <a href="docs/ChorusWorkspace.zh-CN.md">合唱修音</a> ·
  <a href="CHANGELOG.md">更新日志</a> ·
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose">问题反馈</a>
</p>

---

## 为什么选择 VWA？

- **告别在七八个软件间来回倒腾**：拖入一首歌（或贴入 B 站链接），自动完成人声/和声/伴奏分离、扒谱写词、调音修音、多轨混音、视频对齐合成与投稿资料整理，全流程在一个工作台内无缝衔接。
- **真正跨声库生态，12 种工程安全互通**：支持 Synthesizer V（SV1 & SV2）、OpenUtau（USTX）、VOCALOID（VPR/VSQX）、ACE Studio（ACEP/UFData 与音高线直接导入）、MIDI 等 12 种格式，编辑与互转**绝不覆盖原文件**。
- **开箱即用，开源免费，不挑显卡**：无需手动装 Python 或复杂依赖；N 卡、A 卡、Intel 核显和纯 CPU 都能顺畅运行；内置国内镜像加速，下包下模型不再卡死。

---

## v4.0 最大亮点

- **分轨更干净、扒谱音高更像真人调教**
  - 新增新一代三轨高精度分离（一次拆清主唱、和声与伴奏），支持跨厂商显卡加速；
  - 音高分析全面重构，大幅消除以往的音高下陷、强平与奇怪尖刺，并新增「分析专用去混响」（只净化扒谱音高，绝不损伤导出的干声）；
  - 正式支持**普通话 / 粤语 / 日语 / 英语**歌词识别，内置自动测速、干声体检与调音页交互式音符核对，出谱后一眼修完问题音符。
- **内置 16 轨实时混音台，零插件开箱即用**
  - 全新自研原生混音核心，彻底告别旧版外部插件依赖，响应速度大幅提升；
  - 拖入干声与伴奏即可实时调节音量、声像、对齐偏移、4 段 EQ、去齿音、压缩与混响，支持 A/B 响度匹配对比与实时频谱。
- **全新液态玻璃界面 & 更顺手的创作体验**
  - 通透轻盈的液态玻璃视觉层次与浅/深色自适应，支持中/英/日三语界面随时切换；
  - 调音、合唱修音与 12 格式互转深度打通（新增 **ACE Studio 音高线直接桥接导入**），随时按 `Ctrl+K` 唤出快捷命令、直接拖入任意音视频或工程文件即可开工。
- **更轻更快的一键安装与无损升级**
  - 精简超 150 MB 冗余运行库，Full 完整版比上代还更轻；
  - 全新三合一安装助手 `VWA-Setup-4.0.2-x64.exe` 自动走国内镜像高速下载，支持 **Core 轻量版**与 **Full 完整版**自由选择，老版本可原地升级并保留旧程序及未迁移文件作为安全备份（确认新版正常后可手动删除备份），v4.0.x 用户可在应用内一键增量热更。

---

## 下载与升级

前往 [**VWA v4.0.2 发布页**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest)（国内用户优先使用发布页提供的魔搭镜像直链或 `VWA-Setup` 自动加速）：

- **⭐ 推荐：一键安装与升级助手 — `VWA-Setup-4.0.2-x64.exe`**
  - 双击运行，在界面中选择 **Core 轻量版**（约 512 MB，开箱可用，大体积语言/分离模型按需一键补装）或 **Full 完整版**（约 4.67 GB，开箱内置全套中/粤/英/日模型）；
  - 自动国内镜像竞速、断点续传与完整性校验，免手动合并分卷。
- **绿色便携版（解压即用）**
  - **Core 轻量版**：下载单个 `VWA-Windows-x64-Core.zip`，解压后双击 `VWA.exe`；
  - **Full 完整版**：下载 `VWA-Windows-x64.zip.001`～`.003`、`portable-metadata-full.json` 与 `Merge-PortableParts.ps1` 放同一目录，运行 `powershell -NoProfile -ExecutionPolicy Bypass -File .\Merge-PortableParts.ps1` 合并解压。
- **从 v4.0.0 / v4.0.1 升级**：直接在应用内 **设置 → 更新与关于 → 检查更新** 即可一键增量热更（约 3.5 MB），无需重下完整包。
- **从 v3.0.0 / v4.0.0 内测版 / 更早版本升级**
  - 关闭旧版 VWA，运行 **`VWA-Setup-4.0.2-x64.exe`** 并指向**真正的旧版 VWA 根目录**即可原地升级：该目录顶层必须含有 `VWA.exe` / `BVWA.exe` 或有效的 `version.json`。只装着旧版的父目录、或其它无关的非空目录会被拒绝且原目录不作任何修改；也可以安装到新目录后使用安装器「离线数据与模型迁移」页签迁入；
  - 任务工程、个人设置、自定义输出路径、预设库、账号会话与已下载模型会迁移到新安装。旧版程序、未知文件及同名冲突而被跳过的文件会保留在旁边作为 `VWA.old-<进程号>` 安全备份；请先验证新版正常，确认不再需要后手动删除该备份。已迁移用户数据不会在备份中重复保留，因此它不是可单独使用的完整旧版快照。

> 仅支持 Windows 10 / 11 x64；声库合成需自行准备对应的歌声合成编辑器与声库。请勿下载 GitHub 自动生成的 Source code 源码包当作安装包使用。

---

## 常用文档与社区

- **使用文档**：[完整使用指南](docs/UserGuide.zh-CN.md) · [合唱修音工作台](docs/ChorusWorkspace.zh-CN.md) · [调音工作流](docs/TuningWorkflow.zh-CN.md) · [简易混音](docs/SimpleMixingComponent.zh-CN.md) · [便携版与安装](docs/Portable.zh-CN.md) · [下载源加速](docs/DownloadSources.zh-CN.md) · [更新日志](CHANGELOG.md)
- **交流与反馈**：QQ 交流群 **`490619616`** ｜ [GitHub Issues 反馈问题](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose)（建议在应用内 **设置 → 更新与关于 → 复制环境摘要** 一键附带已脱敏的诊断信息）

---

## 致谢与许可

衷心感谢所有开源上游项目与社区贡献者：

- **核心技术与模型**：[Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi)（含 GAME / RMVPE / RomajiASR / TiFA / kashi-g2p / llama.cpp）、[LibreSVIP](https://github.com/SoulMelody/LibreSVIP)、[Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch)、[SwiftF0](https://github.com/lars76/swift-f0)、[UVR](https://github.com/Anjok07/ultimatevocalremovergui) / [UVR 模型库](https://github.com/TRvlvr/model_repo)、[Pymss](https://github.com/pymss-project/pymss) / [becruily BS-RoFormer](https://huggingface.co/becruily/bs-roformer-karaoke)、[PyWORLD / WORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder)、[FFmpeg / Jellyfin](https://github.com/jellyfin/jellyfin-ffmpeg)、[yt-dlp](https://github.com/yt-dlp/yt-dlp)、[ONNX Runtime](https://github.com/microsoft/onnxruntime)、[Qt Quick / PySide6](https://doc.qt.io/qtforpython-6.10/)。
- **特别致谢**：[@reqiqiu111](https://github.com/reqiqiu111)（[ACE Studio CLI 音高桥接](https://github.com/reqiqiu111/ace-studio-ufdata-pitch-importer)与 ACEP2 锚点解析 [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42)）、[@AU-ki](https://github.com/AU-ki)（BS-RoFormer ONNX 导出与跨厂商 WebGPU 验证）、[CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces) 与 [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass)（液态玻璃光学着色与弹簧动力学参考）、[Pymss Studio](https://github.com/pymss-project/pymss-studio)（界面布局参考）。

VWA 原创代码采用 [MIT 许可证](LICENSE)；第三方组件、运行库与模型权重遵循各自原许可，详见[第三方说明](THIRD_PARTY_NOTICES.zh-CN.md)与[运行库源码声明](docs/ThirdPartyRuntime.md)。
