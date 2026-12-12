# 第三方说明

[English](THIRD_PARTY_NOTICES.md) | [简体中文](THIRD_PARTY_NOTICES.zh-CN.md) | [README](README.zh-CN.md)

便携包含第三方组件和模型，各自的许可证与声明仍适用。项目名称不改变其归属或授权；助手原创代码采用 MIT；第三方代码与权重的授权仍分别适用。

| 组件 | 来源与声明 |
| --- | --- |
| Vocal2Midi | [上游项目](https://github.com/Xiantaidu/Vocal2Midi)，Apache-2.0；保留 `dependencies/vocal2midi2/LICENSE` 与 `ACKNOWLEDGEMENTS.md` |
| Qwen3-ASR-1.7B | [原始模型卡](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/blob/b188e100bd85038c06d2812d24a39776eba774ca/README.md)声明 Apache-2.0；随包的 `dependencies/vocal2midi2/LICENSE` 也包含该许可全文。ONNX/GGUF 文件是来自[固定版本分发源](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c)的转换产物，各文件摘要记录在 `components/runtime-features.json`；公开发布前仍需核实转换版本是否另有声明。 |
| MDX 分离模型 | [UVR 模型发布](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models)、[模型参数](https://github.com/TRvlvr/application_data)；模型授权与助手代码不同 |
| 可选 BS-RoFormer 模型 | [becruily/bs-roformer-karaoke](https://huggingface.co/becruily/bs-roformer-karaoke) 的原权重与配置；版本、哈希见 `components/roformer.json`；模型授权独立适用 |
| 可选 Pymss、Pymss Core、PyTorch 及支持库 | 从冻结的上游 wheel 下载，包元数据及原声明保留于 `dependencies/optional/bs-roformer/current/packages` |
| Python | 3.12.10，保留运行库的 `LICENSE.txt` |
| Python 库 | 保留原 `LICENSE`、`COPYING`、包内许可及元数据 |
| 可选简易混音效果（Pedalboard 0.9.26） | [PyPI](https://pypi.org/project/pedalboard/0.9.26/) 官方 CPython 3.12 Windows x64 wheel，GPL-3.0-only；JUCE 6.1.4、随附 VST3 SDK、Rubber Band、LAME ／ mpglib、libgsm、Xiph FLAC ／ Ogg Vorbis、dr_wav 与 pybind11 分别适用各自条款。准确修订与构建范围见 `components/pedalboard-THIRD_PARTY_NOTICES.md`，wheel 许可证与上游 NOTICE 一并保留。 |
| 核心参考演唱分析器 | [PyWORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder)，MIT；其内置 [WORLD](https://github.com/mmorise/World) 使用 BSD-3-Clause。保留 wheel 元数据和 `components/world-LICENSE.txt` 声明 |
| yt-dlp | [上游](https://github.com/yt-dlp/yt-dlp)，`vendor/` 内保留代码与许可 |
| FFmpeg | 7.1.3-Jellyfin，启用 GPL/version3；[源码](https://github.com/jellyfin/jellyfin-ffmpeg)、[许可说明](https://ffmpeg.org/legal.html) |

Vocal2Midi 的上游资料保留 GAME、TiFA、Qwen3-ASR、RMVPE、RomajiASR、llama.cpp、ONNX Runtime 的致谢。固定环境经过验证，不代表所有第三方文件具有相同许可证。

侧栏、卡片和操作分组参考 [Pymss Studio](https://github.com/pymss-project/pymss-studio)。本助手的 Qt 布局与 SVG 控件为原创实现，未打包 Studio 的前端代码或素材。

Pedalboard 是单独下载的可选组件，不随基础运行库分发。现有 v1.0.0 二进制早于该组件登记且未包含此 wheel；本说明不声称任何既有发行包已经合规。将来分发 Pedalboard 或含其代码的二进制时，必须为该确切构建保留适用声明、许可证文本与对应源码／书面要约。

基础包不含可选 BS-RoFormer 运行库，也不含浏览器账号、会话、私人音视频、封面、MIDI 或发布草稿。二进制包中的第三方组件仍需遵守各自的再分发条款。

LibreSVIP 2.9.2 核心及依赖保存在 `dependencies/export`，保留各包的许可与元数据；无需其桌面 GUI。Vocal2Midi 2.0 的应用层与推理代码保存在 `dependencies/vocal2midi2`，复用已有模型与 Python，保留 Apache-2.0、NOTICE 与致谢。网易云歌词入口使用独立实现的公开接口客户端；163MusicLyrics 仅作为行为参考，未复制或分发其程序。卡片布局参考 MaaEnd 截图，Qt 实现由本项目编写。

集成适配另按语言检查原模型路径，并共用 DirectML 显卡与 CPU 线程设置。原权重不变。助手运行库精简未使用的上游 GUI 模块与 Qt 功能，保留所需包的原许可证资料。
# 连续试听原生组件

连续试听输出使用 miniaudio 0.11.26（提交
877ea4a7c2601c7b0f2a44e83dfac42e6470fea6），选择 MIT No Attribution
许可；完整文本见 `components/miniaudio-LICENSE.txt`。

独立加载的 `vwa_limiter.dll` 改编自 FFmpeg n7.1 的 alimiter，使用
LGPL-2.1-or-later。对应修改源码及头文件随包提供于
`src/native/vwa_limiter.c` 和 `src/native/vwa_limiter.h`；许可与来源见
`components/ffmpeg-alimiter-LICENSE.txt` 和
`components/ffmpeg-alimiter-NOTICE.txt`。可独立重建并替换该 DLL，操作见
`docs/RealtimeAudition.zh-CN.md`。

## 离线模型来源

| 随附模型文件 | 上游或分发来源 |
| --- | --- |
| `UVR-MDX-NET-Inst_HQ_3.onnx`, `UVR_MDXNET_KARA_2.onnx` | [UVR model repository](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models). 模型条款与 VWA 源码许可证各自适用。 |
| GAME 1.0.3 | [openvpi/GAME](https://github.com/openvpi/GAME), 由 Vocal2Midi 分发来源声明。 |
| RMVPE | [Dream-High/RMVPE](https://github.com/Dream-High/RMVPE) 为原始实现。固定清单记录了随 Vocal2Midi 提供的 ONNX 文件。 |
| RomajiASR | [Xiantaidu/RomajiASR](https://github.com/Xiantaidu/RomajiASR). 模型目录包含说明和模型信息。 |
| TiFA 1.0 and kashi-g2p | [openvpi/TIFA](https://github.com/openvpi/TIFA) and [Xiantaidu/kashi-g2p](https://github.com/Xiantaidu/kashi-g2p). 随附目录保留 TiFA 的来源和上游代码许可证，以及 kashi-g2p 的许可证和第三方声明。 |
| Qwen3-ASR | [Qwen3-ASR-1.7B-DML](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c). 下载清单固定了三个模型文件。 |
| Qt Quick | 保留列在以下路径中的 Qt 第三方声明 `runtime/qt6/WHEELS.json`. |
| Liquid Glass 光学着色器与弹簧动力学（`UiSegmentedControl`） | 基于 [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces)（Apache-2.0）适配为 Qt Quick 6 实现，上游光学与形状数学源自 [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) 与 [Kyant0/Shapes](https://github.com/Kyant0/Shapes)（Apache-2.0）。 |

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
