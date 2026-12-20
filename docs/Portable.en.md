<p align="center"><img src="assets/app.png" width="80" alt="VWA icon"></p>

# VWA 4.x — Vocaloid Workflow Assistant

[English](README.md) | [简体中文](README.zh-CN.md)

A free, open-source all-in-one Windows 10/11 x64 desktop studio for singing-synthesis covers: vocal separation with 15s A/B audition, transcription & lyrics, non-destructive tuning with `commonnote` clipboard interop, multi-track vocal repair, safe 16+ format project conversion, 16-track native mixing with REAPER `.rpp` export, offline JIZURA / still-image PV delivery, and publishing prep.

## Quick Start

1. **Launch**: Keep `VWA.exe` next to its companion folders (`dependencies`, `runtime/qt6`, `models`, `assets`, `components`, `vendor`) and double-click **`VWA.exe`**.
2. **Preparation**: Drop a local audio/video file or paste a Bilibili BV/URL, choose the vocal language (**Mandarin / Cantonese / Japanese / English**) and output formats, then click **Start preparation**. Dual-vocal separation supports 4 non-destructive harmony-repair policies (zero model rerun), a 15-second loudness-matched A/B excerpt audition, and one-click send to **TuneLab** or **ACE Studio**.
3. **Tuning & 16+ Format Converter**: Open task outputs or local `SVP` (SV1/SV2), `USTX`, `VPR`/`VPRX`, `VSQX`, `ACEP`, `UFData`, or `TLPX` projects non-destructively in **Tuning** with batch lyrics, Chinese Pinyin conversion, and `commonnote` clipboard copy/paste; use **Project Converter** to safely convert across 16+ formats (including direct ACE Studio pitch transfer and timed LRC/SRT export).
4. **Vocal Repair & 16-Track Mixing**: Polish dry vocal stems in **Vocal Repair** (virtual-singer-only users can hide this entry anytime in Settings), then mix up to 16 tracks in **Mixing** powered by VWA's built-in MIT native engine (**zero external plugins required**) with ±30 s auto-align, live EQ/de-esser/compressor/reverb/spectrum, WAV mixdown, and **REAPER `.rpp`** multitrack export.
5. **PV, Video & Delivery**: Create offline **JIZURA** kinetic-text PVs, 16:9 / 9:16 still-image PVs, or synced MP4/MKV/MOV video muxes, and assemble publishing packages in **Delivery**.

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

- **Upgrading from an earlier v4.x release**: Open **Settings → Updates & About → Check for updates** inside VWA for a fast ~3.5 MB in-place hotfix with automatic post-install health verification and rollback—no need to redownload the full package.
- **Upgrading from older major / beta releases**: Close any running VWA instance, run **`VWA-Setup-<version>-x64.exe`**, and point it to your existing VWA folder for a non-destructive in-place upgrade that preserves `jobs/`, settings, presets, sign-in sessions, and downloaded models.
- **Optional Agent / MCP**: Compatible hosts can connect to the local MCP server via [MCP setup](tools/Setup-AgentMCP.ps1).
- **Troubleshooting & Community**: Check `launcher.log` for startup issues, or click the top-right **Local Diagnostics** button to export a privacy-redacted diagnostic `.zip` bundle or copy an AI troubleshooting prompt. QQ Community: **`490619616`**.

VWA's original code is licensed under [MIT](LICENSE). Third-party components retain their respective terms; see [notices](THIRD_PARTY_NOTICES.md). [Project repository](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant).
