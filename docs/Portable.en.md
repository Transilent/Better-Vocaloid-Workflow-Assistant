<p align="center"><img src="assets/app.png" width="80" alt="VWA icon"></p>

# VWA 4.x — Vocaloid Workflow Assistant

[English](README.md) | [简体中文](README.zh-CN.md)

A free, open-source all-in-one Windows 10/11 x64 desktop studio for singing-synthesis covers: vocal separation, transcription & lyrics, lyric-driven tuning, multi-track chorus pitch correction, safe 12-format project conversion, 16-track native mixing, video delivery, and publishing prep.

## Quick Start

1. **Launch**: Keep `VWA.exe` next to its companion folders (`dependencies`, `runtime/qt6`, `models`, `assets`, `components`, `vendor`) and double-click **`VWA.exe`**.
2. **Preparation**: Drop a local audio/video file or paste a Bilibili BV/URL, choose the vocal language (**Mandarin / Cantonese / Japanese / English**) and output formats, then click **Start preparation**.
3. **Tuning & 12-Format Converter**: Open task outputs or local SVP (SV1 / SV2), USTX, VPR, VSQX, ACEP, or UFData projects non-destructively in **Tuning**; use **Project Converter** to safely convert across 12 formats (including **direct ACE Studio pitch transfer** and timed LRC/SRT export).
4. **Chorus Correction & 16-Track Mixing**: Polish dry vocal stems against reference MIDI in **Vocal Correction**, then mix up to 16 tracks in **Mixing** powered by VWA's built-in MIT native engine (**zero external plugins required**) with live EQ, de-esser, compressor, reverb, spectrum, and loudness-matched A/B auditioning.
5. **Video & Delivery**: Sync finished audio with video and prepare covers and platform drafts in **Delivery**, then confirm upload manually on your target platform.

> Press `Ctrl+K` for the Command Palette, `Ctrl+/` for keyboard shortcuts, or drag and drop media/project files anywhere onto the window to jump straight to the matching workspace.

## Editions & Packages

- **⭐ Unified Setup & Upgrade Assistant (`VWA-Setup-<version>-x64.exe`)**: Recommended download from [Releases](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest). Pick **Core** or **Full** visually with automatic mirror acceleration, chunked resume, SHA-256 verification, and **non-destructive in-place upgrades** on existing folders.
- **Portable Core (`VWA-Windows-x64-Core.zip`, ~512 MB)**: Complete studio ready to run; add language packs, next-gen 3-stem separation, or FoxJoy analysis-only de-reverb on demand under **Models & Components**.
- **Portable Full (`VWA-Windows-x64.zip.001`–`.003` + `portable-metadata-full.json` + `Merge-PortableParts.ps1`, ~4.67 GB merged)**: Bundles core recognition models and portable runtime for offline extract-and-run use.

> GitHub auto-generated Source code archives and incremental update packages (`VWA-Program-Update.zip`) do not contain a full runtime and must not be extracted manually as standalone installations.

## GPU Acceleration, Models & Mirrors

- **Runs on any hardware**: Automatically detects NVIDIA (CUDA / DirectML), AMD / Intel (WebGPU / DirectML), and pure CPU; customize anytime under **Settings → Hardware & Engine**.
- **Modular AI Packs**: Install language bundles, Mel-Band RoFormer 3-stem separation, BS-RoFormer WebGPU, or FoxJoy analysis-only de-reverb with one click in **Models & Components**.
- **Liquid Glass UI & Languages**: Adaptive Light/Dark Liquid Glass design with instant English / Simplified Chinese / Japanese UI switching.
- **Accelerated Mirrors**: Verified mirrors enabled by default with automatic fallback; see [Download Sources](docs/DownloadSources.en.md) and [Simple Mixing](docs/SimpleMixingComponent.en.md).

## Updates & Diagnostics

- **Upgrading from an earlier v4.x release**: Open **Settings → Updates & About → Check for updates** inside VWA for a fast ~3.5 MB in-place hotfix—no need to redownload the full package.
- **Upgrading from v3.0.0 / v4.0.0 beta / older releases**: Close any running VWA instance, run **`VWA-Setup-<version>-x64.exe`**, and point it to your existing VWA folder for a non-destructive in-place upgrade that preserves `jobs/`, settings, presets, sign-in sessions, and downloaded models.
- **Optional Agent / MCP**: Compatible hosts can connect to the technical preview via [MCP setup](tools/Setup-AgentMCP.ps1).
- **Troubleshooting & Community**: Check `launcher.log` for startup issues, or click **Settings → Updates & About → Export diagnostic bundle** (privacy-redacted, automatically includes the latest failed job traceback). QQ Community: **`490619616`**.

VWA's original code is licensed under [MIT](LICENSE). Third-party components retain their respective terms; see [notices](THIRD_PARTY_NOTICES.md). [Project repository](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant).
