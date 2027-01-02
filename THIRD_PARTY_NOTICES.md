# Third-party notices

[English](THIRD_PARTY_NOTICES.md) | [简体中文](THIRD_PARTY_NOTICES.zh-CN.md) | [README](README.md)

The portable package includes third-party components and model weights. Their original licenses and notices apply to those components; the name Better Vocaloid Workflow Assistant does not replace their ownership or license terms. The assistant's original source (including the built-in C++17 `vwa_mixdown_core.dll`) is licensed under MIT; this does not relicense third-party components or weights.

| Component | Source / notice |
| --- | --- |
| Vocal2Midi | [Xiantaidu/Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi), Apache-2.0; included `dependencies/vocal2midi2/LICENSE` and `ACKNOWLEDGEMENTS.md` |
| Qwen3-ASR-1.7B | The [upstream model card](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/blob/b188e100bd85038c06d2812d24a39776eba774ca/README.md) declares Apache-2.0; the license text is also included at `dependencies/vocal2midi2/LICENSE`. The ONNX/GGUF files are converted artifacts from [the pinned distribution](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c), which declares MIT in its model metadata with no separate notice file; file hashes are pinned in `components/runtime-features.json`. |
| MDX separation & analysis de-reverb model weights | [UVR model repository](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models), [model parameter registry](https://github.com/TRvlvr/application_data) (including `UVR-MDX-NET-Inst_HQ_3.onnx`, `UVR_MDXNET_KARA_2.onnx`, and optional analysis-only `Reverb_HQ_By_FoxJoy.onnx`); model licenses are distinct from the assistant code |
| Optional Mel-Band RoFormer Duality+KARA2 (ONNX) | Apache-2.0; 3-stem FP16 ONNX separation weights and external data pinned by SHA-256 in `components/roformer-onnx.json` and `components/catalog.json` |
| Optional BS-RoFormer model | Original checkpoint/config from [becruily/bs-roformer-karaoke](https://huggingface.co/becruily/bs-roformer-karaoke); revision and hashes recorded in `components/roformer.json` and `components/roformer-onnx.json`; model terms remain separate |
| Optional ONNX Runtime WebGPU 1.27.0 | [microsoft/onnxruntime](https://github.com/microsoft/onnxruntime), MIT; isolated optional wheel for WebGPU/CPU separation recorded in `components/roformer-onnx.json` |
| Optional Pymss, Pymss Core, PyTorch and supporting libraries | Downloaded from pinned upstream wheels; original package metadata and bundled notices are retained in `dependencies/optional/bs-roformer/current/packages` |
| Built-in native mixdown core (`vwa_mixdown_core.dll`) | VWA original C++17 DSP core (de-esser, 4-band EQ, gate, compressor, reverb, true-peak limiter), MIT; replaces the former GPL Pedalboard optional component and LGPL `vwa_limiter.dll` |
| Signalsmith Stretch | [Signalsmith-Audio/signalsmith-stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch), MIT; native high-fidelity continuous pitch shifting with formant preservation for Chorus Workbench |
| SwiftF0 | [lars76/swift-f0](https://github.com/lars76/swift-f0), MIT; fast vocal F0 estimation used alongside RMVPE for pitch refinement and spike suppression |
| Core vocal expression analyzer | [PyWORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder), MIT, wrapping [WORLD](https://github.com/mmorise/World), BSD-3-Clause; wheel metadata is retained, and the WORLD notice is included in `components/world-LICENSE.txt` |
| Python | Python 3.12.10; included `dependencies/vocal2midi/python/LICENSE.txt` |
| Python libraries | Original `LICENSE`, `COPYING`, `.dist-info/licenses/` and package metadata retained in the portable runtime |
| yt-dlp | Included source, license and metadata in `vendor/`; [upstream](https://github.com/yt-dlp/yt-dlp) |
| FFmpeg | 7.1.3-Jellyfin, built with `--enable-gpl --enable-version3`; [Jellyfin FFmpeg source](https://github.com/jellyfin/jellyfin-ffmpeg), [FFmpeg licensing](https://ffmpeg.org/legal.html) |

The original model directories and bundled libraries retain upstream materials. GAME, TiFA, Qwen3-ASR, RMVPE, RomajiASR, SwiftF0, llama.cpp and ONNX Runtime acknowledgements are included with Vocal2Midi and VWA. This snapshot was tested as one fixed environment; it does not imply that licenses for all third-party binaries are identical.

The sidebar/card layout draws design inspiration from [Pymss Studio](https://github.com/pymss-project/pymss-studio). The assistant's Qt layout and SVG controls are original; Studio's frontend code and assets are not bundled.

Starting with VWA 4.0.0, both the optional GPL-3.0 Pedalboard mixing plugin and the LGPL-2.1 `vwa_limiter.dll` have been removed and replaced by VWA's original MIT-licensed C++17 `vwa_mixdown_core.dll`.

The base archive excludes optional separation payloads (Duality+KARA2, BS-RoFormer, FoxJoy de-reverb) as well as browser profiles, cookies, saved sessions, source songs, videos, covers, generated MIDI, and user publication drafts. Third-party redistribution terms apply to their corresponding components in the binary package.

LibreSVIP 2.9.2 core and its dependencies reside in `dependencies/export`, with package licenses and metadata retained; its desktop GUI is not included. Vocal2Midi 2.0 application/inference code resides in `dependencies/vocal2midi2`, reusing existing models and Python, with Apache-2.0 LICENSE, NOTICE and acknowledgements preserved. NetEase lookup is an independently implemented public API client; 163MusicLyrics is a behavioral reference, without copied or bundled application code. The compact card layout references the supplied MaaEnd screenshot; the Qt implementation is original.

Integration patches also scope original model-path checks by language and apply shared DirectML/WebGPU adapter and CPU-thread preferences. Original model weights are unchanged. Unused upstream GUI modules, packaging tools, and Qt facilities are omitted from the headless assistant runtime; retained package license metadata remains included.

# Continuous audition native components

The continuous audition output uses miniaudio 0.11.26 (commit 877ea4a7c2601c7b0f2a44e83dfac42e6470fea6), under the MIT No Attribution option; see `components/miniaudio-LICENSE.txt`.

Real-time mixing, vocal bus processing, and true-peak limiting are performed by VWA's built-in `vwa_mixdown_core.dll` (MIT; source under `src/native/`). Chorus pitch shifting uses Signalsmith Stretch (MIT).

## Bundled & mirrored model provenance

| Model / UI component | Upstream or distribution source |
| --- | --- |
| `UVR-MDX-NET-Inst_HQ_3.onnx`, `UVR_MDXNET_KARA_2.onnx`, `Reverb_HQ_By_FoxJoy.onnx` | [UVR model repository](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models). The model terms are separate from the VWA source license. |
| GAME 1.0.3 | [openvpi/GAME](https://github.com/openvpi/GAME), as identified by the Vocal2Midi distribution. |
| RMVPE | [Dream-High/RMVPE](https://github.com/Dream-High/RMVPE) is the original implementation. The frozen manifest pins the ONNX artifact received with Vocal2Midi. |
| SwiftF0 | [lars76/swift-f0](https://github.com/lars76/swift-f0), MIT. |
| RomajiASR | [Xiantaidu/RomajiASR](https://github.com/Xiantaidu/RomajiASR). The model directory includes its README and metadata. |
| TiFA 1.0 and kashi-g2p | [openvpi/TIFA](https://github.com/openvpi/TIFA) and [Xiantaidu/kashi-g2p](https://github.com/Xiantaidu/kashi-g2p). The shipped directories retain TiFA's source and upstream code license and kashi-g2p's license and notices. |
| Qwen3-ASR | [Qwen3-ASR-1.7B-DML](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c). The download catalog pins the three model files and trimmed runtime repair pack. |
| Mel-Band RoFormer Duality+KARA2 | Apache-2.0 FP16 ONNX separation weights pinned by SHA-256 in `components/roformer-onnx.json` and `components/catalog.json`. |
| Qt Quick | The package retains the Qt wheel notices listed in `runtime/qt6/WHEELS.json`. |
| Liquid Glass optical shader & spring kinematics (`UiSegmentedControl`, sidebar capsule & Liquid Glass surfaces) | Adapted for Qt Quick 6 from [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces) (Apache-2.0), which builds on [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) and [Kyant0/Shapes](https://github.com/Kyant0/Shapes) (Apache-2.0). |
| Optional Kinetic Typography PV Studio (JIZURA 0.14.0 & mp4-muxer) | [852wa/JIZURA](https://github.com/852wa/JIZURA) (MIT License, Copyright (c) 2026 hakoniwa) and bundled [Vanilagy/mp4-muxer](https://github.com/Vanilagy/mp4-muxer) (MIT License, Copyright (c) 2023 Vanilagy); downloaded on demand from the verified mirror into `dependencies/optional/jizura/current` with original `LICENSE` retained. |
| Optional Jianying Draft Exporter (`pv_jianying`) | [GuanYixuan/pyJianYingDraft](https://github.com/GuanYixuan/pyJianYingDraft) 0.3.1 (Apache-2.0) with runtime dependencies `pymediainfo` (MIT), `imageio` (BSD-2-Clause), `pillow` (MIT-CMU), `uiautomation` (Apache-2.0), and `comtypes` (MIT); downloaded on demand from the verified mirror into `dependencies/optional/pv_jianying/current` with `THIRD_PARTY_LICENSES.txt` and `.dist-info` notices retained. |
| Optional 3D Piano Waterfall (`pv_midivisualizer`) | [kosua20/MIDIVisualizer](https://github.com/kosua20/MIDIVisualizer) v7.3 (MIT License, Copyright (c) 2020 Simon Rodriguez; official Windows release linked with LGPL FFmpeg static build); downloaded on demand from ModelScope mirror or official GitHub Release into `dependencies/optional/midivisualizer/current`. |
| Microsoft Edge WebView2 SDK (`Microsoft.Web.WebView2` 1.0.4443.33) | Copyright (C) Microsoft Corporation, BSD-3-Clause; official NuGet binaries (`Microsoft.Web.WebView2.Core.dll`, `Microsoft.Web.WebView2.WinForms.dll`, `WebView2Loader.dll`) pinned by SHA-256 in `packaging/webview2-sdk.lock.json` and embedded into `VWA-Setup` for the optional Liquid Glass setup wizard UI. |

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
