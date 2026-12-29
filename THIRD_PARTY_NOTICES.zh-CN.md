# 第三方说明

[English](THIRD_PARTY_NOTICES.md) | [简体中文](THIRD_PARTY_NOTICES.zh-CN.md) | [README](README.zh-CN.md)

便携包含第三方组件和模型，各自的许可证与声明仍适用。项目名称不改变其归属或授权；助手原创代码（含内置 C++17 `vwa_mixdown_core.dll`）采用 MIT；第三方代码与权重的授权仍分别适用。

| 组件 | 来源与声明 |
| --- | --- |
| Vocal2Midi | [上游项目](https://github.com/Xiantaidu/Vocal2Midi)，Apache-2.0；保留 `dependencies/vocal2midi2/LICENSE` 与 `ACKNOWLEDGEMENTS.md` |
| Qwen3-ASR-1.7B | [原始模型卡](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/blob/b188e100bd85038c06d2812d24a39776eba774ca/README.md)声明 Apache-2.0；随包的 `dependencies/vocal2midi2/LICENSE` 也包含该许可全文。ONNX/GGUF 文件来自[固定版本分发源](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c)，其模型元数据声明 MIT 且快照内无额外独立声明文件；各文件摘要固定记录在 `components/runtime-features.json`。 |
| MDX 分离与分析去混响模型 | [UVR 模型发布](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models)、[模型参数](https://github.com/TRvlvr/application_data)（含 `UVR-MDX-NET-Inst_HQ_3.onnx`、`UVR_MDXNET_KARA_2.onnx` 及可选分析专用 `Reverb_HQ_By_FoxJoy.onnx`）；模型授权与助手代码不同 |
| 可选 Mel-Band RoFormer Duality+KARA2（ONNX） | Apache-2.0；三轨 FP16 ONNX 分离权重与外部数据按 SHA-256 固定记录在 `components/roformer-onnx.json` 与 `components/catalog.json` |
| 可选 BS-RoFormer 模型 | [becruily/bs-roformer-karaoke](https://huggingface.co/becruily/bs-roformer-karaoke) 的原权重与配置；版本、哈希见 `components/roformer.json` 与 `components/roformer-onnx.json`；模型授权独立适用 |
| 可选 ONNX Runtime WebGPU 1.27.0 | [microsoft/onnxruntime](https://github.com/microsoft/onnxruntime)，MIT；用于隔离运行的 WebGPU/CPU 分离组件，版本摘要记录在 `components/roformer-onnx.json` |
| 可选 Pymss、Pymss Core、PyTorch 及支持库 | 从冻结的上游 wheel 下载，包元数据及原声明保留于 `dependencies/optional/bs-roformer/current/packages` |
| 内置原生混音核心（`vwa_mixdown_core.dll`） | VWA 原创 C++17 DSP 核心（去齿音、4 段 EQ、门限、压缩、混响、真峰值限幅），MIT 许可；已完全替代原 GPL Pedalboard 可选组件与 LGPL `vwa_limiter.dll` |
| Signalsmith Stretch | [Signalsmith-Audio/signalsmith-stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch)，MIT；用于合唱修音工作台原生高保真连续变调与共振峰保留 |
| SwiftF0 | [lars76/swift-f0](https://github.com/lars76/swift-f0)，MIT；与 RMVPE 联合用于快速基频分析与音高尖刺抑制 |
| 核心参考演唱分析器 | [PyWORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder)，MIT；其内置 [WORLD](https://github.com/mmorise/World) 使用 BSD-3-Clause。保留 wheel 元数据和 `components/world-LICENSE.txt` 声明 |
| Python | 3.12.10，保留运行库的 `LICENSE.txt` |
| Python 库 | 保留原 `LICENSE`、`COPYING`、包内许可及元数据 |
| yt-dlp | [上游](https://github.com/yt-dlp/yt-dlp)，`vendor/` 内保留代码与许可 |
| FFmpeg | 7.1.3-Jellyfin，启用 GPL/version3；[源码](https://github.com/jellyfin/jellyfin-ffmpeg)、[许可说明](https://ffmpeg.org/legal.html) |

Vocal2Midi 与 VWA 的上游资料保留 GAME、TiFA、Qwen3-ASR、RMVPE、RomajiASR、SwiftF0、llama.cpp、ONNX Runtime 的致谢。固定环境经过验证，不代表所有第三方文件具有相同许可证。

侧栏、卡片和操作分组参考 [Pymss Studio](https://github.com/pymss-project/pymss-studio)。本助手的 Qt 布局与 SVG 控件为原创实现，未打包 Studio 的前端代码或素材。

自 VWA 4.0.0 起，原可选 GPL-3.0 Pedalboard 混音组件及 LGPL-2.1 `vwa_limiter.dll` 已彻底移除，并由 VWA 原创 MIT 许可的 C++17 `vwa_mixdown_core.dll` 替代。

基础包不含可选分离载荷（Duality+KARA2、BS-RoFormer、FoxJoy 去混响），也不含浏览器账号、会话、私人音视频、封面、MIDI 或发布草稿。二进制包中的第三方组件仍需遵守各自的再分发条款。

LibreSVIP 2.9.2 核心及依赖保存在 `dependencies/export`，保留各包的许可与元数据；无需其桌面 GUI。Vocal2Midi 2.0 的应用层与推理代码保存在 `dependencies/vocal2midi2`，复用已有模型与 Python，保留 Apache-2.0、NOTICE 与致谢。网易云歌词入口使用独立实现的公开接口客户端；163MusicLyrics 仅作为行为参考，未复制或分发其程序。卡片布局参考 MaaEnd 截图，Qt 实现由本项目编写。

集成适配另按语言检查原模型路径，并共用 DirectML/WebGPU 显卡与 CPU 线程设置。原权重不变。助手运行库精简未使用的上游 GUI 模块、打包工具与 Qt 功能，保留所需包的原许可证资料。

# 连续试听原生组件

连续试听输出使用 miniaudio 0.11.26（提交 877ea4a7c2601c7b0f2a44e83dfac42e6470fea6），选择 MIT No Attribution 许可；完整文本见 `components/miniaudio-LICENSE.txt`。

实时混音、人声总线处理与真峰值限幅均由 VWA 内置的 `vwa_mixdown_core.dll`（MIT，源码位于 `src/native/`）完成；合唱变调使用 Signalsmith Stretch（MIT）。

## 离线与镜像模型来源

| 模型 / 界面组件 | 上游或分发来源 |
| --- | --- |
| `UVR-MDX-NET-Inst_HQ_3.onnx`, `UVR_MDXNET_KARA_2.onnx`, `Reverb_HQ_By_FoxJoy.onnx` | [UVR model repository](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models)。模型条款与 VWA 源码许可证各自适用。 |
| GAME 1.0.3 | [openvpi/GAME](https://github.com/openvpi/GAME)，由 Vocal2Midi 分发来源声明。 |
| RMVPE | [Dream-High/RMVPE](https://github.com/Dream-High/RMVPE) 为原始实现。固定清单记录了随 Vocal2Midi 提供的 ONNX 文件。 |
| SwiftF0 | [lars76/swift-f0](https://github.com/lars76/swift-f0)，MIT 许可。 |
| RomajiASR | [Xiantaidu/RomajiASR](https://github.com/Xiantaidu/RomajiASR)。模型目录包含说明和模型信息。 |
| TiFA 1.0 and kashi-g2p | [openvpi/TIFA](https://github.com/openvpi/TIFA) and [Xiantaidu/kashi-g2p](https://github.com/Xiantaidu/kashi-g2p)。随附目录保留 TiFA 的来源和上游代码许可证，以及 kashi-g2p 的许可证和第三方声明。 |
| Qwen3-ASR | [Qwen3-ASR-1.7B-DML](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c)。下载清单固定了三个模型文件与精简运行库补全包。 |
| Mel-Band RoFormer Duality+KARA2 | Apache-2.0 FP16 ONNX 分离权重，SHA-256 摘要固定记录在 `components/roformer-onnx.json` 与 `components/catalog.json`。 |
| Qt Quick | 保留列在以下路径中的 Qt 第三方声明：`runtime/qt6/WHEELS.json`。 |
| Liquid Glass 光学着色器与弹簧动力学（`UiSegmentedControl`、侧栏胶囊与全站液态玻璃表面） | 基于 [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces)（Apache-2.0）适配为 Qt Quick 6 实现，上游光学与形状数学源自 [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) 与 [Kyant0/Shapes](https://github.com/Kyant0/Shapes)（Apache-2.0）。 |
| 可选动态文字 PV 工作台（JIZURA 0.14.0 & mp4-muxer） | [852wa/JIZURA](https://github.com/852wa/JIZURA)（MIT，Copyright (c) 2026 hakoniwa）与内置 [Vanilagy/mp4-muxer](https://github.com/Vanilagy/mp4-muxer)（MIT，Copyright (c) 2023 Vanilagy）；按需从校验镜像下载至 `dependencies/optional/jizura/current`，保留原 `LICENSE`。 |
| Microsoft Edge WebView2 SDK（`Microsoft.Web.WebView2` 1.0.4443.33） | Copyright (C) Microsoft Corporation，BSD-3-Clause 许可；官方 NuGet 二进制（`Microsoft.Web.WebView2.Core.dll`、`Microsoft.Web.WebView2.WinForms.dll`、`WebView2Loader.dll`）按 SHA-256 锁定于 `packaging/webview2-sdk.lock.json`，用于 `VWA-Setup` 液态玻璃安装向导。 |

## ACE Studio UFData Pitch Importer

[reqiqiu111/ace-studio-ufdata-pitch-importer](https://github.com/reqiqiu111/ace-studio-ufdata-pitch-importer) · `src/vwa/formats/ace_bridge.py`

MIT License

Copyright (c) 2026 Contributors

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
