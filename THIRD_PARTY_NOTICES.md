# Third-party notices

[English](THIRD_PARTY_NOTICES.md) | [简体中文](THIRD_PARTY_NOTICES.zh-CN.md) | [README](README.md)

The portable package includes third-party components and model weights. Their original licenses and notices apply to those components; the name Better Vocaloid Workflow Assistant does not replace their ownership or license terms. The assistant’s original source is licensed under MIT; this does not relicense third-party components or weights.

| Component | Source / notice |
| --- | --- |
| Vocal2Midi | [Xiantaidu/Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi), Apache-2.0; included `dependencies/vocal2midi2/LICENSE` and `ACKNOWLEDGEMENTS.md` |
| Qwen3-ASR-1.7B | The [upstream model card](https://huggingface.co/Qwen/Qwen3-ASR-1.7B/blob/b188e100bd85038c06d2812d24a39776eba774ca/README.md) declares Apache-2.0; the license text is also included at `dependencies/vocal2midi2/LICENSE`. The ONNX/GGUF files are converted artifacts from [the pinned distribution](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c), with file hashes in `components/runtime-features.json`. Verify any additional conversion notices before public release. |
| MDX separation model weights | [UVR model repository](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models), [model parameter registry](https://github.com/TRvlvr/application_data); model licenses are distinct from the assistant code |
| Optional BS-RoFormer model | Original checkpoint/config from [becruily/bs-roformer-karaoke](https://huggingface.co/becruily/bs-roformer-karaoke); revision and hashes recorded in `components/roformer.json`; model terms remain separate |
| Optional Pymss, Pymss Core, PyTorch and supporting libraries | Downloaded from pinned upstream wheels; original package metadata and bundled notices are retained in `dependencies/optional/bs-roformer/current/packages` |
| Python | Python 3.12.10; included `dependencies/vocal2midi/python/LICENSE.txt` |
| Python libraries | Original `LICENSE`, `COPYING`, `.dist-info/licenses/` and package metadata retained in the portable runtime |
| Optional simple-mixing effects (Pedalboard 0.9.26) | Official CPython 3.12 Windows x64 wheel from [PyPI](https://pypi.org/project/pedalboard/0.9.26/), GPL-3.0-only. JUCE 6.1.4, the bundled VST3 SDK, Rubber Band, LAME/mpglib, libgsm, Xiph FLAC/Ogg Vorbis, dr_wav and pybind11 have separate terms. Exact revisions and build scope are recorded in `components/pedalboard-THIRD_PARTY_NOTICES.md`; the wheel license and upstream NOTICE are retained beside it. |
| Core vocal expression analyzer | [PyWORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder), MIT, wrapping [WORLD](https://github.com/mmorise/World), BSD-3-Clause; wheel metadata is retained, and the WORLD notice is included in `components/world-LICENSE.txt` |
| yt-dlp | Included source, license and metadata in `vendor/`; [upstream](https://github.com/yt-dlp/yt-dlp) |
| FFmpeg | 7.1.3-Jellyfin, built with `--enable-gpl --enable-version3`; [Jellyfin FFmpeg source](https://github.com/jellyfin/jellyfin-ffmpeg), [FFmpeg licensing](https://ffmpeg.org/legal.html) |

The original model directories and bundled libraries retain upstream materials. GAME, TiFA, Qwen3-ASR, RMVPE, RomajiASR, llama.cpp and ONNX Runtime acknowledgements are included with Vocal2Midi. This snapshot was tested as one fixed environment; it does not imply that licenses for all third-party binaries are identical.

The sidebar/card layout draws design inspiration from [Pymss Studio](https://github.com/pymss-project/pymss-studio). The assistant's Qt layout and SVG controls are original; Studio's frontend code and assets are not bundled.

Pedalboard is an optional component downloaded separately and is not bundled in the base runtime. The existing v1.0.0 binaries predate this component entry and do not include this wheel; this notice does not claim that any existing release archive is compliant. A future package that redistributes Pedalboard or a binary containing it must preserve the applicable notices, license texts and corresponding-source offer for that exact build.

The base archive excludes the optional BS-RoFormer payload as well as browser profiles, cookies, saved sessions, source songs, videos, covers, generated MIDI, and user publication drafts. Third-party redistribution terms apply to their corresponding components in the binary package.

LibreSVIP 2.9.2 core and its dependencies reside in `dependencies/export`, with package licenses and metadata retained; its desktop GUI is not included. Vocal2Midi 2.0 application/inference code resides in `dependencies/vocal2midi2`, reusing existing models and Python, with Apache-2.0 LICENSE, NOTICE and acknowledgements preserved. NetEase lookup is an independently implemented public API client; 163MusicLyrics is a behavioral reference, without copied or bundled application code. The compact card layout references the supplied MaaEnd screenshot; the Qt implementation is original.

Integration patches also scope original model-path checks by language and apply shared DirectML adapter/CPU-thread preferences. Original model weights are unchanged. Unused upstream GUI modules and Qt facilities are omitted from the headless assistant runtime; retained package license metadata remains included.
# Continuous audition native components

The continuous audition output uses miniaudio 0.11.26 (commit
877ea4a7c2601c7b0f2a44e83dfac42e6470fea6), under the MIT No Attribution
option; see `components/miniaudio-LICENSE.txt`.

The separately loaded `vwa_limiter.dll` adapts FFmpeg n7.1's alimiter under
LGPL-2.1-or-later. Its corresponding modified source and header are shipped as
`src/native/vwa_limiter.c` and `src/native/vwa_limiter.h`; its license and
provenance are in `components/ffmpeg-alimiter-LICENSE.txt` and
`components/ffmpeg-alimiter-NOTICE.txt`. It can be rebuilt and replaced
independently; see `docs/RealtimeAudition.zh-CN.md`.

## Bundled model provenance

| Bundled model files | Upstream or distribution source |
| --- | --- |
| `UVR-MDX-NET-Inst_HQ_3.onnx`, `UVR_MDXNET_KARA_2.onnx` | [UVR model repository](https://github.com/TRvlvr/model_repo/releases/tag/all_public_uvr_models). The model terms are separate from the VWA source license. |
| GAME 1.0.3 | [openvpi/GAME](https://github.com/openvpi/GAME), as identified by the Vocal2Midi distribution. |
| RMVPE | [Dream-High/RMVPE](https://github.com/Dream-High/RMVPE) is the original implementation. The frozen manifest pins the ONNX artifact received with Vocal2Midi. |
| RomajiASR | [Xiantaidu/RomajiASR](https://github.com/Xiantaidu/RomajiASR). The model directory includes its README and metadata. |
| TiFA 1.0 and kashi-g2p | [openvpi/TIFA](https://github.com/openvpi/TIFA) and [Xiantaidu/kashi-g2p](https://github.com/Xiantaidu/kashi-g2p). The shipped directories retain TiFA's source and upstream code license and kashi-g2p's license and notices. |
| Qwen3-ASR | [Qwen3-ASR-1.7B-DML](https://huggingface.co/xian-taidu/Qwen3-ASR-1.7B-DML/tree/ba77390c544ce36b6736d95a1c25adcf4651566c). The download catalog pins the three model files. |
| Qt Quick | The package retains the Qt wheel notices listed in `runtime/qt6/WHEELS.json`. |
| Liquid Glass optical shader & spring kinematics (`UiSegmentedControl`) | Adapted for Qt Quick 6 from [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces) (Apache-2.0), which builds on [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) and [Kyant0/Shapes](https://github.com/Kyant0/Shapes) (Apache-2.0). |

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
