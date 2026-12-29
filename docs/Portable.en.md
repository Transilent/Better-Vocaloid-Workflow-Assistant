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

- **⭐ Unified Setup & Upgrade Assistant (`VWA-Setup-<version>-x64.exe`)**: Recommended download from [Releases](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant/releases/latest). Installs **Split Layout v2** (`app/` + `data/` + `components-data/`) via a WAL transactional engine: lays down the lightweight **Pure Core** base (~689 MB unpacked), then lets you pick optional model packs (**AI Base Pack**, **Japanese Lyrics**, **Chinese Lyrics**) in Step 3 with automatic mirror acceleration, chunked resume, RSA-SHA256 manifest verification, and **non-destructive in-place upgrades** on existing folders.
- **Standalone Core Archive (`VWA-Core-<version>-x64.zip`)**: Clean Pure Core archive for manual or offline staging; extract, launch `VWA.exe`, and install language packs, 3-stem separation, or FoxJoy de-reverb on demand under **Models & Components**.

> GitHub auto-generated Source code archives and incremental update packages (`VWA-Program-Update.zip`, `VWA-Delta-*.zip`) do not contain a full runtime and must not be extracted manually as standalone installations.

## GPU Acceleration, Models & Mirrors

- **Runs on any hardware**: Automatically detects NVIDIA (CUDA / DirectML), AMD / Intel (WebGPU / DirectML), and pure CPU; customize anytime under **Settings → Hardware & Engine**.
- **Modular AI Packs**: Install language bundles, Mel-Band RoFormer 3-stem separation, BS-RoFormer WebGPU, or FoxJoy analysis-only de-reverb with one click in **Models & Components**.
- **Liquid Glass UI & Languages**: Dark-first Prism Frost Liquid Glass design with Light/Dark theme switching and instant English / Simplified Chinese / Japanese UI switching.
- **Accelerated Mirrors**: Verified mirrors enabled by default with automatic fallback; see [Download Sources](docs/DownloadSources.en.md) and [Simple Mixing](docs/SimpleMixingComponent.en.md).

## Updates & Diagnostics

- **Upgrading from `v4.3.0+`**: Open **Settings → Updates & About → Check for updates** inside VWA for RSA-SHA256 signed file-level delta updates (`VWA-Delta` / `VWA-Program-Update`) with atomic rollback—downloaded models remain untouched.
- **Migrating from `v4.0–v4.2.4` or `v3.x`**: Close any running VWA instance, run **`VWA-Setup-<version>-x64.exe`**, and point it to your existing VWA folder for a non-destructive in-place migration to Split Layout v2 that preserves `jobs/`, settings, presets, feedback tickets, sign-in sessions, and downloaded models (with unrecognized files safely retained in `data/migrated-unclassified/`).
- **Optional Agent / MCP**: Compatible hosts can connect to the local MCP server via [MCP setup](tools/Setup-AgentMCP.ps1).
- **Troubleshooting & Community**: Check `launcher.log` in your data folder for startup issues, or click **Local Diagnostics** / **Feedback** inside VWA to export or submit a privacy-redacted diagnostic `.zip` bundle. QQ Community: **`490619616`**.

VWA's original code is licensed under [MIT](LICENSE). Third-party components retain their respective terms; see [notices](THIRD_PARTY_NOTICES.md). [Project repository](https://github.com/Transilent/Better-Vocaloid-Workflow-Assistant).
