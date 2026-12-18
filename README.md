<p align="center">
  <img src="assets/app.png" width="84" alt="VWA icon">
</p>

<h1 align="center">VWA · Vocaloid Workflow Assistant</h1>

<p align="center">
  <strong>Free, open-source all-in-one Windows desktop studio for singing-synthesis covers</strong><br>
  Vocal Separation · Transcription & Lyrics · Lyric Tuning · Chorus Pitch Correction · 12-Format Converter · 16-Track Mixing · Video Delivery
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
  <img src="https://img.shields.io/badge/QQ%20Community-490619616-12B7F5" alt="QQ Group 490619616">
</p>

<p align="center">
  <strong>English</strong> ·
  <a href="README.zh-CN.md">简体中文</a> ·
  <a href="README.ja.md">日本語</a>
</p>

<p align="center">
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest"><strong>Download Latest</strong></a> ·
  <a href="docs/UserGuide.en.md">User Guide</a> ·
  <a href="docs/Portable.en.md">Portable Guide</a> ·
  <a href="CHANGELOG.md">Changelog</a> ·
  <a href="https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose">Report an Issue</a>
</p>

---

## Why VWA?

- **One seamless studio instead of juggling 6 separate tools**: Drop in a song (or paste a Bilibili link) and flow directly from vocal/backing/instrumental separation and lyric transcription to tuning, multi-track chorus pitch correction, 16-track mixing, video sync, and publishing prep.
- **True cross-editor freedom across 12 formats**: Read, edit, and safely convert between Synthesizer V (SV1 & SV2), OpenUtau (USTX), VOCALOID (VPR/VSQX), ACE Studio (ACEP/UFData + direct ACE pitch transfer), MIDI, and more—**without ever overwriting your original project**.
- **Zero-setup Windows desktop app, 100% open source (MIT)**: No manual Python setup or paid plugins required; runs smoothly on NVIDIA, AMD, Intel integrated GPUs, or pure CPU.

---

## What's New in v4.0

- **Cleaner Stems & Natural, Spike-Free Pitch**
  - Optional next-gen 3-stem separation (lead, backing, and instrumental in one pass) with cross-vendor GPU acceleration and automatic CPU fallback;
  - Overhauled joint pitch analysis eliminates unnatural dips, flat-clamping, and spikes, paired with non-destructive analysis-only de-reverb (cleans up transcription without touching your exported vocal stems);
  - Full lyric recognition across **Mandarin, Cantonese, Japanese, and English**, plus Auto-BPM, dry-vocal health checks, and an interactive note review checklist in Tuning.
- **Built-in 16-Track Real-Time Mixer — Zero External Plugins**
  - Brand-new native MIT mixing engine replaces legacy external plugins—dramatically faster and ready right out of the box;
  - Drop in dry vocals and instrumental to audition live EQ, de-essing, compression, reverb, real-time spectrum, and loudness-matched A/B comparisons.
- **Refreshed Liquid Glass UI & Smoother Creation**
  - Crisp Liquid Glass surfaces with Light/Dark themes and instant English / Simplified Chinese / Japanese UI switching;
  - Deeper cross-editor workflow (including **ACE Studio CLI pitch transfer**), `Ctrl+K` Command Palette, and window-wide drag-and-drop routing.
- **Lighter Downloads, One-Click Setup & Lossless Upgrades**
  - Trimmed 150+ MB of unused runtime bloat—Full edition is even smaller than v3.0.0 while shipping more capabilities;
  - Unified `VWA-Setup-<version>-x64.exe` lets you pick **Core** (~512 MB, add AI packs on demand) or **Full** (~4.67 GB, all models bundled), accelerates downloads via automatic mirrors, and upgrades older versions in place without losing projects, settings, or models. The old program and any unmigrated files are retained as a safety backup for you to remove after verification (and v4.0.x users get a ~3.5 MB in-app hotfix).

---

## Download & Upgrade

Grab the release on the [**VWA Release Page**](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest):

- **⭐ Recommended: `VWA-Setup-<version>-x64.exe`**
  - Run once, pick **Core** or **Full** and your target folder, and let VWA-Setup handle multi-threaded mirror downloads, SHA-256 verification, and extraction automatically.
