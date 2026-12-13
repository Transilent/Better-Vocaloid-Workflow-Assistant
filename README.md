<p align="center">
  <img src="assets/app.png" width="84" alt="VWA icon">
</p>

<h1 align="center">VWA · Vocaloid Workflow Assistant</h1>

<p align="center">
  <strong>End-to-end Windows desktop studio for singing-synthesis workflows</strong><br>
  Song Preparation · Lyric-Driven Tuning · Multi-Track Chorus Pitch Correction · 12-Format Project Converter · 16-Track Native Mixing · Video & Publishing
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
  <img src="https://img.shields.io/badge/QQ%20Community-490619616-12B7F5" alt="QQ Group 490619616">
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>Download v4.0.0</strong></a> ·
  <a href="docs/UserGuide.en.md">User Guide</a> ·
  <a href="docs/Portable.en.md">Portable Guide</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose">Report an Issue</a>
</p>

---

## Contents

- [What's New in v4.0](#whats-new-in-v40)
- [Workspaces & Capabilities](#workspaces--capabilities)
- [Download & Installation](#download--installation)
- [Upgrading from Older Versions](#upgrading-from-older-versions)
- [Quick Start](#quick-start)
- [Hardware & GPU Acceleration](#hardware--gpu-acceleration)
- [Documentation Map](#documentation-map)
- [Community & Support](#community--support)
- [Acknowledgements & License](#acknowledgements--license)

---

## What's New in v4.0

- **Pure MIT C++17 Native 5-Slot Mixdown Core (Zero GPL Dependencies)**: Built-in `vwa_mixdown_core.dll` (MIT) delivers native de-esser, 4-band EQ, gate, compressor, reverb, and true-peak limiting (**25x+** faster than reference) with automatic scientific fallback, completely retiring GPL Pedalboard and LGPL `vwa_limiter.dll`.
- **Next-Gen Separation & Pitch Analysis Pipeline**: Optional **Mel-Band RoFormer Duality+KARA2** 3-stem separation (Apache-2.0, WebGPU/CPU with automatic OOM/TDR fallback), **SwiftF0 + RMVPE** fused pitch extraction with spike suppression, non-destructive **FoxJoy Reverb_HQ** analysis de-reverb, **Cantonese** lyric preparation, Auto-BPM & dry-vocal health diagnostics, and interactive note review in Tuning.
- **Studio A + Liquid Glass Native Desktop UI (Qt 6.10.3)**: Qt Quick 6 Liquid Glass optical surfaces and spring kinematics adapted from `CNDY1390/liquid-glass-surfaces` and `Kyant0/AndroidLiquidGlass` (with automatic software-rendering fallback), native `Win32FramelessHost` (Aero Snap, accurate DPI framing), unified `QUndoStack` undo/redo, `pageActive` hibernation, and modular 8-domain ZH/EN/JA i18n.
- **Unified Setup & Maintenance Assistant (`VWA-Setup-4.0.0-x64.exe`) + Slimmed Portable Builds**: Combines online installation, zero-copy transactional in-place upgrades (with full rollback), and offline v3.0.0 → v4.0.0 data/model migration; trims 150+ MiB of unused runtime bloat and pins immutable ModelScope mirrors for all core and optional downloads.
- **Backend Reliability, Multi-Track Chorus & 12-Format Safe Converter**: Global `Win32JobObject` child supervision, atomic `.bak-1`/`.bak-2` persistence recovery, SQLite WAL preset indexing, secure XML parsing (`lxml` primary + bounded `expat` fallback), native Signalsmith Stretch chorus pitch correction, and lossless 12-format project conversion with **ACE Studio CLI pitch transfer** and ACEP2 anchor decoding.

---

## Workspaces & Capabilities

| Workspace | Capabilities |
| --- | --- |
| **Preparation** | Import local audio or Bilibili BV/links (with batch queue and safe pause/resume), separate lead vocals, backing vocals, and accompaniment (built-in MDX, Mel-Band RoFormer Duality+KARA2, BS-RoFormer ONNX/PyTorch), transcribe Chinese, Cantonese, Japanese, or English lyrics and notes, run Auto-BPM/dry-vocal diagnostics and optional analysis-only de-reverb, and export MIDI, USTX, VSQX, VPR, ACEP, UFData, or SVP (SV1/SV2). |
| **Tuning** | Open task projects or local SVP/SV2 (`version: 203+` independent groups supported), USTX, VPR, VSQX, ACEP, or UFData. Use interactive note review, navigate by lyric, edit notes/lyrics, draw pitch, apply reference-vocal mapping, measured voicebank calibration, or Chinese-opera styling, and save non-destructively. |
| **Chorus Workbench** | Multi-track vocal stem pitch/timing correction against reference MIDI with phrase review, hand-drawn pitch, syllable gain, native Signalsmith Stretch auditioning, and stem delivery. |
| **Project Converter** | Standalone safe converter across 12 singing-synthesis project formats with track splitting, post-convert readback verification, ACE Studio CLI pitch transfer, and timed LRC/SRT lyric export. |
| **Simple Mixing** | Up to 16-track native continuous PCM mixer powered by built-in MIT `vwa_mixdown_core.dll` with level, pan, mute/solo, vocal alignment, dedicated reverb return, shared vocal-bus EQ/de-esser/compressor/limiter, A/B loudness-matched preview, and WASAPI hot-plug recovery. |
| **Video Assembly** | Combine original video or still cover artwork with your Mixdown with automatic alignment, alignment preview auditioning, manual offset, and optional loudness processing. |
| **Publishing** | Prepare covers, titles, descriptions, credits, and platform drafts (Bilibili assisted upload; Xiaohongshu local handoff package with copy helpers and AI-content disclosure checklist). |
| **Tasks & Results** | SQLite-backed task index with search, filtering, resume/retry, custom task roots, artifact lineage checks, raw logs, and privacy-redacted local diagnostic summaries. |
| **Models & Components** | Language- and capability-grouped one-click installer for Qwen3-ASR (Chinese/Cantonese/English + on-demand Qwen runtime repair), Mel-Band RoFormer Duality+KARA2, BS-RoFormer ONNX/PyTorch, FoxJoy analysis de-reverb, and core components with ModelScope mirror priority and SHA-256 verification. |
| **Settings & Support** | Light/Dark themes, Liquid Glass / Moonlight / solid surfaces, ZH/EN/JA UI languages, scaling, [local preset library](docs/PresetLibrary.en.md), safe cache cleanup, and stable/beta dual-channel update checks. |
| **Agent / MCP (Optional)** | Separate optional technical preview exposing eight tools for compatible hosts without adding an arbitrary command executor. See [MCP setup](tools/Setup-AgentMCP.ps1). |

> **Productivity Shortcuts**: Press `Ctrl+K` anywhere to open the Command Palette, `Ctrl+/` for the shortcut reference, or drag and drop audio, video, or project files onto the window to route directly to the right workspace.

---

## Download & Installation

Get the latest files on the [**VWA v4.0.0 Release Page**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest). Every package supports English, Simplified Chinese, and Japanese UI (configured independently from lyric-recognition language):

| Method | Best For | Files | Highlights |
| --- | --- | --- | --- |
| **⭐ Unified Setup & Maintenance (`VWA-Setup`, Recommended)** | New users & non-destructive upgrades / migration | `VWA-Setup-4.0.0-x64.exe` (compact single file) | Zero-dependency Windows 10/11 bootstrapper. Pick **Core** or **Full** and target folder visually; ModelScope mirror priority, multi-threaded HTTP Range resume, SHA-256 verification, zero-copy transactional in-place upgrade, and offline v3 → v4 migration. |
| **Portable Core** | Fast single download / on-demand model setup / migrating from v3.0.0 | `VWA-Windows-x64-Core.zip` (single file) | Bundles all desktop studios, Qt 6.10.3, built-in MIT native mixdown core, and base runtime; install AI language/separation packs on demand inside **Models & Components** or migrate existing weights from v3. |
| **Portable Full** | Offline archival / complete out-of-the-box setup | `VWA-Windows-x64.zip.001`… + `portable-metadata-full.json` + `Merge-PortableParts.ps1` | Includes Chinese/Cantonese/English Qwen3-ASR weights & runtime plus all base models and portable runtime; extract and run `VWA.exe`. |

> **Note**: GitHub's auto-generated **Source code** archives and update payloads (`VWA-Program-Update.zip`, `VWA-App-Update-*.zip`, `VWA-Runtime-Upgrade-*.zip`) are **not** standalone installations.

### Option 1: Using `VWA-Setup-4.0.0-x64.exe` (Easiest)

1. Download and run **`VWA-Setup-4.0.0-x64.exe`**.
2. Choose **Core Edition** or **Full Edition** and select a short writable folder such as `D:\Apps\VWA` (pointing to an existing VWA folder automatically enables transactional non-destructive in-place upgrade).
3. Click **Download & Install**—parts are downloaded in parallel, verified by SHA-256, extracted, and ready to launch.

### Option 2: Portable ZIP

- **Core Edition**: Download and extract `VWA-Windows-x64-Core.zip`, then launch **`VWA.exe`** inside the extracted `VWA` folder.
- **Full Edition**: Place all `VWA-Windows-x64.zip.001`… parts, `portable-metadata-full.json`, and `Merge-PortableParts.ps1` in one folder and run in PowerShell:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Merge-PortableParts.ps1
```

Extract the verified `VWA-Windows-x64.zip` and run **`VWA.exe`**. Verify any downloaded release file against `SHA256SUMS.txt`.

---

## Upgrading from Older Versions

| Current Version | Upgrade Path | Data & Model Preservation |
| --- | --- | --- |
| **`v3.0.0`** | Run **`VWA-Setup-4.0.0-x64.exe`** and point it to your existing v3.0.0 folder for **zero-copy in-place upgrade** (or install to a new folder and use the built-in offline migrator). | Automatically preserves and upgrades `config.json` (including custom `output_directory` and appearance settings), `jobs/`, `user-presets/`, `cache/accounts/`, `cache/tuning-sessions/`, `publish-packages/`, `dependencies/optional/`, and downloaded models with transactional rollback on failure. |
| **`v4.0.0-beta.1` – `beta.5`** | Run **`VWA-Setup-4.0.0-x64.exe`** pointed at your existing folder to upgrade cleanly to GA (`beta.5` also supports in-app update checks). | Preserves all settings, tasks, presets, sign-in sessions, WebGPU runtimes, and downloaded weights. |
| **`v0.3.x` – `v2.1.0`** | Run **`VWA-Setup-4.0.0-x64.exe`** for non-destructive in-place upgrade or offline migration into a new folder. | Preserves config, jobs, presets, sign-in sessions, and installed models. |

> Close running VWA instances and back up any editor projects you are actively modifying before upgrading.

---

## Quick Start

1. **Prepare**: Drop a local song or Bilibili BV/link into **Preparation**, open **Preparation Presets** for one-click hardware-aware recommendations (or choose separation engine, lyric language, and output folder), and run to get stems, MIDI, and editor projects.
2. **Tune & Convert**: Open a task or local SVP/SV2/USTX/VPR/VSQX/ACEP/UFData project in **Tuning** to review flagged notes, edit lyrics/styles/pitch curves, and render dry vocals in your singing editor. Use **Project Converter** for safe 12-format conversion or ACE Studio CLI pitch transfer.
3. **Polish & Mix**: Fine-tune multi-track vocal stems in **Chorus Workbench**, then balance up to 16 tracks in **Simple Mixing** (built-in MIT native DSP) with live EQ, de-essing, compression, reverb, and A/B auditioning.
4. **Assemble & Publish**: Sync video with your Mixdown and prepare covers/metadata in **Delivery**, then confirm publication manually on the target platform.

---

## Hardware & GPU Acceleration

- **OS**: Windows 10 / 11 x64. Portable packages and `VWA-Setup` bundle an isolated Python 3.12 and Qt 6.10.3 runtime (no system Python required). A compatible singing editor and voicebank are required for voice synthesis.

| GPU Vendor | Recommended Backend | Notes |
| --- | --- | --- |
| **NVIDIA / AMD / Intel Discrete GPUs** | Base DirectML + optional **Mel-Band RoFormer Duality+KARA2 (ONNX WebGPU)** | Cross-vendor native WebGPU FP16 3-stem separation; NVIDIA users can also optionally install legacy PyTorch CUDA BS-RoFormer. |
| **Integrated GPUs / ≤8 GB VRAM** | Base DirectML + optional **Duality+KARA2** or **BS-RoFormer ONNX `10s FP16`** | WebGPU skips software/WARP adapters and falls back automatically to CPU on OOM/TDR mid-inference without losing progress. |
| **CPU / Remote Desktop / Headless GPU** | CPU mode + automatic software UI fallback | Qt Quick automatically detects software rendering and disables GPU shader effects; all separation, pitch, and mixdown pipelines run cleanly on CPU. |

---

## Documentation Map

| Category | Guides |
| --- | --- |
| **Getting Started** | [User Guide](docs/UserGuide.en.md) · [Portable Guide](docs/Portable.en.md) · [Startup & Tour (ZH)](docs/StartupExperience.zh-CN.md) · [Preset Library](docs/PresetLibrary.en.md) |
| **Core Workflows** | [Tuning Guide](docs/TuningWorkflow.en.md) · [Chorus Workbench (ZH)](docs/ChorusWorkspace.zh-CN.md) · [Simple Mixing Guide](docs/SimpleMixingComponent.en.md) · [Style Presets](docs/StylePresets.en.md) |
| **Models, Network & Updates** | [Download Sources](docs/DownloadSources.en.md) · [AMD WebGPU Guide (ZH)](docs/AmdGpuAdaptation.zh-CN.md) · [Update Protocol](docs/UpdateProtocol.en.md) · [Interface Languages](docs/InterfaceLanguages.en.md) |
| **Advanced & Contributing** | [MCP Setup](tools/Setup-AgentMCP.ps1) · [Architecture](docs/Architecture.en.md) · [Contributing Guide](CONTRIBUTING.md) · [Security Policy](SECURITY.md) |

---

## Community & Support

- **User Community**: QQ Group **`490619616`**
- **Bug Reports & Feature Requests**: [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose) — start by clicking **Settings → Updates & About → Copy environment summary** (personal usernames and paths are automatically redacted) and review [SUPPORT.md](.github/SUPPORT.md).

---

## Acknowledgements & License

Thanks to the authors and contributors of the following projects:

| Project / Contributor | Use in VWA |
| --- | --- |
| [Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi) | Note transcription and Chinese/Cantonese/Japanese/English lyric alignment. |
| [LibreSVIP](https://github.com/SoulMelody/LibreSVIP) | Multi-format singing-synthesis project I/O and conversion. |
| [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch) | Native high-fidelity continuous pitch shifting with formant preservation for Chorus Workbench (MIT). |
| [SwiftF0](https://github.com/lars76/swift-f0) | Fast vocal F0 analysis and joint pitch-spike suppression (MIT). |
| [Ultimate Vocal Remover](https://github.com/Anjok07/ultimatevocalremovergui) / [UVR models](https://github.com/TRvlvr/model_repo) | MDX vocal separation, FoxJoy analysis de-reverb model weights, and metadata. |
| [Mel-Band RoFormer Duality+KARA2](https://huggingface.co/datasets/Transilent/vwa-release-mirror) / [Pymss](https://github.com/pymss-project/pymss) / [becruily BS-RoFormer karaoke](https://huggingface.co/becruily/bs-roformer-karaoke) | Optional high-precision lead/backing/instrumental separation models and engines. |
| [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces) / [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) | Liquid Glass optical shader and spring kinematics adapted for Qt Quick 6 (Apache-2.0). |
| [@reqiqiu111](https://github.com/reqiqiu111) | [ACE Studio CLI pitch transfer](https://github.com/reqiqiu111/ace-studio-ufdata-pitch-importer) · UFData pitch export, read-back checks and ACEP2 anchor decoding. [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42) |
| [@AU-ki](https://github.com/AU-ki) | BS-RoFormer ONNX export (`tools/export_roformer_onnx.py`) and cross-vendor WebGPU validation (RX 9070 XT, Arc 130V, RTX 2080Ti, etc.). |
| [Pymss Studio](https://github.com/pymss-project/pymss-studio) | Interface and model-management design reference. |
| [PyWORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder) / [WORLD](https://github.com/mmorise/World) | Reference-vocal acoustic analysis. |
| [163MusicLyrics](https://github.com/jitwxs/163MusicLyrics) | Lyric-lookup behavior reference. |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | Media downloading. |
| [FFmpeg](https://ffmpeg.org/) / [Jellyfin FFmpeg](https://github.com/jellyfin/jellyfin-ffmpeg) | Audio/video processing. |
| [Playwright for Python](https://github.com/microsoft/playwright-python) | Browser sign-in and upload assistance. |
| [ONNX Runtime](https://github.com/microsoft/onnxruntime) / [PyTorch](https://pytorch.org/) | Model execution runtimes (DirectML / WebGPU / CUDA / CPU). |
| [Qt Quick and PySide6](https://doc.qt.io/qtforpython-6.10/) | Desktop interface framework. |
| [NumPy](https://numpy.org/), [SciPy](https://scipy.org/), [librosa](https://librosa.org/), [SoundFile](https://github.com/bastibe/python-soundfile), [Mido](https://github.com/mido/mido), [Pillow](https://python-pillow.org/) | Numeric, audio, MIDI, and image processing. |

The integrated Vocal2Midi pipeline also uses [GAME](https://github.com/openvpi/GAME), [HubertFA](https://github.com/wolfgitpr/HubertFA), [LyricFA](https://github.com/wolfgitpr/LyricFA), [RomajiASR](https://github.com/Xiantaidu/RomajiASR), [llama.cpp](https://github.com/ggml-org/llama.cpp), and related speech and pitch models. See [upstream acknowledgements](dependencies/vocal2midi2/ACKNOWLEDGEMENTS.md) for further credits.

- **License**: VWA's original code (including native C++17 `vwa_mixdown_core.dll`) is licensed under [MIT](LICENSE). Third-party code, runtimes, and model weights retain their own licenses and notices; see [Third-party notices](THIRD_PARTY_NOTICES.md) and [v4.0.0 runtime notices and corresponding source](docs/ThirdPartyRuntime.md).