- **Portable ZIP (Extract & Run)**
  - **Core**: Download `VWA-Windows-x64-Core.zip`, extract, and launch `VWA.exe`.
  - **Full**: Place `VWA-Windows-x64.zip.001`–`.003`, `portable-metadata-full.json`, and `Merge-PortableParts.ps1` in one folder, run `powershell -NoProfile -ExecutionPolicy Bypass -File .\Merge-PortableParts.ps1`, extract, and launch `VWA.exe`.
- **Upgrading from v4.0.0 / v4.0.1**: Click **Settings → Updates & About → Check for updates** inside VWA for a ~3.5 MB in-place hotfix.
- **Upgrading from v3.0.0 / v4.0.0 beta / older releases**
  - Close any running VWA window, launch **`VWA-Setup-<version>-x64.exe`**, and point it to the **actual old VWA root folder** for a **zero-copy in-place upgrade**. Its own top level must contain `VWA.exe` / `BVWA.exe` or a valid `version.json`. A parent folder that merely contains an older install (or an unrelated non-empty folder) is rejected without changing any files; alternatively, install to a fresh folder and use the built-in **Offline Migration** tab;
  - All tasks, settings, custom output paths, presets, sign-in sessions, and downloaded models are migrated to the new install. The old program, unknown files and files skipped on name conflicts are retained next to it as `VWA.old-<process-id>`; verify the new version first, then delete that safety backup manually when it is no longer needed. Migrated user data is not duplicated in the backup, so this is a safety copy for leftovers, not a standalone full rollback snapshot.

> Requires Windows 10 / 11 x64. A compatible singing synthesizer and voicebank are required for vocal rendering. Do not download GitHub's auto-generated Source code archive as an installer.

---

## Docs & Community

- **Guides**: [User Guide](docs/UserGuide.en.md) · [Tuning Guide](docs/TuningWorkflow.en.md) · [Simple Mixing](docs/SimpleMixingComponent.en.md) · [Portable Guide](docs/Portable.en.md) · [Download Sources](docs/DownloadSources.en.md) · [Changelog](CHANGELOG.md)
- **Community & Issues**: QQ Group **`490619616`** ｜ [GitHub Issues](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/issues/new/choose) (click **Settings → Updates & About → Copy environment summary** for a privacy-redacted report)

---

## Acknowledgements & License

Special thanks to the open-source projects and contributors that make VWA possible:

- **Core Engines & Models**: [Vocal2Midi](https://github.com/Xiantaidu/Vocal2Midi) (GAME, RMVPE, RomajiASR, TiFA, kashi-g2p, llama.cpp), [LibreSVIP](https://github.com/SoulMelody/LibreSVIP), [Signalsmith Stretch](https://github.com/Signalsmith-Audio/signalsmith-stretch), [SwiftF0](https://github.com/lars76/swift-f0), [UVR](https://github.com/Anjok07/ultimatevocalremovergui) / [UVR models](https://github.com/TRvlvr/model_repo), [Pymss](https://github.com/pymss-project/pymss) / [becruily BS-RoFormer](https://huggingface.co/becruily/bs-roformer-karaoke), [PyWORLD / WORLD](https://github.com/JeremyCCHsu/Python-Wrapper-for-World-Vocoder), [FFmpeg / Jellyfin](https://github.com/jellyfin/jellyfin-ffmpeg), [yt-dlp](https://github.com/yt-dlp/yt-dlp), [ONNX Runtime](https://github.com/microsoft/onnxruntime), and [Qt Quick / PySide6](https://doc.qt.io/qtforpython-6.10/).
- **Special Credits**: [@reqiqiu111](https://github.com/reqiqiu111) ([ACE Studio CLI pitch transfer](https://github.com/reqiqiu111/ace-studio-ufdata-pitch-importer) & ACEP2 anchor decoding [#42](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/pull/42)), [@AU-ki](https://github.com/AU-ki) (BS-RoFormer ONNX export & cross-vendor WebGPU validation), [CNDY1390/liquid-glass-surfaces](https://github.com/CNDY1390/liquid-glass-surfaces) & [Kyant0/AndroidLiquidGlass](https://github.com/Kyant0/AndroidLiquidGlass) (Liquid Glass shader & spring kinematics), and [Pymss Studio](https://github.com/pymss-project/pymss-studio) (UI layout reference).

VWA's original code is licensed under [MIT](LICENSE). Third-party components, runtimes, and model weights retain their own licenses; see [Third-party notices](THIRD_PARTY_NOTICES.md) and [Runtime notices](docs/ThirdPartyRuntime.md).
